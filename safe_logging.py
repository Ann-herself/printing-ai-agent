import re
from config import settings


def redact(value):
    if value is None:
        return None
    text = str(value)
    for name in (
        "whatsapp_access_token",
        "whatsapp_verify_token",
        "meta_app_secret",
        "anthropic_api_key",
        "openai_api_key",
        "admin_dashboard_password",
    ):
        secret = getattr(settings, name, "")
        if secret:
            text = text.replace(secret, "[REDACTED]")
    text = re.sub(r"(?i)(bearer\s+)[^\s,;]+", r"\1[REDACTED]", text)
    text = re.sub(r"(?i)(access_token|api_key|token)=([^&\s]+)", r"\1=[REDACTED]", text)
    return text
