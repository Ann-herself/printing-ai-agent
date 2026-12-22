from __future__ import annotations

import secrets
from functools import wraps
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status, Request
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from pydantic import BaseModel

import database as db
from ai_service import ai
from config import settings, normalize_phone, is_admin
from conversation_lock import conversation_lock
from media_service import extract_document_text, save_bytes, transcribe_audio, DocumentExtractionError
from messaging_service import send_media, send_text


def protect_write(request: Request):
    if request.method not in {"GET", "HEAD", "OPTIONS"} and request.headers.get("X-Printing-Inbox") != "1":
        raise HTTPException(status_code=403, detail="Missing Inbox request header")


router = APIRouter(prefix="/admin", tags=["Admin Inbox"], dependencies=[Depends(protect_write)])


def customer_operation(fn):
    @wraps(fn)
    def wrapped(phone: str, *args, **kwargs):
        phone = normalize_phone(phone)
        if not db.get_customer(phone) or is_admin(phone):
            raise HTTPException(status_code=404, detail="Customer not found")
        with conversation_lock(phone):
            return fn(phone, *args, **kwargs)

    return wrapped


security = HTTPBasic()


def authenticate(credentials: HTTPBasicCredentials = Depends(security)) -> str:
    username_ok = secrets.compare_digest(credentials.username.encode(), settings.admin_dashboard_username.encode())
    password_ok = bool(settings.admin_dashboard_password) and secrets.compare_digest(
        credentials.password.encode(), settings.admin_dashboard_password.encode()
    )
    if not (username_ok and password_ok):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid credentials",
            headers={"WWW-Authenticate": "Basic"},
        )
    return credentials.username


class TakeoverRequest(BaseModel):
    admin_name: str = "Admin Inbox"


class ReplyRequest(BaseModel):
    message: str


@router.get("", response_class=HTMLResponse)
def admin_inbox(_: str = Depends(authenticate)):
    template_path = Path(__file__).resolve().parent / "templates" / "admin_inbox.html"
    if not template_path.exists():
        raise HTTPException(status_code=500, detail="Dashboard template is missing")
    return template_path.read_text(encoding="utf-8")


@router.get("/api/summary")
def summary(_: str = Depends(authenticate)):
    conversations = db.get_inbox_conversations(limit=500)
    pending = db.get_open_pending_questions(limit=500)
    return {
        "conversations": len(conversations),
        "unread": sum(int(c.get("unread_count") or 0) for c in conversations),
        "human_takeovers": sum(1 for c in conversations if not c.get("ai_enabled")),
        "needs_admin": sum(1 for c in conversations if c.get("status") == "needs_admin"),
        "pending_questions": len(pending),
    }


@router.get("/api/conversations")
def conversations(q: str | None = None, _: str = Depends(authenticate)):
    return db.get_inbox_conversations(limit=150, search=q)


@router.get("/api/conversations/{phone}")
@customer_operation
def conversation_details(phone: str, _: str = Depends(authenticate)):
    conversation = db.get_conversation(phone)
    if not conversation:
        raise HTTPException(status_code=404, detail="Conversation not found")
    messages = db.get_recent_messages(phone, limit=300)
    enriched = []
    for message in messages:
        item = dict(message)
        if item.get("media_id"):
            media = db.get_media(int(item["media_id"]))
            if media:
                item["media"] = {
                    "id": media["id"],
                    "message_type": media.get("message_type"),
                    "mime_type": media.get("mime_type"),
                    "filename": media.get("original_filename"),
                    "description": media.get("description"),
                    "caption": media.get("caption"),
                    "transcript": media.get("extracted_text") if (media.get("message_type") == "audio" or (media.get("mime_type") or "").startswith("audio/")) else None,
                    "download_url": f"/admin/api/media/{media['id']}",
                }
        enriched.append(item)
    db.reset_unread_count(phone)
    customer = db.get_customer(phone) or {}
    return {**conversation, "customer": customer, "messages": enriched, "pending_questions": db.pending_for_customer(phone)}


@router.post("/api/conversations/{phone}/takeover")
@customer_operation
def take_over(phone: str, request: TakeoverRequest, _: str = Depends(authenticate)):
    db.touch_conversation(phone)
    db.set_ai_enabled(phone, False)
    db.assign_conversation(phone, request.admin_name)
    db.set_conversation_status(phone, "human")
    db.log_admin_action(
        action_type="dashboard_takeover",
        admin_name=request.admin_name,
        action_payload={"customer_phone": phone},
        result="success",
    )
    return {"ok": True}


