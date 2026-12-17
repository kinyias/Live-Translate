"""Biểu tượng khay hệ thống (System Tray) dùng pystray."""

import queue

from PIL import Image, ImageDraw
import pystray

from .config import QUICK_LANGUAGES, QUICK_SOURCE_LANGUAGES


def create_tray_icon(ui_queue: queue.Queue, backend, on_quit_cb):
    """Tạo biểu tượng chạy ngầm dưới khay hệ thống (System Tray) có dấu tick trạng thái."""
    img = Image.new("RGB", (64, 64), color="#1e88e5")
    draw = ImageDraw.Draw(img)
    draw.ellipse((14, 14, 50, 50), fill="#ffffff")

    def on_toggle_ui(icon, item):
        ui_queue.put(("toggle", None))

    def make_radio_item(label: str, code: str, on_select, get_current):
        return pystray.MenuItem(
            label,
            lambda icon, item: on_select(code),
            checked=lambda item: get_current() == code,
            radio=True,
        )

    src_lang_items = [
        make_radio_item(label, code, backend.set_source_lang, lambda: backend.source_lang)
        for label, code in QUICK_SOURCE_LANGUAGES
    ]
    lang_items = [
        make_radio_item(label, code, backend.set_target_lang, lambda: backend.target_lang)
        for label, code in QUICK_LANGUAGES
    ]

    menu = pystray.Menu(
        pystray.MenuItem("Ẩn / Hiện phụ đề", on_toggle_ui, default=True),
        pystray.MenuItem(
            "Tạm dừng dịch",
            lambda icon, item: backend.toggle_pause(),
            checked=lambda item: backend.paused,
        ),
        pystray.MenuItem("Chọn ngôn ngữ nguồn", pystray.Menu(*src_lang_items)),
        pystray.MenuItem("Đổi ngôn ngữ đích", pystray.Menu(*lang_items)),
        pystray.MenuItem(
            "Tải lại thiết bị loa/tai nghe",
            lambda icon, item: backend.request_reload_audio(),
        ),
        pystray.MenuItem(
            "Bật / Tắt chế độ Captions",
            lambda icon, item: ui_queue.put(("toggle_captions", None)),
        ),
        pystray.MenuItem(
            "Đọc giọng dịch (TTS)",
            lambda icon, item: backend.toggle_tts(),
            checked=lambda item: backend.play_translated_audio,
        ),
        pystray.MenuItem(
            "Giảm nhỏ tiếng gốc khi đọc dịch",
            lambda icon, item: backend.toggle_auto_duck(),
            checked=lambda item: backend.auto_duck,
        ),
        pystray.MenuItem("Thoát", lambda icon, item: on_quit_cb()),
    )
    icon = pystray.Icon("GeminiLiveTranslate", img, "Gemini Live Translate", menu)
    icon.run_detached()
    return icon
