# ANT Backend — GWAI và OpenRouter

FastAPI nhận webhook Zalo, kiểm tra ADMIN/group/secret, đưa vào hàng đợi PostgreSQL và trả lời riêng admin qua worker FIFO. GWAI Gemini Account Pool là provider ưu tiên; OpenRouter là dự phòng. Không tự deploy production.

## Provider và khả năng đã kiểm chứng

| Vai trò | Endpoint | Model |
| --- | --- | --- |
| GWAI ưu tiên | `https://1gw.gwai.cloud/v1/messages` | `GWAI_MODEL` cho mọi tác vụ, mặc định `gemini-4-hydrogen` |
| OpenRouter dự phòng | `https://openrouter.ai/api/v1/chat/completions` | Thường: `google/gemini-3.5-flash-lite`, reasoning `low`; nâng cao: `google/gemini-3.8-flash`, reasoning `high` |

GWAI đọc model từ biến môi trường `GWAI_MODEL`, dùng chung cho tin nhắn thường, tin nhắn phức tạp, probe và các lượt xử lý tiếp theo; mặc định `gemini-4-hydrogen` nếu biến thiếu hoặc trống. Muốn đổi model, sửa `GWAI_MODEL` trong `.env` hoặc runtime secrets rồi khởi động lại ứng dụng. `GWAI_ADVANCED_MODEL` không được sử dụng. `GWAI_MAX_TOKENS` là giới hạn đầu ra chung cho GWAI (mặc định 4096), độc lập với cấu hình token/reasoning/model của OpenRouter.

GWAI dùng `x-api-key`, `anthropic-version: 2023-06-01`, `content-type: application/json`. Adapter tách system prompt, đổi nhiều ảnh data URL sang image/base64, function definitions sang `input_schema`, lời gọi sang `tool_use`, kết quả sang `tool_result`. OpenRouter giữ Chat Completions, reasoning, privacy `data_collection=deny` và `require_parameters=true` hiện có.

**Kiểm tra trực tiếp trước đây, ngày 24/12/2026:** `GET https://1gw.gwai.cloud/v1/models` trả HTTP 200; danh sách công khai chưa chứa các model Gemini theo cấu hình lúc đó. `.env` lúc kiểm thử chưa có `GWAI_API_KEY`. Vì vậy lần kiểm tra đó chưa xác nhận được Messages, Vision, Function Calling, JSON hay Structured Output trên tài khoản GWAI thực. Danh sách công khai thiếu model không đủ kết luận alias riêng của tài khoản không hoạt động. Không tự thay sang model khác.

Router kiểm chứng bằng dữ liệu tổng hợp trước khi gửi dữ liệu tác vụ tới Hydrogen. Probe Vision kiểm tra hai ảnh màu trong cùng request; probe tool kiểm tra cả lời gọi và lượt trả kết quả; probe JSON/Structured Output kiểm tra object/schema. Cache trong bộ nhớ 5 phút theo tính năng của Hydrogen, dùng chung cho mọi tác vụ và lượt kiểm tra lại. Probe có thể chứng minh đồng thời text/JSON để giảm số request. HTTP 200 đơn thuần không đủ xác nhận tính năng.

Mọi tác vụ ưu tiên GWAI, gồm Web Search, Vision, function calling và JSON. Adapter đổi yêu cầu tìm kiếm thành native tool `GWAI_WEB_SEARCH_TOOL` (mặc định `web_search_20250305`), giới hạn `GWAI_WEB_SEARCH_MAX_USES=1` lượt tìm kiếm/request; giới hạn này khác số kết quả Exa của OpenRouter. Kết quả phải có bằng chứng thực thi search và URL nguồn hợp lệ, đồng thời đạt kiểm tra JSON của research. Nếu GWAI chỉ trả lời bằng kiến thức sẵn có hoặc yêu cầu ứng dụng gọi `web_search` nhưng không thực thi, ghi `web_search_not_executed` rồi chuyển completion đó sang OpenRouter. Lỗi công cụ ghi `web_search_failed`; thiếu nguồn ghi `web_search_missing_sources`. Các lỗi search này không mở circuit cho toàn bộ GWAI. JSON object dùng chỉ dẫn JSON kèm kiểm tra đầu ra; JSON schema dùng `output_config.format` sau probe.

