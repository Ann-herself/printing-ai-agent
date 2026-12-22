from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import PlainTextResponse

import database as db
from admin_agent import handle_admin_text
from admin_dashboard import router as admin_router
from ai_service import ai
from config import admin_numbers, get_admin_name, is_admin, normalize_phone, settings
from conversation_lock import conversation_lock
from media_service import (
    DocumentExtractionError,
    download_and_store_whatsapp_media,
    extract_document_text,
    parse_whatsapp_media_message,
    transcribe_audio,
)
from messaging_service import send_media, send_text
from whatsapp_service import whatsapp


def verify_meta_signature(raw_body: bytes, signature_header: str | None) -> bool:
    if not settings.meta_app_secret:
        return not settings.require_meta_signature
    if not signature_header:
        return False
    expected = (
        "sha256="
        + hmac.new(
            settings.meta_app_secret.encode("utf-8"),
            raw_body,
            hashlib.sha256,
        ).hexdigest()
    )
    return hmac.compare_digest(expected, signature_header)


def notify_admins_about_question(
    question_id: int,
    customer_phone: str,
    customer_message: str,
    admin_question: str,
) -> None:
    ending = customer_phone[-4:] if customer_phone else "????"
    notification = (
        "استفسار يحتاج تدخل الإدارة\n\n"
        f"طلب #{question_id}\n"
        f"العميل: ****{ending}\n\n"
        f"رسالة العميل:\n{customer_message}\n\n"
        f"المعلومة المطلوبة:\n{admin_question}\n\n"
        f"للرد مباشرة اكتب:\n#{question_id} جوابك هنا\n\n"
        "أو احكيلي بشكل طبيعي مثل: رد عليه بطريقة ألطف واحكيله ..."
    )
    for admin_phone in admin_numbers():
        if not db.get_admin_session(admin_phone):
            db.set_admin_session(
                admin_phone, active_customer_phone=customer_phone, last_pending_question_id=question_id
            )
        send_text(
            admin_phone,
            notification,
            sender_role="bot",
            allow_template_fallback=True,
            metadata={"question_id": question_id},
        )


def _process_media_record(message: dict[str, Any], sender: str, sender_role: str) -> tuple[dict[str, Any] | None, str]:
    parsed = parse_whatsapp_media_message(message)
    if not parsed or not parsed.get("whatsapp_media_id"):
        return None, ""

    download = download_and_store_whatsapp_media(
        parsed["whatsapp_media_id"],
        original_filename=parsed.get("filename"),
        message_type=parsed.get("message_type"),
    )
    if not download.get("ok"):
        db.log_system_event(
            "media_download_failed",
            message=download.get("error"),
            details={"sender": sender, "media_id": parsed.get("whatsapp_media_id")},
            severity="error",
        )
        return None, ""

    message_type = parsed.get("message_type") or "document"
    description = ""
    extracted_text = ""
    tags = ""
    product_name = None
    transcription_provider = None

    if message_type == "image":
        try:
            vision = ai.describe_image(download["file_path"], parsed.get("caption"))
            description = vision.get("description") or ""
            raw_tags = vision.get("tags") or []
            tags = ", ".join(str(tag) for tag in raw_tags) if isinstance(raw_tags, list) else str(raw_tags)
            product_name = vision.get("product_name")
        except Exception as exc:
            description = ""
            db.log_system_event(
                "image_analysis_failed",
                message=str(exc),
                details={"sender": sender},
                severity="warning",
            )

    elif message_type == "document":
        try:
            extracted_text = extract_document_text(
                download["file_path"], mime_type=download.get("mime_type"), original_filename=parsed.get("filename")
            )
        except DocumentExtractionError as exc:
            description = "تعذر استخراج محتوى الملف؛ أرسل نسخة مقروءة أو قسّم الملف الكبير."
            db.log_system_event("document_extraction_failed", str(exc), {"sender": sender}, severity="warning")

    elif message_type == "audio":
        transcript = transcribe_audio(download["file_path"])
        if transcript.get("ok"):
            extracted_text = transcript.get("text") or ""
            transcription_provider = transcript.get("provider")
        else:
            db.log_system_event(
                "audio_transcription_failed",
                message=transcript.get("error"),
                details={"sender": sender},
                severity="warning",
            )

    media_id = db.save_media(
        whatsapp_media_id=parsed.get("whatsapp_media_id"),
        source_message_id=message.get("id"),
        owner_phone=sender,
        file_path=download.get("file_path"),
        original_filename=parsed.get("filename"),
        mime_type=download.get("mime_type"),
        file_size=download.get("file_size"),
        message_type=message_type,
        caption=parsed.get("caption"),
        description=description,
        extracted_text=extracted_text,
        tags=tags,
        product_name=product_name,
        created_by=get_admin_name(sender) if sender_role == "admin" else "customer",
        status="pending" if sender_role == "admin" else "customer_upload",
    )
    media = db.get_media(media_id)

    content_parts = []
    if parsed.get("caption"):
        content_parts.append(parsed["caption"])
    if message_type == "audio" and extracted_text:
        content_parts.append(f"العميل أرسل تسجيلًا صوتيًا. تفريغ التسجيل: {extracted_text}")
    elif message_type == "image" and description:
        content_parts.append(f"[Image description] {description}")
    elif message_type == "document" and extracted_text:
        content_parts.append(f"[Document text] {extracted_text[:12000]}")
    else:
        content_parts.append(f"[{message_type}] {parsed.get('filename') or ''}".strip())
    content = "\n".join(part for part in content_parts if part).strip()

    db.update_incoming_message(
        message.get("id"),
        content=content,
        media_id=media_id,
        message_type=message_type,
        metadata={
            "caption": parsed.get("caption"),
            "filename": parsed.get("filename"),
            "mime_type": download.get("mime_type"),
            "transcription_provider": transcription_provider,
        },
    )
    return media, content