@router.post("/api/conversations/{phone}/resume")
@customer_operation
def resume_ai(phone: str, _: str = Depends(authenticate)):
    db.touch_conversation(phone)
    db.set_ai_enabled(phone, True)
    db.assign_conversation(phone, None)
    db.set_conversation_status(phone, "active")
    db.log_admin_action(
        action_type="dashboard_resume_ai",
        admin_name="Admin Inbox",
        action_payload={"customer_phone": phone},
        result="success",
    )
    return {"ok": True}


@router.post("/api/conversations/{phone}/reply")
@customer_operation
def reply(phone: str, request: ReplyRequest, _: str = Depends(authenticate)):
    message = request.message.strip()
    if not message:
        return {"ok": False, "error": "Message is empty"}
    result = send_text(phone, message, sender_role="admin")
    if not result.get("ok"):
        return {"ok": False, "error": result.get("error") or "WhatsApp send failed"}
    db.set_ai_enabled(phone, False)
    db.assign_conversation(phone, "Admin Inbox")
    db.set_conversation_status(phone, "human")
    db.log_admin_action(
        action_type="dashboard_manual_reply",
        admin_name="Admin Inbox",
        action_payload={"customer_phone": phone, "message": message},
        result="success",
    )
    return {"ok": True}


@router.post("/api/conversations/{phone}/upload")
@customer_operation
def upload_to_customer(
    phone: str,
    file: UploadFile = File(...),
    caption: str = Form(""),
    _: str = Depends(authenticate),
):
    data = file.file.read(settings.max_media_bytes + 1)
    if len(data) > settings.max_media_bytes:
        raise HTTPException(status_code=413, detail="File exceeds configured size limit")
    if not data:
        return {"ok": False, "error": "Empty file"}
    mime_type = file.content_type or "application/octet-stream"
    message_type = (
        "image"
        if mime_type.startswith("image/")
        else "audio"
        if mime_type.startswith("audio/")
        else "video"
        if mime_type.startswith("video/")
        else "document"
    )
    path = save_bytes(data, file.filename, mime_type, message_type)
    description = ""
    extracted = ""
    if message_type == "image":
        try:
            vision = ai.describe_image(path, caption)
            description = vision.get("description") or ""
        except Exception:
            description = caption
    elif message_type == "audio":
        transcript = transcribe_audio(path)
        extracted = transcript.get("text") or "" if transcript.get("ok") else ""
    else:
        try:
            extracted = extract_document_text(path, mime_type=mime_type, original_filename=file.filename)
        except DocumentExtractionError:
            extracted = ""

    media_id = db.save_media(
        owner_phone="dashboard",
        file_path=path,
        original_filename=file.filename,
        mime_type=mime_type,
        file_size=len(data),
        message_type=message_type,
        caption=caption,
        description=description,
        extracted_text=extracted,
        created_by="Admin Inbox",
        status="dashboard_upload",
    )
    media = db.get_media(media_id)
    result = send_media(phone, media, caption=caption or None, sender_role="admin")
    if not result.get("ok"):
        return {"ok": False, "error": result.get("error") or "Media send failed"}
    db.set_ai_enabled(phone, False)
    db.assign_conversation(phone, "Admin Inbox")
    db.set_conversation_status(phone, "human")
    db.log_admin_action(
        action_type="dashboard_send_media",
        admin_name="Admin Inbox",
        action_payload={"customer_phone": phone, "media_id": media_id},
        result="success",
    )
    return {"ok": True, "media_id": media_id}


@router.get("/api/pending")
def pending_questions(_: str = Depends(authenticate)):
    return db.get_open_pending_questions(limit=100)


@router.post("/api/conversations/{phone}/questions/{question_id}/dismiss")
@customer_operation
def dismiss_question(phone: str, question_id: int, _: str = Depends(authenticate)):
    question = db.get_pending_question(question_id)
    if not question or question.get("customer_phone") != phone:
        raise HTTPException(status_code=404, detail="Question not found")
    changed = db.dismiss_pending_question(question_id, "Admin Inbox")
    if changed:
        db.log_admin_action(
            "dashboard_dismiss_question",
            admin_name="Admin Inbox",
            action_payload={"question_id": question_id, "customer_phone": phone},
            result="success",
        )
    conversation = db.get_conversation(phone)
    if conversation and conversation.get("ai_enabled") and not db.pending_for_customer(phone):
        db.set_conversation_status(phone, "active")
    return {"ok": True, "dismissed": bool(changed)}


