from __future__ import annotations

from pathlib import Path
from typing import Any

import database as db
from config import normalize_phone
from whatsapp_service import whatsapp


def split_text(text: str, max_chars: int = 3500) -> list[str]:
    text = (text or "").strip()
    if not text:
        return []
    if len(text) <= max_chars:
        return [text]
    chunks: list[str] = []
    remaining = text
    while remaining:
        if len(remaining) <= max_chars:
            chunks.append(remaining)
            break
        cut = remaining.rfind("\n", 0, max_chars)
        if cut < max_chars // 2:
            cut = remaining.rfind(" ", 0, max_chars)
        if cut <= 0:
            cut = max_chars
        chunk = remaining[:cut].strip()
        if chunk:
            chunks.append(chunk)
        remaining = remaining[cut:].strip()
    return chunks


def send_text(
    to: str,
    text: str,
    *,
    sender_role: str = "bot",
    allow_template_fallback: bool = False,
    metadata: dict | None = None,
) -> dict[str, Any]:
    phone = normalize_phone(to)
    chunks = split_text(text)
    if not chunks:
        return {"ok": False, "error": "Empty message", "results": []}

    results = []
    all_ok = True
    for chunk in chunks:
        local_id = db.save_message(
            phone=phone,
            sender_role=sender_role,
            direction="outgoing",
            content=chunk,
            message_type="text",
            status="sending",
            metadata=metadata,
        )
        result = (
            whatsapp.send_text_with_template_fallback(phone, chunk)
            if allow_template_fallback
            else whatsapp.send_text(phone, chunk)
        )
        results.append(result)
        db.complete_outgoing(local_id, result)
        if not result.get("ok"):
            all_ok = False
            db.log_system_event(
                "outgoing_send_failed", "Text delivery not confirmed", {"local_message_id": local_id}, severity="error"
            )
            break  # Never send later chunks after an earlier chunk failed.
    return {
        "ok": all_ok,
        "error": next((r.get("error") for r in results if not r.get("ok")), None),
        "results": results,
    }


def send_media(
    to: str,
    media: dict[str, Any],
    *,
    caption: str | None = None,
    sender_role: str = "bot",
) -> dict[str, Any]:
    phone = normalize_phone(to)
    file_path = media.get("file_path")
    if not file_path or not Path(file_path).exists():
        return {"ok": False, "error": "Stored media file is unavailable"}
    local_id = db.save_message(
        phone=phone,
        sender_role=sender_role,
        direction="outgoing",
        content=caption or f"[{media.get('message_type') or 'media'}] {media.get('original_filename') or ''}",
        message_type=media.get("message_type") or "document",
        status="sending",
        media_id=media.get("id"),
    )
    result = whatsapp.send_file(
        phone,
        file_path,
        mime_type=media.get("mime_type"),
        caption=caption,
        filename=media.get("original_filename") or Path(file_path).name,
        existing_media_id=media.get("whatsapp_media_id"),
    )
    db.complete_outgoing(local_id, result)
    if result.get("ok"):
        uploaded_media_id = result.get("uploaded_media_id")
        if uploaded_media_id and uploaded_media_id != media.get("whatsapp_media_id"):
            db.update_media(media["id"], whatsapp_media_id=uploaded_media_id)
    return result
