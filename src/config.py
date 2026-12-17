"""Cấu hình chung cho ứng dụng Gemini Live Translate."""

import os
import sys


def _load_dotenv() -> None:
    """Nạp biến môi trường từ file .env ở thư mục gốc nếu có (không ghi đè biến đã đặt sẵn)."""
    base_dir = (
        os.path.dirname(os.path.abspath(sys.executable))
        if getattr(sys, "frozen", False)
        else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    )
    env_path = os.path.join(base_dir, ".env")
    if not os.path.isfile(env_path):
        return
    try:
        with open(env_path, encoding="utf-8") as f:
            for raw_line in f:
                line = raw_line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                key = key.strip()
                value = value.strip().strip('"').strip("'")
                if key and key not in os.environ:
                    os.environ[key] = value
    except OSError:
        pass


_load_dotenv()

API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
MODEL_ID = "gemini-4-live-translate"
SOURCE_LANG = "auto"            # "auto" = tự nhận diện, hoặc mã BCP-47: "zh-CN", "en-US", "ja-JP", "ko-KR"...
TARGET_LANG = "vi"              # Mã ngôn ngữ đích mặc định: "vi", "en", "ja", "zh", "ko"...
CUSTOM_VOCABULARY: list[str] = []  # Danh sách thuật ngữ/tên riêng muốn ưu tiên nhận diện (tùy chọn)

# Các ngôn ngữ nguồn hiển thị trong menu chọn nhanh
QUICK_SOURCE_LANGUAGES = [
    ("Tự động nhận diện", "auto"),
    ("Tiếng Trung (zh-CN)", "zh-CN"),
    ("Tiếng Trung Phồn thể (zh-TW)", "zh-TW"),
    ("Tiếng Anh (en-US)", "en-US"),
    ("Tiếng Nhật (ja-JP)", "ja-JP"),
    ("Tiếng Hàn (ko-KR)", "ko-KR"),
    ("Tiếng Việt (vi-VN)", "vi-VN"),
]

# Các ngôn ngữ đích hiển thị trong menu đổi nhanh
QUICK_LANGUAGES = [
    ("Tiếng Việt (vi)", "vi"),
    ("Tiếng Anh (en)", "en"),
    ("Tiếng Nhật (ja)", "ja"),
    ("Tiếng Trung (zh)", "zh"),
    ("Tiếng Hàn (ko)", "ko"),
]

# Tinh chỉnh bắt âm thanh & tiết kiệm quota Free Tier (20K TPM)
SILENCE_THRESHOLD = 150         # Ngưỡng âm lượng (tăng lên 250-300 nếu loa có tiếng rè nền)
SPEECH_START_CHUNKS = 3         # Cần ít nhất 3 gói liên tiếp (~300ms) có tiếng mới mở Live
HANGOVER_SEC = 1.5              # Tự bơm thêm 1.5s im lặng cuối câu trước khi gửi audio_stream_end
IDLE_DISCONNECT_SEC = 15.0      # Im lặng quá 15s -> chủ động đóng WebSocket về chế độ chờ
SUBTITLE_RESET_GAP_SEC = 4.0    # Khoảng lặng > 4s giữa 2 câu -> làm mới chữ cũ cho gọn
WS_SEND_TIMEOUT_SEC = 10.0      # Giới hạn thời gian gửi mỗi gói WebSocket để tránh treo mạng

# Chống vòng lặp âm thanh khi phát giọng dịch (TTS)
PLAY_TRANSLATED_AUDIO = False    # False = chỉ phụ đề (an toàn 100%). True = đọc cả tiếng dịch
AUTO_DUCK_ORIGINAL = False       # Tự động giảm nhỏ tiếng gốc (Chrome/Video...) khi TTS đang đọc
DUCK_VOLUME_RATIO = 1.0        # Mức giảm tiếng gốc khi đọc dịch (0.20 = còn 20% âm lượng ban đầu)
CAPTIONS_MODE = False           # True = chỉ hiển thị phụ đề dịch (ẩn chữ gốc như phụ đề video)
INPUT_DEVICE_INDEX = None       # None = bắt Loopback từ loa mặc định. Điền index từ `--list-devices` để thu riêng (vd: 18).
OUTPUT_DEVICE_INDEX = None      # None = phát ra loa mặc định (tự bật chống lặp Echo Gating).
                                # Chạy `python main.py --list-devices` để lấy index tai nghe riêng.
TTS_COOLDOWN_SEC = 0.45         # Khóa thu âm thêm 0.45s sau khi đọc xong để hết vang phần cứng

ENABLE_FILE_LOGGING = False     # True = ghi log ra live_translate.log để debug; False = không sinh file log
APP_MUTEX_NAME = "Local\\GeminiLiveTranslateDesktopApp_SingleInstance_Mutex"
