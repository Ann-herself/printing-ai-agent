from __future__ import annotations

import csv
import hashlib
import subprocess
import tempfile
import zipfile
import mimetypes
import re
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

import requests
from docx import Document
from openpyxl import load_workbook
from pypdf import PdfReader

from config import JORDAN_TZ, settings
from whatsapp_service import whatsapp


def _safe_filename(name: str | None, fallback: str) -> str:
    raw = (name or fallback).strip()
    raw = re.sub(r"[^A-Za-z0-9._-]+", "_", raw)
    raw = raw.strip("._") or fallback
    return raw[:160]


def _extension_for_mime(mime_type: str | None, message_type: str | None = None) -> str:
    if message_type == "image":
        if mime_type == "image/png":
            return ".png"
        if mime_type == "image/webp":
            return ".webp"
        return ".jpg"
    if message_type == "audio":
        if mime_type and "ogg" in mime_type:
            return ".ogg"
        if mime_type and "webm" in mime_type:
            return ".webm"
        if mime_type and "wav" in mime_type:
            return ".wav"
        if mime_type and "mpeg" in mime_type:
            return ".mp3"
        return ".ogg"
    ext = mimetypes.guess_extension(mime_type or "")
    return ext or ".bin"


def save_bytes(data: bytes, original_filename: str | None, mime_type: str | None, message_type: str | None) -> str:
    if not data or len(data) > settings.max_media_bytes:
        raise ValueError("Empty file or file exceeds MAX_MEDIA_BYTES")
    now = datetime.now(JORDAN_TZ)
    folder = settings.storage_dir / now.strftime("%Y") / now.strftime("%m")
    folder.mkdir(parents=True, exist_ok=True)
    extension = Path(original_filename or "").suffix or _extension_for_mime(mime_type, message_type)
    if not re.fullmatch(r"\.[A-Za-z0-9]{1,10}", extension):
        extension = ".bin"
    digest = hashlib.sha256(data).hexdigest()[:16]
    base = _safe_filename(Path(original_filename or "media").stem, "media")
    filename = f"{now.strftime('%Y%m%d_%H%M%S')}_{digest}_{base}{extension}"
    path = folder / filename
    path.write_bytes(data)
    return str(path.resolve())


def download_and_store_whatsapp_media(
    whatsapp_media_id: str,
    *,
    original_filename: str | None = None,
    message_type: str | None = None,
) -> dict[str, Any]:
    result = whatsapp.download_media(whatsapp_media_id)
    if not result.get("ok"):
        return {"ok": False, "error": result.get("error", "Media download failed")}
    metadata = result.get("metadata") or {}
    data = result.get("data") or b""
    mime_type = (
        metadata.get("mime_type") or mimetypes.guess_type(original_filename or "")[0] or "application/octet-stream"
    )
    file_path = save_bytes(data, original_filename, mime_type, message_type)
    return {
        "ok": True,
        "file_path": file_path,
        "mime_type": mime_type,
        "file_size": metadata.get("file_size") or len(data),
        "sha256": metadata.get("sha256"),
        "bytes": data,
    }


class DocumentExtractionError(ValueError):
    pass


def _run_text(command: list[str]) -> str:
    try:
        result = subprocess.run(command, capture_output=True, timeout=60, check=True)
        return result.stdout.decode("utf-8", errors="replace")
    except (OSError, subprocess.SubprocessError) as exc:
        raise DocumentExtractionError("Document converter unavailable or failed") from exc


