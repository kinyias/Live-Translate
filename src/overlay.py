"""Cửa sổ phụ đề nổi trong suốt bằng Tkinter."""

import queue
import tkinter as tk
from tkinter import messagebox

from .config import (
    AUTO_DUCK_ORIGINAL,
    CAPTIONS_MODE,
    PLAY_TRANSLATED_AUDIO,
    QUICK_LANGUAGES,
    QUICK_SOURCE_LANGUAGES,
    SOURCE_LANG,
    TARGET_LANG,
)


class SubtitleOverlay:
    """Cửa sổ phụ đề nổi trong suốt, tự co giãn vừa chữ (không che mất chữ) và kéo co giãn được."""

    def __init__(
        self,
        ui_queue: queue.Queue,
        on_pause_cb,
        on_reload_cb,
        on_lang_cb,
        on_quit_cb,
        on_source_lang_cb=None,
        on_toggle_tts_cb=None,
        on_toggle_duck_cb=None,
    ):
        self.ui_queue = ui_queue
        self.on_pause_cb = on_pause_cb
        self.on_reload_cb = on_reload_cb
        self.on_lang_cb = on_lang_cb
        self.on_quit_cb = on_quit_cb
        self.on_source_lang_cb = on_source_lang_cb
        self.on_toggle_tts_cb = on_toggle_tts_cb
        self.on_toggle_duck_cb = on_toggle_duck_cb

        self.root = tk.Tk()
        self.root.title("Gemini Live Translate")
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        self.root.attributes("-alpha", 0.88)
        self.root.configure(bg="#111111")
        self.root.protocol("WM_DELETE_WINDOW", self.on_quit_cb)

        self._dpi_scale = max(1.0, float(self.root.winfo_fpixels("1i")) / 96.0)
        screen_w = self.root.winfo_screenwidth()
        screen_h = self.root.winfo_screenheight()

        self._default_width = min(int(920 * self._dpi_scale), int(screen_w * 0.92))
        self._min_width = min(int(340 * self._dpi_scale), int(screen_w * 0.9))
        self._min_height = int(120 * self._dpi_scale)
        self._pad_x = int(14 * self._dpi_scale)
        self._current_width = self._default_width
        self._user_min_height = 0
        wrap_len = max(180, self._current_width - self._pad_x * 2)

        self._drag_x = 0
        self._drag_y = 0
        self._dragging = False
        self._resizing = False
        self._resize_start_x = 0
        self._resize_start_y = 0
        self._resize_orig_x = 0
        self._resize_orig_y = 0
        self._resize_orig_w = self._current_width
        self._resize_orig_h = self._min_height
        self._resize_widgets: tuple[tk.Widget, ...] = ()

        self.status_var = tk.StringVar(value="● Đang khởi động...")
        self.src_var = tk.StringVar(value="")
        self.dst_var = tk.StringVar(value="Phụ đề dịch trực tiếp sẽ hiển thị tại đây")
        self.source_lang_var = tk.StringVar(value=SOURCE_LANG)
        self.lang_var = tk.StringVar(value=TARGET_LANG)
        self.paused_var = tk.BooleanVar(value=False)
        self.captions_var = tk.BooleanVar(value=CAPTIONS_MODE)
        self.tts_var = tk.BooleanVar(value=PLAY_TRANSLATED_AUDIO)
        self.auto_duck_var = tk.BooleanVar(value=AUTO_DUCK_ORIGINAL)

        self.content_frame = tk.Frame(self.root, bg="#111111")
        self.content_frame.pack(fill="x", anchor="n")

        self.lbl_status = tk.Label(
            self.content_frame, textvariable=self.status_var, fg="#7ee787", bg="#111111",
            font=("Segoe UI", 9), anchor="w", cursor="fleur"
        )
        self.lbl_status.pack(fill="x", padx=self._pad_x, pady=(int(6 * self._dpi_scale), 0))

        self.lbl_src = tk.Label(
            self.content_frame, textvariable=self.src_var, fg="#b0b0b0", bg="#111111",
            font=("Segoe UI", 11), anchor="nw", justify="left", wraplength=wrap_len, cursor="fleur"
        )
        self.lbl_src.pack(fill="x", padx=self._pad_x, pady=(int(2 * self._dpi_scale), 0))

        self.lbl_dst = tk.Label(
            self.content_frame, textvariable=self.dst_var, fg="#ffffff", bg="#111111",
            font=("Segoe UI", 15, "bold"), anchor="nw", justify="left", wraplength=wrap_len, cursor="fleur"
        )
        self.lbl_dst.pack(
            fill="x", padx=self._pad_x, pady=(int(2 * self._dpi_scale), int(14 * self._dpi_scale))
        )

        self.ctx_menu = tk.Menu(self.root, tearoff=0)
        self.ctx_menu.add_checkbutton(
            label="Tạm dừng dịch", variable=self.paused_var, command=self.on_pause_cb
        )

        if self.on_source_lang_cb is not None:
            src_lang_menu = tk.Menu(self.ctx_menu, tearoff=0)
            for label, code in QUICK_SOURCE_LANGUAGES:
                src_lang_menu.add_radiobutton(
                    label=label,
                    variable=self.source_lang_var,
                    value=code,
                    command=lambda c=code: self.on_source_lang_cb(c),
                )
            self.ctx_menu.add_cascade(label="Chọn ngôn ngữ nguồn", menu=src_lang_menu)

        lang_menu = tk.Menu(self.ctx_menu, tearoff=0)
        for label, code in QUICK_LANGUAGES:
            lang_menu.add_radiobutton(
                label=label,
                variable=self.lang_var,
                value=code,
                command=lambda c=code: self.on_lang_cb(c),
            )
        self.ctx_menu.add_cascade(label="Đổi ngôn ngữ đích", menu=lang_menu)

        self.ctx_menu.add_command(label="Tải lại thiết bị loa/tai nghe", command=self.on_reload_cb)
        self.ctx_menu.add_checkbutton(
            label="Chế độ Captions (chỉ hiện chữ dịch)",
            variable=self.captions_var,
            command=self._apply_captions_mode,
        )
        if self.on_toggle_tts_cb is not None:
            self.ctx_menu.add_checkbutton(
                label="Đọc giọng dịch (TTS)",
                variable=self.tts_var,
                command=self.on_toggle_tts_cb,
            )
        if self.on_toggle_duck_cb is not None:
            self.ctx_menu.add_checkbutton(
                label="Giảm nhỏ tiếng gốc khi đọc dịch",
                variable=self.auto_duck_var,
                command=self.on_toggle_duck_cb,
            )
        self.ctx_menu.add_command(label="Xóa chữ hiện tại", command=self._clear_text)
        self.ctx_menu.add_command(label="Đặt lại kích thước khung", command=self._reset_size)
        self.ctx_menu.add_command(
            label="Ẩn thanh phụ đề (mở lại ở khay hệ thống)", command=self.toggle_visibility
        )
        self.ctx_menu.add_separator()
        self.ctx_menu.add_command(label="Thoát hoàn toàn", command=self.on_quit_cb)

        for widget in (self.root, self.content_frame, self.lbl_status, self.lbl_src, self.lbl_dst):
            widget.bind("<Button-1>", self._start_drag)
            widget.bind("<B1-Motion>", self._do_drag)
            widget.bind("<ButtonRelease-1>", self._end_drag)
            widget.bind("<Button-3>", self._show_context_menu)

        self._init_resize_handles()

        self.root.update_idletasks()
        if self.captions_var.get():
            self.lbl_src.pack_forget()
            self._min_height = int(76 * self._dpi_scale)
        init_h = max(self._min_height, self.content_frame.winfo_reqheight())
        x = max(0, (screen_w - self._current_width) // 2)
        y = max(0, screen_h - init_h - int(75 * self._dpi_scale))
        self.root.geometry(f"{self._current_width}x{init_h}+{x}+{y}")
        self.root.update_idletasks()

        self.visible = True
        self.root.after(80, self._poll_queue)

    def _init_resize_handles(self) -> None:
        edge_px = max(6, int(7 * self._dpi_scale))
        grip_px = max(14, int(14 * self._dpi_scale))

        self._edge_right = tk.Frame(self.root, bg="#111111", cursor="sb_h_double_arrow")
        self._edge_right.place(relx=1.0, rely=0.0, relheight=1.0, anchor="ne", width=edge_px)
        self._bind_resize_widget(self._edge_right, "e")

        self._edge_bottom = tk.Frame(self.root, bg="#111111", cursor="sb_v_double_arrow")
        self._edge_bottom.place(relx=0.0, rely=1.0, relwidth=1.0, anchor="sw", height=edge_px)
        self._bind_resize_widget(self._edge_bottom, "s")

        self._grip = tk.Canvas(
            self.root,
            width=grip_px,
            height=grip_px,
            bg="#111111",
            highlightthickness=0,
            cursor="size_nw_se",
        )
        for offset in (4, 8, 12):
            off = int(offset * self._dpi_scale)
            self._grip.create_line(
                grip_px - off, grip_px - 2, grip_px - 2, grip_px - off, fill="#6e7681", width=1
            )
        self._grip.place(relx=1.0, rely=1.0, anchor="se")
        tk.Misc.lift(self._grip)
        self._bind_resize_widget(self._grip, "se")

        self._resize_widgets = (self._edge_right, self._edge_bottom, self._grip)

    def _bind_resize_widget(self, widget: tk.Widget, mode: str) -> None:
        widget.bind("<Button-1>", lambda e: self._start_resize(e, mode))
        widget.bind("<B1-Motion>", lambda e: self._do_resize(e, mode))
        widget.bind("<ButtonRelease-1>", self._end_resize)
        widget.bind("<Button-3>", self._show_context_menu)

    def _update_wrap_length(self, width: int) -> None:
        wrap_len = max(180, width - self._pad_x * 2)
        self.lbl_src.configure(wraplength=wrap_len)
        self.lbl_dst.configure(wraplength=wrap_len)

    def _fit_window_to_content(self) -> None:
        self._update_wrap_length(self._current_width)
        self.root.update_idletasks()

        screen_w = self.root.winfo_screenwidth()
        screen_h = self.root.winfo_screenheight()
        req_h = self.content_frame.winfo_reqheight()
        max_h = max(self._min_height, int(screen_h * 0.75))
        target_h = min(max_h, max(self._min_height, self._user_min_height, req_h))

        cur_x = self.root.winfo_x()
        cur_y = self.root.winfo_y()
        cur_w = self.root.winfo_width()
        cur_h = self.root.winfo_height()

        if target_h == cur_h and self._current_width == cur_w:
            return

        # Nếu khung nằm ở nửa dưới màn hình, giữ cạnh dưới cố định để khung giãn lên trên
        if cur_h > 1 and (cur_y + cur_h / 2) > (screen_h / 2):
            new_y = cur_y + cur_h - target_h
        else:
            new_y = cur_y

        new_x = max(0, min(cur_x, max(0, screen_w - self._current_width)))
        new_y = max(0, min(new_y, max(0, screen_h - target_h)))
        self.root.geometry(f"{self._current_width}x{target_h}+{new_x}+{new_y}")

    def _reset_size(self) -> None:
        screen_w = self.root.winfo_screenwidth()
        self._default_width = min(int(920 * self._dpi_scale), int(screen_w * 0.92))
        self._current_width = self._default_width
        self._user_min_height = 0
        self._fit_window_to_content()

    def _start_drag(self, event):
        if self._resizing or event.widget in self._resize_widgets:
            self._dragging = False
            return "break"
        self._dragging = True
        self._drag_x = event.x_root - self.root.winfo_x()
        self._drag_y = event.y_root - self.root.winfo_y()

    def _do_drag(self, event):
        if not self._dragging or self._resizing or event.widget in self._resize_widgets:
            return "break"
        x = event.x_root - self._drag_x
        y = event.y_root - self._drag_y
        self.root.geometry(f"+{x}+{y}")

    def _end_drag(self, event) -> None:
        self._dragging = False

    def _start_resize(self, event, mode: str) -> str:
        self._dragging = False
        self._resizing = True
        self._resize_start_x = event.x_root
        self._resize_start_y = event.y_root
        self._resize_orig_x = self.root.winfo_x()
        self._resize_orig_y = self.root.winfo_y()
        self._resize_orig_w = self.root.winfo_width()
        self._resize_orig_h = self.root.winfo_height()
        return "break"

    def _do_resize(self, event, mode: str) -> str:
        if not self._resizing:
            return "break"
        screen_w = self.root.winfo_screenwidth()
        screen_h = self.root.winfo_screenheight()
        cur_x = self._resize_orig_x
        cur_y = self._resize_orig_y

        new_w = self._resize_orig_w
        if "e" in mode:
            dx = event.x_root - self._resize_start_x
            max_w = max(self._min_width, screen_w - cur_x)
            new_w = max(self._min_width, min(max_w, self._resize_orig_w + dx))

        self._current_width = int(new_w)
        self._update_wrap_length(self._current_width)
        self.root.update_idletasks()
        req_h = self.content_frame.winfo_reqheight()
        max_h = max(self._min_height, screen_h - cur_y)

        if "s" in mode:
            dy = event.y_root - self._resize_start_y
            desired_h = max(self._min_height, self._resize_orig_h + dy)
            self._user_min_height = 0 if desired_h <= req_h else int(desired_h)
            new_h = min(max_h, max(self._min_height, desired_h, req_h))
        else:
            new_h = min(max_h, max(self._min_height, self._user_min_height, req_h))

        self.root.geometry(f"{self._current_width}x{int(new_h)}+{cur_x}+{cur_y}")
        return "break"

    def _end_resize(self, event) -> str:
        self._resizing = False
        return "break"

    def _show_context_menu(self, event) -> str:
        try:
            self.ctx_menu.tk_popup(event.x_root, event.y_root)
        finally:
            self.ctx_menu.grab_release()
        return "break"

    def _apply_captions_mode(self) -> None:
        if self.captions_var.get():
            self.lbl_src.pack_forget()
            self._min_height = int(76 * self._dpi_scale)
        else:
            self.lbl_src.pack(
                fill="x",
                padx=self._pad_x,
                pady=(int(2 * self._dpi_scale), 0),
                before=self.lbl_dst,
            )
            self._min_height = int(120 * self._dpi_scale)
        self._fit_window_to_content()

    def _clear_text(self) -> None:
        self.src_var.set("")
        self.dst_var.set("")
        self._fit_window_to_content()

    def toggle_visibility(self) -> None:
        if self.visible:
            self.root.withdraw()
            self.visible = False
        else:
            self.root.deiconify()
            self.root.attributes("-topmost", True)
            self.visible = True
            self._fit_window_to_content()

    def _poll_queue(self) -> None:
        needs_refit = False
        try:
            while True:
                kind, payload = self.ui_queue.get_nowait()
                if kind == "status":
                    self.status_var.set(payload)
                    needs_refit = True
                elif kind == "src":
                    self.src_var.set(payload)
                    needs_refit = True
                elif kind == "dst":
                    self.dst_var.set(payload)
                    needs_refit = True
                elif kind == "source_lang":
                    self.source_lang_var.set(payload)
                elif kind == "lang":
                    self.lang_var.set(payload)
                elif kind == "paused":
                    self.paused_var.set(bool(payload))
                elif kind == "tts":
                    self.tts_var.set(bool(payload))
                elif kind == "auto_duck":
                    self.auto_duck_var.set(bool(payload))
                elif kind == "clear":
                    self.src_var.set("")
                    self.dst_var.set("")
                    needs_refit = True
                elif kind == "toggle":
                    self.toggle_visibility()
                elif kind == "toggle_captions":
                    self.captions_var.set(not self.captions_var.get())
                    self._apply_captions_mode()
                elif kind == "fatal":
                    # Tắt topmost để hộp thoại lỗi không bị thanh phụ đề che mất
                    self.root.attributes("-topmost", False)
                    self.root.withdraw()
                    messagebox.showerror("Gemini Live Translate - Lỗi", payload)
                    self.root.destroy()
                    return
                elif kind == "quit":
                    self.root.destroy()
                    return
        except queue.Empty:
            pass
        if needs_refit and self.visible:
            self._fit_window_to_content()
        self.root.after(80, self._poll_queue)

    def run(self) -> None:
        self.root.mainloop()
