"""Only allowlisted, validated, side-effect-free tools. No arbitrary URLs or writes."""

from app.modules.catalog.schema import CATALOG_TOOLS, RESEARCH


def available(cfg):
    result = [RESEARCH] if cfg.search_enabled else []
    if cfg.catalog_mode == "mock":
        result += CATALOG_TOOLS
    return result


def validate(name, args, cfg):
    defs = {t["function"]["name"]:t["function"]["parameters"]["properties"] for t in available(cfg)}
    if not isinstance(args, dict) or name not in defs:
        raise ValueError("unknown tool")
    fields = defs[name]
    if set(args) != set(fields):
        raise ValueError("wrong arguments")
    for key, prop in fields.items():
        value = args[key]
        if prop["type"] == "integer":
            if type(value) is not int or not prop["minimum"] <= value <= prop["maximum"]:
                raise ValueError("invalid number")
        elif not isinstance(value, str) or not value.strip() or len(value)>(350 if key=="query" else 120) or any(ord(x)<32 for x in value):
            raise ValueError("invalid text")
    return args


def catalog_preview(name, a):
    """Single fixture from the Postman test, never a real price or write."""
    result = {"mode":"mock","committed":False}
    if (a["model"].strip().casefold(),a["ram_gb"],a["storage_gb"]) != ("redmi k90",12,256):
        return {**result,"success":False,"error":"Không tìm thấy phiên bản trong dữ liệu giả lập"}
    result.update(success=True,model="Redmi K90",ram_gb=12,storage_gb=256)
    if name == "get_product_price":
        return {**result,"price_vnd":8990000}
    return {**result,"old_price_vnd":8990000,"new_price_vnd":a["new_price_vnd"]}
