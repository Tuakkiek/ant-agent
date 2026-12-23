# Phase B–D · Nối ANT với API website Trung Đông Nật

Đây là yêu cầu triển khai kế tiếp; không phải danh sách endpoint đã tồn tại. Bản chat OpenRouter chưa gọi các API dưới đây. Cần repository website Node/Express để xác minh và tái sử dụng business logic hiện có.

## Bước 1 – đọc danh mục và preview giá
- Mở repo website, xác định route backend thực phục vụ quản trị sản phẩm, bản sao lưu, đồng bộ giá JSON. Không coi URL giao diện /admin/price-sync là endpoint API.
- Bổ sung xác thực service-to-service scoped credential riêng, audit actor, request ID. Phân quyền read_catalog, preview_price trước. Không dùng long-lived admin JWT chung.
- Contract cần dữ liệu thực gồm ID sản phẩm/phiên bản/màu, tên, RAM/ROM, giá và version. ANT chỉ tra cứu bằng LLM khi cần; model trả structured intent, không tự xác định URL hoặc mã sản phẩm để ghi. Server validate Pydantic và đối chiếu ID danh mục.
- PATCH mặc định cho giá lẻ. FULL chỉ khi xác định nguồn là bản giá đầy đủ và có thời điểm; bản vắng chuyển Liên hệ theo business logic hiện có, không xóa sản phẩm/phiên bản. Preview chỉ đọc, kiểm thử không thay đổi website.

## Bước 2 – giá apply
- Sử dụng previewId, catalogVersion và idempotency key; bắt buộc preview hợp lệ, backup trước ghi theo nghiệp vụ hiện tại, kiểm tra xung đột/giá bất thường. Cần xác nhận nghiệp vụ của admin với thông tin mâu thuẫn hoặc FULL không đủ căn cứ.
- Apply qua API website sử dụng đúng logic admin hiện có. Nếu timeout sau apply, query trạng thái run bằng idempotency key trước khi quyết định xử lý tiếp. Không retry thay đổi mù quáng.
- Hậu kiểm dữ liệu giao diện công khai và báo cáo đúng biên nhận. Mô hình không bịa thành công.

## Bước 3 – ảnh và sản phẩm
- Lấy schema callback ảnh thật của Zalo Bot được làm mờ dữ liệu và token; kiểm tra cách nhận ảnh/group mention. Gom đúng model/màu/cụm ảnh, hạn chế loại file/bytes, chống SSRF khi tải URL, giới hạn số ảnh.
- Chỉ gọi Vision nếu màu/model chưa rõ. Không mặc định chọn album đầu tiên khi còn phân biệt được màu. Mỗi ảnh cần map đúng model và màu; bảo toàn ảnh đại diện. Stage, xác minh ảnh, swap album tham chiếu, sau đó mới dọn ảnh thực tế cũ. Không xóa ảnh cũ trước khi ảnh mới được lưu đúng.
- Sản phẩm mới: tra cứu nguồn chính hãng/web có trích dẫn, thông số chưa chắc chắn phải xử lý riêng. Giá bán lấy từ nhóm nội bộ/người bán. Chỉ sử dụng ảnh có quyền sử dụng. Quyền tạo sản phẩm thông qua API.
- Agent không trực tiếp truy cập MongoDB hoặc Cloudinary secret. Giữ flags write false cho đến khi có xác thực, validation, idempotency, backup/restore, test staging và hậu kiểm.

## Kiểm thử
- Kiểm thử độc lập API Node/Express và mock ANT. Test người không quyền, phiên bản thiếu, model nhầm, price PATCH/FULL, backup fail, stale preview, idempotency, apply timeout, album sai, ảnh trùng, URL hết hạn, rollback.
- Chỉ đưa lên production sau khi kiểm thử trên staging và cấu hình credential có phạm vi đúng. Không thay đổi URL webhook Zalo trong bước nối website.