def _handle_admin_message(message: dict[str, Any], sender: str, message_type: str, initial_content: str) -> None:
    quoted_id = (message.get("context") or {}).get("id")
    if quoted_id:
        quoted = db.get_message_by_whatsapp_id(quoted_id)
        if quoted and quoted.get("phone") == sender:
            question_id = json.loads(quoted.get("metadata_json") or "{}").get("question_id")
            question = db.get_pending_question(question_id) if question_id else None
            if question:
                db.set_admin_session(
                    sender, active_customer_phone=question["customer_phone"], last_pending_question_id=question_id
                )
                initial_content = f"بخصوص الاستفسار #{question_id}: {initial_content}"
    if message_type == "text":
        reply = handle_admin_text(sender, initial_content)
        send_text(sender, reply, sender_role="bot")
        return

    if message_type in {"image", "document", "audio", "video"}:
        media, content = _process_media_record(message, sender, "admin")
        if not media:
            send_text(sender, "وصلتني الوسائط بس صار خطأ بتنزيلها. جرّب ابعتها مرة ثانية.", sender_role="bot")
            return
        db.set_admin_session(sender, last_media_id=media["id"])

        caption = (media.get("caption") or "").strip()
        if message_type == "audio":
            transcript = (media.get("extracted_text") or "").strip()
            if not transcript:
                send_text(
                    sender,
                    "وصل التسجيل وحفظته، لكن تعذر تفريغه حاليًا. ابعت الأمر كتابة أو جرّب تسجيلًا أوضح.",
                    sender_role="bot",
                )
                return
            reply = handle_admin_text(sender, transcript)
            send_text(sender, reply, sender_role="bot")
            return

        if caption:
            reply = handle_admin_text(sender, caption)
            send_text(sender, reply, sender_role="bot")
            return

        kind = "الصورة" if message_type == "image" else "الملف"
        send_text(
            sender,
            f"وصلت {kind} وحفظتها مؤقتًا.\nاحكيلي طبيعي شو بدك أعمل فيها، مثل: «اعتمدها للردود»، «لخصها»، أو «ابعتها للعميل».\nMedia #{media['id']}",
            sender_role="bot",
        )
        return

    send_text(sender, "وصلت الرسالة، بس هالنوع لسه مش مدعوم كأمر إداري.", sender_role="bot")


