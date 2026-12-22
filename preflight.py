"""Production configuration/dependency validation. Never prints secret values."""

from __future__ import annotations

import shutil

import database as db
from config import admin_numbers, settings


def configuration_errors() -> list[str]:
    required = {
        "DATABASE_URL": settings.database_url,
        "WHATSAPP_VERIFY_TOKEN": settings.whatsapp_verify_token,
        "WHATSAPP_ACCESS_TOKEN": settings.whatsapp_access_token,
        "WHATSAPP_PHONE_NUMBER_ID": settings.whatsapp_phone_number_id,
        "META_APP_SECRET": settings.meta_app_secret,
        "ADMIN_DASHBOARD_PASSWORD": settings.admin_dashboard_password,
    }
    if settings.ai_provider == "anthropic":
        required["ANTHROPIC_API_KEY"] = settings.anthropic_api_key
    elif settings.ai_provider == "openai":
        required["OPENAI_API_KEY"] = settings.openai_api_key
    else:
        required["AI_PROVIDER (anthropic/openai)"] = ""

    # OpenAI is optional for voice only when the local Whisper fallback is enabled.
    if not settings.openai_api_key and not settings.local_whisper_enabled:
        required["OPENAI_API_KEY or LOCAL_WHISPER_ENABLED=true"] = ""

    errors = [
        name
        for name, value in required.items()
        if not value or any(marker in str(value).lower() for marker in ("replace_me", "change_me", "xxxxxxxx"))
    ]
    if not settings.database_url.lower().startswith(("postgresql://", "postgres://")):
        errors.append("DATABASE_URL must use PostgreSQL")
    if not settings.whatsapp_phone_number_id.isascii() or not settings.whatsapp_phone_number_id.isdigit():
        errors.append("WHATSAPP_PHONE_NUMBER_ID must be numeric")
    if len(admin_numbers()) != 2 or any(
        not n.isascii() or not n.isdigit() or not 10 <= len(n) <= 15 for n in admin_numbers()
    ):
        errors.append("Configure two distinct valid admin numbers")
    if len(settings.admin_dashboard_password) < 16:
        errors.append("ADMIN_DASHBOARD_PASSWORD must have at least 16 characters")
    if settings.app_env == "production" and not settings.require_meta_signature:
        errors.append("REQUIRE_META_SIGNATURE must be true for production")
    if settings.voice_transcription_provider not in {"auto", "openai", "local"}:
        errors.append("VOICE_TRANSCRIPTION_PROVIDER must be auto, openai, or local")
    if any(
        v <= 0
        for v in (
            settings.max_media_bytes,
            settings.max_document_pages,
            settings.max_document_chars,
            settings.max_knowledge_chars,
            settings.local_whisper_cpu_threads,
        )
    ):
        errors.append("Content/voice limits must be positive")
    return errors


def main() -> int:
    errors = configuration_errors()
    errors.extend(
        f"Install executable: {name}"
        for name in ("ffmpeg", "pdftoppm", "tesseract")
        if not shutil.which(name)
    )
    if errors:
        print("PREFLIGHT FAILED")
        for error in errors:
            print(f"- {error}")
        return 1

    try:
        db.init_db()
        conn = db.get_connection()
        try:
            row = conn.execute("SELECT 1 AS ok").fetchone()
            if not row or int(row.get("ok", 0)) != 1:
                raise RuntimeError("PostgreSQL health probe returned an unexpected result")
        finally:
            conn.close()
    except Exception as exc:
        print(f"PREFLIGHT FAILED: PostgreSQL unavailable ({type(exc).__name__})")
        return 1

    settings.storage_dir.mkdir(parents=True, exist_ok=True)
    probe = settings.storage_dir / ".write_test"
    probe.write_text("ok", encoding="utf-8")
    probe.unlink(missing_ok=True)
    print("PREFLIGHT PASSED (PostgreSQL + local dependencies; external API delivery not tested)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
