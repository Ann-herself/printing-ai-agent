from __future__ import annotations

import json
import math
import re
from datetime import datetime
from typing import Any

import database as db
from ai_service import ai
from config import JORDAN_TZ, get_admin_name, get_admin_phone, is_admin, normalize_phone
from messaging_service import send_media, send_text


# Drafts are kept in-process for immediate admin workflows and persisted to
# admin_sessions when the current schema exposes draft columns.
_ADMIN_DRAFTS: dict[str, dict[str, str]] = {}


def _customer_exists(phone: str) -> bool:
    phone = normalize_phone(phone)
    if not phone:
        return False
    getter = getattr(db, "get_customer", None)
    if callable(getter):
        try:
            return bool(getter(phone))
        except Exception:
            return False
    return False


def _save_draft(admin_phone: str, customer_phone: str, text: str) -> None:
    _ADMIN_DRAFTS[admin_phone] = {"customer_phone": customer_phone, "text": text}
    try:
        db.save_draft(admin_phone, customer_phone, text)
    except Exception:
        # Runtime DB errors are handled by the surrounding admin workflow; keep
        # the in-process draft so the admin never loses the current reply.
        pass


def _load_draft(admin_phone: str) -> dict[str, str] | None:
    cached = _ADMIN_DRAFTS.get(admin_phone)
    if cached:
        return cached
    try:
        session = db.get_admin_session(admin_phone) or {}
        text = (session.get("draft_text") or "").strip()
        phone = normalize_phone(session.get("draft_customer_phone"))
        if text and phone:
            return {"customer_phone": phone, "text": text}
    except Exception:
        pass
    return None


def _suggestion_rows() -> list[dict[str, Any]]:
    getter = getattr(db, "get_product_suggestions", None)
    if not callable(getter):
        return []
    return getter()


def _suggestion_update(
    suggestion_id: int,
    changes: dict[str, Any],
    admin_name: str,
    *,
    approve: bool = False,
) -> int | None:
    """Update/approve an internal product suggestion through the canonical DB helper."""
    fn = getattr(db, "update_product_suggestion", None)
    if callable(fn):
        return fn(suggestion_id, changes, admin_name, approve=approve)
    return None


def _suggestion_by_id(suggestion_id: int) -> dict[str, Any] | None:
    return next((x for x in _suggestion_rows() if int(x.get("id", -1)) == suggestion_id), None)



def _format_price(item: dict[str, Any]) -> str:
    parts = [str(item.get("product_name") or "")]
    if item.get("quantity") is not None:
        parts.append(f"كمية {item['quantity']}")
    if item.get("size"):
        parts.append(f"مقاس {item['size']}")
    if item.get("material"):
        parts.append(str(item["material"]))
    if item.get("sides"):
        parts.append(str(item["sides"]))
    if item.get("finishing"):
        parts.append(str(item["finishing"]))
    parts.append(f"{item.get('price_jod')} د.أ")
    return " - ".join(parts)


def _resolve_customer_phone(admin_phone: str, action_data: dict[str, Any]) -> str:
    explicit = normalize_phone(action_data.get("customer_phone"))
    if explicit:
        return explicit
    session = db.get_admin_session(admin_phone) or {}
    return normalize_phone(session.get("active_customer_phone"))


def _resolve_media(admin_phone: str, action_data: dict[str, Any]) -> dict[str, Any] | None:
    media_id = action_data.get("media_id")
    if media_id is None:
        session = db.get_admin_session(admin_phone) or {}
        media_id = session.get("last_media_id")
    try:
        media_id = int(media_id) if media_id is not None else None
    except (TypeError, ValueError):
        media_id = None
    return db.get_media(media_id) if media_id else None


def _adopt_media_now(
    admin_phone: str,
    media: dict[str, Any],
    instruction: str | None = None,
    allow_customer_send: bool = False,
) -> str:
    admin_name = get_admin_name(admin_phone)
    content = (media.get("extracted_text") or "").strip()
    description = (media.get("description") or "").strip()
    caption = (media.get("caption") or "").strip()
    message_type = (media.get("message_type") or "").strip().lower()

    # Preserve extracted business data verbatim. Extraction-error descriptions
    # are not knowledge; images may use their analyzed description/caption.
    if content:
        knowledge_content = content
    elif message_type == "image":
        knowledge_content = "\n".join(part for part in [caption, description] if part).strip()
    else:
        knowledge_content = ""

    if not knowledge_content:
        return "الملف محفوظ، بس ما في محتوى مستخرج صالح للاعتماد. ابعت نسخة مقروءة أو وصف واضح للصورة."

    title = media.get("original_filename") or caption or f"Media #{media['id']}"
    usage = (instruction or "").strip()
    knowledge_id = db.adopt_media_reference(
        media_id=media["id"],
        content=knowledge_content,
        title=title,
        admin_name=admin_name,
        usage=usage,
        allow_send=bool(allow_customer_send),
    )
    db.log_admin_action(
        action_type="adopt_media",
        admin_phone=admin_phone,
        admin_name=admin_name,
        action_payload={
            "media_id": media["id"],
            "knowledge_id": knowledge_id,
            "instruction": usage,
            "allow_customer_send": bool(allow_customer_send),
        },
        result="success",
    )
    return f"اعتمدت الملف/الصورة كمرجع للردود. Knowledge ID: {knowledge_id}"


