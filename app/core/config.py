from dataclasses import dataclass, field
import os

from app.integrations.image_hosts import parse_image_hosts


def required(name):
    value = os.getenv(name, "").strip()
    if not value:
        raise ValueError("Missing " + name)
    return value


def number(name, default, low, high):
    value = int(os.getenv(name, str(default)))
    if not low <= value <= high:
        raise ValueError("Invalid " + name)
    return value


@dataclass(frozen=True)
class Settings:
    admin: str
    group: str
    bot: str
    secret: str = field(repr=False)
    database: str = field(repr=False)
    api_key: str = field(repr=False)
    model: str
    timeout: int
    max_tokens: int
    history_chars: int
    history_turns: int
    attempts: int
    daily_calls: int
    retention_days: int
    max_pending: int
    reasoning: str = "low"
    advanced_model: str = "google/gemini-3.8-flash"
    advanced_reasoning: str = "high"
    advanced_tokens: int = 4096
    max_job_calls: int = 6
    search_enabled: bool = True
    vision_enabled: bool = True
    image_hosts: tuple[str, ...] = ()
    image_max_mb: int = 6
    catalog_mode: str = "disabled"
    search_results: int = 5
    search_total: int = 10
    vision_max_images: int = 20
    vision_group_wait: int = 5
    gwai_api_key: str = field(default="", repr=False)
    gwai_base_url: str = "https://1gw.gwai.cloud"
    gwai_timeout: int = 90
    gwai_failure_threshold: int = 3
    gwai_max_tokens: int = 4096
    # Shared by every task level, capability probe, and follow-up completion.
    gwai_model: str = "gemini-4-hydrogen"
    gwai_web_search_tool: str = "web_search_20250305"
    gwai_web_search_max_uses: int = 1
    tavily_api_key: str = field(default="", repr=False)
    tavily_timeout: int = 20
    tavily_search_depth: str = "basic"
    tavily_max_searches: int = 3
    tavily_max_extracts: int = 2
    tavily_content_chars: int = 1500
    tavily_extract_chars: int = 5000
    search_progress: bool = True

    @classmethod
    def load(cls):
        # Accept the legacy setting during upgrades; GWAI is always preferred.
        if os.getenv("ANT_AI_PROVIDER", "gwai").strip().lower() not in ("gwai", "openrouter"):
            raise ValueError("ANT_AI_PROVIDER must be gwai")
        if os.getenv("GWAI_BASE_URL", "https://1gw.gwai.cloud").rstrip("/") != "https://1gw.gwai.cloud":
            raise ValueError("GWAI_BASE_URL must be the configured gateway")
        for flag in ("ANT_WEBSITE_WRITE_ENABLED", "ANT_PRICE_SYNC_APPLY_ENABLED",
                     "ANT_IMAGE_SYNC_APPLY_ENABLED", "ANT_PRODUCT_CREATE_ENABLED"):
            if os.getenv(flag, "false").lower() != "false":
                raise ValueError(flag + " is not implemented in this release")
        admin, group = required("ADMIN_ID"), required("GROUP_ID")
        bot = required("BOT_NAME").removeprefix("@").strip()
        if not bot or admin == group:
            raise ValueError("Invalid Zalo config")
        required("ZALO_BOT_TOKEN")
        database = os.getenv("DATABASE_URL", "").strip() or required("POSTGRES_URI")
        if not database.startswith(("postgresql://", "postgres://")):
            raise ValueError("Invalid PostgreSQL config")
        def boolean(name, default):
            value = os.getenv(name, default).strip().lower()
            if value not in ("true", "false"):
                raise ValueError("Invalid " + name)
            return value == "true"

        model = os.getenv("OPENROUTER_MODEL", "").strip() or os.getenv("OPENROUTER_CHAT_MODEL", "").strip() or "google/gemini-3.5-flash-lite"
        advanced = os.getenv("OPENROUTER_ADVANCED_MODEL", "google/gemini-3.8-flash").strip()
        effort = os.getenv("OPENROUTER_REASONING_EFFORT", "low").strip()
        advanced_effort = os.getenv("OPENROUTER_ADVANCED_REASONING_EFFORT", "high").strip()
        mode = os.getenv("ANT_CATALOG_MODE", "disabled").strip()
        if mode not in ("disabled", "mock"):
            raise ValueError("Invalid ANT_CATALOG_MODE")
        hosts = parse_image_hosts(os.getenv("ANT_ALLOWED_IMAGE_HOSTS", ""))
        depth = os.getenv("TAVILY_SEARCH_DEPTH", "basic").strip()
        if depth not in ("basic", "advanced"):
            raise ValueError("Invalid TAVILY_SEARCH_DEPTH")
        results = number("ANT_SEARCH_MAX_RESULTS", 5, 1, 10)
        total = number("ANT_SEARCH_MAX_TOTAL_RESULTS", 10, results, 10)
        return cls(admin, group, bot, required("ZALO_WEBHOOK_SECRET"), database,
                   os.getenv("OPENROUTER_API_KEY", "").strip(), model,
                   number("OPENROUTER_TIMEOUT_SECONDS", 60, 5, 120),
                   number("OPENROUTER_MAX_TOKENS", 1800, 128, 8192),
                   number("ANT_HISTORY_CHARS", 12000, 1000, 50000),
                   number("ANT_HISTORY_TURNS", 10, 1, 30),
                   number("ANT_MAX_AI_ATTEMPTS", 3, 1, 5),
                   number("ANT_DAILY_AI_CALLS", 100, 1, 10000),
                   number("ANT_HISTORY_DAYS", 7, 1, 30),
                   number("ANT_MAX_PENDING", 30, 1, 200),
                   effort, advanced, advanced_effort,
                   number("OPENROUTER_ADVANCED_MAX_TOKENS", 4096, 512, 8192),
                   number("ANT_MAX_JOB_AI_CALLS", 6, 2, 10),
                   boolean("ANT_WEB_SEARCH_ENABLED", "true"), boolean("ANT_VISION_ENABLED", "true"),
                   hosts, number("ANT_IMAGE_MAX_MB", 6, 1, 10), mode, results, total,
                   number("ANT_VISION_MAX_IMAGES", 20, 1, 50),
                   number("ANT_VISION_GROUP_WAIT_SECONDS", 5, 1, 30),
                   os.getenv("GWAI_API_KEY", "").strip(), "https://1gw.gwai.cloud",
                   number("GWAI_TIMEOUT_SECONDS", 90, 5, 120),
                   number("GWAI_FAILURE_THRESHOLD", 3, 1, 10),
                   number("GWAI_MAX_TOKENS", 4096, 128, 8192),
                   gwai_model=os.getenv("GWAI_MODEL", "").strip() or "gemini-4-hydrogen",
                   gwai_web_search_tool=os.getenv("GWAI_WEB_SEARCH_TOOL", "").strip() or "web_search_20250305",
                   gwai_web_search_max_uses=number("GWAI_WEB_SEARCH_MAX_USES", 1, 1, 3),
                   tavily_api_key=os.getenv("TAVILY_API_KEY", "").strip(),
                   tavily_timeout=number("TAVILY_TIMEOUT_SECONDS", 20, 5, 60),
                   tavily_search_depth=depth,
                   tavily_max_searches=number("TAVILY_MAX_SEARCHES", 3, 1, 5),
                   tavily_max_extracts=number("TAVILY_MAX_EXTRACTS", 2, 0, 3),
                   tavily_content_chars=number("TAVILY_CONTENT_CHARS", 1500, 300, 3000),
                   tavily_extract_chars=number("TAVILY_EXTRACT_CHARS", 5000, 500, 8000),
                   search_progress=boolean("ANT_SEARCH_PROGRESS_ENABLED", "true"))