def extract_document_text(file_path: str, mime_type: str | None = None, original_filename: str | None = None) -> str:
    path = Path(file_path)
    suffix = path.suffix.lower() or Path(original_filename or "").suffix.lower()
    mime_type = (mime_type or "").lower()
    chunks, count = [], 0

    def append(text):
        nonlocal count
        count += len(text) + 1
        if count > settings.max_document_chars:
            raise DocumentExtractionError("Document exceeds text limit; split into smaller files")
        chunks.append(text)

    try:
        if path.stat().st_size > settings.max_media_bytes:
            raise DocumentExtractionError("File exceeds size limit")
        if suffix in {".docx", ".xlsx", ".xlsm"}:
            with zipfile.ZipFile(path) as archive:
                if sum(i.file_size for i in archive.infolist()) > 100 * 1024 * 1024:
                    raise DocumentExtractionError("Expanded document exceeds size limit")
        if suffix == ".pdf" or mime_type == "application/pdf":
            reader = PdfReader(str(path))
            if reader.is_encrypted:
                raise DocumentExtractionError("Encrypted PDFs need an unlocked copy")
            if len(reader.pages) > settings.max_document_pages:
                raise DocumentExtractionError("PDF exceeds page limit")
            for number, page in enumerate(reader.pages, 1):
                text = page.extract_text() or ""
                if not text.strip():
                    with tempfile.TemporaryDirectory(prefix="laith-ocr-") as tmp:
                        prefix = str(Path(tmp) / "page")
                        _run_text(
                            [
                                "pdftoppm",
                                "-f",
                                str(number),
                                "-l",
                                str(number),
                                "-scale-to",
                                "2200",
                                "-singlefile",
                                "-png",
                                str(path),
                                prefix,
                            ]
                        )
                        text = _run_text(["tesseract", prefix + ".png", "stdout", "-l", "ara+eng"])
                    if not text.strip():
                        raise DocumentExtractionError("A PDF page could not be read; supply a searchable PDF")
                append(f"--- Page {number} ---\n{text}")
        elif suffix == ".docx" or "wordprocessingml" in mime_type:
            doc = Document(str(path))
            for paragraph in doc.paragraphs:
                if paragraph.text.strip():
                    append(paragraph.text)
            for table in doc.tables:
                for row in table.rows:
                    append("\t".join(cell.text for cell in row.cells))
        elif suffix == ".doc":
            append(_run_text(["antiword", str(path)]))
        elif suffix in {".xlsx", ".xlsm"} or "spreadsheetml" in mime_type:
            wb = load_workbook(str(path), read_only=True, data_only=True)
            formulas = load_workbook(str(path), read_only=True, data_only=False)
            try:
                for sheet in wb.worksheets:
                    append(f"--- Sheet: {sheet.title} ---")
                    for row, raw in zip(
                        sheet.iter_rows(values_only=True), formulas[sheet.title].iter_rows(values_only=True)
                    ):
                        if any(isinstance(f, str) and f.startswith("=") and v is None for v, f in zip(row, raw)):
                            raise DocumentExtractionError(
                                "Spreadsheet has uncalculated formulas; recalculate and save it first"
                            )
                        if any(value is not None for value in row):
                            append("\t".join("" if value is None else str(value) for value in row))
            finally:
                wb.close()
                formulas.close()
        elif suffix == ".xls":
            import xlrd

            wb = xlrd.open_workbook(str(path), on_demand=True)
            try:
                for sheet in wb.sheets():
                    append(f"--- Sheet: {sheet.name} ---")
                    for row in range(sheet.nrows):
                        append("\t".join(str(v) for v in sheet.row_values(row)))
            finally:
                wb.release_resources()
        elif suffix == ".csv" or mime_type in {"text/csv", "application/csv"}:
            raw = path.read_bytes()
            if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
                text = raw.decode("utf-16")
            else:
                try:
                    text = raw.decode("utf-8-sig")
                except UnicodeDecodeError:
                    text = raw.decode("cp1256")
            import io

            try:
                dialect = csv.Sniffer().sniff(text[:8192], delimiters=",;\t")
            except csv.Error:
                dialect = csv.excel
            for row in csv.reader(io.StringIO(text), dialect):
                append("\t".join(row))
        elif suffix in {".txt", ".md", ".json", ".xml", ".html", ".htm"} or mime_type.startswith("text/"):
            append(path.read_text(encoding="utf-8-sig"))
        else:
            raise DocumentExtractionError("Unsupported document type; use PDF, DOCX, XLSX or CSV")
    except DocumentExtractionError:
        raise
    except Exception as exc:
        raise DocumentExtractionError(f"Unable to extract document ({type(exc).__name__})") from exc
    text = "\n".join(chunks).strip()
    if not text:
        raise DocumentExtractionError("No readable content in the file")
    return text


_LOCAL_WHISPER_MODEL = None
_LOCAL_WHISPER_LOCK = threading.Lock()


def _audio_for_openai(source: Path, temporary: tempfile.TemporaryDirectory) -> Path:
    """Convert WhatsApp OGG/Opus and other uncommon containers to a stable MP3."""
    if source.suffix.lower() in {".mp3", ".mp4", ".m4a", ".wav", ".webm"}:
        return source
    temp_root = getattr(temporary, "name", temporary)
    converted = Path(temp_root) / "voice.mp3"
    _run_text(
        [
            "ffmpeg",
            "-y",
            "-nostdin",
            "-v",
            "error",
            "-i",
            str(source),
            "-map",
            "0:a:0",
            "-vn",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-c:a",
            "libmp3lame",
            "-b:a",
            "48k",
            str(converted),
        ]
    )
    return converted


