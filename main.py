"""Điểm khởi chạy chính của ứng dụng Gemini Live Translate."""

import os
import queue
import sys
import threading

from src.audio import list_output_devices
from src.backend import LiveTranslateBackend, check_genai_sdk_supported
from src.config import API_KEY, APP_MUTEX_NAME, ENABLE_FILE_LOGGING
from src.overlay import SubtitleOverlay
from src.tray import create_tray_icon
from src.utils import (
    acquire_single_instance_mutex,
    enable_windows_dpi_awareness,
    release_single_instance_mutex,
    setup_logging,
    show_already_running_info,
    show_startup_error,
)


def _get_app_dir() -> str:
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def main() -> None:
    if "--list-devices" in sys.argv:
        list_output_devices()
        return

    setup_logging(_get_app_dir(), enabled=ENABLE_FILE_LOGGING)
    enable_windows_dpi_awareness()

    already_running, mutex_handle = acquire_single_instance_mutex(APP_MUTEX_NAME)
    if already_running:
        show_already_running_info()
        return

    try:
        if not check_genai_sdk_supported():
            show_startup_error(
                "Phiên bản thư viện google-genai quá cũ",
                'Vui lòng cập nhật thư viện bằng lệnh:\npip install -U "google-genai>=3.2.0"',
            )
            raise SystemExit(1)

        if not API_KEY or API_KEY in ("DAN_API_KEY_CUA_BAN_VAO_DAY", "your_gemini_api_key_here"):
            show_startup_error(
                "Thiếu Gemini API Key",
                "Vui lòng thiết lập GEMINI_API_KEY trong file .env hoặc biến môi trường hệ thống.",
            )
            raise SystemExit(1)

        ui_q: queue.Queue = queue.Queue()
        backend = LiveTranslateBackend(ui_q)
        tray_ref = {"icon": None}
        quit_lock = threading.Lock()
        quitting = {"done": False}

        def handle_quit():
            with quit_lock:
                if quitting["done"]:
                    return
                quitting["done"] = True
            if tray_ref["icon"] is not None:
                try:
                    tray_ref["icon"].stop()
                except Exception:
                    pass
            ui_q.put(("quit", None))

        tray_ref["icon"] = create_tray_icon(ui_q, backend, handle_quit)
        backend.start_in_thread()

        overlay = SubtitleOverlay(
            ui_q,
            backend.toggle_pause,
            backend.request_reload_audio,
            backend.set_target_lang,
            handle_quit,
            on_source_lang_cb=backend.set_source_lang,
            on_toggle_tts_cb=backend.toggle_tts,
            on_toggle_duck_cb=backend.toggle_auto_duck,
        )
        try:
            overlay.run()
        finally:
            if tray_ref["icon"] is not None:
                try:
                    tray_ref["icon"].stop()
                except Exception:
                    pass
            backend.stop()
    finally:
        release_single_instance_mutex(mutex_handle)


if __name__ == "__main__":
    main()
