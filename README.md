---
title: CIT Voice Clone
emoji: 🎙️
colorFrom: teal
colorTo: cyan
sdk: docker
app_port: 7860
pinned: false
---

# CIT Voice Clone

Phiên bản tách gọn và độc lập hoàn toàn từ **CIT Voice Studio**, **chỉ tập trung vào Nhân bản giọng nói (Voice Cloning)** và đọc văn bản bằng giọng đã nhân bản (`VieNeu-TTS v3 Turbo`, 48 kHz).

- **Nhúng sẵn giọng cố định**: Kèm sẵn giọng `"Giọng của tôi"` trong [app/bundled_voices.json](app/bundled_voices.json) (khoá chống xoá nhầm, hỗ trợ xuất file `.json` sao lưu).
- **Không kèm 25 giọng mặc định hay model nước ngoài**: Tập trung gọn nhẹ cho nhân bản giọng tiếng Việt.
- **Kết nối sẵn với Văn phòng 3D MRT SOFT HUB**: Hỗ trợ CORS + Private Network Access và tương thích API `/voices`, `/api/tts/generate`, `/api/tts/conversation`, `/stream` cho [https://nguyenthanhazt.tech/mrt-soft-hub/](https://nguyenthanhazt.tech/mrt-soft-hub/).
- **Chạy offline 100% hoặc deploy lên Cloud**: Hỗ trợ cả chạy trực tiếp trên Windows (`run.bat`) lẫn deploy Docker lên Hugging Face Spaces / Render / Railway / VPS.

---

## 1. Chạy trên máy Windows (Local)

### Cách 1: Giao diện Web (`http://127.0.0.1:8002`)
Bấm đúp `run.bat` — ứng dụng tự đồng bộ thư viện qua `uv`, mở trình duyệt và nạp mô hình (~312 MB tải một lần vào `models/hf_cache/`).

### Cách 2: Cửa sổ Desktop riêng
Bấm đúp `run_desktop.bat` — mở trong cửa sổ PyWebView (tự fallback trình duyệt nếu thiếu PyWebView).

Để dừng máy chủ cổng 8002, chạy `stop.bat`.

---

## 2. Kết nối với Văn phòng 3D (`MRT SOFT HUB`)

Mở **[https://nguyenthanhazt.tech/mrt-soft-hub/](https://nguyenthanhazt.tech/mrt-soft-hub/)** → chọn nút **🔊 AI VOICE**:

- **Nếu chạy CIT Voice Clone trên máy bạn (`run.bat`)**: Trang web 3D sẽ **tự động dò** `http://127.0.0.1:8002` và hiển thị trạng thái **`● CIT CLONE`** (chọn **Cho phép / Allow** nếu trình duyệt hỏi quyền truy cập mạng cục bộ).
- **Nếu chạy CIT Voice Clone online trên Cloud**: Dán URL HTTPS của server vào ô **URL CIT Voice Clone** trong cửa sổ **🔊 AI VOICE** → bấm **Kết nối** để dùng từ mọi thiết bị / điện thoại.

---

## 3. Đưa lên chạy Online 24/7 (Cloud Docker)

Kho mã đã chuẩn bị sẵn `Dockerfile`, `docker-compose.yml` và `render.yaml` (cổng mặc định `7860`):

### Cách A: Hugging Face Spaces (Miễn phí 16 GB RAM, 2 vCPU — Khuyên dùng)
1. Vào [huggingface.co/new-space](https://huggingface.co/new-space), chọn SDK **Docker** (Blank).
2. Import hoặc push kho GitHub `nguyenthanhmrt/cit-voice-clone` lên Space.
3. Sau khi build xong (~2–3 phút), bạn có link `https://<ten-space>.hf.space` (hoặc link `.hf.space` trực tiếp) để mở giao diện hoặc dán vào Văn phòng 3D.

### Cách B: Render / Railway
- **Render**: New → **Blueprint** (hoặc Web Service dùng `Dockerfile`), Render tự đọc `render.yaml` và kiểm tra `/health`.
- **Railway**: New Project → Deploy from GitHub repo `nguyenthanhmrt/cit-voice-clone` (tự nhận `Dockerfile`).

### Cách C: VPS / Docker Compose
```bash
docker compose up -d --build
```
Mặc định lắng nghe tại cổng `8002` và lưu bền vững `models/` + `data/` ra ổ đĩa ngoài container.

---

## 4. Biến môi trường tuỳ chọn

- `HOST=127.0.0.1` (`0.0.0.0` trong Docker)
- `PORT=8002` (`7860` trong Docker)
- `CIT_CLONE_PRECISION=int8` (hoặc `fp32`)
- `CIT_CLONE_DEVICE=auto` (đặt `cuda` nếu chạy GPU NVIDIA)
- `CIT_CLONE_DATA_DIR`: Thư mục lưu `cloned_voices.json`, `history/`, `previews/`.

---

## Giấy phép

Phát hành theo **Apache License 2.0** (xem [LICENSE](LICENSE) và [NOTICE](NOTICE)).