def _transcribe_openai(source: Path) -> dict[str, Any]:
    if not settings.openai_api_key:
        return {"ok": False, "text": "", "provider": "openai", "error": "OpenAI transcription is not configured"}
    with tempfile.TemporaryDirectory(prefix="laith-audio-") as tmp:
        path = _audio_for_openai(source, tmp)
        if path.stat().st_size > 24_000_000:
            return {"ok": False, "text": "", "provider": "openai", "error": "Converted audio exceeds transcription limit"}
        with path.open("rb") as handle:
            response = requests.post(
                "https://api.openai.com/v1/audio/transcriptions",
                headers={"Authorization": f"Bearer {settings.openai_api_key}"},
                data={
                    "model": settings.openai_transcribe_model,
                    "prompt": (
                        "The speaker uses Arabic or English only. "
                        "Transcribe faithfully in the language actually spoken. "
                        "Do not translate and do not invent unclear words."
                    ),
                },
                files={"file": (path.name, handle)},
                timeout=120,
            )
        try:
            payload = response.json()
        except ValueError:
            payload = {"text": response.text}
        if not response.ok:
            error = payload.get("error") if isinstance(payload, dict) else None
            if isinstance(error, dict):
                error = error.get("message")
            return {
                "ok": False,
                "text": "",
                "provider": "openai",
                "error": str(error or f"OpenAI transcription HTTP {response.status_code}")[:500],
            }
        text = payload.get("text", "") if isinstance(payload, dict) else ""
        text = str(text).strip()
        return {"ok": bool(text), "text": text, "provider": "openai", "error": None if text else "Empty transcript"}


def _get_local_whisper_model():
    global _LOCAL_WHISPER_MODEL
    if _LOCAL_WHISPER_MODEL is not None:
        return _LOCAL_WHISPER_MODEL
    with _LOCAL_WHISPER_LOCK:
        if _LOCAL_WHISPER_MODEL is None:
            from faster_whisper import WhisperModel

            _LOCAL_WHISPER_MODEL = WhisperModel(
                settings.local_whisper_model,
                device=settings.local_whisper_device,
                compute_type=settings.local_whisper_compute_type,
                cpu_threads=settings.local_whisper_cpu_threads,
                download_root=settings.local_whisper_download_root,
            )
    return _LOCAL_WHISPER_MODEL


def _transcribe_local(source: Path) -> dict[str, Any]:
    """Transcribe voice notes assuming the customer speaks Arabic or English.

    Whisper may occasionally mis-detect short Arabic notes as French, Spanish,
    etc. We therefore accept only Arabic/English detection. If auto-detection
    is uncertain or picks another language, both Arabic and English passes are
    tried and the stronger result is selected. Very weak results are rejected
    instead of being treated as customer intent.
    """
    if not settings.local_whisper_enabled:
        return {
            "ok": False,
            "text": "",
            "provider": "local_whisper",
            "error": "Local Whisper is disabled",
        }

    try:
        model = _get_local_whisper_model()

        def run_pass(language: str | None = None) -> dict[str, Any]:
            kwargs = {
                "beam_size": 5,
                "vad_filter": True,
                "condition_on_previous_text": True,
            }
            if language:
                kwargs["language"] = language

            raw_segments, info = model.transcribe(str(source), **kwargs)
            segments = list(raw_segments)

            text_value = " ".join(
                (segment.text or "").strip()
                for segment in segments
                if (segment.text or "").strip()
            ).strip()

            speech_segments = [
                segment
                for segment in segments
                if (segment.text or "").strip()
            ]

            if speech_segments:
                avg_logprob = sum(
                    float(getattr(segment, "avg_logprob", -2.0) or -2.0)
                    for segment in speech_segments
                ) / len(speech_segments)

                no_speech_prob = sum(
                    float(getattr(segment, "no_speech_prob", 1.0) or 0.0)
                    for segment in speech_segments
                ) / len(speech_segments)
            else:
                avg_logprob = -2.0
                no_speech_prob = 1.0

            detected_language = (
                language
                or str(getattr(info, "language", "") or "").lower()
                or None
            )

            try:
                language_probability = float(
                    getattr(info, "language_probability", 0.0) or 0.0
                )
            except (TypeError, ValueError):
                language_probability = 0.0

            # Higher is better.
            score = avg_logprob - (0.75 * no_speech_prob)

            if language is None:
                score += 0.25 * language_probability

            return {
                "text": text_value,
                "language": detected_language,
                "language_probability": language_probability,
                "avg_logprob": avg_logprob,
                "no_speech_prob": no_speech_prob,
                "score": score,
            }

        auto = run_pass()
        auto_language = auto.get("language")

        # Strong Arabic/English auto-detection can be trusted directly.
        if (
            auto_language in {"ar", "en"}
            and auto.get("text")
            and auto.get("language_probability", 0.0) >= 0.80
            and auto.get("avg_logprob", -2.0) > -0.90
            and auto.get("no_speech_prob", 1.0) < 0.60
        ):
            confidence = (
                "high"
                if auto.get("avg_logprob", -2.0) > -0.50
                and auto.get("no_speech_prob", 1.0) < 0.30
                else "medium"
            )

            return {
                "ok": True,
                "text": auto["text"],
                "provider": "local_whisper",
                "language": auto_language,
                "confidence": confidence,
                "needs_confirmation": confidence != "high",
                "error": None,
            }

        # Anything else: explicitly compare Arabic vs English.
        arabic = run_pass("ar")
        english = run_pass("en")

        candidates = [
            candidate
            for candidate in (arabic, english)
            if candidate.get("text")
        ]

        if not candidates:
            return {
                "ok": False,
                "text": "",
                "provider": "local_whisper",
                "language": None,
                "confidence": "low",
                "needs_confirmation": True,
                "error": "Voice note could not be understood as Arabic or English",
            }

        best = max(candidates, key=lambda candidate: candidate["score"])

        # Do not let a Whisper hallucination become customer intent.
        if (
            best.get("avg_logprob", -2.0) <= -1.35
            or best.get("no_speech_prob", 1.0) >= 0.75
        ):
            return {
                "ok": False,
                "text": "",
                "candidate_text": best.get("text", ""),
                "provider": "local_whisper",
                "language": best.get("language"),
                "confidence": "low",
                "needs_confirmation": True,
                "error": "Voice note transcription was too uncertain",
            }

        if (
            best.get("avg_logprob", -2.0) > -0.50
            and best.get("no_speech_prob", 1.0) < 0.30
        ):
            confidence = "high"
        else:
            confidence = "medium"

        return {
            "ok": True,
            "text": best["text"],
            "provider": "local_whisper",
            "language": best["language"],
            "confidence": confidence,
            "needs_confirmation": confidence != "high",
            "error": None,
        }

    except Exception as exc:
        return {
            "ok": False,
            "text": "",
            "provider": "local_whisper",
            "language": None,
            "confidence": "low",
            "needs_confirmation": True,
            "error": f"Local transcription failed ({type(exc).__name__})",
        }

