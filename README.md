# ANT – Phase B: AI Engine (Preview)

Nâng cấp từ gói `ANT_OpenRouter_Phase_A.zip` ngày 23/12/2026. Một FastAPI chạy Northflank, sử dụng PostgreSQL đã có và Zalo Bot. Không phụ thuộc Gmail, Dot hay Windows.

**Đây là bản tích hợp AI, chưa phải bản tự động ghi dữ liệu cửa hàng.** Chat, Vision, Web Search và Function Calling được nối vào worker. Hai chức năng giá chỉ có fixture khi bật mock. Không có route ghi trungdongnat.net; các flags write bật lên sẽ bị từ chối ngay khi khởi động. API website cần được triển khai trong repo Node/Express theo WEBSITE_API_NEXT.md.

## 1. Kiến trúc

Zalo -> POST /webhook (secret, admin/group ACL, dedup) -> hàng đợi PostgreSQL -> worker FIFO -> OpenRouter -> trả lời riêng admin Zalo.

- Lite Low mặc định. Model và reasoning qua env.
- Chat context: 10 lượt thành công, giới hạn 12.000 ký tự, riêng từng chat; /reset xóa nội dung hội thoại, giữ dấu chống trùng.
- Web Search: LLM chọn function research_product; vòng con chỉ gửi query công khai và tool openrouter:web_search (Exa), thu URL từ annotations và đếm search_requests thực tế. Flash High chạy lại tối đa 1 lần nếu JSON/nguồn lỗi, thiếu nguồn hoặc cần kiểm chứng. Nguồn tìm được không đồng nghĩa tất cả claim đã xác minh.
- Vision: message.image.received, photo_url và caption theo tài liệu webhook Zalo; mọi ảnh đều được gom bền vững theo album_id hoặc cùng chat trong 5 giây sau ảnh cuối, kể cả webhook không có album ID. Caption sau ảnh trong cửa sổ gom được gắn vào nhóm. Ảnh từ hostname tin cậy, HTTPS, public DNS, không redirect, giới hạn bytes/format/pixels, chuyển JPEG 1600px (loại EXIF) rồi gửi data URL. Tối đa 20 ảnh/request (`ANT_VISION_MAX_IMAGES`), nhóm lớn được chia batch và hợp nhất một báo cáo. Không chuyển URL ảnh vào history. Lite phân tích, Flash High nếu mơ hồ hoặc JSON không hợp lệ; mỗi lần nâng model gửi lại toàn batch. Không đảm bảo đúng model; luôn là ứng viên để đối chiếu catalog. Ảnh tải chậm có thể hết hạn.
- Tool calling: tool allowlist, kiểm tra kiểu/field/range; truyền nguyên reasoning_details + tool_call_id trong cùng vòng hội thoại. Hai công cụ catalog chỉ mock, không có write. Không mở URL do AI chỉ định.
- PostgreSQL: tự thêm photo_url vào ant_ai_jobs, bảng ant_ai_usage (metadata từng response); ant_ai_calls đếm từng HTTP request, kể cả lượt thứ hai để trả tool result và các lượt research. Dữ liệu legacy không xóa. Khi job kết thúc xóa URL ảnh khỏi hàng đợi. Retention mặc định 7 ngày nội dung, 30 ngày job/usage. /ready kiểm tra DB/worker, **không** kiểm tra số dư hoặc gọi OpenRouter.
- Giới hạn 6 request AI/tác vụ mỗi lần thử, tối đa 2 lần thử job theo cấu hình đề nghị, 100 request/24h theo quota; limit kết quả Exa 5 mỗi lượt, 10 tổng/request. Phí search/server tool có thể phát sinh thêm; đây không phải giới hạn USD tuyệt đối. Giữ giới hạn $2 đã thiết lập trên key để tránh chi phí ngoài dự kiến; thay đổi nếu chủ dự án muốn.
- Chỉ nhận ảnh trực tiếp admin gửi private; group đúng GROUP_ID phải tag @BOT_NAME ở đầu caption (nếu Zalo cung cấp). Không có quyền đọc lịch sử các nhóm khác hoặc tự gom ảnh cũ trong nhóm.
- Ảnh liên tiếp được gom vào một tác vụ Vision và trả một báo cáo chung, kể cả khi chỉ gửi ảnh không có câu hỏi. Webhook gửi lại cùng message_id không tạo thêm tác vụ. Nhóm được chốt khi worker bắt đầu; ảnh đến sau khi nhóm đã chốt thuộc tác vụ mới. Chưa tra cache catalog, chưa upload Cloudinary/website. Không ghi dữ liệu từ kết quả Vision.

