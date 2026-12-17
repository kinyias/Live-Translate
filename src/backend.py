"""Backend thu âm WASAPI Loopback, phát TTS chống lặp và kết nối Gemini Live Translate."""

import asyncio
from collections import deque
import logging
import queue
import threading
import time

from google import genai
from google.genai import types
import pyaudiowpatch as pyaudio

from .audio import (
    SILENCE_PCM_100MS,
    AudioSessionDucker,
    compute_pcm16_rms,
    convert_24k_mono_to_output,
    convert_to_16k_mono_pcm,
    find_loopback_device,
)
from .config import (
    API_KEY,
    AUTO_DUCK_ORIGINAL,
    CUSTOM_VOCABULARY,
    DUCK_VOLUME_RATIO,
    HANGOVER_SEC,
    IDLE_DISCONNECT_SEC,
    INPUT_DEVICE_INDEX,
    MODEL_ID,
    OUTPUT_DEVICE_INDEX,
    PLAY_TRANSLATED_AUDIO,
    SILENCE_THRESHOLD,
    SOURCE_LANG,
    SPEECH_START_CHUNKS,
    SUBTITLE_RESET_GAP_SEC,
    TARGET_LANG,
    TTS_COOLDOWN_SEC,
    WS_SEND_TIMEOUT_SEC,
)
from .utils import SubtitleBuffer

_SOURCE_LANG_NAMES = {
    "zh-CN": "Mandarin Chinese (zh-CN)",
    "zh-TW": "Traditional Chinese (zh-TW)",
    "en-US": "English (en-US)",
    "ja-JP": "Japanese (ja-JP)",
    "ko-KR": "Korean (ko-KR)",
    "vi-VN": "Vietnamese (vi-VN)",
}


def check_genai_sdk_supported() -> bool:
    """Kiểm tra thư viện google-genai có hỗ trợ TranslationConfig hay không."""
    return hasattr(types, "TranslationConfig")