def transcribe_audio(file_path: str) -> dict[str, Any]:
    """Transcribe a WhatsApp voice note with automatic local fallback.

    In ``auto`` mode OpenAI is tried first when configured. If the API is out of
    credits, rate-limited, or otherwise unavailable, the server-local Whisper model
    takes over so voice notes still work.
    """
    source = Path(file_path)
    try:
        if not source.is_file():
            return {"ok": False, "text": "", "provider": None, "error": "Audio file is unavailable"}
        if source.stat().st_size > min(settings.max_media_bytes, 24_000_000):
            return {"ok": False, "text": "", "provider": None, "error": "Audio exceeds transcription limit"}

        mode = settings.voice_transcription_provider
        attempts: list[dict[str, Any]] = []
        if mode in {"auto", "openai"} and settings.openai_api_key:
            try:
                result = _transcribe_openai(source)
            except (requests.RequestException, OSError, DocumentExtractionError) as exc:
                result = {
                    "ok": False,
                    "text": "",
                    "provider": "openai",
                    "error": f"OpenAI transcription failed ({type(exc).__name__})",
                }
            if result.get("ok"):
                return result
            attempts.append(result)
            if mode == "openai":
                return result

        if mode in {"auto", "local"} and settings.local_whisper_enabled:
            result = _transcribe_local(source)
            if result.get("ok"):
                if attempts:
                    result["fallback_from"] = attempts[-1].get("provider")
                return result
            attempts.append(result)

        if not attempts:
            return {
                "ok": False,
                "text": "",
                "provider": None,
                "error": "No voice transcription provider is configured",
            }
        return {
            "ok": False,
            "text": "",
            "provider": attempts[-1].get("provider"),
            "error": "; ".join(str(x.get("error") or "unknown error") for x in attempts)[:1000],
        }
    except OSError as exc:
        return {"ok": False, "text": "", "provider": None, "error": f"Audio processing failed ({type(exc).__name__})"}


def parse_whatsapp_media_message(message: dict[str, Any]) -> dict[str, Any] | None:
    message_type = message.get("type")
    if message_type not in {"image", "document", "audio", "video"}:
        return None
    payload = message.get(message_type) or {}
    return {
        "message_type": message_type,
        "whatsapp_media_id": payload.get("id"),
        "mime_type": payload.get("mime_type"),
        "sha256": payload.get("sha256"),
        "caption": payload.get("caption") or "",
        "filename": payload.get("filename") or None,
    }


def media_summary_for_prompt(media: dict[str, Any]) -> str:
    pieces = [f"Media ID: {media.get('id')}"]
    if media.get("original_filename"):
        pieces.append(f"filename={media['original_filename']}")
    if media.get("mime_type"):
        pieces.append(f"mime={media['mime_type']}")
    if media.get("caption"):
        pieces.append(f"caption={media['caption']}")
    if media.get("description"):
        pieces.append(f"description={media['description']}")
    if media.get("tags"):
        pieces.append(f"tags={media['tags']}")
    return " | ".join(pieces)