## 2. Đưa vào repository đang dùng

Nếu repo đúng bản Phase A, tạo branch mới rồi copy tất cả file trong zip vào **thư mục root ANT** (nơi có main.py, requirements.txt, Dockerfile); không copy đè .env thật, không đụng secret. Nếu repo đã được Codex sửa tiếp, merge theo từng file và giữ phần logic đã có. Không xóa các tích hợp độc lập chỉ vì zip không chứa chúng. Nếu repo vẫn chạy Gmail Phase 5/6, review diff cutover, tắt Gmail listener/jobs cũ trước khi bật worker mới; kiểm tra không còn đường gửi lệnh tới Dot. Gói không chứa credentials, .git hay .env thật.

Tạo backup DB PostgreSQL trước khi rollout. Migration chỉ thêm schema/column; cần account DB có CREATE/ALTER quyền phù hợp lúc khởi động. Triển khai staging trước, dùng một replica/worker; tránh chạy hai pipeline cùng webhook. Không đổi URL /webhook.

PowerShell trên máy Windows:
```powershell
git status
git switch -c feat/ant-ai-engine
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements-dev.txt
python -m unittest discover -s tests -v
git diff
```
Nếu nhánh đã tồn tại, dùng git switch feat/ant-ai-engine. Nếu PowerShell đã có venv, dùng lại. PostgreSQL test mặc định bỏ qua nếu không đặt ANT_TEST_DATABASE_URL; chỉ cung cấp **database test riêng**, không production. Kiểm tra diff trước commit/push:
```powershell
git add main.py services tests requirements.txt requirements-dev.txt Dockerfile .env.example README.md WEBSITE_API_NEXT.md ANT_AI_Engine.postman_collection.json
git commit -m "feat: integrate OpenRouter AI engine"
git push -u origin feat/ant-ai-engine
```
Không commit .env thật. Thêm .env, .env.*, .venv/, __pycache__/ vào .gitignore hiện có và ngoại lệ !.env.example. Nếu repo có cấu trúc khác thì chọn file tương ứng.

## 3. Northflank

Trong project Default, mở service ant-backend, cấu hình runtime environment/secret (không phải build args). Giữ nguyên ADMIN_ID, GROUP_ID, BOT_NAME, ZALO_BOT_TOKEN, ZALO_WEBHOOK_SECRET, DATABASE_URL hoặc POSTGRES_URI (private URI kết nối trong project). OPENROUTER_API_KEY đã mua, dùng secret. Tuyệt đối không dán key vào logs hoặc repo.

