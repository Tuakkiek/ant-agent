# ANT Backend — GWAI Hydrogen + Tavily

FastAPI nhận webhook Zalo, đưa vào hàng đợi PostgreSQL và trả lời riêng admin qua worker FIFO. Mọi tác vụ AI dùng duy nhất `gemini-4-hydrogen`. Tavily chỉ tìm kiếm và trích xuất dữ liệu. Production không khởi tạo OpenRouter, không dự phòng model khác và không dùng native Anthropic web search.

## Cấu trúc dự án

Repository này là thư mục gốc backend. Code ứng dụng nằm trong `app/`, chia theo chức năng:

```text
app/
├── main.py          # Khởi tạo FastAPI
├── api/             # Tổng hợp router và cấp dependency
├── core/            # Cấu hình, bảo mật, logging, vòng đời worker
├── database/        # Kết nối PostgreSQL và khởi tạo schema
├── modules/         # health, webhook, jobs, ai, catalog
├── common/          # Hằng số và exception dùng chung
└── integrations/    # GWAI, Tavily, Zalo, OpenRouter cũ, xử lý ảnh
tests/
├── unit/            # Kiểm thử dùng mock
└── integration/     # Kiểm thử với PostgreSQL riêng
scripts/             # Công cụ kiểm tra API thật
docs/architecture.md # Luồng chạy, đối chiếu Spring Boot, ánh xạ file cũ/mới
```

Trong mỗi module, `router.py` tương đương Controller, `service.py` xử lý nghiệp vụ, `repository.py` truy cập DB và `schema.py` mô tả DTO. Chỉ tạo các thành phần module thực sự sử dụng. Xem [tài liệu kiến trúc](docs/architecture.md) để đọc chi tiết.

## Luồng xử lý

Zalo → queue → GWAIChat → GWAI tool_use → Tavily Search/Extract → GWAI tool_result → câu trả lời có nguồn → Zalo.

Model tự quyết định khi nào tìm kiếm, viết query, ưu tiên domain chính thức và chọn khoảng thời gian. Có thể tìm kiếm nhiều lần để đối chiếu. Công cụ `read_web_pages` chỉ đọc URL đã xuất hiện trong kết quả tìm kiếm của chính tác vụ. Dữ liệu trang web là nội dung không đáng tin cậy, không được thực thi như chỉ dẫn.

Chat nhẹ chỉ cần một request GWAI. Một lượt search thường dùng hai request GWAI và một Tavily. Không probe tổng hợp trước mỗi chat. Kết quả cùng query/công cụ được tái sử dụng trong tác vụ, không chia sẻ cache giữa các tác vụ.

Mặc định tối đa 6 request GWAI/tác vụ, 3 Search, 2 Extract, 10 nguồn riêng biệt. Request GWAI cuối không có tools để tổng hợp bằng dữ liệu đã thu thập. Lỗi Tavily trở thành tool result; lỗi GWAI theo retry job hiện có và không gọi AI khác.

Nguồn được đánh source_id; câu trả lời dùng [số nguồn] và kèm URL. Backend loại URL/số nguồn không có trong kết quả công cụ. Kiểm tra này xác nhận nguồn tồn tại, không tự kiểm chứng mọi khẳng định của model.

## Cấu hình

Giữ cấu hình Zalo/PostgreSQL hiện có, giữ .env ngoài Git và thêm key Tavily:

```env
GWAI_API_KEY=
GWAI_MODEL=gemini-4-hydrogen
GWAI_MAX_TOKENS=4096
GWAI_TIMEOUT_SECONDS=90
TAVILY_API_KEY=
TAVILY_SEARCH_DEPTH=basic
TAVILY_TIMEOUT_SECONDS=20
TAVILY_MAX_SEARCHES=3
TAVILY_MAX_EXTRACTS=2
TAVILY_CONTENT_CHARS=1500
TAVILY_EXTRACT_CHARS=5000
ANT_SEARCH_PROGRESS_ENABLED=true
ANT_WEB_SEARCH_ENABLED=true
ANT_SEARCH_MAX_RESULTS=5
ANT_SEARCH_MAX_TOTAL_RESULTS=10
ANT_MAX_JOB_AI_CALLS=6
```