def _customer_input_from_message(
    message: dict[str, Any], sender: str, message_type: str, initial_content: str
) -> tuple[str, dict[str, Any] | None]:
    if message_type == "text":
        return initial_content, None
    if message_type in {"image", "document", "audio", "video"}:
        media, content = _process_media_record(message, sender, "customer")
        if not media:
            return "", None
        if message_type == "audio" and not (media.get("extracted_text") or "").strip():
            return "", media
        return content, media
    return "", None


def _handle_customer_message(message: dict[str, Any], sender: str, message_type: str, initial_content: str) -> None:
    db.touch_customer(sender)
    db.touch_conversation(sender, increment_unread=True)
    conversation = db.get_conversation(sender)

    customer_text, incoming_media = _customer_input_from_message(message, sender, message_type, initial_content)

    if conversation and not conversation.get("ai_enabled"):
        db.set_conversation_status(sender, "human")
        return

    if message_type == "audio" and not customer_text:
        send_text(
            sender, "وصلني التسجيل، بس ما قدرت أحوله لنص حاليًا. ابعتلي نفس الطلب كتابة إذا بتقدر.", sender_role="bot"
        )
        return

    if not customer_text:
        if message_type in {"image", "document", "video"}:
            send_text(sender, "وصلني الملف. احكيلي شو حابب تعمل فيه أو شو المطلوب بالطباعة.", sender_role="bot")
        return

    try:
        decision = ai.customer_decision(sender, customer_text)
        reply_intent = decision.get("reply_intent") or "كيف بقدر أساعدك؟"
        try:
            customer_reply = ai.naturalize_customer_reply(sender, reply_intent, customer_text)
        except Exception:
            # Never send raw internal/meta instructions if wording fails.
            customer_reply = ai.ensure_customer_facing(reply_intent, customer_text)
    except Exception as exc:
        db.log_system_event(
            "customer_ai_failed",
            message=str(exc),
            details={"customer": sender},
            severity="error",
        )
        # A technical/model error must never create a fake business escalation.
        # Pending admin questions are created only from a validated Claude decision
        # that found a genuinely missing price or an explicit active admin rule.
        decision = {
            "action": "reply",
            "send_media_id": None,
        }
        customer_reply = (
            "تمام، احكيلي شو بدك تطبع وبمشي معك خطوة خطوة."
        )

    if decision.get("action") == "escalate":
        question = decision.get("admin_question") or "العميل يحتاج معلومة غير متوفرة بالنظام."
        context = "\n".join(
            f"{m.get('sender_role')}: {m.get('content') or ''}" for m in db.get_recent_messages(sender, 12)
        )
        question_id = db.create_pending_question(
            customer_phone=sender,
            question=question,
            customer_message=customer_text,
            context=context,
        )
        db.set_conversation_status(sender, "needs_admin")
        notify_admins_about_question(question_id, sender, customer_text, question)
    else:
        db.set_conversation_status(sender, "needs_admin" if db.pending_for_customer(sender) else "active")

    # Last line of defense against prompt/rule leakage to customers.
    customer_reply = ai.ensure_customer_facing(customer_reply, customer_text)
    send_text(sender, customer_reply, sender_role="bot")

    media_id = decision.get("send_media_id")
    if media_id:
        try:
            media = db.get_media(int(media_id))
        except (TypeError, ValueError):
            media = None
        if media and media.get("status") == "adopted" and media.get("allow_customer_send"):
            send_media(sender, media, sender_role="bot")


