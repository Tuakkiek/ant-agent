# ANT Phase 4 · PostgreSQL trên Northflank

Mục tiêu là giữ được những nhiệm vụ đã lưu khi thay container và chỉ chuyển phản hồi của Dot tới Zalo riêng của ADMIN. Mã chạy trên Python 3.12. Bản này dùng PostgreSQL với Psycopg 3, không cần gắn ổ đĩa vào FastAPI.

## 1. Tạo PostgreSQL đúng gói miễn phí

1. Mở [Northflank](https://app.northflank.com), chọn đúng team chứa ANT. Vào **Billing → Plans**. Kiểm tra team đang ở **Developer Sandbox** và chưa dùng suất addon. Theo trang giá và tài liệu thanh toán, gói này có 2 services, 2 jobs và 1 addon. Northflank có thể yêu cầu phương thức thanh toán để xác minh. Đây là gói thử nghiệm. Hạn mức tính theo team, không mặc định có thêm một database cho mỗi service.
2. Mở đúng project chứa service `ant-backend`. Chọn **Create new → Addon → PostgreSQL**. Nếu thấy tên **Add-on**, đó cũng là mục cần chọn.
3. Đặt tên addon `ant-db`. Có thể để phiên bản mặc định hoặc chọn PostgreSQL 16 như môi trường đã thử. Giữ TLS bật, **Publicly accessible** tắt. Có thể để tên database mặc định do hệ thống sinh.
4. Dùng cấu hình Sandbox miễn phí với một instance. Giữ dung lượng mặc định miễn phí trên giao diện. Không thêm replica, HA, sao lưu trả phí hay volume riêng. Kiểm tra mức phải trả sau ưu đãi là 0 USD trước khi bấm **Create addon**. Nếu giao diện yêu cầu nâng gói hoặc chưa rõ có bị tính phí, dừng ở đây và kiểm tra Billing. Đừng xóa database khác để lấy chỗ.
5. Chờ addon báo Running hoặc Ready. Nếu gói miễn phí đã hết suất thì hướng dẫn này chưa đảm bảo miễn phí cho database thứ hai.

## 2. Kết nối service với addon

Mở `ant-db → Connection details` (có thể nằm trong Network). Dùng URI nội bộ **POSTGRES_URI** của tài khoản ứng dụng, kết nối chính đọc/ghi. Tránh URI admin, JDBC, read replica và public. Không đổi host, port, tên DB hoặc phần TLS của chuỗi.

**Cách nhanh.** Trong service `ant-backend`, mở **Environment → Runtime variables**. Thêm khóa `DATABASE_URL` và dán nguyên giá trị POSTGRES_URI. Bảo mật giá trị này vì có mật khẩu. Nếu đã có biến tên đó cho ứng dụng khác, kiểm tra kỹ trước khi thay. Không đưa vào Build arguments.

**Cách tự đồng bộ khi thay mật khẩu.** Tạo hoặc chọn một secret group mà chỉ service ANT kế thừa lúc chạy. Từ **Linked addons → Configure** liên kết addon và đặt alias `DATABASE_URL` cho POSTGRES_URI. Nếu dùng cách này thì bỏ biến cùng tên đã dán thủ công để tránh che giá trị mới. Mã cũng nhận tên `POSTGRES_URI` nếu thiếu DATABASE_URL. Tên tự sinh có tiền tố NF_ cần alias.

Giữ lại ADMIN_ID, GROUP_ID, BOT_NAME, ZALO_WEBHOOK_SECRET, ZALO_BOT_TOKEN, GMAIL_SENDER, DOT_EMAIL, GOOGLE_CLIENT_ID và GOOGLE_CLIENT_SECRET. Kiểm tra GOOGLE_REFRESH_TOKEN là token đã cấp cho cả gmail.send và gmail.readonly của tài khoản gửi thư. Không thêm GMAIL_ACCESS_TOKEN của Postman vào backend. Tạo `ANT_REPLY_MODE=preview`. Bỏ biến ANT_STATE_DB cũ nếu có. Chọn Save.

## 3. Cập nhật mã

Đây là bộ mã hoàn chỉnh dựa trên bản ANT đã chia sẻ. Chưa có thao tác deploy hay thay đổi tài khoản Northflank. Hãy đối chiếu những sửa đổi riêng trong repo trước khi ghi đè. Các tệp dịch vụ Gmail và Zalo đóng gói theo giao diện đã trao đổi. Nếu service cũ có tính năng riêng, giữ phần đó khi ghép.

- Đặt main.py, requirements.txt, Dockerfile và thư mục services cạnh nhau ở thư mục backend mà Northflank build. Dùng cấu trúc ngay bên trong thư mục giải nén. Dockerfile mẫu dùng một Uvicorn worker, cổng 8000. Nếu có Dockerfile tùy chỉnh, chỉ cần giữ bước cài requirements.txt và sao chép đầy đủ services.
- Tệp quan trọng mới là services/pg_store.py. Nếu giữ requirements.txt hiện có, thêm dòng `psycopg[binary]>=3.2,<4`. Giữ fastapi, uvicorn, requests và python-dotenv. requirements-dev.txt và tests chỉ dùng để kiểm thử.
- Không chép giá trị bí mật vào Git. Không commit .env, tệp JSON OAuth, email, dữ liệu SQLite hay ZIP. Nếu có bản SQLite đã chạy, bản mới không tự nhập các việc cũ. Hãy hoàn tất nhiệm vụ đang chờ hoặc kiểm tra Gmail trước khi đổi. Tránh gửi lại các lệnh chỉnh giá, xóa ảnh.
- Nếu chưa sử dụng bản SQLite, có thể đi thẳng từ Phase 3. Những nhiệm vụ mới tạo trong preview và send sẽ lưu trên PostgreSQL.

Từ thư mục backend, kiểm tra chính xác tệp được đưa vào commit. Nếu Northflank đang liên kết nhánh và có tự động triển khai, push sẽ khởi động bản build.

```bash
git status --short
git add main.py requirements.txt Dockerfile services/__init__.py services/dot_reply.py services/gmail_listener.py services/gmail_service.py services/pg_store.py services/zalo_service.py
git diff --cached --stat
git commit -m "ANT Phase 4: persist Gmail tracking and Zalo deduplication in PostgreSQL"
git push
```

## 4. Kiểm tra theo thứ tự

1. Log khởi động cần có `ANT: PostgreSQL ready` và `ANT: Gmail listener preview`. Hai bảng được tạo trong schema public bằng tài khoản ứng dụng. Không chạy SQL thủ công để tạo bảng.
2. Truy cập đường dẫn **/ready** trên tên miền API đang dùng. Kết quả dự kiến là `{"status":"ok","mode":"preview","postgres":"ok"}`. Đường dẫn này kiểm tra bảng DB và luồng xử lý. Nó chưa kiểm tra Gmail hay Zalo. Giữ nguyên POST /webhook.
3. Nhắn riêng từ tài khoản ADMIN cho bot Zalo “Trả lời email này đúng một dòng ANT PG TEST. Không mở website hoặc sửa dữ liệu.” Chế độ preview vẫn gửi email tới Dot và Zalo vẫn nhận xác nhận gửi. Nội dung phản hồi Dot chỉ được xử lý để ghi số ký tự và số phần vào log. Chờ dòng `ANT: Dot reply preview`.
4. Xác nhận ADMIN_ID là tài khoản nhận riêng. Đổi ANT_REPLY_MODE thành `send`, triển khai lại, kiểm tra /ready trả mode send. Nhắn một lệnh mới “Chỉ trả lời email này bằng ANT PG SEND. Không mở website hoặc sửa dữ liệu.” Phản hồi sẽ đến riêng ADMIN_ID. Các nhiệm vụ preview không chuyển sang gửi thật.
5. Nếu cần chạy lại Phase 3 tạm thời, đặt `ANT_REPLY_MODE=off` rồi redeploy. Chế độ này dùng RAM chống trùng và không kết nối PostgreSQL. Khi bật lại cùng chế độ trước đó, nhiệm vụ chưa hết hạn có thể tiếp tục.

## 5. Dữ liệu và giới hạn

| Bảng | Dữ liệu | Thời hạn |
|---|---|---|
| ant_jobs | ID chat và tin nhắn, ID quản trị, địa chỉ Dot, chế độ, trạng thái, Gmail id và threadId | 24 giờ từ lúc nhận webhook |
| ant_deliveries | Gmail id, thứ tự phần tin, trạng thái gửi và thời điểm ghi | 48 giờ |

Bộ dọn chạy khoảng 10 phút một lần khi listener hoạt động. Không lưu nội dung thư, nội dung lệnh hay token vào hai bảng. Khóa duy nhất chặn webhook trùng và phần tin trùng. Dữ liệu chỉ tồn tại nếu addon và các bảng vẫn còn. Bắt đầu bằng một replica, một worker. Mỗi nhiệm vụ mới có tiêu đề thư riêng, phần thân giữ nguyên yêu cầu. Gmail được kiểm tra khoảng 30 giây một lần khi chưa có phản hồi, sau đó khoảng 5 phút. Nếu một worker dừng lúc đang đọc, công việc đang giữ có thể phải chờ khoảng 2 phút trước khi được lấy lại.

ANT đối chiếu From, kết quả DMARC, threadId và mã thư gốc trong References hoặc In-Reply-To. Tin nhóm vẫn phải do ADMIN gửi, có tag đúng bot ở đầu và đúng GROUP_ID. Nhóm chỉ nhận trạng thái ngắn của bước giao nhiệm vụ. Mỗi phần phản hồi gửi riêng tới ADMIN_ID. Thư không đủ điều kiện, đi sang luồng khác, tệp đính kèm hoặc mẫu thư mới chưa hỗ trợ cần kiểm tra trong Gmail. Phiên bản này chưa tự nối lệnh trả lời của anh vào luồng cũ.

Nếu container dừng giữa lúc nhận webhook và lưu Gmail id, ANT giữ bản ghi sending hoặc uncertain. Không phát lại lệnh tự động vì nhiệm vụ có thể đã thực hiện. Nếu Zalo không xác nhận, phần tin ở trạng thái pending và không tự gửi lại. Kiểm tra hai nơi trước khi quyết định gửi lại. Đây là chống trùng, không bảo đảm giao thư đúng một lần trong mọi sự cố.

Nếu có trình truy vấn SQL trong mạng nội bộ, có thể kiểm tra số lượng mà không đọc dữ liệu riêng.

```sql
SELECT mode, state, count(*) FROM public.ant_jobs GROUP BY mode, state;
SELECT state, count(*) FROM public.ant_deliveries WHERE part > 0 GROUP BY state;
```

| Dấu hiệu | Kiểm tra |
|---|---|
| `startup failed` | Kiểm tra DATABASE_URL, tài khoản ứng dụng, quyền tạo bảng trong public, cùng project và URI nội bộ. Giữ TLS, không mở public để thử. |
| /ready trả 404 hoặc mode off | Kiểm tra nhánh deploy, thư mục build và biến runtime ANT_REPLY_MODE. |
| /ready trả 503 | Kiểm tra addon, log và kết nối. Nếu không ghi được webhook, ANT trả 503 trước khi gửi Gmail. |
| Không thấy phản hồi | Kiểm tra email đã gửi, DOT_EMAIL, POST /webhook, gmail.readonly, Google Refresh Token, chế độ và threadId trong request 03 của Postman. Refresh token OAuth External ở Testing cho Gmail có thể hết hạn sau 7 ngày. |
| Chưa xác nhận gửi Zalo | Kiểm tra ADMIN_ID, ZALO_BOT_TOKEN, nhắn riêng bot và Gmail. Không dùng lệnh thay đổi dữ liệu để thử lại. |

## 6. Kiểm thử tùy chọn trên máy phát triển

Dùng Python 3.12 và PostgreSQL thử nghiệm riêng. Cài `python -m pip install -r requirements-dev.txt`. Đặt biến cục bộ `ANT_TEST_DATABASE_URL` trỏ đến DB thử nghiệm, tài khoản có quyền tạo schema. Chạy `python -m unittest discover -s tests -v`. Các kiểm thử tích hợp tạo và dọn schema tạm riêng. Nếu thiếu biến thử nghiệm, các kiểm thử PostgreSQL bị bỏ qua. Không cần mở database Northflank ra Internet để làm bước này.

## Tài liệu đối chiếu

- [Hạn mức Sandbox](https://northflank.com/docs/v1/application/billing/pricing-on-northflank)
- [Tạo PostgreSQL](https://northflank.com/docs/v1/application/databases-and-persistence/deploy-databases-on-northflank/deploy-postgresql-on-northflank)
- [Liên kết secret của addon](https://northflank.com/docs/v1/application/databases-and-persistence/connect-database-secrets-to-workloads)
- [Thời hạn OAuth](https://developers.google.com/identity/protocols/oauth2#expiration)
