"""JSON schemas for allowlisted catalog and legacy research tools."""

def schema(name, description, fields):
    return {"type":"function","function":{"name":name,"description":description,
            "parameters":{"type":"object","properties":fields,"required":list(fields),
                          "additionalProperties":False}}}

MODEL = {"type":"string","description":"Tên thương mại đầy đủ, phân biệt Pro/Pro Max/Ultra và vùng"}
RAM = {"type":"integer","minimum":1,"maximum":128}
ROM = {"type":"integer","minimum":1,"maximum":4096}

CATALOG_TOOLS = [
    schema("get_product_price","Đọc giá cửa hàng theo đúng model và cấu hình; ở bản thử nghiệm chỉ fixture.",{
        "model":MODEL,"ram_gb":RAM,"storage_gb":ROM}),
    schema("preview_price_update","Giả lập thay đổi giá, tuyệt đối không ghi website; cần đủ model, RAM, ROM và giá mới.",{
        "model":MODEL,"ram_gb":RAM,"storage_gb":ROM,
        "new_price_vnd":{"type":"integer","minimum":1,"maximum":1000000000}})
]
RESEARCH = schema("research_product","Tìm thông tin điện thoại hoặc thông số mới trên nguồn Internet công khai. Không dùng để lấy giá bán nội bộ, không đưa dữ liệu cá nhân hay bí mật vào truy vấn.",{
        "query":{"type":"string","description":"Truy vấn ngắn, chỉ tên máy, thị trường và câu hỏi công khai"}})