@router.post("/api/conversations/{phone}/questions/dismiss-all")
@customer_operation
def dismiss_all_questions(phone: str, _: str = Depends(authenticate)):
    changed = db.dismiss_pending_for_customer(phone, "Admin Inbox")
    if changed:
        db.log_admin_action(
            "dashboard_dismiss_all_questions",
            admin_name="Admin Inbox",
            action_payload={"customer_phone": phone, "count": changed},
            result="success",
        )
    conversation = db.get_conversation(phone)
    if conversation and conversation.get("ai_enabled"):
        db.set_conversation_status(phone, "active")
    return {"ok": True, "dismissed": changed}


@router.get("/api/media/{media_id}")
def media_file(media_id: int, _: str = Depends(authenticate)):
    media = db.get_media(media_id)
    if not media or not media.get("file_path"):
        raise HTTPException(status_code=404, detail="Media not found")
    path = Path(media["file_path"])
    if not path.exists():
        raise HTTPException(status_code=404, detail="Stored file is missing")
    return FileResponse(
        str(path),
        media_type=media.get("mime_type") or "application/octet-stream",
        filename=media.get("original_filename") or path.name,
        headers={
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "sandbox",
            "Cache-Control": "no-store",
        },
    )


@router.get("/api/issues")
def issues(_: str = Depends(authenticate)):
    return db.operational_issues()


@router.post("/api/issues/{issue_type}/{issue_id}/review")
def review_issue(issue_type: str, issue_id: int, _: str = Depends(authenticate)):
    try:
        changed = db.review_operational_issue(issue_type, issue_id, "Admin Inbox")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not changed:
        raise HTTPException(status_code=404, detail="Issue not found")
    db.log_admin_action(
        "dashboard_review_operational_issue",
        admin_name="Admin Inbox",
        action_payload={"issue_type": issue_type, "issue_id": issue_id},
        result="success",
    )
    return {"ok": True}


@router.post("/api/issues/review-all")
def review_all_issues(_: str = Depends(authenticate)):
    count = db.review_all_operational_issues("Admin Inbox")
    db.log_admin_action(
        "dashboard_review_all_operational_issues",
        admin_name="Admin Inbox",
        action_payload={"count": count},
        result="success",
    )
    return {"ok": True, "reviewed": count}


@router.post("/api/conversations/{phone}/draft")
@customer_operation
def draft(phone: str, request: ReplyRequest, _: str = Depends(authenticate)):
    if not request.message.strip():
        raise HTTPException(status_code=400, detail="Enter instructions for the draft")
    return {"ok": True, "draft": ai.generate_customer_reply_from_admin_instruction(phone, request.message)}


@router.post("/api/conversations/{phone}/questions/{question_id}/answer")
@customer_operation
def answer_question(phone: str, question_id: int, request: ReplyRequest, _: str = Depends(authenticate)):
    question = db.get_pending_question(question_id)
    if not question or question["customer_phone"] != phone:
        raise HTTPException(status_code=404, detail="Question not found")
    if not request.message.strip():
        raise HTTPException(status_code=400, detail="Answer is empty")
    if not db.claim_question(question_id):
        raise HTTPException(status_code=409, detail="Question already answered or being processed")
    try:
        result = send_text(phone, request.message.strip(), sender_role="admin")
    except Exception:
        db.finish_question(question_id, "", "", False)
        raise
    db.finish_question(question_id, request.message, "Admin Inbox", bool(result.get("ok")))
    if result.get("ok"):
        db.log_admin_action(
            "dashboard_answer_question",
            admin_name="Admin Inbox",
            action_payload={"question_id": question_id},
            result="success",
        )
        conversation = db.get_conversation(phone)
        if conversation and conversation.get("ai_enabled"):
            db.set_conversation_status(phone, "needs_admin" if db.pending_for_customer(phone) else "active")
    return {"ok": bool(result.get("ok")), "error": result.get("error")}