Bổ sung toàn bộ các biến trong .env.example, nhất là:
```env
ANT_AI_PROVIDER=openrouter
OPENROUTER_MODEL=google/gemini-3.5-flash-lite
OPENROUTER_REASONING_EFFORT=low
OPENROUTER_ADVANCED_MODEL=google/gemini-3.8-flash
OPENROUTER_ADVANCED_REASONING_EFFORT=high
OPENROUTER_TIMEOUT_SECONDS=90
OPENROUTER_MAX_TOKENS=1800
OPENROUTER_ADVANCED_MAX_TOKENS=4096
ANT_DAILY_AI_CALLS=100
ANT_MAX_JOB_AI_CALLS=6
ANT_MAX_AI_ATTEMPTS=2
ANT_WEB_SEARCH_ENABLED=true
ANT_SEARCH_MAX_RESULTS=5
ANT_SEARCH_MAX_TOTAL_RESULTS=10
ANT_VISION_ENABLED=true
ANT_ALLOWED_IMAGE_HOSTS=res.cloudinary.com,*.zdn.vn
ANT_CATALOG_MODE=mock
ANT_WEBSITE_WRITE_ENABLED=false
ANT_PRICE_SYNC_APPLY_ENABLED=false
ANT_IMAGE_SYNC_APPLY_ENABLED=false
ANT_PRODUCT_CREATE_ENABLED=false
ANT_VISION_GROUP_WAIT_SECONDS=5
ANT_VISION_MAX_IMAGES=20
```
Dùng mock chỉ trong buổi test. Sau đó đổi ANT_CATALOG_MODE=disabled và rollout lại, đến khi API thật được nối. OPENROUTER_MODEL ưu tiên hơn tên cũ OPENROUTER_CHAT_MODEL; không đổi model nếu user đã test khác. Nếu model/provider 404 vì chính sách data_collection=deny hoặc parameters không được hỗ trợ, kiểm tra provider/capability; không tự nới privacy.

Chọn build/deploy theo Git branch đã kiểm tra, port 8000 theo Dockerfile, giữ một instance. Không xóa DB, không đổi tên miền, không đặt lại webhook đang chạy. Dừng job/pipeline Gmail legacy nếu đang bật. Kiểm tra logs có ANT OpenRouter worker started; GET /ready trả postgres ok, worker ok, model, advanced_model, features và website_write false. Trạng thái này không đảm bảo key còn credit.

## 4. Test từ Zalo

**Chat**: chat riêng với Bot: "Anh tên Kiệt, nhớ mã ANT-72948 giúp anh" rồi "Mã lúc nãy là gì?". Sau khi đã gửi thành công, restart backend, hỏi lại. Group gửi @BOT_NAME trước câu lệnh, kết quả luôn gửi riêng admin; ngữ cảnh giữa private và group tách biệt.

**Web Search**: "Tra cứu thông số Redmi K100 Pro Max bản Trung Quốc mới nhất, ghi rõ nguồn". Kiểm tra log job, model, cost, searches. Nếu không tìm thấy nguồn thật hoặc response length, ANT báo chưa đủ dữ liệu, không tạo sản phẩm.

**Vision**: gửi ảnh trực tiếp trong chat riêng. Caption ví dụ "K70E 12/256". Đặt `ANT_ALLOWED_IMAGE_HOSTS=res.cloudinary.com,*.zdn.vn` để tự nhận các tên miền con CDN Zalo như `photo-stal-36.zdn.vn`, không cần thêm từng hostname. Wildcard chỉ khớp tên miền con hợp lệ, không khớp `zdn.vn`, `fakezdn.vn` hay `zdn.vn.example.com`; muốn cho phép tên miền gốc phải thêm chính xác tên miền đó. Nếu ANT báo host chưa được phép, xem log `ANT image webhook host=...` và xác minh CDN tin cậy trước khi mở rộng allowlist. Rollout rồi gửi lại ảnh. Không dán URL ảnh có token lên chat/log. HTTPS, public DNS, giới hạn dung lượng/định dạng và chặn redirect vẫn được áp dụng; URL hết hạn/redirect sẽ báo lỗi tải ảnh.

Gửi một album nhiều ảnh, không cần caption: ANT đợi mặc định 5 giây sau ảnh cuối rồi phân tích cả nhóm và trả một báo cáo. Khi Zalo không gửi album ID, các ảnh trong cùng chat được gom theo khoảng nghỉ này. Nếu tải ảnh chậm khiến khoảng nghỉ vượt 5 giây, có thể tăng `ANT_VISION_GROUP_WAIT_SECONDS` (1–30 giây); ảnh đến sau khi nhóm đã chốt sẽ được xử lý ở nhóm mới. Báo cáo dài vẫn có thể được chia thành các phần đánh số theo giới hạn tin nhắn Zalo. URL ảnh trong nhóm được xóa khi lưu kết quả hoặc thông báo lỗi cuối cùng; message_id được giữ để chống webhook trùng.

