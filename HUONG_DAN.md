# ANT Phase 5 · Chat trực tiếp

Dùng bản này thay cho bản Phase 5 có mã hội thoại. Bản Chat được xây từ Phase 4 PostgreSQL đang chạy ở chế độ send.

## Cách dùng

Nhắn cho bot Zalo như nhắn cho Dot. Không cần câu lệnh hay mã hội thoại. Khi Dot hỏi thêm, chỉ cần trả lời bằng tin nhắn bình thường. ANT gửi nguyên nội dung mới, bỏ khoảng trắng ngoài cùng và tag đầu tin nhóm. Các chuỗi như /moi, /tiep hoặc /ds cũng được chuyển nguyên văn tới Dot nếu anh gõ chúng.

- Chế độ send chỉ hiện phản hồi Dot và lỗi, bỏ thông báo gửi thành công. Tin quá dài được chia và đánh số phần.
- Chỉ ADMIN điều khiển. Trong nhóm đúng GROUP_ID vẫn phải tag bot ở đầu, sau đó thêm khoảng trắng và nội dung. Phản hồi chỉ về Zalo riêng của ADMIN.
- Anh có thể bắt đầu trong nhóm rồi trả lời tiếp ở chat riêng. Hai nơi dùng chung một đường gửi tới cùng Dot. Khi có nhiều việc song song, nên nhắc tên sản phẩm trong câu trả lời để tránh nhầm. Chức năng trích dẫn tin nhắn của Zalo không chọn luồng Gmail.
- ANT dùng mã thư mà Phase 4 đã có trong ant_jobs để tự trả lời trong chuỗi Gmail gần nhất của cùng ADMIN, địa chỉ Dot và chế độ. Nếu không có thư nào được theo dõi trong 24 giờ gần nhất, ANT tự gửi thư mới. Đây là thời hạn theo dõi của ANT. Việc Dot nhớ nội dung đến đâu phụ thuộc vào Dot.
- Khi soạn thư trả lời, ANT chỉ đọc thông tin đầu thư Gmail. Backend không ghép nội dung cũ, không tạo bảng lưu hội thoại và không ghi nội dung trò chuyện vào PostgreSQL. Thư vẫn nằm trong Gmail. Thành phần chuyển tiếp vẫn cần đọc nội dung phản hồi mới để gửi về Zalo.
- Chỉ hỗ trợ văn bản. Đây là kết nối qua email. Với thư mới, ANT kiểm tra khoảng 5 giây một lần trong 2 phút đầu, sau đó khoảng 30 giây khi chưa có trả lời. Khi đã thấy phản hồi, ANT kiểm tra bổ sung khoảng 5 phút một lần. Tốc độ thực tế còn tùy Gmail, Dot, Zalo và server.

## Nâng cấp

1. Giải nén vào thư mục tạm. Nếu đang chạy nguyên bản Phase 4 PostgreSQL, chép đè main.py và thư mục services vào repo backend. Nếu có tùy chỉnh riêng, xem diff trước khi hợp nhất. Các tệp thay đổi là main.py, services/gmail_listener.py, services/gmail_service.py, services/pg_store.py và tệp mới services/mail_headers.py.
2. Nếu đã triển khai Phase 5 bản có mã, thay cùng các tệp trên. Bản Chat không dùng conversations.py, mail_context.py, router.py hoặc các bảng ngữ cảnh của bản trước. Có thể để nguyên các bảng cũ. Nếu chép các bài kiểm thử, dùng trọn thư mục tests trong gói Chat, tránh chạy kèm test_phase5.py của bản cũ.
3. Giữ nguyên .env, DATABASE_URL hoặc POSTGRES_URI nội bộ, thông tin Zalo và Gmail, ANT_REPLY_MODE=send và webhook. Không dùng .env.example đè lên cấu hình thật. Không cần cấp thêm quyền Google hoặc tạo bảng thủ công. Giữ một replica và một Uvicorn worker. Chờ deploy xong rồi mới nhắn thử.
4. Từ thư mục backend, kiểm tra và đẩy thay đổi lên đúng nhánh Northflank đang build.

```bash
git add main.py services/mail_headers.py services/gmail_listener.py services/gmail_service.py services/pg_store.py
git diff --cached --stat
git commit -m "ANT chat - relay new messages directly to Dot"
git push
```

5. Trên Northflank, kiểm tra service ant-backend đã triển khai commit mới. Nếu chưa bật tự động deploy, build và deploy commit vừa đẩy. Mở /ready trên URL backend. Kết quả mong đợi như sau.

```json
{"status":"ok","phase":5,"chat":"direct","mode":"send","postgres":"ok"}
```

## Kiểm tra thực tế

Nhắn riêng “Anh đang chọn giữa Trắng và Đen. Hãy hỏi anh thích màu nào. Chỉ trò chuyện, không sửa website.” Chờ Dot hỏi, rồi nhắn “Màu thứ hai nhé. Anh vừa chọn màu gì?” Kết quả mong đợi là Đen. Xem trong Gmail để kiểm tra hai lượt cùng chuỗi thư và thư gửi sau chỉ chứa nội dung mới.

Nếu chưa nhận phản hồi, xem hộp Đã gửi, thư trả lời của Dot và log Northflank. /ready kiểm tra worker và database, không kiểm tra Dot. Nếu không xác minh được quan hệ thư, địa chỉ gửi hoặc kết quả gửi, ANT báo lỗi riêng và không tự gửi lại lệnh. Hãy kiểm tra Gmail trước khi thử lại, nhất là với lệnh sửa dữ liệu. Không chia sẻ token, URI hay mật khẩu.

Chế độ preview vẫn gửi lệnh thật và có xác nhận, nhưng không chuyển câu trả lời về Zalo. Chế độ off bỏ theo dõi và gửi mỗi tin dưới dạng một email riêng.

## Kiểm thử cho lập trình viên

Dùng Python 3.12. Cài python -m pip install -r requirements-dev.txt và đặt ANT_TEST_DATABASE_URL trỏ tới PostgreSQL thử nghiệm có quyền tạo schema. Chạy python -m unittest discover -s tests -v. Dùng database thử nghiệm riêng. Nếu không đặt biến, các bài tích hợp PostgreSQL tự bỏ qua. Gmail, Dot và Zalo trong bộ test là mô phỏng.