def process_single_message(message: dict[str, Any]) -> None:
    sender = normalize_phone(message.get("from") or "")
    if not sender or not message.get("id"):
        return
    whatsapp_message_id = message.get("id") or ""
    message_type = message.get("type") or "unknown"
    admin_mode = is_admin(sender)

    if message_type in {"button", "interactive"}:
        payload = message.get(message_type) or {}
        selection = payload.get("button_reply") or payload.get("list_reply") or payload
        body = selection.get("title") or selection.get("text") or selection.get("id") or ""
        message = {**message, "type": "text", "text": {"body": body}}
        message_type = "text"
    if message_type == "text":
        initial_content = ((message.get("text") or {}).get("body") or "").strip()
    else:
        initial_content = f"[{message_type} message]"

    inserted = db.claim_incoming_message(
        whatsapp_message_id=whatsapp_message_id,
        phone=sender,
        sender_role="admin" if admin_mode else "customer",
        content=initial_content,
        message_type=message_type,
        metadata={"raw_type": message_type},
    )
    if not inserted:
        existing = db.get_message_by_whatsapp_id(whatsapp_message_id)
        if existing and existing.get("status") in {"failed", "interrupted", "processing"}:
            raise RuntimeError("Previously interrupted message requires Inbox review")
        return
    db.update_message_status(whatsapp_message_id, "processing")

    try:
        whatsapp.mark_read(whatsapp_message_id)
    except Exception:
        pass

    try:
        if admin_mode:
            _handle_admin_message(message, sender, message_type, initial_content)
        else:
            with conversation_lock(sender):
                _handle_customer_message(message, sender, message_type, initial_content)
        db.update_message_status(whatsapp_message_id, "processed")
    except Exception as exc:
        db.log_system_event(
            "message_processing_error",
            message=str(exc),
            details={"sender": sender, "message_id": whatsapp_message_id, "type": message_type},
            severity="error",
        )
        db.update_message_status(whatsapp_message_id, "failed")
        raise


def process_status_updates(value: dict[str, Any]) -> None:
    for status in value.get("statuses") or []:
        message_id = status.get("id")
        state = status.get("status")
        if message_id and state:
            existing = db.get_message_by_whatsapp_id(message_id)
            rank = {"sent": 1, "delivered": 2, "read": 3}
            if existing and (state == "failed" or rank.get(state, 0) >= rank.get(existing.get("status"), 0)):
                db.update_message_status(message_id, state)


def process_webhook_payload(data: dict[str, Any]) -> None:
    try:
        for entry in data.get("entry") or []:
            for change in entry.get("changes") or []:
                value = change.get("value") or {}
                process_status_updates(value)
                errors = []
                for message in value.get("messages") or []:
                    try:
                        process_single_message(message)
                    except Exception:
                        errors.append(message.get("id"))
                if errors:
                    raise RuntimeError("One or more messages require operational review")
    except Exception as exc:
        db.log_system_event(
            "webhook_processing_error",
            message=str(exc),
            details={"object": data.get("object")},
            severity="error",
        )
        raise


def deliver_reminder(reminder: dict[str, Any]) -> None:
    text = f"⏰ تذكير من {reminder.get('created_by_name') or 'الإدارة'}\n\n{reminder.get('reminder_text') or ''}"
    result = send_text(
        reminder["target_phone"],
        text,
        sender_role="bot",
        allow_template_fallback=True,
    )
    if result.get("ok"):
        db.mark_reminder_sent(reminder["id"])
        db.log_system_event("reminder_sent", message=f"Reminder #{reminder['id']} sent")
    else:
        error = result.get("error") or "unknown error"
        ambiguous = any(r.get("status_code", 0) == 0 for r in result.get("results", []))
        db.mark_reminder_failed(reminder["id"], error, max_attempts=1 if ambiguous else 3)
        db.log_system_event(
            "reminder_failed",
            message=f"Reminder #{reminder['id']} failed: {error}",
            severity="error",
        )


async def reminder_worker() -> None:
    while True:
        try:
            reminders = db.claim_due_reminders(limit=20)
            for reminder in reminders:
                await asyncio.to_thread(deliver_reminder, reminder)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            db.log_system_event("reminder_worker_error", message=str(exc), severity="error")
        await asyncio.sleep(30)


async def webhook_worker() -> None:
    while True:
        try:
            jobs = db.claim_webhook_jobs(limit=10)
            if not jobs:
                await asyncio.sleep(0.5)
                continue
            for job in jobs:
                try:
                    await asyncio.to_thread(process_webhook_payload, job.get("payload") or {})
                    db.mark_webhook_job_done(job["id"])
                except Exception as exc:
                    db.mark_webhook_job_failed(job["id"], str(exc))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            db.log_system_event("webhook_worker_error", message=str(exc), severity="error")
            await asyncio.sleep(1)