def _execute_confirmation(admin_phone: str, confirmation: dict[str, Any]) -> str:
    action_type = confirmation.get("action_type")
    payload = confirmation.get("payload") or {}
    if action_type == "adopt_media":
        media = db.get_media(int(payload.get("media_id"))) if payload.get("media_id") else None
        if not media:
            db.resolve_confirmation(confirmation["id"], "cancelled")
            return "ما لقيت الملف المرتبط بالتأكيد، فتم إلغاء العملية."
        result = _adopt_media_now(
            admin_phone,
            media,
            payload.get("instruction"),
            bool(payload.get("allow_customer_send", False)),
        )
        db.resolve_confirmation(confirmation["id"], "confirmed")
        return result

    db.resolve_confirmation(confirmation["id"], "cancelled")
    return "التأكيد الموجود مرتبط بعملية غير مدعومة بهالنسخة، فتم إلغاؤه بأمان."


def _try_pending_question_answer(admin_phone: str, text: str) -> str | None:
    match = re.match(r"^\s*#(\d+)\s+(.+)$", text, flags=re.DOTALL)
    if not match:
        return None
    question_id = int(match.group(1))
    answer = match.group(2).strip()
    question = db.get_pending_question(question_id)
    if not question:
        return f"ما لقيت طلب #{question_id}."
    if question.get("status") != "open":
        return f"طلب #{question_id} تم الرد عليه مسبقًا."

    customer_phone = question["customer_phone"]
    db.set_admin_session(
        admin_phone,
        active_customer_phone=customer_phone,
        last_pending_question_id=question_id,
    )
    customer_reply = ai.generate_reply_from_pending_answer(question, answer)
    result = send_text(customer_phone, customer_reply, sender_role="bot")
    if not result.get("ok"):
        return f"ما قدرت أبعت الرد للعميل. الخطأ: {result.get('error') or 'غير معروف'}"

    admin_name = get_admin_name(admin_phone)
    if db.resolve_pending_question(question_id, answer, admin_name):
        conversation = db.get_conversation(customer_phone)
        if conversation and conversation.get("ai_enabled"):
            db.set_conversation_status(customer_phone, "active")
        db.log_admin_action(
            action_type="resolve_customer_question",
            admin_phone=admin_phone,
            admin_name=admin_name,
            action_payload={"question_id": question_id, "answer": answer},
            result="success",
        )
    return f"جاوبت العميل وسكرت طلب #{question_id}."


