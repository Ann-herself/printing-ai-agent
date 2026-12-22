from __future__ import annotations

import mimetypes
from urllib.parse import urlparse
from safe_logging import redact
from pathlib import Path
from typing import Any

import requests

from config import normalize_phone, settings


class WhatsAppClient:
    def __init__(self) -> None:
        self.session = requests.Session()

    @property
    def base_url(self) -> str:
        return f"https://graph.facebook.com/{settings.meta_graph_version}"

    @property
    def auth_headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {settings.whatsapp_access_token}"}

    def _messages_url(self) -> str:
        return f"{self.base_url}/{settings.whatsapp_phone_number_id}/messages"

    def send_text(self, to: str, text: str) -> dict[str, Any]:
        to = normalize_phone(to)
        payload = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": to,
            "type": "text",
            "text": {"body": text},
        }
        return self._post_json(self._messages_url(), payload)

    def send_template_reminder(self, to: str, reminder_text: str) -> dict[str, Any]:
        if not settings.whatsapp_reminder_template_name:
            return {
                "ok": False,
                "status_code": 0,
                "error": "No WHATSAPP_REMINDER_TEMPLATE_NAME configured",
                "message_id": None,
            }
        payload = {
            "messaging_product": "whatsapp",
            "to": normalize_phone(to),
            "type": "template",
            "template": {
                "name": settings.whatsapp_reminder_template_name,
                "language": {"code": settings.whatsapp_template_language},
                "components": [
                    {
                        "type": "body",
                        "parameters": [{"type": "text", "text": reminder_text}],
                    }
                ],
            },
        }
        return self._post_json(self._messages_url(), payload)

    def send_text_with_template_fallback(self, to: str, text: str) -> dict[str, Any]:
        result = self.send_text(to, text)
        if result["ok"]:
            return result
        if settings.whatsapp_reminder_template_name and result.get("error_code") == 131047:
            fallback = self.send_template_reminder(to, text)
            if fallback["ok"]:
                fallback["used_template_fallback"] = True
                return fallback
        return result

    def send_media_id(
        self,
        to: str,
        media_id: str,
        media_type: str,
        caption: str | None = None,
        filename: str | None = None,
    ) -> dict[str, Any]:
        media_type = self._normalize_media_type(media_type)
        media: dict[str, Any] = {"id": media_id}
        if caption and media_type in {"image", "video", "document"}:
            media["caption"] = caption
        if filename and media_type == "document":
            media["filename"] = filename
        payload = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": normalize_phone(to),
            "type": media_type,
            media_type: media,
        }
        return self._post_json(self._messages_url(), payload)

    def upload_media(
        self,
        file_path: str,
        mime_type: str | None = None,
        filename: str | None = None,
    ) -> dict[str, Any]:
        path = Path(file_path)
        if not path.exists():
            return {"ok": False, "error": f"File not found: {file_path}", "media_id": None}
        mime_type = mime_type or mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        filename = filename or path.name
        url = f"{self.base_url}/{settings.whatsapp_phone_number_id}/media"
        data = {"messaging_product": "whatsapp", "type": mime_type}
        try:
            with path.open("rb") as handle:
                response = self.session.post(
                    url,
                    headers=self.auth_headers,
                    data=data,
                    files={"file": (filename, handle, mime_type)},
                    timeout=60,
                )
            payload = self._safe_json(response)
            return {
                "ok": response.ok,
                "status_code": response.status_code,
                "media_id": payload.get("id") if isinstance(payload, dict) else None,
                "error": None if response.ok else self._extract_error(payload, response.text),
                "raw": payload,
            }
        except requests.RequestException as exc:
            return {
                "ok": False,
                "status_code": 0,
                "media_id": None,
                "error": f"Transport error ({type(exc).__name__})",
                "raw": None,
            }

    def send_file(
        self,
        to: str,
        file_path: str,
        mime_type: str | None = None,
        caption: str | None = None,
        filename: str | None = None,
        existing_media_id: str | None = None,
    ) -> dict[str, Any]:
        path = Path(file_path)
        mime_type = mime_type or mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        media_type = self._normalize_media_type(mime_type)
        media_id = existing_media_id

        if media_id:
            first = self.send_media_id(to, media_id, media_type, caption=caption, filename=filename or path.name)
            if first["ok"] or first.get("status_code", 0) == 0:
                return first

        upload = self.upload_media(str(path), mime_type=mime_type, filename=filename or path.name)
        if not upload.get("ok") or not upload.get("media_id"):
            return {
                "ok": False,
                "status_code": upload.get("status_code", 0),
                "message_id": None,
                "error": upload.get("error", "Media upload failed"),
                "uploaded_media_id": None,
            }
        sent = self.send_media_id(
            to,
            upload["media_id"],
            media_type,
            caption=caption,
            filename=filename or path.name,
        )
        sent["uploaded_media_id"] = upload["media_id"]
        return sent

    def get_media_metadata(self, media_id: str) -> dict[str, Any]:
        url = f"{self.base_url}/{media_id}"
        try:
            response = self.session.get(url, headers=self.auth_headers, timeout=30)
            payload = self._safe_json(response)
            return {
                "ok": response.ok,
                "status_code": response.status_code,
                "data": payload if response.ok and isinstance(payload, dict) else {},
                "error": None if response.ok else self._extract_error(payload, response.text),
            }
        except requests.RequestException as exc:
            return {"ok": False, "status_code": 0, "data": {}, "error": f"Transport error ({type(exc).__name__})"}

    def download_media(self, media_id: str) -> dict[str, Any]:
        metadata = self.get_media_metadata(media_id)
        if not metadata["ok"]:
            return {"ok": False, "error": metadata.get("error"), "data": None, "metadata": {}}
        info = metadata["data"]
        url = info.get("url")
        if not url:
            return {"ok": False, "error": "Media URL missing", "data": None, "metadata": info}
        parsed = urlparse(url)
        host = parsed.hostname or ""
        if parsed.scheme != "https" or not any(
            host == d or host.endswith("." + d) for d in ("fbsbx.com", "facebook.com", "fbcdn.net")
        ):
            return {"ok": False, "error": "Unexpected media download host", "data": None, "metadata": info}
        if int(info.get("file_size") or 0) > settings.max_media_bytes:
            return {"ok": False, "error": "Media exceeds size limit", "data": None, "metadata": info}
        try:
            with self.session.get(
                url, headers=self.auth_headers, timeout=60, stream=True, allow_redirects=False
            ) as response:
                if not response.ok or response.is_redirect:
                    return {"ok": False, "error": f"Media HTTP {response.status_code}", "data": None, "metadata": info}
                chunks, length = [], 0
                for chunk in response.iter_content(65536):
                    length += len(chunk)
                    if length > settings.max_media_bytes:
                        return {"ok": False, "error": "Media exceeds size limit", "data": None, "metadata": info}
                    chunks.append(chunk)
                return {"ok": True, "error": None, "data": b"".join(chunks), "metadata": info}
        except requests.RequestException as exc:
            return {"ok": False, "error": f"Transport error ({type(exc).__name__})", "data": None, "metadata": info}

    def mark_read(self, whatsapp_message_id: str) -> dict[str, Any]:
        payload = {
            "messaging_product": "whatsapp",
            "status": "read",
            "message_id": whatsapp_message_id,
        }
        return self._post_json(self._messages_url(), payload)

    def _post_json(self, url: str, payload: dict[str, Any]) -> dict[str, Any]:
        headers = {**self.auth_headers, "Content-Type": "application/json"}
        try:
            response = self.session.post(url, headers=headers, json=payload, timeout=30)
            body = self._safe_json(response)
            message_id = None
            if isinstance(body, dict):
                messages = body.get("messages") or []
                if messages and isinstance(messages[0], dict):
                    message_id = messages[0].get("id")
            return {
                "ok": response.ok and bool(message_id),
                "status_code": response.status_code,
                "error_code": (
                    (body.get("error") or {}).get("code")
                    if isinstance(body, dict) and isinstance(body.get("error"), dict)
                    else None
                ),
                "message_id": message_id,
                "error": None if response.ok else self._extract_error(body, response.text),
                "raw": body,
            }
        except requests.RequestException as exc:
            return {
                "ok": False,
                "status_code": 0,
                "message_id": None,
                "error": f"Transport error ({type(exc).__name__})",
                "raw": None,
            }

    @staticmethod
    def _safe_json(response: requests.Response) -> Any:
        try:
            return response.json()
        except ValueError:
            return {"text": response.text}

    @staticmethod
    def _extract_error(payload: Any, fallback: str) -> str:
        if isinstance(payload, dict):
            error = payload.get("error")
            if isinstance(error, dict):
                message = error.get("message")
                code = error.get("code")
                subcode = error.get("error_subcode")
                pieces = [
                    str(x)
                    for x in [message, f"code={code}" if code else None, f"subcode={subcode}" if subcode else None]
                    if x
                ]
                if pieces:
                    return redact(" | ".join(pieces))
        return "Unexpected API response"

    @staticmethod
    def _normalize_media_type(value: str) -> str:
        value = (value or "").lower()
        if value in {"image", "video", "audio", "document"}:
            return value
        if value.startswith("image/"):
            return "image"
        if value.startswith("video/"):
            return "video"
        if value.startswith("audio/"):
            return "audio"
        return "document"


whatsapp = WhatsAppClient()
