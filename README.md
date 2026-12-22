# cafebiz-digest

Dự án Python tự động quét **50 bài báo mới nhất** từ [cafebiz.vn](https://cafebiz.vn), lọc bỏ các chủ đề không mong muốn (**thời sự, thời tiết, showbiz/drama**), tóm tắt bằng **Gemini API**, xuất file `.docx` theo bố cục chuẩn (Mục lục + mỗi bài 1 trang riêng kèm màu chuyên mục, hộp `ĐIỂM NỔI BẬT`, ảnh minh họa, link `Đọc bài gốc ↗` & `↑ Quay lại Mục lục`), và gửi tự động về **Telegram** thông qua **GitHub Actions**.

## Lịch chạy tự động (GitHub Actions)

- `cron: '0 13 * * 0,3'` — Chủ nhật & Thứ tư hàng tuần lúc 13:00 UTC (**20:00 giờ Việt Nam**).
- `workflow_dispatch:` — Hỗ trợ chạy thủ công bất cứ lúc nào từ tab **Actions** trên GitHub.

## Cấu hình GitHub Secrets

Vào **Settings → Secrets and variables → Actions → New repository secret** và thêm 3 biến:

| Secret | Mô tả |
|---|---|
| `GEMINI_API_KEY` | API key của Google Gemini (tạo tại Google AI Studio) |
| `TELEGRAM_BOT_TOKEN` | Token bot Telegram (tạo qua `@BotFather`) |
| `TELEGRAM_CHAT_ID` | ID cuộc trò chuyện / nhóm / kênh nhận file `.docx` |

## Chạy thử trên máy local

```bash
python -m pip install -r requirements.txt

# Tạo file .docx kiểm tra (chưa gửi Telegram)
python -m src.main --count 5 --skip-telegram --output-dir output

# Chạy đầy đủ và gửi về Telegram
python -m src.main --count 50 --output-dir output
```

## Cấu trúc dự án

```
cafebiz-digest/
├── .github/workflows/cafebiz-digest.yml   # Lịch chạy cron & workflow_dispatch
├── src/
│   ├── scraper.py                         # Quét RSS + HTML cafebiz.vn & bộ lọc chủ đề
│   ├── summarizer.py                      # Tóm tắt bằng Gemini API (có retry & fallback)
│   ├── docx_builder.py                    # Xuất file .docx đúng bố cục mẫu
│   ├── telegram_sender.py                 # Gửi file .docx qua Telegram Bot API
│   └── main.py                            # Điểm vào chương trình
├── requirements.txt
├── .env.example
└── README.md
```