@asynccontextmanager
async def lifespan(app: FastAPI):
    if settings.app_env == "production":
        from preflight import configuration_errors

        errors = configuration_errors()
        if errors:
            raise RuntimeError("Invalid production configuration: " + ", ".join(errors))
    from bootstrap import bootstrap

    bootstrap_result = bootstrap()
    db.recover_interrupted_work()
    if bootstrap_result.get("legacy_imported") or bootstrap_result.get("master_imported"):
        db.log_system_event(
            "startup_bootstrap",
            message="PostgreSQL startup bootstrap completed",
            details=bootstrap_result,
        )
    reminder_task = asyncio.create_task(reminder_worker())
    webhook_task = asyncio.create_task(webhook_worker())
    app.state.reminder_task = reminder_task
    app.state.webhook_task = webhook_task
    if settings.require_meta_signature and not settings.meta_app_secret:
        db.log_system_event(
            "production_config_error",
            message="REQUIRE_META_SIGNATURE=true but META_APP_SECRET is missing",
            severity="error",
        )
    yield
    for task in (reminder_task, webhook_task):
        task.cancel()
    for task in (reminder_task, webhook_task):
        try:
            await task
        except asyncio.CancelledError:
            pass


app = FastAPI(title=settings.app_name, lifespan=lifespan)
app.include_router(admin_router)


@app.get("/")
def home() -> dict[str, str]:
    return {"message": f"{settings.app_name} API is working"}


@app.get("/health")
def health() -> dict[str, Any]:
    try:
        conn = db.get_connection()
        try:
            conn.execute("SELECT 1").fetchone()
        finally:
            conn.close()
    except Exception:
        raise HTTPException(status_code=503, detail="Database unavailable")
    provider_key_ok = bool(
        settings.openai_api_key if settings.ai_provider == "openai" else settings.anthropic_api_key
    )
    return {
        "status": "ok",
        "environment": settings.app_env,
        "database": "ok",
        "ai_provider": settings.ai_provider,
        "main_ai": "configured" if provider_key_ok else "not_configured",
        "audio_transcription": (
            "openai+local_fallback"
            if settings.openai_api_key and settings.local_whisper_enabled
            else "openai"
            if settings.openai_api_key
            else "local_whisper"
            if settings.local_whisper_enabled
            else "not_configured"
        ),
        "meta_signature_verification": bool(settings.require_meta_signature and settings.meta_app_secret),
    }


@app.get("/webhook", response_class=PlainTextResponse)
async def verify_whatsapp_webhook(request: Request):
    mode = request.query_params.get("hub.mode")
    token = request.query_params.get("hub.verify_token")
    challenge = request.query_params.get("hub.challenge")
    if (
        mode == "subscribe"
        and settings.whatsapp_verify_token
        and token
        and hmac.compare_digest(token, settings.whatsapp_verify_token)
        and challenge
    ):
        return challenge
    raise HTTPException(status_code=403, detail="Webhook verification failed")


@app.post("/webhook")
async def receive_whatsapp_webhook(request: Request):
    raw_body = bytearray()
    async for chunk in request.stream():
        raw_body.extend(chunk)
        if len(raw_body) > settings.max_webhook_bytes:
            raise HTTPException(status_code=413, detail="Webhook body too large")
    raw_body = bytes(raw_body)
    signature = request.headers.get("X-Hub-Signature-256")
    if not verify_meta_signature(raw_body, signature):
        raise HTTPException(status_code=403, detail="Invalid Meta signature")
    try:
        data = json.loads(raw_body)
    except json.JSONDecodeError:
        raise HTTPException(status_code=400, detail="Invalid JSON")
    if not isinstance(data, dict) or data.get("object") != "whatsapp_business_account":
        raise HTTPException(status_code=400, detail="Invalid WhatsApp event")
    if not isinstance(data.get("entry", []), list):
        raise HTTPException(status_code=400, detail="Invalid event entries")
    job_id = db.enqueue_webhook(data)
    return {"status": "accepted", "job_id": job_id}