def handle_admin_text(admin_phone: str, text: str) -> str:
    admin_phone = normalize_phone(admin_phone)
    if not is_admin(admin_phone):
        raise PermissionError("Admin privileges required")
    admin_name = get_admin_name(admin_phone)
    text = (text or "").strip()
    if not text:
        return "احكيلي شو بدك أعمل."

    pending_answer = _try_pending_question_answer(admin_phone, text)
    if pending_answer is not None:
        return pending_answer

    # Deterministic confirmation handling so a plain "اعتمد" / "نعم" does not
    # depend on model classification when a bulk action is already waiting.
    pending_confirmation = db.get_latest_pending_confirmation(admin_phone)
    normalized_confirmation = re.sub(r"[!؟?.،,]+", "", text.strip().lower()).strip()
    confirm_phrases = {
        "اعتمد", "نعم", "موافق", "تمام", "تمام اعتمد", "اعتمدها",
        "yes", "confirm", "approved", "approve"
    }
    cancel_phrases = {
        "الغاء", "إلغاء", "الغي", "ألغي", "لا", "cancel", "رفض", "لا تعتمد"
    }
    if pending_confirmation and normalized_confirmation in confirm_phrases:
        return _execute_confirmation(admin_phone, pending_confirmation)
    if pending_confirmation and normalized_confirmation in cancel_phrases:
        db.resolve_confirmation(pending_confirmation["id"], "cancelled")
        return "تمام، ألغيت العملية المعلقة."

    session = db.get_admin_session(admin_phone) or {}
    last_media = db.get_media(session.get("last_media_id")) if session.get("last_media_id") else None
    action_data = ai.admin_intent(
        admin_phone,
        text,
        active_customer_phone=session.get("active_customer_phone"),
        last_media=last_media,
    )
    action = action_data.get("action", "chat")

    # ---------------- Confirm / cancel ----------------
    if action == "confirm":
        confirmation = db.get_latest_pending_confirmation(admin_phone)
        if not confirmation:
            return "ما في عملية معلقة تحتاج تأكيد حاليًا."
        return _execute_confirmation(admin_phone, confirmation)

    if action == "cancel_confirmation":
        confirmation = db.get_latest_pending_confirmation(admin_phone)
        if not confirmation:
            return "ما في عملية معلقة حتى ألغيها."
        db.resolve_confirmation(confirmation["id"], "cancelled")
        return "تمام، ألغيت العملية المعلقة."

    # ---------------- Draft / reply to customer ----------------
    if action in {"draft_reply", "send_reply"}:
        customer_phone = _resolve_customer_phone(admin_phone, action_data)
        if not customer_phone:
            return "حددلي العميل أو رقمه أول، عشان أعرف أي محادثة تقصد."
        db.set_admin_session(admin_phone, active_customer_phone=customer_phone)
        instruction = (
            action_data.get("instruction")
            or action_data.get("message")
            or text
        )

        if action == "send_reply" and action_data.get("use_saved_draft"):
            draft = _load_draft(admin_phone)
            if not draft:
                return "ما في Draft محفوظ حاليًا."
            draft_phone = normalize_phone(draft.get("customer_phone"))
            if customer_phone and draft_phone and customer_phone != draft_phone:
                return "الـDraft المحفوظ مربوط بعميل ثاني. حددلي إذا بدك Draft جديد."
            customer_phone = draft_phone or customer_phone
            reply = draft.get("text") or ""
        else:
            reply = ai.generate_customer_reply_from_admin_instruction(customer_phone, instruction)

        if action == "draft_reply":
            _save_draft(admin_phone, customer_phone, reply)
            return f"اقتراح الرد:\n\n{reply}"

        if not _customer_exists(customer_phone):
            return "الرقم مش موجود ضمن العملاء المسجلين، فما بعتت أي رسالة."

        result = send_text(customer_phone, reply, sender_role="admin")
        if result.get("ok"):
            db.set_ai_enabled(customer_phone, False)
            db.assign_conversation(customer_phone, admin_name)
            db.set_conversation_status(customer_phone, "human")
            db.log_admin_action(
                action_type="send_reply",
                admin_phone=admin_phone,
                admin_name=admin_name,
                action_payload={"customer_phone": customer_phone, "instruction": instruction},
                result="success",
            )
            return "صغت الرد وبعتته للعميل، ووقفت الرد الآلي عنه حتى ما يصير تداخل."
        return f"صغت الرد بس فشل الإرسال: {result.get('error') or 'غير معروف'}"

    # ---------------- Prices ----------------
    if action == "set_price":
        product_name = (action_data.get("product_name") or "").strip()
        price_jod = action_data.get("price_jod")
        if not product_name or price_jod is None:
            return "ناقصني اسم المنتج أو السعر."
        try:
            price_jod = float(price_jod)
        except (TypeError, ValueError):
            return "ما قدرت أفهم السعر كرقم."
        if not math.isfinite(price_jod) or price_jod < 0:
            return "السعر لازم يكون رقم صحيح غير سالب."
        quantity = action_data.get("quantity")
        try:
            quantity = int(quantity) if quantity is not None else None
        except (TypeError, ValueError):
            quantity = None
        price_id = db.save_price(
            product_name=product_name,
            price_jod=price_jod,
            updated_by=admin_name,
            quantity=quantity,
            size=action_data.get("size"),
            material=action_data.get("material"),
            sides=action_data.get("sides"),
            finishing=action_data.get("finishing"),
            notes=action_data.get("notes"),
        )
        db.log_admin_action(
            action_type="set_price",
            admin_phone=admin_phone,
            admin_name=admin_name,
            action_payload=action_data,
            result=f"Price ID {price_id}",
        )
        return f"تم اعتماد السعر\n{product_name}: {price_jod:g} د.أ\nPrice ID: {price_id}"

    if action == "list_prices":
        prices = db.get_active_prices()
        if not prices:
            return "ما في أسعار محفوظة حاليًا."
        return "الأسعار المعتمدة:\n" + "\n".join(f"• {_format_price(p)}" for p in prices)

    if action == "find_price":
        search_text = (action_data.get("search_text") or "").strip()
        if not search_text:
            return "شو المنتج اللي بدك أدور على سعره؟"
        results = db.search_prices(search_text)
        if not results:
            return f"ما لقيت سعر منظم لـ «{search_text}»."
        return "لقيت:\n" + "\n".join(f"• {_format_price(p)}" for p in results)

    if action == "delete_price":
        try:
            price_id = int(action_data.get("price_id"))
        except (TypeError, ValueError):
            return "حددلي Price ID اللي بدك تلغيه."
        if db.deactivate_price(price_id):
            db.log_admin_action(
                action_type="delete_price",
                admin_phone=admin_phone,
                admin_name=admin_name,
                action_payload={"price_id": price_id},
                result="success",
            )
            return f"تم إلغاء السعر رقم {price_id}."
        return f"ما لقيت سعر فعال برقم {price_id}."

    # ---------------- Suggested catalog (admin-only, not customer-approved) ----------------
    if action == "list_suggestions":
        suggestions = _suggestion_rows()
        if not suggestions:
            return "ما في مقترحات محفوظة حاليًا."
        lines = ["المقترحات الداخلية (غير معتمدة للعملاء):"]
        for item in suggestions:
            parts = [f"#{item.get('id')}", str(item.get('product_name') or item.get('name') or 'منتج')]
            if item.get("quantity") is not None:
                parts.append(f"كمية {item.get('quantity')}")
            if item.get("price_jod") is not None:
                parts.append(f"{item.get('price_jod')} د.أ")
            lines.append(" - ".join(parts))
        return "\n".join(lines)

    if action == "update_suggestion":
        try:
            suggestion_id = int(action_data.get("suggestion_id"))
        except (TypeError, ValueError):
            return "حددلي رقم المقترح اللي بدك تعدله."
        existing = _suggestion_by_id(suggestion_id)
        if not existing:
            return f"ما لقيت مقترح رقم {suggestion_id}."
        changes: dict[str, Any] = {}
        for key in ("product_name", "quantity", "size", "material", "sides", "finishing", "notes"):
            value = action_data.get(key)
            if value is not None:
                changes[key] = value
        if action_data.get("price_jod") is not None:
            try:
                amount = float(action_data.get("price_jod"))
            except (TypeError, ValueError):
                return "ما قدرت أفهم السعر المقترح."
            if not math.isfinite(amount) or amount < 0:
                return "السعر المقترح لازم يكون رقم صحيح غير سالب."
            changes["price_jod"] = amount
        if not changes:
            return "ما في تعديل واضح على المقترح."
        if not _suggestion_update(suggestion_id, changes, admin_name):
            return "ما قدرت أحدث المقترح في قاعدة البيانات."
        return f"تم تعديل المقترح #{suggestion_id}. ولسه غير معتمد للعملاء."

    if action == "approve_suggestion":
        try:
            suggestion_id = int(action_data.get("suggestion_id"))
        except (TypeError, ValueError):
            return "حددلي رقم المقترح اللي بدك تعتمده."
        suggestion = _suggestion_by_id(suggestion_id)
        if not suggestion:
            return f"ما لقيت مقترح رقم {suggestion_id}."
        merged = dict(suggestion)
        for key in ("product_name", "quantity", "size", "material", "sides", "finishing", "notes", "price_jod"):
            if action_data.get(key) is not None:
                merged[key] = action_data.get(key)
        product_name = str(merged.get("product_name") or merged.get("name") or "").strip()
        try:
            amount = float(merged.get("price_jod"))
        except (TypeError, ValueError):
            return "المقترح ما فيه سعر صالح للاعتماد."
        if not product_name or not math.isfinite(amount) or amount < 0:
            return "المقترح ناقص اسم منتج أو سعر صالح."
        quantity = merged.get("quantity")
        try:
            quantity = int(quantity) if quantity is not None else None
        except (TypeError, ValueError):
            quantity = None
        # The database helper owns approval atomically: it publishes the price,
        # cleans the internal "unapproved" note, and links the suggestion.
        approval_fields = {
            "product_name": product_name,
            "quantity": quantity,
            "size": merged.get("size"),
            "material": merged.get("material"),
            "sides": merged.get("sides"),
            "finishing": merged.get("finishing"),
            "price_jod": amount,
            "notes": merged.get("notes"),
        }
        price_id = _suggestion_update(
            suggestion_id,
            approval_fields,
            admin_name,
            approve=True,
        )
        if not price_id:
            return "ما قدرت أعتمد المقترح في قاعدة البيانات."
        db.log_admin_action(
            action_type="approve_suggestion",
            admin_phone=admin_phone,
            admin_name=admin_name,
            action_payload={"suggestion_id": suggestion_id, "price_id": price_id},
            result="success",
        )
        return f"تم اعتماد المقترح #{suggestion_id} كسعر فعلي. Price ID: {price_id}"

    # ---------------- Rules ----------------
    if action == "save_rule":
        rule_text = (action_data.get("rule_text") or "").strip()
        if not rule_text:
            return "شو التعليمات اللي بدك أعتمدها كقاعدة دائمة؟"
        rule_id = db.save_admin_rule(rule_text, admin_name)
        db.log_admin_action(
            action_type="save_rule",
            admin_phone=admin_phone,
            admin_name=admin_name,
            action_payload={"rule_id": rule_id, "rule_text": rule_text},
            result="success",
        )
        return f"تم حفظها كتعليمات دائمة\nRule ID: {rule_id}\n{rule_text}"

    if action == "update_rule":
        try:
            rule_id = int(action_data.get("rule_id"))
        except (TypeError, ValueError):
            return "حددلي رقم القاعدة اللي بدك تعدلها."
        rule_text = (action_data.get("rule_text") or "").strip()
        if not rule_text:
            return "اكتبلي النص الجديد للقاعدة."
        existing = next((r for r in db.get_active_admin_rules() if int(r.get("id")) == rule_id), None)
        if not existing:
            return f"ما لقيت قاعدة فعالة رقم {rule_id}."
        if not db.deactivate_admin_rule(rule_id):
            return f"ما قدرت ألغي النسخة القديمة من القاعدة رقم {rule_id}."
        new_id = db.save_admin_rule(rule_text, admin_name)
        db.log_admin_action(
            action_type="update_rule",
            admin_phone=admin_phone,
            admin_name=admin_name,
            action_payload={"old_rule_id": rule_id, "new_rule_id": new_id, "rule_text": rule_text},
            result="success",
        )
        return f"تم تعديل القاعدة. النسخة الجديدة Rule ID: {new_id}\n{rule_text}"

    if action == "delete_rule":
        try:
            rule_id = int(action_data.get("rule_id"))
        except (TypeError, ValueError):
            return "حددلي رقم القاعدة اللي بدك تلغيها."
        if db.deactivate_admin_rule(rule_id):
            db.log_admin_action(
                action_type="delete_rule",
                admin_phone=admin_phone,
                admin_name=admin_name,
                action_payload={"rule_id": rule_id},
                result="success",
            )
            return f"تم إلغاء القاعدة رقم {rule_id}."
        return f"ما لقيت قاعدة فعالة رقم {rule_id}."

    if action == "list_rules":
        rules = db.get_active_admin_rules()
        if not rules:
            return "ما في تعليمات دائمة محفوظة."
        return "التعليمات المعتمدة:\n" + "\n".join(f"#{r['id']} — {r['rule_text']}" for r in rules)

    # ---------------- Knowledge ----------------
    if action == "adopt_text_as_knowledge":
        knowledge_text = (action_data.get("knowledge_text") or action_data.get("message") or "").strip()
        if not knowledge_text:
            return "شو المعلومة اللي بدك أعتمدها للردود؟"
        knowledge_id = db.save_knowledge(
            content=knowledge_text,
            created_by=admin_name,
            category=action_data.get("knowledge_category") or "admin_note",
            title=action_data.get("knowledge_title") or "معلومة معتمدة من الإدارة",
        )
        db.log_admin_action(
            action_type="adopt_text_as_knowledge",
            admin_phone=admin_phone,
            admin_name=admin_name,
            action_payload={"knowledge_id": knowledge_id, "text": knowledge_text},
            result="success",
        )
        return f"اعتمدت المعلومة كمرجع للردود. Knowledge ID: {knowledge_id}"

    if action == "update_knowledge":
        try:
            knowledge_id = int(action_data.get("knowledge_id"))
        except (TypeError, ValueError):
            return "حددلي Knowledge ID اللي بدك تعدله."
        knowledge_text = (action_data.get("knowledge_text") or action_data.get("message") or "").strip()
        if not knowledge_text:
            return "اكتبلي المعلومة الجديدة اللي بدك تعتمدها."
        existing = next((x for x in db.get_active_knowledge(limit=10000) if int(x.get("id")) == knowledge_id), None)
        if not existing:
            return f"ما لقيت Knowledge فعالة رقم {knowledge_id}."
        if not db.deactivate_knowledge(knowledge_id):
            return f"ما قدرت ألغي النسخة القديمة من Knowledge رقم {knowledge_id}."
        new_id = db.save_knowledge(
            content=knowledge_text,
            created_by=admin_name,
            category=action_data.get("knowledge_category") or existing.get("category") or "admin_note",
            title=action_data.get("knowledge_title") or existing.get("title") or "معلومة معتمدة من الإدارة",
        )
        db.log_admin_action(
            action_type="update_knowledge",
            admin_phone=admin_phone,
            admin_name=admin_name,
            action_payload={"old_knowledge_id": knowledge_id, "new_knowledge_id": new_id},
            result="success",
        )
        return f"تم تعديل المرجع. Knowledge ID الجديد: {new_id}"

    if action == "delete_knowledge":
        try:
            knowledge_id = int(action_data.get("knowledge_id"))
        except (TypeError, ValueError):
            return "حددلي Knowledge ID اللي بدك تلغيه."
        if db.deactivate_knowledge(knowledge_id):
            db.log_admin_action(
                action_type="delete_knowledge",
                admin_phone=admin_phone,
                admin_name=admin_name,
                action_payload={"knowledge_id": knowledge_id},
                result="success",
            )
            return f"تم إلغاء Knowledge رقم {knowledge_id}."
        return f"ما لقيت Knowledge فعالة رقم {knowledge_id}."

    if action == "list_knowledge":
        items = db.get_active_knowledge(limit=30)
        if not items:
            return "ما في Knowledge Base إضافية محفوظة."
        lines = ["آخر المراجع المعتمدة:"]
        for item in items:
            preview = (item.get("content") or "").replace("\n", " ")[:140]
            lines.append(f"#{item['id']} — {item.get('title') or item.get('category') or 'Knowledge'}: {preview}")
        return "\n".join(lines)

    # ---------------- Media ----------------
    if action in {"adopt_media", "discard_media", "summarize_media", "send_media_to_customer"}:
        media = _resolve_media(admin_phone, action_data)
        if not media:
            return "ما لقيت ملف/صورة حديثة مرتبطة بالأمر. ابعتها مرة ثانية أو حدد Media ID."
        db.set_admin_session(admin_phone, last_media_id=media["id"])

        if action == "discard_media":
            db.discard_media_reference(media["id"])
            return f"تمام، ألغيت اعتماد Media #{media['id']} ومرجعه من قاعدة المعرفة."

        if action == "summarize_media":
            source = (media.get("extracted_text") or media.get("description") or media.get("caption") or "").strip()
            if not source:
                return "الملف محفوظ، بس ما عندي نص أو وصف كافي ألخصه."
            return ai.admin_chat_reply(admin_phone, f"لخص هذا المحتوى بدقة بدون اعتماد أي تعديل:\n\n{source[:30000]}")

        if action == "send_media_to_customer":
            customer_phone = _resolve_customer_phone(admin_phone, action_data)
            if not customer_phone:
                return "حددلي العميل اللي بدك أبعتله الملف/الصورة."
            result = send_media(
                customer_phone,
                media,
                caption=action_data.get("message") or None,
                sender_role="admin",
            )
            if result.get("ok"):
                db.set_ai_enabled(customer_phone, False)
                db.assign_conversation(customer_phone, admin_name)
                db.set_conversation_status(customer_phone, "human")
                db.log_admin_action(
                    action_type="send_media_to_customer",
                    admin_phone=admin_phone,
                    admin_name=admin_name,
                    action_payload={"media_id": media["id"], "customer_phone": customer_phone},
                    result="success",
                )
                return "بعتت الملف/الصورة للعميل ووقفت الرد الآلي عنه مؤقتًا."
            return f"فشل إرسال الملف: {result.get('error') or 'غير معروف'}"

        # adopt_media
        extracted_len = len((media.get("extracted_text") or "").strip())
        filename = (media.get("original_filename") or "").lower()
        needs_confirmation = extracted_len > 12000 or filename.endswith((".xlsx", ".xlsm", ".csv"))
        if needs_confirmation:
            existing = db.get_latest_pending_confirmation(admin_phone)
            if existing and existing.get("action_type") == "adopt_media" and (existing.get("payload") or {}).get("media_id") == media["id"]:
                return f"العملية جاهزة للتأكيد. إذا بدك أكمل ابعت: اعتمد / نعم. إذا لا: إلغاء.\nMedia #{media['id']}"
            confirmation_id = db.create_confirmation(
                admin_phone=admin_phone,
                action_type="adopt_media",
                payload={
                    "media_id": media["id"],
                    "instruction": action_data.get("instruction") or action_data.get("message") or "",
                    "allow_customer_send": bool(action_data.get("allow_customer_send", False)),
                },
                description=f"اعتماد ملف كبير/جدول {media.get('original_filename') or media['id']} كمرجع للردود",
            )
            preview = (media.get("extracted_text") or media.get("description") or "").replace("\n", " ")[:700]
            return (
                f"الملف فيه بيانات كثيرة/جدول، فقبل ما أعتمدها بقاعدة المعرفة بدي تأكيد واحد.\n"
                f"Confirmation #{confirmation_id}\n"
                f"معاينة: {preview}\n\n"
                "إذا تمام ابعت: اعتمد\nوإذا لا ابعت: إلغاء"
            )
        return _adopt_media_now(
            admin_phone,
            media,
            action_data.get("instruction") or action_data.get("message"),
            bool(action_data.get("allow_customer_send", False)),
        )

    # ---------------- Orders / data ----------------
    if action == "list_orders":
        orders = db.get_all_orders()
        if not orders:
            return "ما في طلبات محفوظة حاليًا."
        lines = ["آخر الطلبات:"]
        for order in orders[:50]:
            phone = str(order.get("customer_phone") or "")
            lines.append(
                f"#{order.get('id')} — ****{phone[-4:]} — {order.get('status') or 'بدون حالة'} — "
                f"{(order.get('summary') or '').strip()[:180]}"
            )
        return "\n".join(lines)

    if action == "update_order_status":
        try:
            order_id = int(action_data.get("order_id"))
        except (TypeError, ValueError):
            return "حددلي رقم الطلب اللي بدك تعدل حالته."
        status_value = (action_data.get("status") or "").strip()
        if not status_value:
            return "شو الحالة الجديدة للطلب؟"
        if db.update_order_status(order_id, status_value):
            db.log_admin_action(
                action_type="update_order_status",
                admin_phone=admin_phone,
                admin_name=admin_name,
                action_payload={"order_id": order_id, "status": status_value},
                result="success",
            )
            return f"تم تحديث حالة الطلب #{order_id} إلى {status_value}."
        return f"ما لقيت طلب رقم {order_id}."

    if action == "data_overview":
        customers = db.get_all_customers(limit=100000)
        prices = db.get_active_prices()
        rules = db.get_active_admin_rules()
        knowledge = db.get_active_knowledge(limit=100000)
        pending = db.get_open_pending_questions(limit=100000)
        reminders = db.get_pending_reminders(limit=100000)
        orders = db.get_all_orders()
        status_counts: dict[str, int] = {}
        for order in orders:
            status_key = str(order.get("status") or "unknown")
            status_counts[status_key] = status_counts.get(status_key, 0) + 1
        return (
            "ملخص الداتا الحالية:\n"
            f"العملاء: {len(customers)}\n"
            f"الأسعار المعتمدة: {len(prices)}\n"
            f"القواعد الفعالة: {len(rules)}\n"
            f"مراجع المعرفة: {len(knowledge)}\n"
            f"الاستفسارات المعلقة: {len(pending)}\n"
            f"التذكيرات المعلقة: {len(reminders)}\n"
            f"الطلبات: {len(orders)}\n"
            f"حالات الطلبات: {status_counts}"
        )

    # ---------------- Pending questions ----------------
    if action == "list_pending":
        pending = db.get_open_pending_questions()
        if not pending:
            return "ما في استفسارات معلقة حاليًا"
        lines = ["الاستفسارات المعلقة:"]
        for item in pending:
            phone = item.get("customer_phone") or ""
            lines.append(f"#{item['id']} — ****{phone[-4:]}\n{item['question']}")
        return "\n\n".join(lines)

    # ---------------- Admin-to-admin ----------------
    if action == "send_admin_message":
        target_admin = action_data.get("target_admin")
        target_phone = get_admin_phone(target_admin)
        message = (action_data.get("message") or "").strip()
        if not target_phone:
            return "ما قدرت أحدد الأدمن المطلوب."
        if not message:
            return "شو الرسالة اللي بدك أبعتها؟"
        outgoing = f"رسالة من {admin_name}:\n\n{message}"
        result = send_text(target_phone, outgoing, sender_role="admin", allow_template_fallback=True)
        db.log_admin_action(
            action_type="send_admin_message",
            admin_phone=admin_phone,
            admin_name=admin_name,
            action_payload={"target_admin": target_admin, "message": message},
            result="success" if result.get("ok") else result.get("error"),
            success=bool(result.get("ok")),
        )
        return f"بعتت الرسالة لـ {target_admin}." if result.get("ok") else f"ما قدرت أبعتها: {result.get('error') or 'غير معروف'}"

    if action == "create_reminder":
        target_admin = action_data.get("target_admin")
        if target_admin:
            target_phone = get_admin_phone(target_admin)
            target_name = target_admin
        else:
            target_phone = admin_phone
            target_name = admin_name
        reminder_text = (action_data.get("reminder_text") or "").strip()
        remind_at = action_data.get("remind_at")
        if not target_phone:
            return "ما قدرت أحدد مين الأدمن المطلوب."
        if not reminder_text:
            return "شو نص التذكير؟"
        if not remind_at:
            return "ناقصني وقت التذكير."
        try:
            parsed = datetime.fromisoformat(str(remind_at))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=JORDAN_TZ)
            parsed = parsed.astimezone(JORDAN_TZ)
            if parsed <= datetime.now(JORDAN_TZ):
                return "وقت التذكير لازم يكون بالمستقبل."
            remind_at = parsed.isoformat(timespec="seconds")
        except (TypeError, ValueError):
            return "ما قدرت أفهم وقت التذكير بشكل صحيح."
        reminder_id = db.create_reminder(
            created_by_phone=admin_phone,
            created_by_name=admin_name,
            target_phone=target_phone,
            target_name=target_name,
            reminder_text=reminder_text,
            remind_at=remind_at,
        )
        db.log_admin_action(
            action_type="create_reminder",
            admin_phone=admin_phone,
            admin_name=admin_name,
            action_payload={"reminder_id": reminder_id, "target_admin": target_name, "remind_at": remind_at},
            result="success",
        )
        return f"تم إنشاء التذكير\n#{reminder_id} → {target_name}\n{remind_at}\n{reminder_text}"

    if action == "list_reminders":
        reminders = db.get_pending_reminders()
        if not reminders:
            return "ما في تذكيرات معلقة."
        return "التذكيرات المعلقة:\n" + "\n\n".join(
            f"#{r['id']} → {r.get('target_name') or r.get('target_phone')}\n{r.get('remind_at')}\n{r.get('reminder_text')}"
            for r in reminders
        )

    if action == "cancel_reminder":
        try:
            reminder_id = int(action_data.get("reminder_id"))
        except (TypeError, ValueError):
            return "شو رقم التذكير اللي بدك تلغيه؟"
        return f"تم إلغاء التذكير #{reminder_id}" if db.cancel_reminder(reminder_id) else f"ما لقيت تذكير معلق #{reminder_id}."

    # ---------------- AI takeover ----------------
    if action in {"pause_ai", "resume_ai"}:
        customer_phone = _resolve_customer_phone(admin_phone, action_data)
        if not customer_phone:
            return "حددلي رقم العميل أول."
        db.set_admin_session(admin_phone, active_customer_phone=customer_phone)
        if action == "pause_ai":
            db.set_ai_enabled(customer_phone, False)
            db.assign_conversation(customer_phone, admin_name)
            db.set_conversation_status(customer_phone, "human")
            db.log_admin_action(
                action_type="pause_ai",
                admin_phone=admin_phone,
                admin_name=admin_name,
                action_payload={"customer_phone": customer_phone},
                result="success",
            )
            return f"وقفت الرد الآلي عن العميل ****{customer_phone[-4:]} وحولت المحادثة لـ {admin_name}."
        db.set_ai_enabled(customer_phone, True)
        db.assign_conversation(customer_phone, None)
        db.set_conversation_status(customer_phone, "active")
        db.log_admin_action(
            action_type="resume_ai",
            admin_phone=admin_phone,
            admin_name=admin_name,
            action_payload={"customer_phone": customer_phone},
            result="success",
        )
        return f"رجعت شغلت الردود التلقائية للعميل ****{customer_phone[-4:]}."

    # ---------------- Direct customer message ----------------
    if action == "send_customer_message":
        customer_phone = _resolve_customer_phone(admin_phone, action_data)
        message = (action_data.get("message") or "").strip()
        if not customer_phone:
            return "حددلي رقم العميل."
        if not message:
            return "شو الرسالة اللي بدك أبعتها للعميل؟"
        if not _customer_exists(customer_phone):
            return "الرقم مش موجود ضمن العملاء المسجلين، فما بعتت أي رسالة."
        result = send_text(customer_phone, message, sender_role="admin")
        if result.get("ok"):
            db.set_admin_session(admin_phone, active_customer_phone=customer_phone)
            db.set_ai_enabled(customer_phone, False)
            db.assign_conversation(customer_phone, admin_name)
            db.set_conversation_status(customer_phone, "human")
            db.log_admin_action(
                action_type="send_customer_message",
                admin_phone=admin_phone,
                admin_name=admin_name,
                action_payload={"customer_phone": customer_phone, "message": message},
                result="success",
            )
            return "تم إرسال الرسالة للعميل ووقفت الرد الآلي عنه مؤقتًا."
        return f"فشل الإرسال: {result.get('error') or 'غير معروف'}"

    if action == "show_customer_chat":
        customer_phone = _resolve_customer_phone(admin_phone, action_data)
        if not customer_phone:
            return "حددلي رقم العميل."
        db.set_admin_session(admin_phone, active_customer_phone=customer_phone)
        messages = db.get_recent_messages(customer_phone, 20)
        if not messages:
            return "ما لقيت محادثة لهالرقم."
        lines = [f"آخر المحادثة مع ****{customer_phone[-4:]}:"]
        for item in messages:
            label = "العميل" if item.get("direction") == "incoming" else ("الموظف" if item.get("sender_role") == "admin" else "خدمة العملاء")
            lines.append(f"{label}: {item.get('content') or ''}")
        return "\n\n".join(lines)

    if action == "list_customers":
        customers = db.get_all_customers(limit=30)
        if not customers:
            return "ما في عملاء مسجلين."
        return "آخر العملاء:\n" + "\n".join(
            f"• {c.get('name') or 'بدون اسم'} — ****{(c.get('phone') or '')[-4:]}"
            for c in customers
        )

    # ---------------- Default chat mode ----------------
    return ai.admin_chat_reply(admin_phone, action_data.get("message") or text)
