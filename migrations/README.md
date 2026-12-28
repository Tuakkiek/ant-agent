# Nâng cấp schema PostgreSQL

ANT hiện dùng psycopg và SQL trực tiếp. Cơ chế khởi tạo/nâng cấp bổ sung được chuyển nguyên từ `Store.init()` sang `app/database/schema.py:initialize_schema()`.

`Store.init()` vẫn gọi hàm này khi ứng dụng khởi động. Các lệnh tạo bảng/index và bổ sung cột giữ nguyên, có transaction và PostgreSQL advisory lock như trước. Lần tổ chức lại thư mục này không yêu cầu một đợt migration dữ liệu riêng.

Hiện chưa dùng Alembic, vì vậy chưa có `alembic.ini`, `env.py`, `script.py.mako` hoặc revision giả. Khi chuyển sang migration có phiên bản, cần đối chiếu schema trên DB đã triển khai, tạo baseline phù hợp rồi chuyển quyền quản lý thay đổi schema khỏi startup.