**Function Calling mock**: khi ANT_CATALOG_MODE=mock: "K90 12/256 giá bao nhiêu?" fixture giá 8.990.000đ; "K90 12/256 còn 8tr790k" giả lập giá mới 8.790.000đ; "giảm giá K90" hỏi bổ sung. Mọi kết quả mock phải được dán nhãn, không làm thay đổi MongoDB. Lệnh thứ nhất sau lệnh giả lập vẫn trả 8.990.000đ vì fixture cố định.

Import ANT_AI_Engine.postman_collection.json để mô phỏng webhook trực tiếp; điền ANT_BASE_URL, ADMIN_ID, GROUP_ID, BOT_NAME, secret vào giá trị local/private. Dùng duy nhất hệ thống được quản lý bởi anh. Response webhook chỉ ACK hàng đợi; câu trả lời tới Zalo thật của ADMIN_ID. Mỗi lần dùng GUID khác, không gửi hàng loạt. Không chia sẻ collection có giá trị thật.

## 5. Kiểm tra chi phí PostgreSQL

Trong DBeaver:
```sql
SELECT model, count(*) AS requests, sum(cost) AS reported_usd,
       sum(web_search_requests) AS searches,
       count(*) FILTER (WHERE cost IS NULL) AS missing_cost
FROM ant_ai_usage
WHERE created_at >= now() - interval '24 hours'
GROUP BY model;

SELECT id, state, attempts, model, error_code, cost, created_at
FROM ant_ai_jobs
ORDER BY id DESC LIMIT 20;
```
ant_ai_usage có metadata response thành công hoặc response HTTP 200 bị cắt, không khẳng định chi phí thiếu do lỗi mạng/crash bằng 0. Đối soát OpenRouter Activity. Quota call được ghi trước gửi; phí tool nội bộ có thể cao hơn một call text. Không bật Auto Top-Up nếu chưa muốn.

## 6. Test và giới hạn

Tests mock gồm chọn model, round trip tool result, reasoning_details, invalid args, disabled catalog, search escalation, nguồn thật từ annotations, Vision escalation, batch nhiều ảnh và một báo cáo chung, budget, ảnh URL và ACL. tests/test_media.py kiểm tra cấu hình wildcard khi khởi động, dùng chung allowlist ở webhook/download, chặn hostname giả mạo, HTTPS/public DNS/redirect/dung lượng/định dạng/pixels và tải ảnh Zalo vào Vision. tests/test_queue.py dùng PostgreSQL test riêng cho migration, dedup, history, retries, recovery, gom 6 ảnh có/không có album ID, webhook trùng/đồng thời, caption sau ảnh, chờ ảnh cuối, khởi động lại, xóa URL và lệnh /reset khi đang gom ảnh.

Kiểm thử cập nhật gom album: 56 test pass, gồm 33 test unit/mock và 23 test tích hợp chạy với PostgreSQL tạm riêng trên máy, không có test bị bỏ qua. Chưa test bằng API key, Zalo token, PostgreSQL Northflank thật của anh. Chưa có hợp đồng API quản trị website đã xác nhận; chỉ mock. Chưa cache specs, tự động đọc hai nhóm hay đồng bộ giá/ảnh. Các nghiệp vụ đó triển khai tiếp dùng Website API (và chính sách nguồn Zalo) sau khi test hiện tại thành công. Không tự cho AI quyền ghi MongoDB trực tiếp.

Tài liệu:
- https://openrouter.ai/blog/tutorials/tool-calling/
- https://openrouter.ai/tool/web-search/
- https://openrouter.ai/blog/tutorials/send-image-to-llm/
- https://docs.zaloplatforms.com/docs/BOT/webhook