class LiveTranslateBackend:
    """Bắt âm thanh WASAPI Loopback, chống vòng lặp TTS và tự đóng/mở Live theo âm thanh."""

    def __init__(self, ui_queue: queue.Queue):
        self.ui_queue = ui_queue
        self.running = True
        self.paused = False
        self.in_session = False
        self.accepting_audio = False
        self.source_lang = SOURCE_LANG
        self.target_lang = TARGET_LANG
        self.play_translated_audio = PLAY_TRANSLATED_AUDIO
        self.auto_duck = AUTO_DUCK_ORIGINAL
        self._transcription_hints_supported = True
        self._reload_requested = False
        self._reconnect_requested = False

        self._status_lock = threading.Lock()
        self._last_status = None

        self.loop = None
        self.audio_queue = None
        self._wake_event = None
        self._session_task = None
        self._backend_thread = None

        # Khóa bảo vệ vòng đời PortAudio (callback tuyệt đối không chạm khóa này để tránh deadlock)
        self._audio_lock = threading.Lock()
        self.pa = None
        self.in_stream = None
        self.out_stream = None
        self.out_rate = 24000
        self.out_channels = 1

        # Trạng thái VAD: CHỈ audio callback được đọc/ghi _speech_streak và _pre_buffer
        self._vad_reset_needed = False
        self._speech_streak = 0
        self._pre_buffer = deque(maxlen=SPEECH_START_CHUNKS)
        self._last_sound_time = 0.0
        self._last_server_time = 0.0

        # Trạng thái chống vòng lặp âm thanh (Echo Gating)
        self.same_device_playback = False
        self.tts_queue = queue.Queue(maxsize=120)
        self._tts_buf_lock = threading.Lock()
        self._tts_out_buf = bytearray()
        self._tts_stop_event = threading.Event()
        self._tts_interrupt_event = threading.Event()
        self._tts_thread = None
        self.is_tts_playing = False
        self.tts_mute_until = 0.0
        self._ducker = AudioSessionDucker()

        self.client = genai.Client(
            api_key=API_KEY,
            http_options={"api_version": "v1beta"},
        )

    def set_status(self, text: str):
        with self._status_lock:
            if text != self._last_status:
                self._last_status = text
                self.ui_queue.put(("status", text))

    def _wake_async_loop(self, cancel_session: bool = False):
        loop = self.loop
        if loop is None or loop.is_closed():
            return

        def _do_wake():
            if self._wake_event is not None:
                self._wake_event.set()
            if cancel_session and self._session_task is not None and not self._session_task.done():
                self._session_task.cancel()

        try:
            loop.call_soon_threadsafe(_do_wake)
        except RuntimeError:
            pass

    def _enqueue_tts(self, pcm_bytes: bytes):
        if self.paused or not self.running:
            return
        if self.tts_queue.full():
            try:
                self.tts_queue.get_nowait()
            except queue.Empty:
                pass
        try:
            self.tts_queue.put_nowait(pcm_bytes)
        except queue.Full:
            pass

    def _clear_tts_queue(self):
        self._tts_interrupt_event.set()
        while not self.tts_queue.empty():
            try:
                self.tts_queue.get_nowait()
            except queue.Empty:
                break
        with self._tts_buf_lock:
            self._tts_out_buf.clear()

    def _is_input_stream_active(self) -> bool:
        with self._audio_lock:
            stream = self.in_stream
            if stream is None:
                return False
            try:
                return bool(stream.is_active())
            except Exception:
                return False

    def _safe_enqueue(self, chunks: list[bytes]):
        loop = self.loop
        if not self.running or loop is None or loop.is_closed():
            return
        try:
            loop.call_soon_threadsafe(self._enqueue_batch, chunks)
        except RuntimeError:
            pass

    def _enqueue_batch(self, chunks: list[bytes]):
        if not self.running or not self.accepting_audio or self.audio_queue is None:
            return
        for pcm_bytes in chunks:
            if self.audio_queue.full():
                try:
                    self.audio_queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            self.audio_queue.put_nowait(pcm_bytes)

    def _drain_audio_queue(self):
        if self.audio_queue is None:
            return
        while not self.audio_queue.empty():
            try:
                self.audio_queue.get_nowait()
            except asyncio.QueueEmpty:
                break

    def toggle_pause(self):
        self.paused = not self.paused
        self._vad_reset_needed = True
        self.ui_queue.put(("paused", self.paused))
        if self.paused:
            self.accepting_audio = False
            self._clear_tts_queue()
            self._ducker.restore()
            if self.loop and not self.loop.is_closed():
                try:
                    self.loop.call_soon_threadsafe(self._drain_audio_queue)
                except RuntimeError:
                    pass
            self.set_status("⏸ Đã tạm dừng dịch")
        else:
            self._tts_interrupt_event.clear()
            self.set_status(f"● Chế độ chờ [{self._lang_badge()}] (không tốn quota — tự Live khi có tiếng)")
        self._wake_async_loop()

    def _lang_badge(self, src_lang: str | None = None, dst_lang: str | None = None) -> str:
        src = src_lang if src_lang is not None else self.source_lang
        dst = dst_lang if dst_lang is not None else self.target_lang
        return dst if src == "auto" else f"{src}→{dst}"

    def set_source_lang(self, lang_code: str):
        if lang_code == self.source_lang:
            return
        self.source_lang = lang_code
        self._reconnect_requested = True
        self._clear_tts_queue()
        self.ui_queue.put(("source_lang", lang_code))
        self.ui_queue.put(("clear", None))
        label = "Tự động" if lang_code == "auto" else lang_code
        self.set_status(f"↻ Đã đổi ngôn ngữ nguồn sang [{label}] (đang dịch → {self.target_lang})")
        self._wake_async_loop()

    def set_target_lang(self, lang_code: str):
        if lang_code == self.target_lang:
            return
        self.target_lang = lang_code
        self._reconnect_requested = True
        self._clear_tts_queue()
        self.ui_queue.put(("lang", lang_code))
        self.ui_queue.put(("clear", None))
        self.set_status(f"↻ Đã đổi ngôn ngữ đích sang [{self._lang_badge()}]")
        self._wake_async_loop()

    def toggle_tts(self):
        self.play_translated_audio = not self.play_translated_audio
        self.ui_queue.put(("tts", self.play_translated_audio))
        if not self.play_translated_audio:
            self._clear_tts_queue()
            self._ducker.restore()
        self._reload_requested = True
        self.accepting_audio = False
        state = "bật" if self.play_translated_audio else "tắt"
        self.set_status(f"↻ Đã {state} đọc giọng dịch (TTS)")
        self._wake_async_loop()

    def toggle_auto_duck(self):
        self.auto_duck = not self.auto_duck
        self.ui_queue.put(("auto_duck", self.auto_duck))
        if not self.auto_duck:
            self._ducker.restore()
        state = "bật" if self.auto_duck else "tắt"
        self.set_status(f"↻ Đã {state} tự giảm nhỏ tiếng gốc khi đọc dịch")

    def request_reload_audio(self):
        """Khởi tạo lại thiết bị âm thanh sau khi người dùng cắm/rút tai nghe hoặc đổi loa mặc định."""
        self._reload_requested = True
        self.accepting_audio = False
        self.set_status("↻ Đang tải lại thiết bị âm thanh...")
        self._wake_async_loop()

    def _close_audio(self):
        """Dừng sạch luồng TTS trước, sau đó mới đóng PortAudio theo đúng thứ tự an toàn."""
        with self._audio_lock:
            self.accepting_audio = False
            self._tts_stop_event.set()
            self._clear_tts_queue()
            if self._tts_thread and self._tts_thread.is_alive():
                try:
                    self.tts_queue.put_nowait(None)
                except queue.Full:
                    pass
                self._tts_thread.join(timeout=3.0)
            self._tts_thread = None
            self._clear_tts_queue()
            self.is_tts_playing = False
            self._ducker.restore()

            for stream in (self.in_stream, self.out_stream):
                if stream:
                    try:
                        if stream.is_active():
                            stream.stop_stream()
                    except Exception:
                        pass
                    try:
                        stream.close()
                    except Exception:
                        pass
            self.in_stream = None
            self.out_stream = None

            if self.pa:
                try:
                    self.pa.terminate()
                except Exception:
                    pass
                self.pa = None

    def stop(self):
        """Dừng ứng dụng tức thì và giải phóng sạch mọi luồng & thiết bị âm thanh."""
        if not self.running:
            return
        self.running = False
        self.accepting_audio = False
        self._tts_stop_event.set()
        self._clear_tts_queue()
        self._wake_async_loop(cancel_session=True)

        if self._backend_thread and self._backend_thread.is_alive():
            if threading.current_thread() is not self._backend_thread:
                self._backend_thread.join(timeout=3.5)

        self._close_audio()

    def _tts_worker(self):
        """Nạp PCM đã resample vào bộ đệm phát non-blocking và quản lý Echo Gating / Auto-duck."""
        err_logged = False
        tts_play_logged = False
        played_chunks = 0
        empty_since: float | None = None
        try:
            while self.running and not self._tts_stop_event.is_set():
                try:
                    data = self.tts_queue.get(timeout=0.05)
                except queue.Empty:
                    data = b""

                if data is None or self._tts_stop_event.is_set():
                    break

                if data and not self.paused and self.play_translated_audio:
                    self._tts_interrupt_event.clear()
                    try:
                        out_pcm = convert_24k_mono_to_output(data, self.out_rate, self.out_channels)
                        if out_pcm:
                            if not tts_play_logged:
                                logging.info(
                                    "Đang phát TTS ra loa (callback): %d bytes -> %d bytes (%dHz, %dch)",
                                    len(data),
                                    len(out_pcm),
                                    self.out_rate,
                                    self.out_channels,
                                )
                                tts_play_logged = True
                            max_buf_bytes = max(1, int(self.out_rate * 15)) * self.out_channels * 2
                            with self._tts_buf_lock:
                                self._tts_out_buf.extend(out_pcm)
                                if len(self._tts_out_buf) > max_buf_bytes:
                                    excess = len(self._tts_out_buf) - max_buf_bytes
                                    del self._tts_out_buf[:excess]
                            played_chunks += 1
                            empty_since = None
                            if not self.is_tts_playing:
                                self.is_tts_playing = True
                                if self.auto_duck and self.same_device_playback:
                                    self._ducker.duck(DUCK_VOLUME_RATIO)
                        err_logged = False
                    except Exception as e:
                        if not err_logged:
                            logging.warning("Lỗi chuẩn bị âm thanh TTS: %s", e)
                            err_logged = True
                    continue

                with self._tts_buf_lock:
                    buf_len = len(self._tts_out_buf)

                if self.paused or not self.play_translated_audio:
                    if self.is_tts_playing:
                        logging.info("TTS dừng do tạm dừng/tắt -> khôi phục tiếng gốc")
                        played_chunks = 0
                        empty_since = None
                        self.is_tts_playing = False
                        self.tts_mute_until = time.monotonic() + TTS_COOLDOWN_SEC
                        self._ducker.restore()
                elif self.is_tts_playing and buf_len == 0 and self.tts_queue.empty():
                    now = time.monotonic()
                    if empty_since is None:
                        empty_since = now
                    elif (now - empty_since) >= 0.25:
                        logging.info("TTS đọc xong %d gói -> khôi phục tiếng gốc", played_chunks)
                        played_chunks = 0
                        empty_since = None
                        self.is_tts_playing = False
                        self.tts_mute_until = now + TTS_COOLDOWN_SEC
                        self._ducker.restore()
                elif buf_len > 0:
                    empty_since = None
        finally:
            self.is_tts_playing = False
            self._ducker.restore()

    def _open_tts_output_stream(self, pa_inst, default_out_idx):
        """Mở luồng phát TTS non-blocking (stream_callback) theo chuẩn gốc của thiết bị."""
        target_idx = OUTPUT_DEVICE_INDEX if OUTPUT_DEVICE_INDEX is not None else default_out_idx
        dev_info = pa_inst.get_device_info_by_index(target_idx)
        native_rate = int(dev_info.get("defaultSampleRate", 48000))
        native_ch = min(2, max(1, int(dev_info.get("maxOutputChannels", 1))))

        candidates = [
            (native_rate, native_ch),
            (24000, native_ch),
            (native_rate, 1),
            (24000, 1),
        ]
        last_err = None
        for rate, ch in candidates:
            try:
                frame_bytes = ch * 2
                frames_per_buf = max(1, int(rate * 0.05))

                def out_callback(in_data, frame_count, time_info, status, _fb=frame_bytes):
                    needed = frame_count * _fb
                    with self._tts_buf_lock:
                        if (
                            not self.running
                            or self.paused
                            or not self.play_translated_audio
                            or not self._tts_out_buf
                        ):
                            return (b"\x00" * needed, pyaudio.paContinue)
                        take = min(needed, len(self._tts_out_buf))
                        chunk = bytes(self._tts_out_buf[:take])
                        del self._tts_out_buf[:take]
                    if take < needed:
                        chunk += b"\x00" * (needed - take)
                    return (chunk, pyaudio.paContinue)

                stream = pa_inst.open(
                    format=pyaudio.paInt16,
                    channels=ch,
                    rate=rate,
                    frames_per_buffer=frames_per_buf,
                    output=True,
                    output_device_index=target_idx,
                    stream_callback=out_callback,
                )
                stream.start_stream()
                self.out_rate = rate
                self.out_channels = ch
                logging.info("Mở luồng phát TTS (callback): %s (%dHz, %dch)", dev_info["name"], rate, ch)
                return stream
            except Exception as e:
                last_err = e
        raise RuntimeError(f"Không thể mở thiết bị phát TTS (index={target_idx}): {last_err}")

    def _start_audio_capture(self):
        self._close_audio()
        with self._audio_lock:
            if not self.running:
                return

            pa_inst = pyaudio.PyAudio()
            try:
                loopback_dev, default_out_idx, capture_out_idx = find_loopback_device(
                    pa_inst, INPUT_DEVICE_INDEX
                )
                out_target_idx = (
                    OUTPUT_DEVICE_INDEX if OUTPUT_DEVICE_INDEX is not None else default_out_idx
                )

                self.same_device_playback = self.play_translated_audio and (
                    out_target_idx == capture_out_idx
                )

                src_rate = int(loopback_dev["defaultSampleRate"])
                src_channels = int(loopback_dev["maxInputChannels"])
                chunk_frames = max(1, int(src_rate * 0.1))  # 100ms mỗi gói

                if self.play_translated_audio:
                    self.out_stream = self._open_tts_output_stream(pa_inst, default_out_idx)
                    self._clear_tts_queue()
                    self._tts_stop_event.clear()
                    self._tts_interrupt_event.clear()
                    self._tts_thread = threading.Thread(target=self._tts_worker, daemon=True)
                    self._tts_thread.start()

                self._vad_reset_needed = True

                def callback(in_data, frame_count, time_info, status):
                    if not self.running or self.paused or not self.accepting_audio:
                        self._speech_streak = 0
                        self._pre_buffer.clear()
                        return (None, pyaudio.paContinue)

                    if self._vad_reset_needed:
                        self._vad_reset_needed = False
                        self._speech_streak = 0
                        self._pre_buffer.clear()

                    now = time.monotonic()

                    # 1. CHỐNG VÒNG LẶP VÔ TẬN: Khóa thu âm khi đang đọc tiếng dịch trên cùng loa
                    if self.same_device_playback and (self.is_tts_playing or now < self.tts_mute_until):
                        self._speech_streak = 0
                        self._pre_buffer.clear()
                        return (None, pyaudio.paContinue)

                    pcm16k = convert_to_16k_mono_pcm(in_data, src_rate, src_channels)
                    if not pcm16k:
                        return (None, pyaudio.paContinue)

                    rms = compute_pcm16_rms(pcm16k)

                    # 2. CHỈ ĐẨY DỮ LIỆU KHI CÓ ÂM THANH THỰC SỰ
                    if rms > SILENCE_THRESHOLD:
                        self._last_sound_time = now
                        self._speech_streak += 1

                        if self.in_session:
                            self._safe_enqueue([pcm16k])
                        else:
                            self._pre_buffer.append(pcm16k)
                            if self._speech_streak >= SPEECH_START_CHUNKS:
                                chunks = list(self._pre_buffer)
                                self._pre_buffer.clear()
                                self._safe_enqueue(chunks)
                    else:
                        self._speech_streak = 0
                        self._pre_buffer.clear()

                    return (None, pyaudio.paContinue)

                self.in_stream = pa_inst.open(
                    format=pyaudio.paInt16,
                    channels=src_channels,
                    rate=src_rate,
                    frames_per_buffer=chunk_frames,
                    input=True,
                    input_device_index=loopback_dev["index"],
                    stream_callback=callback,
                )
                self.in_stream.start_stream()
                self.pa = pa_inst
                logging.info(
                    "Đang bắt âm thanh từ: %s (%dHz, %dch)",
                    loopback_dev["name"],
                    src_rate,
                    src_channels,
                )
            except Exception:
                self._tts_stop_event.set()
                try:
                    self.tts_queue.put_nowait(None)
                except queue.Full:
                    pass
                if self._tts_thread and self._tts_thread.is_alive():
                    self._tts_thread.join(timeout=1.5)
                self._tts_thread = None
                if self.out_stream:
                    try:
                        self.out_stream.close()
                    except Exception:
                        pass
                    self.out_stream = None
                try:
                    pa_inst.terminate()
                except Exception:
                    pass
                raise

    @staticmethod
    def _is_unsupported_hint_error(err: Exception) -> bool:
        msg = str(err).lower()
        return any(
            token in msg
            for token in ("1007", "1008", "invalid", "unsupported", "not supported", "language_code", "custom_vocabulary")
        )

    @staticmethod
    def _build_live_config(src_lang: str, dst_lang: str, use_transcription_hints: bool) -> types.LiveConnectConfig:
        input_kwargs: dict = {}
        if use_transcription_hints:
            if src_lang != "auto":
                input_kwargs["language_codes"] = [src_lang]
            if CUSTOM_VOCABULARY:
                input_kwargs["custom_vocabulary"] = list(CUSTOM_VOCABULARY)

        sys_instruction = None
        if src_lang != "auto":
            src_name = _SOURCE_LANG_NAMES.get(src_lang, src_lang)
            sys_instruction = (
                f"The incoming speech is in {src_name}. "
                f"Transcribe the {src_name} audio accurately and translate it naturally into {dst_lang}."
            )

        return types.LiveConnectConfig(
            response_modalities=["AUDIO"],
            system_instruction=sys_instruction,
            input_audio_transcription=types.AudioTranscriptionConfig(**input_kwargs),
            output_audio_transcription=types.AudioTranscriptionConfig(),
            translation_config=types.TranslationConfig(
                target_language_code=dst_lang,
                echo_target_language=False,
            ),
        )

    async def _run_session(self, first_chunk: bytes) -> bool:
        active_src_lang = self.source_lang
        active_lang = self.target_lang
        badge = self._lang_badge(active_src_lang, active_lang)

        self.in_session = True
        now_start = time.monotonic()
        self._last_sound_time = now_start
        self._last_server_time = now_start
        connected_ok = False
        self.set_status(f"● Đang kết nối Gemini 4 Live Translate [{badge}]...")

        try:
            while True:
                use_hints = self._transcription_hints_supported and (
                    active_src_lang != "auto" or bool(CUSTOM_VOCABULARY)
                )
                config = self._build_live_config(active_src_lang, active_lang, use_hints)
                try:
                    async with self.client.aio.live.connect(model=MODEL_ID, config=config) as session:
                        connected_ok = True
                        self.set_status(f"● Đang dịch trực tiếp [{badge}] (Live)")
                        stop_event = asyncio.Event()

                        async def sender():
                            stream_end_sent = False
                            await asyncio.wait_for(
                                session.send_realtime_input(
                                    audio=types.Blob(data=first_chunk, mime_type="audio/pcm;rate=16000")
                                ),
                                timeout=WS_SEND_TIMEOUT_SEC,
                            )

                            while self.running and not stop_event.is_set():
                                if self.paused or self._reload_requested or self._reconnect_requested:
                                    stop_event.set()
                                    break

                                if not self._is_input_stream_active():
                                    self._reload_requested = True
                                    stop_event.set()
                                    break

                                try:
                                    chunk = await asyncio.wait_for(self.audio_queue.get(), timeout=0.1)
                                    stream_end_sent = False
                                    await asyncio.wait_for(
                                        session.send_realtime_input(
                                            audio=types.Blob(data=chunk, mime_type="audio/pcm;rate=16000")
                                        ),
                                        timeout=WS_SEND_TIMEOUT_SEC,
                                    )
                                except asyncio.TimeoutError:
                                    now = time.monotonic()
                                    since_sound = now - self._last_sound_time
                                    last_active = max(
                                        self._last_sound_time,
                                        self._last_server_time,
                                        self.tts_mute_until,
                                    )

                                    if self.same_device_playback and self.is_tts_playing:
                                        continue

                                    # Tự bơm 1.5s im lặng cuối câu (kể cả khi WASAPI ngủ lúc bấm Pause video)
                                    if since_sound <= HANGOVER_SEC:
                                        await asyncio.wait_for(
                                            session.send_realtime_input(
                                                audio=types.Blob(
                                                    data=SILENCE_PCM_100MS,
                                                    mime_type="audio/pcm;rate=16000",
                                                )
                                            ),
                                            timeout=WS_SEND_TIMEOUT_SEC,
                                        )
                                    # Gửi audio_stream_end=True đúng 1 lần để ép server xả nốt câu dịch cuối
                                    elif not stream_end_sent:
                                        logging.info("Gửi audio_stream_end=True lên Gemini")
                                        await asyncio.wait_for(
                                            session.send_realtime_input(audio_stream_end=True),
                                            timeout=WS_SEND_TIMEOUT_SEC,
                                        )
                                        stream_end_sent = True

                                    # Im lặng đủ lâu -> đóng WebSocket để không tốn quota Free Tier
                                    if (now - last_active) >= IDLE_DISCONNECT_SEC:
                                        logging.info("Ngắt phiên Live do im lặng %.1fs", now - last_active)
                                        self.set_status(
                                            f"● Im lặng [{badge}] — đã ngắt Live (không tốn quota)"
                                        )
                                        stop_event.set()
                                        break

                        async def receiver():
                            src_sub = SubtitleBuffer(
                                max_buffer_chars=600,
                                display_chars=220,
                                reset_gap_sec=SUBTITLE_RESET_GAP_SEC,
                            )
                            dst_sub = SubtitleBuffer(
                                max_buffer_chars=600,
                                display_chars=280,
                                reset_gap_sec=SUBTITLE_RESET_GAP_SEC,
                            )
                            tts_recv_logged = False
                            turn_tts_chunks = 0

                            while self.running and not stop_event.is_set():
                                got_any = False
                                async for response in session.receive():
                                    got_any = True
                                    if not self.running or stop_event.is_set():
                                        break

                                    if response.go_away is not None:
                                        self.set_status("↻ Sắp hết phiên 60 phút, tự động kết nối lại...")
                                        stop_event.set()
                                        break

                                    sc = response.server_content
                                    if not sc:
                                        continue

                                    now = time.monotonic()
                                    self._last_server_time = now

                                    if sc.interrupted:
                                        logging.info("Gemini server gửi interrupted (giữ hàng đợi TTS)")
                                        dst_sub.mark_turn_boundary()

                                    if sc.input_transcription and sc.input_transcription.text:
                                        self.ui_queue.put(("src", src_sub.append(sc.input_transcription.text, now)))

                                    if sc.output_transcription and sc.output_transcription.text:
                                        self.ui_queue.put(("dst", dst_sub.append(sc.output_transcription.text, now)))

                                    if self.play_translated_audio and sc.model_turn:
                                        for part in sc.model_turn.parts:
                                            if part.inline_data and part.inline_data.data:
                                                turn_tts_chunks += 1
                                                if not tts_recv_logged or turn_tts_chunks <= 5:
                                                    logging.info(
                                                        "Nhận audio TTS #%d từ Gemini (%d bytes, rms=%.0f, qsize=%d)",
                                                        turn_tts_chunks,
                                                        len(part.inline_data.data),
                                                        compute_pcm16_rms(part.inline_data.data),
                                                        self.tts_queue.qsize(),
                                                    )
                                                    tts_recv_logged = True
                                                self._enqueue_tts(part.inline_data.data)

                                    if sc.turn_complete:
                                        logging.info("Hoàn tất lượt dịch (turn_complete, %d gói TTS)", turn_tts_chunks)
                                        turn_tts_chunks = 0
                                        src_sub.mark_turn_boundary()
                                        dst_sub.mark_turn_boundary()

                                if not got_any:
                                    logging.info("session.receive() kết thúc (got_any=False)")
                                    break

                        send_task = asyncio.create_task(sender())
                        recv_task = asyncio.create_task(receiver())
                        try:
                            done, pending = await asyncio.wait(
                                {send_task, recv_task}, return_when=asyncio.FIRST_COMPLETED
                            )
                        except asyncio.CancelledError:
                            send_task.cancel()
                            recv_task.cancel()
                            await asyncio.gather(send_task, recv_task, return_exceptions=True)
                            raise

                        for task in pending:
                            task.cancel()
                        await asyncio.gather(*pending, return_exceptions=True)

                        for task in done:
                            if not task.cancelled() and task.exception():
                                raise task.exception()
                    break
                except Exception as e:
                    if not connected_ok and use_hints and self._is_unsupported_hint_error(e):
                        logging.warning(
                            "Endpoint không hỗ trợ language_codes/custom_vocabulary (%s); tự chuyển sang chỉ dùng system_instruction.",
                            e,
                        )
                        self._transcription_hints_supported = False
                        continue
                    raise
        finally:
            self.in_session = False
            self._vad_reset_needed = True
            self._drain_audio_queue()

        return connected_ok

    async def _interruptible_sleep(self, seconds: float):
        """Ngủ có thể bị đánh thức tức thì khi người dùng Thoát, Tạm dừng hoặc Tải lại loa."""
        self._wake_event.clear()
        try:
            await asyncio.wait_for(self._wake_event.wait(), timeout=seconds)
        except asyncio.TimeoutError:
            pass

    async def _main_loop(self):
        self.loop = asyncio.get_running_loop()
        self.audio_queue = asyncio.Queue(maxsize=25)
        self._wake_event = asyncio.Event()

        try:
            try:
                self._start_audio_capture()
            except Exception as e:
                logging.exception("Không thể khởi tạo thu âm thanh WASAPI")
                self.ui_queue.put(("fatal", f"Không thể bắt âm thanh hệ thống:\n{e}"))
                return

            backoff = 2.0
            idle_notice_shown = False

            while self.running:
                if self._reload_requested or not self._is_input_stream_active():
                    self._reload_requested = False
                    self.accepting_audio = False
                    idle_notice_shown = False
                    try:
                        self._start_audio_capture()
                        self.set_status(
                            f"● Đã tải lại loa/tai nghe [{self._lang_badge()}] — đang chờ tiếng"
                        )
                        idle_notice_shown = True
                    except Exception as e:
                        logging.warning("Chờ thiết bị âm thanh mới: %s", e)
                        self.set_status("⚠ Không thấy loa/tai nghe — đang thử lại...")
                        await self._interruptible_sleep(3.0)
                        continue

                if self._reconnect_requested:
                    self._reconnect_requested = False
                    self._vad_reset_needed = True
                    self._drain_audio_queue()
                    idle_notice_shown = False

                if self.paused:
                    self.accepting_audio = False
                    idle_notice_shown = False
                    await self._interruptible_sleep(0.5)
                    continue

                if not self.accepting_audio:
                    self._vad_reset_needed = True
                    self._drain_audio_queue()
                    self.accepting_audio = True

                if not idle_notice_shown:
                    self.set_status(
                        f"● Chế độ chờ [{self._lang_badge()}] (không tốn quota — tự Live khi có tiếng)"
                    )
                    idle_notice_shown = True

                try:
                    first_chunk = await asyncio.wait_for(self.audio_queue.get(), timeout=0.5)
                except asyncio.TimeoutError:
                    continue

                if self.paused or self._reload_requested or self._reconnect_requested or not self.running:
                    continue

                try:
                    self._session_task = asyncio.create_task(self._run_session(first_chunk))
                    ok = await self._session_task
                    if ok:
                        backoff = 2.0
                    with self._status_lock:
                        idle_notice_shown = (
                            self._last_status is not None and "Im lặng" in self._last_status
                        )
                except asyncio.CancelledError:
                    if not self.running:
                        break
                    idle_notice_shown = False
                except Exception as e:
                    logging.exception("Lỗi phiên Gemini Live Translate")
                    self.accepting_audio = False
                    self._drain_audio_queue()
                    idle_notice_shown = False
                    short_err = str(e).splitlines()[0][:70]
                    self.set_status(
                        f"⚠ Lỗi ({type(e).__name__}: {short_err}) — thử lại sau {int(backoff)}s"
                    )
                    await self._interruptible_sleep(backoff)
                    backoff = min(backoff * 2.0, 30.0)
                finally:
                    self._session_task = None
        finally:
            self._close_audio()
            try:
                if hasattr(self.client, "aio") and hasattr(self.client.aio, "aclose"):
                    await self.client.aio.aclose()
            except Exception:
                pass

    def start_in_thread(self):
        self._backend_thread = threading.Thread(
            target=lambda: asyncio.run(self._main_loop()), daemon=True
        )
        self._backend_thread.start()
