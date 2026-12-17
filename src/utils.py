"""Tiện ích hệ thống Windows, logging, xử lý chuỗi phụ đề và hộp thoại."""

import ctypes
from ctypes import wintypes
import logging
from logging.handlers import RotatingFileHandler
import os
import sys
import tempfile
import tkinter as tk
from tkinter import messagebox


def setup_logging(app_dir: str, enabled: bool = False) -> str:
    """Thiết lập log xoay vòng tối đa 1MB x 2 bản; tắt hoàn toàn nếu enabled=False."""
    root_logger = logging.getLogger()
    root_logger.setLevel(logging.INFO)
    root_logger.handlers.clear()

    if not enabled:
        root_logger.addHandler(logging.NullHandler())
        return ""

    candidates = [
        os.path.join(app_dir, "live_translate.log"),
        os.path.join(tempfile.gettempdir(), "live_translate.log"),
    ]

    for path in candidates:
        try:
            handler = RotatingFileHandler(
                path, maxBytes=1_000_000, backupCount=2, encoding="utf-8"
            )
            handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
            root_logger.addHandler(handler)
            return path
        except OSError:
            continue

    root_logger.addHandler(logging.NullHandler())
    return ""


def enable_windows_dpi_awareness() -> None:
    """Giúp chữ phụ đề sắc nét trên màn hình Windows có scale 125%/150%."""
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def acquire_single_instance_mutex(mutex_name: str) -> tuple[bool, int | None]:
    """
    Ngăn chạy trùng 2 tiến trình trên Windows (hỗ trợ chuẩn HANDLE 64-bit).
    Trả về (already_running, mutex_handle).
    """
    if sys.platform != "win32":
        return False, None
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
        kernel32.CreateMutexW.restype = wintypes.HANDLE
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL

        handle = kernel32.CreateMutexW(None, False, mutex_name)
        last_err = ctypes.get_last_error()
        if not handle:
            logging.warning("CreateMutexW thất bại (error=%s), bỏ qua kiểm tra trùng.", last_err)
            return False, None
        if last_err == 183:  # ERROR_ALREADY_EXISTS
            kernel32.CloseHandle(handle)
            return True, None
        return False, int(handle)
    except Exception as e:
        logging.warning("Không thể kiểm tra Single-Instance Mutex: %s", e)
        return False, None


def release_single_instance_mutex(handle: int | None) -> None:
    if sys.platform != "win32" or handle is None:
        return
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        kernel32.CloseHandle(wintypes.HANDLE(handle))
    except Exception:
        pass


def trim_subtitle(text: str, max_chars: int) -> str:
    """Cắt gọn chuỗi phụ đề theo ranh giới khoảng trắng để không đứt đôi từ."""
    clean = " ".join(text.split())
    if len(clean) <= max_chars:
        return clean
    sliced = clean[-max_chars:]
    space_idx = sliced.find(" ")
    if 0 <= space_idx < 25:
        return "…" + sliced[space_idx + 1 :]
    return "…" + sliced


class SubtitleBuffer:
    """Tích lũy phụ đề theo luồng và tự làm mới khi qua khoảng lặng hoặc đổi lượt nói."""

    def __init__(self, max_buffer_chars: int = 600, display_chars: int = 220, reset_gap_sec: float = 4.0):
        self._max_buffer_chars = max_buffer_chars
        self._display_chars = display_chars
        self._reset_gap_sec = reset_gap_sec
        self._buf = ""
        self._reset_pending = False
        self._last_ts = 0.0

    def mark_turn_boundary(self) -> None:
        self._reset_pending = True

    def append(self, text: str, now: float) -> str:
        if self._reset_pending or (self._last_ts and (now - self._last_ts) > self._reset_gap_sec):
            self._buf = ""
            self._reset_pending = False
        candidate = " ".join((self._buf + text).split())
        if len(candidate) > self._display_chars:
            # Lật sang trang mới thay vì trượt từng từ để chữ không bị nhảy lên dòng trên
            clean_new = " ".join(text.split())
            self._buf = clean_new[-self._display_chars :] if len(clean_new) > self._display_chars else clean_new
        else:
            self._buf = candidate
        self._last_ts = now
        return self._buf


def show_startup_error(title: str, message: str) -> None:
    root = tk.Tk()
    root.withdraw()
    messagebox.showerror(title, message)
    root.destroy()


def show_already_running_info() -> None:
    root = tk.Tk()
    root.withdraw()
    messagebox.showinfo(
        "Gemini Live Translate",
        "Ứng dụng đã đang chạy ngầm ở khay hệ thống (góc dưới bên phải thanh Taskbar).",
    )
    root.destroy()