**Kiểm tra trực tiếp ngày 26/12/2026:** Hydrogen nhận native search tool và trả HTTP 200, nhưng trả `tool_use` cho `web_search`, chưa có kết quả/citation hay usage search. Vì vậy chưa xác nhận tìm kiếm hoàn toàn qua GWAI trên tài khoản này; adapter mới thử GWAI trước và chỉ dự phòng sau lỗi. Cần gateway hỗ trợ thực thi native search để bỏ chi phí OpenRouter cho bước này. Định dạng adapter theo [Messages web search](https://platform.claude.com/docs/en/agents-and-tools/tool-use/web-search-tool); khả năng hỗ trợ thực tế phụ thuộc gateway.

Kiểm chứng độc lập, không cần DB/Zalo và không dùng dữ liệu hội thoại:

```powershell
.\.venv\Scripts\python.exe -m services.verify_gwai
```

Lệnh đọc key và `GWAI_MODEL` cục bộ, kiểm tra registry và probe model đã cấu hình bằng dữ liệu tổng hợp, gồm native web search; in metadata đã lọc. Exit 2 nếu chưa kiểm chứng text của model, kể cả thiếu key. Exit 0 chỉ xác nhận text; xem trạng thái từng tính năng trong báo cáo. Probe có thể tính phí; không gọi OpenRouter, website nội bộ hoặc Zalo. Báo cáo CLI riêng, không ghi usage production hoặc làm nóng cache worker.

## Routing và circuit breaker

- Mỗi completion ưu tiên GWAI; chỉ sau lỗi mới gọi OpenRouter, không chạy đua hai provider. Timeout/mạng, HTTP lỗi (credit, rate limit, model...), response/JSON/schema/tool arguments không hợp lệ và tính năng chưa hỗ trợ đều có lý do fallback. Thiếu key GWAI cho phép dự phòng với lý do `not_configured`.
- Sau `GWAI_FAILURE_THRESHOLD` lỗi liên tiếp (mặc định 3), circuit mở 300 giây. Tác vụ tiếp theo sau thời hạn thử lại GWAI; chỉ một lượt thử khi half-open. Thành công đóng circuit và ưu tiên lại GWAI. Tính năng không hỗ trợ không bị coi là toàn bộ provider ngừng hoạt động. Cache/circuit thuộc một process; tiếp tục dùng một worker/replica.
- Fallback chỉ lặp completion đang lỗi với lịch sử/tool result đã có, không khởi động lại agent loop. Không thêm tool ghi website; preview catalog vẫn mock, `committed=false`.
- Quota áp dụng trước từng HTTP completion, kể cả probe, fallback, research và lượt gửi tool result. Mặc định 6 request/tác vụ/lần thử và 100 request/24h. Hết quota thì dừng; probe làm giảm ngân sách còn lại. Retry job theo `ANT_MAX_AI_ATTEMPTS`; có thể phát sinh phí khi kết quả HTTP không xác định.

## Chức năng và bảo mật giữ nguyên

- History tối đa 10 lượt thành công/12.000 ký tự, tách từng chat, mặc định 7 ngày. `/reset` xóa nội dung, giữ dấu chống webhook trùng.
- Vision gom album hoặc ảnh cùng chat sau 5 giây yên lặng, gắn caption đến sau trong cửa sổ gom. Mặc định 20 ảnh/request; chia batch khi vượt giới hạn. HTTPS, hostname allowlist/public DNS, không redirect, kiểm tra bytes/format/pixels, chuyển JPEG 1600px và bỏ EXIF. Gửi đủ ảnh trong mỗi lần kiểm tra lại/fallback; GWAI luôn dùng Hydrogen, OpenRouter vẫn có hai mức model. Trả một báo cáo, không tự ghi sản phẩm.
- Tool allowlist kiểm tra field/type/range. Catalog chỉ có fixture `Redmi K90 12/256`, giá 8.990.000đ và preview thay giá. `ANT_CATALOG_MODE=disabled` mặc định; dữ liệu mock luôn có nhãn.
- Research chỉ nhận query công khai, không chuyển toàn bộ history/catalog sang search; kiểm tra annotations URL và search count thực tế. Không bịa nguồn hoặc lấy giá nội bộ từ Internet.
- ADMIN, GROUP_ID, tag BOT_NAME, webhook secret, dedup và gửi riêng admin giữ nguyên. Không có quyền tự đọc lịch sử nhóm khác, Gmail hay DB tùy ý.
- Outbound boundary che secret cấu hình, credential có nhãn, Bearer token, email, số điện thoại dạng phổ biến và IMEI trong text/history/tool result. Không đưa ID admin/chat hoặc URI DB vào prompt. Redaction theo quy tắc không nhận diện mọi dữ liệu cá nhân trong văn bản tự do. Ảnh loại EXIF nhưng chưa có OCR cục bộ để che chữ; cần che bí mật/IMEI trên ảnh trước khi gửi bot.
- Các cờ `ANT_WEBSITE_WRITE_ENABLED`, `ANT_PRICE_SYNC_APPLY_ENABLED`, `ANT_IMAGE_SYNC_APPLY_ENABLED`, `ANT_PRODUCT_CREATE_ENABLED` bắt buộc `false`; bật sẽ từ chối startup. Website API tương lai theo [WEBSITE_API_NEXT.md](WEBSITE_API_NEXT.md).

## Cấu hình và chạy cục bộ

Giữ `.env` thật ngoài Git. Bổ sung `GWAI_API_KEY` bằng secret tài khoản trong `.env` hoặc runtime secrets; không gửi key qua hội thoại/log. Giữ ADMIN_ID, GROUP_ID, BOT_NAME, ZALO_BOT_TOKEN, ZALO_WEBHOOK_SECRET, DATABASE_URL/POSTGRES_URI hiện có. Xem [.env.example](.env.example) cho toàn bộ cấu hình:

```env
ANT_AI_PROVIDER=gwai
GWAI_API_KEY=
GWAI_BASE_URL=https://1gw.gwai.cloud
GWAI_MODEL=gemini-4-hydrogen
GWAI_WEB_SEARCH_TOOL=web_search_20250305
GWAI_WEB_SEARCH_MAX_USES=1
GWAI_MAX_TOKENS=4096
GWAI_TIMEOUT_SECONDS=90
GWAI_FAILURE_THRESHOLD=3
OPENROUTER_API_KEY=
OPENROUTER_MODEL=google/gemini-3.5-flash-lite
OPENROUTER_REASONING_EFFORT=low
OPENROUTER_ADVANCED_MODEL=google/gemini-3.8-flash
OPENROUTER_ADVANCED_REASONING_EFFORT=high
```

Giá trị legacy `ANT_AI_PROVIDER=openrouter` được chấp nhận để nâng cấp cấu hình cũ, nhưng router luôn ưu tiên GWAI. Base URL giới hạn đúng host cấu hình; không redirect mang theo credentials. Khi nâng cấp, đặt `GWAI_MODEL=gemini-4-hydrogen` và bỏ `GWAI_ADVANCED_MODEL` khỏi `.env`/runtime secrets. OpenRouter vẫn dự phòng khi GWAI thiếu key, gặp lỗi hoặc không hỗ trợ tính năng; các biến `OPENROUTER_MODEL` và `OPENROUTER_ADVANCED_MODEL` chỉ chọn model dự phòng.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -m uvicorn main:app --host 127.0.0.1 --port 8000
```

Chỉ khởi động ứng dụng khi muốn kết nối DB/Zalo theo `.env`. Startup chạy migration thêm cột và giữ dữ liệu cũ; không chạy migration production khi sửa mã. Backup DB trước rollout có kiểm soát. Không đổi `/webhook`, domain hoặc DB. Docker chạy port 8000, một process, user không phải root. Không tự rollout Northflank.

## Readiness và báo cáo chi phí

`GET /ready` kiểm tra DB/heartbeat worker, trả `providers.primary`/`providers.fallback`: provider, model, configured, last_status; GWAI thêm circuit, retry_after_seconds và capability đã probe. `model` cấp cao nhất và `providers.primary.model` đều theo `GWAI_MODEL`; không còn `advanced_model` ở hai cấp này. `providers.fallback` vẫn trả cả `model` và `advanced_model` của OpenRouter. Endpoint không gọi model/kiểm tra số dư. `configured` không chứng minh key hợp lệ/còn credit.

`ant_ai_usage` ghi từng attempt/probe: provider, model, token, cost, cost_unit, status, error_code, fallback_reason, purpose, search count. Log không chứa payload/lỗi thô. Migration chỉ thêm trường; lịch sử OpenRouter giữ đơn vị USD. Job giữ provider của câu trả lời cuối; chi tiết từng provider nằm trong usage.

- `USD`: giá trị OpenRouter báo.
- `GWAI_CREDIT`: chỉ khi GWAI báo số `usage.credits`.
- `GWAI_UNKNOWN`: không báo credit hoặc chỉ có `usage.cost` chưa rõ đơn vị. Không suy giá, không coi credit bằng USD.
- Chi phí/token thiếu hoặc không nhận được do lỗi mạng giữ `NULL`, không ghi 0. Tổng job trộn nhiều đơn vị có `cost=NULL`; đối soát bằng usage theo từng đơn vị. Probe có `purpose=capability_probe`.

```sql
SELECT provider, model, cost_unit, purpose, status, fallback_reason,
       count(*) AS attempts, sum(prompt_tokens) AS input_tokens,
       sum(completion_tokens) AS output_tokens, sum(cost) AS reported_cost,
       count(*) FILTER (WHERE cost IS NULL) AS missing_cost,
       sum(web_search_requests) AS searches
FROM ant_ai_usage
WHERE created_at >= now() - interval '24 hours'
GROUP BY provider, model, cost_unit, purpose, status, fallback_reason;
```

Đối soát riêng GWAI dashboard và OpenRouter Activity. Quota request không phải hạn mức chi phí tuyệt đối; search/server tool có thể tính phí thêm. Giữ giới hạn key đã thiết lập theo nhu cầu tài khoản.

## Kiểm thử

Unit/mock tests kiểm tra hai giao thức, Hydrogen cho mọi tác vụ GWAI kể cả probe/kiểm tra lại, bỏ qua biến model GWAI legacy, cache probe dùng chung, model/reasoning/token của hai mức OpenRouter khi fallback, không fallback khi GWAI thành công, lỗi mạng/credit/rate-limit/model/response, JSON/schema, Vision nhiều ảnh, tool roundtrip và không thực thi lại tool đã xong, probes, quota, circuit/recovery sau 300 giây, `/ready`, redaction, media/ACL/webhook hiện có.

Kết quả nâng cấp ngày 24/12/2026: **89 test pass, 0 skipped**, gồm 25 integration test với PostgreSQL 18.3 tạm riêng trên máy. Đã kiểm tra migration lặp lại không làm mất hàng cũ/bảng không liên quan và usage fallback tách credit/USD. Không kết nối PostgreSQL production, gửi Zalo thật hoặc deploy. GWAI có xác thực chưa kiểm thử vì thiếu key như ghi ở trên.

Kiểm thử thay đổi dùng duy nhất Hydrogen ngày 25/12/2026: **70 test pass, 25 skipped**, tổng 95 test. Các test PostgreSQL bỏ qua vì phiên kiểm thử chưa có `ANT_TEST_DATABASE_URL`. Đã kiểm tra routing, cache probe, CLI, `/ready`, token GWAI chung, hai mức fallback OpenRouter và luồng research/tool/tổng hợp bằng mock. Chưa gọi GWAI/OpenRouter thật hoặc deploy trong lần thay đổi này.

Test PostgreSQL chỉ chạy khi `ANT_TEST_DATABASE_URL` trỏ **DB test riêng**, tuyệt đối không production. Mỗi test tạo/xóa schema tạm. Bao gồm migration, queue/retry/recovery/dedup, album, history và usage. Thiếu biến này thì integration test báo skipped. Mock pass không chứng minh tài khoản GWAI thực hỗ trợ model.

Tài liệu: [Anthropic Messages](https://platform.claude.com/docs/en/api/messages/create), [Structured Output](https://platform.claude.com/docs/en/build-with-claude/structured-outputs), [OpenRouter tools](https://openrouter.ai/blog/tutorials/tool-calling/), [OpenRouter Web Search](https://openrouter.ai/tool/web-search/), [Zalo webhook](https://docs.zaloplatforms.com/docs/BOT/webhook).
