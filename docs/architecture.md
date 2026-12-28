# Kiến trúc ANT Backend

Thư mục gốc của repository (`C:\ANT-Agent`) tương ứng với `backend/` trong cấu trúc đề xuất. Toàn bộ code ứng dụng nằm trong package `app`.

## Cấu trúc và trách nhiệm

```text
backend/
├── app/
│   ├── main.py                     # Tạo FastAPI, gắn router và lifespan
│   ├── api/
│   │   ├── dependencies.py         # Lấy config, repository và worker từ app.state
│   │   └── v1/router.py            # Tổng hợp router, giữ các URL hiện tại
│   ├── core/
│   │   ├── config.py               # Đọc và kiểm tra biến môi trường
│   │   ├── security.py             # Xác thực secret của webhook
│   │   ├── privacy.py              # Che dữ liệu nhạy cảm khi gọi dịch vụ ngoài
│   │   ├── logging.py              # Logger chung
│   │   └── lifespan.py             # Tạo dependency, khởi động và dừng worker
│   ├── database/
│   │   ├── session.py              # Kết nối PostgreSQL bằng psycopg
│   │   └── schema.py               # SQL tạo bảng và nâng cấp bổ sung hiện có
│   ├── modules/
│   │   ├── health/router.py        # GET / và GET /ready
│   │   ├── webhook/
│   │   │   ├── router.py           # Controller nhận HTTP từ Zalo
│   │   │   ├── service.py          # Lọc sự kiện, quyền chat/admin, đưa vào queue
│   │   │   └── schema.py           # DTO TextEvent và ImageEvent
│   │   ├── jobs/repository.py      # SQL: queue, lịch sử, usage, retry và delivery
│   │   ├── ai/
│   │   │   ├── service.py          # GWAIChat: điều phối AI và tìm kiếm Tavily
│   │   │   ├── worker.py           # Lấy job, tạo câu trả lời, gửi kết quả
│   │   │   ├── schema.py           # DTO Answer
│   │   │   ├── prompts.py          # Hướng dẫn chung cho AI
│   │   │   ├── legacy_service.py   # Logic agent/vision có sẵn, được tái sử dụng
│   │   │   └── provider_router.py  # Cơ chế chọn provider cũ, phục vụ kiểm thử/probe
│   │   └── catalog/
│   │       ├── schema.py           # Định nghĩa JSON schema cho công cụ catalog
│   │       └── service.py          # Kiểm tra tham số và mô phỏng giá sản phẩm
│   ├── common/
│   │   ├── constants.py            # Giới hạn chung
│   │   └── exceptions.py           # AIError, QueueFull, MediaError
│   └── integrations/
│       ├── gwai.py                # HTTP client GWAI
│       ├── tavily.py              # HTTP client Tavily
│       ├── zalo.py                # Gửi tin qua Zalo Bot API
│       ├── openrouter.py          # HTTP transport OpenRouter cũ
│       ├── ai_utils.py            # Chuẩn hóa usage và Retry-After
│       ├── media.py               # Tải, kiểm tra và chuẩn hóa ảnh
│       └── image_hosts.py         # Kiểm tra allowlist tên miền ảnh
├── tests/
│   ├── unit/                      # Test bằng mock, không gọi API thật
│   └── integration/               # Queue/transaction trên PostgreSQL kiểm thử
├── scripts/
│   ├── verify_gwai.py             # Probe gateway cũ, gọi dịch vụ thật
│   └── verify_tavily.py           # Kiểm tra GWAI + Tavily, gọi dịch vụ thật
├── migrations/README.md          # Giải thích cơ chế nâng cấp DB hiện tại
├── docs/architecture.md
├── .github/workflows/ci.yml
├── main.py                        # Entry point tương thích lệnh triển khai cũ
├── pyproject.toml
├── requirements.txt
├── requirements-dev.txt
├── Dockerfile
├── docker-compose.yml
└── README.md
```

Các package Python có `__init__.py`. Các module phản ánh tính năng hiện có của ANT: webhook, jobs, AI, catalog và health. Khi triển khai thêm một tính năng, có thể thêm module tương ứng cùng router/service/repository/schema theo nhu cầu.

## Đối chiếu với Spring Boot

| Spring Boot | ANT | Trách nhiệm |
| --- | --- | --- |
| `Application.java` | `app/main.py` | Lắp ráp ứng dụng |
| `@RestController` | `modules/*/router.py` | Nhận HTTP và trả response |
| `@Service` | `modules/*/service.py` | Xử lý nghiệp vụ |
| `Repository` | `modules/jobs/repository.py` | Truy vấn và cập nhật DB |
| Request/response DTO | `modules/*/schema.py` | Mô tả dữ liệu được truyền giữa các thành phần |
| `application.yml`, `@ConfigurationProperties` | `core/config.py`, `.env` | Cấu hình chạy ứng dụng |
| Constructor injection, `@Bean` | `core/lifespan.py` | Tạo và nối các đối tượng |
| Dependency trong controller | `api/dependencies.py`, `Depends(...)` | Cấp dependency cho endpoint |
| Client gọi API | `integrations/` | Giao tiếp với hệ thống bên ngoài |

ANT dùng SQL trực tiếp qua psycopg. Bản ghi DB được đọc dưới dạng `dict`, vì vậy hiện chưa có lớp ORM entity hay `database/base.py`. `database/schema.py` là định nghĩa bảng bằng SQL; `modules/webhook/schema.py` và `modules/ai/schema.py` là DTO trong Python, hai khái niệm này khác nhau.

