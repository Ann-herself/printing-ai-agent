import os
from pathlib import Path
from urllib.parse import quote_plus
from zoneinfo import ZoneInfo
from dotenv import load_dotenv

load_dotenv(override=False)

JORDAN_TZ = ZoneInfo("Asia/Amman")


def env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}




def database_url_from_env() -> str:
    direct = os.getenv("DATABASE_URL", "").strip()
    if direct:
        return direct
    host = os.getenv("POSTGRES_HOST", "127.0.0.1").strip()
    port = os.getenv("POSTGRES_PORT", "5432").strip()
    database = os.getenv("POSTGRES_DB", "printing_agent").strip()
    user = os.getenv("POSTGRES_USER", "printing_agent").strip()
    password = os.getenv("POSTGRES_PASSWORD", "change_me").strip()
    return f"postgresql://{quote_plus(user)}:{quote_plus(password)}@{host}:{port}/{quote_plus(database)}"

def normalize_phone(phone: str | None) -> str:
    if not phone:
        return ""
    digits = "".join(ch for ch in str(phone) if ch.isdigit())
    if digits.startswith("00"):
        digits = digits[2:]
    if digits.startswith("0") and len(digits) == 10:
        digits = "962" + digits[1:]
    return digits


class Settings:
    app_name = os.getenv("APP_NAME", "Printing AI Agent")
    app_env = os.getenv("APP_ENV", "development").lower().strip()
    port = int(os.getenv("PORT", "8000"))

    whatsapp_verify_token = os.getenv("WHATSAPP_VERIFY_TOKEN", "").strip()
    whatsapp_access_token = os.getenv("WHATSAPP_ACCESS_TOKEN", "").strip()
    whatsapp_phone_number_id = os.getenv("WHATSAPP_PHONE_NUMBER_ID", "").strip()
    meta_app_secret = os.getenv("META_APP_SECRET", "").strip()
    meta_graph_version = os.getenv("META_GRAPH_VERSION", "v26.0").strip()
    require_meta_signature = env_bool(
        "REQUIRE_META_SIGNATURE",
        default=(app_env == "production"),
    )

    # Text/vision AI provider. Keep provider selection in configuration so the
    # business logic does not need to change when switching vendors.
    ai_provider = os.getenv("AI_PROVIDER", "anthropic").strip().lower()

    anthropic_api_key = os.getenv("ANTHROPIC_API_KEY", "").strip()
    anthropic_model = os.getenv("ANTHROPIC_MODEL", "claude-sonnet-5").strip()
    claude_max_tokens = int(os.getenv("CLAUDE_MAX_TOKENS", "8192"))

    # OpenAI can be used for the main text/vision model and is also used for
    # WhatsApp voice-note transcription.
    openai_api_key = os.getenv("OPENAI_API_KEY", "").strip()
    openai_chat_model = os.getenv("OPENAI_CHAT_MODEL", "gpt-5.6-terra").strip()
    openai_reasoning_effort = os.getenv("OPENAI_REASONING_EFFORT", "low").strip().lower()
    openai_transcribe_model = os.getenv("OPENAI_TRANSCRIBE_MODEL", "gpt-transcribe").strip()
    voice_transcription_provider = os.getenv("VOICE_TRANSCRIPTION_PROVIDER", "auto").strip().lower()
    local_whisper_enabled = env_bool("LOCAL_WHISPER_ENABLED", default=True)
    local_whisper_model = os.getenv("LOCAL_WHISPER_MODEL", "small").strip()
    local_whisper_device = os.getenv("LOCAL_WHISPER_DEVICE", "cpu").strip().lower()
    local_whisper_compute_type = os.getenv("LOCAL_WHISPER_COMPUTE_TYPE", "int8").strip()
    local_whisper_cpu_threads = int(os.getenv("LOCAL_WHISPER_CPU_THREADS", "2"))
    local_whisper_download_root = os.getenv("LOCAL_WHISPER_DOWNLOAD_ROOT", "").strip() or None

    # Legacy number variables remain accepted for existing deployments.
    admin_1_number = normalize_phone(os.getenv("ADMIN_1_NUMBER") or os.getenv("ANN_ADMIN_NUMBER"))
    admin_2_number = normalize_phone(os.getenv("ADMIN_2_NUMBER") or os.getenv("LAITH_ADMIN_NUMBER"))
    admin_1_name = os.getenv("ADMIN_1_NAME", "Admin 1").strip() or "Admin 1"
    admin_2_name = os.getenv("ADMIN_2_NAME", "Admin 2").strip() or "Admin 2"

    admin_dashboard_username = os.getenv("ADMIN_DASHBOARD_USERNAME", "admin").strip()
    admin_dashboard_password = os.getenv("ADMIN_DASHBOARD_PASSWORD", "").strip()

    database_url = database_url_from_env()
    storage_dir = Path(os.getenv("STORAGE_DIR", "storage/media")).resolve()
    bootstrap_legacy_snapshot = env_bool("BOOTSTRAP_LEGACY_SNAPSHOT", default=False)
    bootstrap_master_data = env_bool("BOOTSTRAP_MASTER_DATA", default=False)

    # Optional template fallback for admin reminders/messages that fall outside
    # WhatsApp's customer-service conversation window.
    whatsapp_reminder_template_name = os.getenv("WHATSAPP_REMINDER_TEMPLATE_NAME", "").strip()
    whatsapp_template_language = os.getenv("WHATSAPP_TEMPLATE_LANGUAGE", "ar").strip()

    max_media_bytes = int(os.getenv("MAX_MEDIA_BYTES", "20971520"))
    max_document_pages = int(os.getenv("MAX_DOCUMENT_PAGES", "200"))
    max_webhook_bytes = int(os.getenv("MAX_WEBHOOK_BYTES", "1048576"))

    max_knowledge_chars = int(os.getenv("MAX_KNOWLEDGE_CHARS", "30000"))
    max_document_chars = int(os.getenv("MAX_DOCUMENT_CHARS", "120000"))
    max_admin_context_messages = int(os.getenv("MAX_ADMIN_CONTEXT_MESSAGES", "20"))
    max_customer_context_messages = int(os.getenv("MAX_CUSTOMER_CONTEXT_MESSAGES", "24"))


settings = Settings()
settings.storage_dir.mkdir(parents=True, exist_ok=True)


def admin_numbers() -> set[str]:
    numbers = [settings.admin_1_number, settings.admin_2_number]
    return {
        normalized
        for number in numbers
        if number
        for normalized in [normalize_phone(number)]
        if normalized
    }


def is_admin(phone: str | None) -> bool:
    return normalize_phone(phone) in admin_numbers()


def get_admin_name(phone: str | None) -> str:
    normalized = normalize_phone(phone)
    if normalized and normalized == settings.admin_1_number:
        return settings.admin_1_name
    if normalized and normalized == settings.admin_2_number:
        return settings.admin_2_name
    return "Admin"


def get_admin_phone(name: str | None) -> str | None:
    if not name:
        return None
    normalized = name.strip().casefold()
    if normalized in {settings.admin_1_name.casefold(), "admin 1", "first admin"}:
        return settings.admin_1_number or None
    if normalized in {settings.admin_2_name.casefold(), "admin 2", "second admin"}:
        return settings.admin_2_number or None
    return None