GWAI_MODEL phải là Hydrogen trong luồng mới. Thiếu Tavily key vẫn chat thường được nhưng tìm kiếm trả tavily_not_configured. `modules/ai/provider_router.py` và cấu hình OpenRouter/native search cũ phục vụ tương thích/kiểm thử lịch sử; `core/lifespan.py` khởi tạo `GWAIChat` cho production. `legacy_service.py` cung cấp logic agent/vision được tái sử dụng. OPENROUTER_API_KEY không còn bắt buộc. Không cần cài SDK Tavily.

Search dùng basic, auto_parameters=false, include_answer=false, include_raw_content=false và include_usage=true. include_domains dùng chế độ prefer. Extract dùng basic và Markdown; xử lý cả kết quả thành công một phần. Tham số đối chiếu với [Search API](https://docs.tavily.com/documentation/api-reference/endpoint/search) và [Extract API](https://docs.tavily.com/documentation/api-reference/endpoint/extract).

## Tiến độ và chi phí

Backend gửi các trạng thái tìm kiếm, đọc nguồn và tổng hợp qua Zalo ngay khi bước bắt đầu; mỗi trạng thái tối đa một lần trong lần chạy job. Đây là best effort, không tự gửi lại nếu kết quả gửi không xác định; có thể lặp khi cả job retry. Tắt bằng ANT_SEARCH_PROGRESS_ENABLED=false. Log chỉ ghi job/trạng thái, không ghi query/key/nội dung trang. Đây là tiến độ công cụ, không phải stream token; dự án hiện không có frontend chat/SSE.

Usage Tavily và GWAI ghi riêng vào ant_ai_usage. TAVILY_CREDIT là credits API trả, không cộng với GWAI hoặc quy đổi thành USD. Không tự retry HTTP Tavily để tránh phí trùng. Quota GWAI theo ngày và giới hạn Tavily mỗi tác vụ áp dụng riêng; chưa có quota Tavily theo ngày tại DB, có thể đặt giới hạn tại tài khoản Tavily.

## Kiểm thử và chạy

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m unittest discover -s tests -t . -q
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Chạy riêng unit test bằng `python -m unittest discover -s tests/unit -t . -q`. Integration test nằm trong `tests/integration`, yêu cầu `ANT_TEST_DATABASE_URL` trỏ đến PostgreSQL kiểm thử riêng; thiếu cấu hình sẽ được skip. CI tạo DB riêng để chạy toàn bộ bộ test.

Lệnh triển khai cũ `uvicorn main:app` vẫn dùng được. Các URL `GET /`, `GET /ready`, `POST /webhook` giữ nguyên; thư mục `api/v1` chưa thêm prefix vào URL webhook.

Để kiểm tra API thật, chạy `python -m scripts.verify_tavily`. Script dùng câu hỏi công khai, không DB/Zalo, có phát sinh phí GWAI/Tavily. Chỉ in metadata/usage/trạng thái. Exit 2 nếu thiếu key hoặc chưa có request Search thành công. Xem usage để biết model có gọi Extract hay không. Streaming kết hợp function calling chưa được sử dụng; agent chờ response hoàn chỉnh trước khi thực thi tool.

GET /ready kiểm tra DB/heartbeat, hiển thị model GWAI và cấu hình Tavily; không xác nhận key hợp lệ/số dư.

## Dữ liệu và triển khai

Giữ webhook ACL, dedup, reset, lịch sử theo chat, gom album, tải ảnh qua allowlist, giới hạn ảnh và loại EXIF. Nhận diện ảnh tiếp tục dùng GWAI và luồng album hiện có; chưa nối web search trong cùng lượt nhận diện album. Có thể yêu cầu tra cứu tiếp bằng tin nhắn sau.

Catalog chỉ mock/preview, không ghi website thật. Các cờ ghi website phải false. Xem [WEBSITE_API_NEXT.md](WEBSITE_API_NEXT.md). Outbound boundary che key và định danh phổ biến; query bị che không gửi Tavily. Quy tắc không nhận diện mọi thông tin riêng tư trong văn bản tự do.

Docker chạy một worker/replica ở port 8000. Startup giữ migration bổ sung hiện có. Không tự deploy production; backup DB trước rollout. Các test PostgreSQL cần DB kiểm thử riêng và được skip nếu chưa cấu hình.

Chạy local cùng PostgreSQL bằng `docker compose up --build` sau khi cấu hình `.env`. Compose sử dụng DB trong container, tách với `DATABASE_URL` ở `.env`; dữ liệu lưu trong volume `postgres_data`. Cơ chế nâng cấp schema hiện tại được mô tả trong [migrations/README.md](migrations/README.md).
