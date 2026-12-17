# Gemini Live Translate

Ứng dụng desktop Windows bắt âm thanh hệ thống theo thời gian thực (**WASAPI Loopback**) và dịch trực tiếp bằng **Gemini 4 Live Translate** (`gemini-4-live-translate`), hiển thị qua khung phụ đề nổi trong suốt và hỗ trợ tùy chọn đọc giọng dịch (TTS).

![Giao diện phụ đề Gemini Live Translate](assets/preview.png)

## Tính năng chính

- **Bắt âm thanh hệ thống (WASAPI Loopback):** Tự động thu âm thanh đang phát trên loa/tai nghe (video, cuộc họp, livestream...) mà không cần micro.
- **Tiết kiệm quota tự động:** Chỉ mở phiên Live WebSocket khi phát hiện có tiếng (`SILENCE_THRESHOLD`, `SPEECH_START_CHUNKS`) và tự ngắt về chế độ chờ khi im lặng lâu (`IDLE_DISCONNECT_SEC`).
- **Khung phụ đề nổi linh hoạt:**
  - Trong suốt, luôn nổi trên cùng (`topmost`), hỗ trợ DPI scaling Windows.
  - Tự giãn chiều cao theo nội dung, lật trang mượt không bị nhảy dòng khi đọc.
  - Kéo thả di chuyển tự do, kéo cạnh phải/cạnh dưới/góc phải-dưới để thay đổi kích thước.
  - **Chế độ Captions:** Ẩn dòng chữ gốc, chỉ hiển thị phần chữ đã dịch như phụ đề video.
- **Chọn ngôn ngữ nguồn & ngôn ngữ đích nhanh:**
  - Đổi trực tiếp trên menu chuột phải của khung phụ đề hoặc menu khay hệ thống (System Tray).
  - Hỗ trợ tự nhận diện (`auto`) hoặc chỉ định ngôn ngữ nguồn (`zh-CN`, `zh-TW`, `en-US`, `ja-JP`, `ko-KR`, `vi-VN`...) và từ vựng tùy chỉnh (`CUSTOM_VOCABULARY`).
- **Đọc giọng dịch (TTS) & Tách thiết bị:**
  - Phát audio dịch non-blocking qua `stream_callback`.
  - Hỗ trợ **Echo Gating** (khóa thu tạm thời khi dùng chung 1 loa), **Auto-ducking** (tự giảm âm lượng các app khác khi TTS đọc qua `pycaw`), hoặc tách riêng `INPUT_DEVICE_INDEX` và `OUTPUT_DEVICE_INDEX`.

## Yêu cầu

- Hệ điều hành **Windows 10 / 11** (hỗ trợ WASAPI)
- **Python 3.10+**
- Đã cắm/bật ít nhất một thiết bị phát âm thanh (loa hoặc tai nghe)
- Gemini API Key có quyền truy cập `gemini-4-live-translate` (`v1beta`)

## Cài đặt

1. Cài các thư viện cần thiết từ `requirements.txt`:

```powershell
pip install -r requirements.txt
```

2. Tạo file `.env` từ mẫu `.env.example` và điền API Key của bạn:

```powershell
Copy-Item .env.example .env
```

Nội dung `.env`:

```env
GEMINI_API_KEY=your_gemini_api_key_here
```

## Sử dụng

Khởi chạy ứng dụng:

```powershell
python main.py
```

- **Chuột trái + kéo** trên khung phụ đề để di chuyển vị trí; **kéo viền phải / dưới / góc dưới-phải** để đổi kích thước.
- **Chuột phải** lên khung phụ đề (hoặc vào biểu tượng ở **System Tray**) để:
  - Tạm dừng / tiếp tục dịch
  - Chọn ngôn ngữ nguồn / đổi ngôn ngữ đích
  - Bật / tắt chế độ Captions
  - Bật / tắt đọc giọng dịch (TTS) và Auto-ducking
  - Tải lại thiết bị loa/tai nghe, đặt lại kích thước khung, ẩn/hiện khung hoặc thoát hoàn toàn.

### Tách riêng thiết bị thu & phát (khuyên dùng nếu bật TTS)

Nếu muốn **chỉ nghe tiếng dịch** mà không bị đè tiếng gốc hoặc xung đột trên cùng tai nghe Bluetooth:

1. Liệt kê Index các thiết bị phát WASAPI trên máy:

```powershell
python main.py --list-devices
```

2. Trong **Windows Settings → System → Sound → Volume mixer**, chuyển Output của riêng trình duyệt/app phát video sang một thiết bị trung gian không phát tiếng ra tai bạn (ví dụ *VB-Audio Virtual Cable* hoặc cổng màn hình không gắn loa).
3. Mở `src/config.py` và cấu hình:

```python
PLAY_TRANSLATED_AUDIO = True
INPUT_DEVICE_INDEX = 18   # Index thiết bị trung gian nhận tiếng gốc
OUTPUT_DEVICE_INDEX = 19  # Index tai nghe bạn đang đeo
```

## Cấu trúc dự án

```text
LiveTranslate/
├── main.py             # Điểm khởi chạy ứng dụng và CLI (--list-devices)
├── requirements.txt    # Danh sách thư viện Python cần thiết
├── .env.example        # Mẫu biến môi trường cho Gemini API Key
├── .env                # Chứa GEMINI_API_KEY thực tế (đã được .gitignore bỏ qua)
├── live_translate.log  # File log xoay vòng tự sinh khi chạy (tối đa 1MB x 2 bản)
├── assets/
│   └── preview.png     # Ảnh minh họa giao diện khung phụ đề
└── src/
    ├── config.py       # Nạp .env và chứa các tham số cấu hình
    ├── backend.py      # Bắt âm thanh WASAPI Loopback, phát TTS và phiên Gemini Live
    ├── audio.py        # Tìm thiết bị loopback, xử lý PCM 16k/24k và AudioSessionDucker
    ├── overlay.py      # Cửa sổ phụ đề nổi Tkinter
    ├── tray.py         # Biểu tượng và menu System Tray (pystray)
    └── utils.py        # Logging, DPI awareness, Windows Mutex, SubtitleBuffer
```