Thư mục `tests/` dùng `unittest`, không cần `conftest.py` của pytest. Middleware, phân trang, seed dữ liệu và các module auth/user/product sẽ được bổ sung khi tính năng tương ứng được triển khai. Catalog hiện chỉ có fixture mô phỏng; chưa có bảng sản phẩm hay repository sản phẩm.

## Luồng một tin nhắn văn bản

```mermaid
sequenceDiagram
    participant Z as Zalo
    participant R as webhook/router.py
    participant S as webhook/service.py
    participant DB as jobs/repository.py + PostgreSQL
    participant W as ai/worker.py
    participant AI as ai/service.py
    participant API as GWAI / Tavily
    Z->>R: POST /webhook
    R->>R: Xác thực secret, giới hạn body, đọc JSON
    R->>S: extract(config, data)
    S-->>R: TextEvent / ImageEvent / None
    R->>S: enqueue_event(store, event)
    S->>DB: Lưu job và commit
    R-->>Z: {"ok": true}
    W->>DB: Lấy job đầu hàng đợi và lịch sử
    W->>AI: chat(history, text)
    AI->>API: Gọi AI; tìm kiếm/đọc trang nếu cần
    API-->>AI: Kết quả và usage
    AI-->>W: Answer
    W->>DB: Lưu câu trả lời
    W->>Z: integrations/zalo.py gửi riêng cho admin
    W->>DB: Ghi nhận trạng thái gửi
```

Webhook xác nhận đã tiếp nhận công việc, không trả câu trả lời AI trong HTTP response. Worker là một thread trong cùng process; hàng đợi nằm trong PostgreSQL. Advisory lock của PostgreSQL bảo đảm một worker xử lý hàng đợi tại một thời điểm, kể cả khi các deployment chạy chồng nhau.

Vòng đời bình thường của job:

```text
queued → running → ready → delivering → done
```

Lỗi AI có thể đưa job về `queued` theo giới hạn retry. Trạng thái gửi Zalo không xác định được đánh dấu `uncertain`, không tự gửi lại. Nhánh nhận ảnh gom album trước khi worker xử lý; `/reset` xóa ngữ cảnh chat theo cơ chế hiện có.

## Khởi tạo và dependency

`core/lifespan.py` đọc `.env` ở thư mục gốc, nạp `Settings`, khởi tạo `Store`, chạy khởi tạo schema PostgreSQL, tạo `GWAIChat` và truyền chúng vào `Worker`. Các đối tượng được lưu trong `app.state` và cấp cho endpoint qua `Depends`.

`GWAIChat` gọi GWAI và Tavily. Lớp này kế thừa logic có sẵn từ `legacy_service.py`, đặc biệt nhánh vision. Việc kế thừa không khởi tạo HTTP client OpenRouter trong luồng production. `provider_router.py` là router chọn provider cũ, khác với HTTP router của FastAPI.

## Ánh xạ file cũ sang file mới

| Vị trí cũ | Vị trí mới |
| --- | --- |
| `main.py` | `app/main.py`, `core/lifespan.py`, `modules/health/router.py`, `modules/webhook/router.py` và `service.py` |
| `services/settings.py` | `app/core/config.py` |
| `services/ai_store.py` | `app/modules/jobs/repository.py`, `app/database/session.py`, `app/database/schema.py` |
| `services/ai_worker.py` | `app/modules/ai/worker.py` |
| `services/gwai_chat.py` | `app/modules/ai/service.py` |
| `services/ai_router.py` | `app/modules/ai/provider_router.py` |
| `services/openrouter_client.py` | `app/modules/ai/legacy_service.py`, `schema.py`, `prompts.py`, `app/integrations/openrouter.py`, `ai_utils.py`, `app/common/exceptions.py` |
| `services/ai_tools.py` | `app/modules/catalog/service.py`, `schema.py` |
| `services/ai_privacy.py` | `app/core/privacy.py` |
| `services/gwai_client.py` | `app/integrations/gwai.py` |
| `services/tavily_client.py` | `app/integrations/tavily.py` |
| `services/zalo_service.py` | `app/integrations/zalo.py` |
| `services/media.py`, `image_hosts.py` | `app/integrations/media.py`, `image_hosts.py`; lỗi dùng chung ở `app/common/exceptions.py` |
| `services/verify_*.py` | `scripts/verify_*.py` |
| `tests/test_queue.py` | `tests/integration/test_queue.py` |
| Các file test còn lại | `tests/unit/` |

## Chạy và kiểm thử

Từ thư mục gốc backend:

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
.\.venv\Scripts\python.exe -m unittest discover -s tests -t . -q
```

Lệnh cũ `uvicorn main:app` tiếp tục hoạt động nhờ file tương thích ở thư mục gốc. Endpoint hiện tại vẫn là `GET /`, `GET /ready`, `POST /webhook`; package `api/v1` chưa thêm prefix `/api/v1` vào các URL này.

Test PostgreSQL yêu cầu `ANT_TEST_DATABASE_URL` trỏ tới database kiểm thử riêng. Khi thiếu biến này, các test đó được skip. CI tạo PostgreSQL riêng để chạy toàn bộ test. Script `python -m scripts.verify_tavily` gọi API thật và có phát sinh chi phí, không nằm trong bộ unit test.

`docker compose up --build` chạy backend cùng PostgreSQL local, đọc cấu hình Zalo/GWAI/Tavily từ `.env` và ghi đè `DATABASE_URL` bằng địa chỉ database trong Compose. Volume `postgres_data` lưu dữ liệu local giữa các lần chạy.
