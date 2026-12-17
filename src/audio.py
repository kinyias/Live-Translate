"""Xử lý tín hiệu PCM, liệt kê/tìm thiết bị WASAPI và tự động giảm âm lượng ứng dụng khác (Auto-duck)."""

from contextlib import contextmanager
import logging
import os
import threading

import numpy as np
import pyaudiowpatch as pyaudio

try:
    import comtypes
    from pycaw.pycaw import AudioUtilities
except ImportError:
    comtypes = None
    AudioUtilities = None

SILENCE_PCM_100MS = b"\x00" * (16000 * 2 // 10)  # 100ms im lặng chuẩn 16kHz Mono 16-bit PCM


def list_output_devices() -> None:
    """In danh sách thiết bị phát âm thanh WASAPI để chọn OUTPUT_DEVICE_INDEX."""
    pa = pyaudio.PyAudio()
    try:
        wasapi = pa.get_host_api_info_by_type(pyaudio.paWASAPI)
        default_idx = wasapi["defaultOutputDevice"]
        print("Danh sách thiết bị phát âm thanh (WASAPI Output):")
        for i in range(pa.get_device_count()):
            info = pa.get_device_info_by_index(i)
            if (
                info.get("hostApi") == wasapi["index"]
                and info.get("maxOutputChannels", 0) > 0
                and not info.get("isLoopbackDevice", False)
            ):
                mark = " [MẶC ĐỊNH]" if i == default_idx else ""
                print(f"  Index {i:2d}: {info['name']}{mark}")
    finally:
        pa.terminate()


def find_loopback_device(pa_inst, input_device_index: int | None = None):
    """Tìm thiết bị WASAPI Loopback tương ứng với input_device_index (hoặc loa mặc định nếu None)."""
    wasapi_info = pa_inst.get_host_api_info_by_type(pyaudio.paWASAPI)
    default_out_idx = wasapi_info["defaultOutputDevice"]
    capture_out_idx = input_device_index if input_device_index is not None else default_out_idx
    target_speakers = pa_inst.get_device_info_by_index(capture_out_idx)

    loopback_dev = None
    if input_device_index is None and hasattr(pa_inst, "get_default_wasapi_loopback"):
        try:
            loopback_dev = pa_inst.get_default_wasapi_loopback()
        except Exception:
            loopback_dev = None

    if loopback_dev is None:
        if target_speakers.get("isLoopbackDevice", False):
            loopback_dev = target_speakers
        else:
            for dev in pa_inst.get_loopback_device_info_generator():
                if target_speakers["name"] in dev["name"]:
                    loopback_dev = dev
                    break

    if loopback_dev is None or loopback_dev.get("maxInputChannels", 0) <= 0:
        raise RuntimeError(
            f"Không tìm thấy thiết bị WASAPI Loopback cho index={capture_out_idx}. "
            "Hãy đảm bảo máy tính đã cắm/bật thiết bị âm thanh hợp lệ."
        )
    return loopback_dev, default_out_idx, capture_out_idx


def _resample_linear(audio: np.ndarray, src_rate: int, dst_rate: int) -> np.ndarray:
    num_samples = int(round(audio.size * dst_rate / src_rate))
    if num_samples == 0:
        return np.empty(0, dtype=np.float32)
    x_old = np.linspace(0.0, 1.0, audio.size, endpoint=False)
    x_new = np.linspace(0.0, 1.0, num_samples, endpoint=False)
    return np.interp(x_new, x_old, audio)


def convert_to_16k_mono_pcm(raw_bytes: bytes, src_rate: int, src_channels: int) -> bytes:
    """Chuyển âm thanh hệ thống (44.1/48/96kHz Stereo/Multi-ch) sang chuẩn 16kHz Mono 16-bit PCM."""
    even_len = len(raw_bytes) - (len(raw_bytes) % 2)
    if even_len <= 0:
        return b""
    audio = np.frombuffer(raw_bytes[:even_len], dtype=np.int16)

    if src_channels > 1:
        valid_len = (audio.size // src_channels) * src_channels
        if valid_len == 0:
            return b""
        audio = audio[:valid_len].reshape(-1, src_channels).mean(axis=1)
    else:
        audio = audio.astype(np.float32)

    if src_rate % 16000 == 0 and src_rate > 16000:
        factor = src_rate // 16000
        valid_len = (audio.size // factor) * factor
        if valid_len == 0:
            return b""
        audio = audio[:valid_len].reshape(-1, factor).mean(axis=1)
    elif src_rate != 16000:
        audio = _resample_linear(audio, src_rate, 16000)
        if audio.size == 0:
            return b""

    return np.clip(audio, -32768, 32767).astype(np.int16).tobytes()


def convert_24k_mono_to_output(raw_bytes: bytes, dst_rate: int, dst_channels: int) -> bytes:
    """Chuyển âm thanh đầu ra 24kHz Mono của Gemini sang đúng chuẩn thiết bị phát."""
    if dst_rate == 24000 and dst_channels == 1:
        return raw_bytes

    even_len = len(raw_bytes) - (len(raw_bytes) % 2)
    if even_len <= 0:
        return b""
    audio = np.frombuffer(raw_bytes[:even_len], dtype=np.int16).astype(np.float32)

    if dst_rate != 24000:
        audio = _resample_linear(audio, 24000, dst_rate)
        if audio.size == 0:
            return b""

    if dst_channels > 1:
        audio = np.repeat(audio[:, None], dst_channels, axis=1).reshape(-1)

    return np.clip(audio, -32768, 32767).astype(np.int16).tobytes()


def compute_pcm16_rms(pcm_bytes: bytes) -> float:
    """Tính biên độ hiệu dụng (RMS) của buffer PCM 16-bit."""
    if not pcm_bytes:
        return 0.0
    samples = np.frombuffer(pcm_bytes, dtype=np.int16)
    if samples.size == 0:
        return 0.0
    return float(np.sqrt(np.mean(samples.astype(np.float32) ** 2)))


@contextmanager
def _com_scope():
    if comtypes is None:
        yield
        return
    comtypes.CoInitialize()
    try:
        yield
    finally:
        comtypes.CoUninitialize()


class AudioSessionDucker:
    """Tự động hạ âm lượng các ứng dụng khác khi TTS đang đọc và khôi phục lại ngay khi đọc xong."""

    def __init__(self):
        self._lock = threading.Lock()
        self._saved_volumes: dict[int, float] = {}
        self._warned_missing = False

    def duck(self, ratio: float) -> None:
        if AudioUtilities is None:
            if not self._warned_missing:
                logging.warning("Thiếu thư viện pycaw nên không thể bật Auto-duck tiếng gốc.")
                self._warned_missing = True
            return
        ratio = max(0.0, min(1.0, float(ratio)))
        if ratio >= 1.0:
            return

        current_pid = os.getpid()
        with self._lock:
            try:
                with _com_scope():
                    for session in AudioUtilities.GetAllSessions():
                        pid = getattr(session, "ProcessId", 0)
                        if not pid or pid == current_pid:
                            continue
                        if pid in self._saved_volumes:
                            continue
                        vol = getattr(session, "SimpleAudioVolume", None)
                        if vol is None:
                            continue
                        orig = float(vol.GetMasterVolume())
                        self._saved_volumes[pid] = orig
                        vol.SetMasterVolume(max(0.0, min(1.0, orig * ratio)), None)
            except Exception as e:
                logging.warning("Không thể giảm nhỏ tiếng gốc (Auto-duck): %s", e)

    def restore(self) -> None:
        if AudioUtilities is None:
            return
        with self._lock:
            if not self._saved_volumes:
                return
            saved = dict(self._saved_volumes)
            self._saved_volumes.clear()
            try:
                with _com_scope():
                    for session in AudioUtilities.GetAllSessions():
                        pid = getattr(session, "ProcessId", 0)
                        if pid in saved:
                            vol = getattr(session, "SimpleAudioVolume", None)
                            if vol is not None:
                                vol.SetMasterVolume(saved[pid], None)
            except Exception as e:
                logging.warning("Không thể khôi phục âm lượng tiếng gốc: %s", e)
