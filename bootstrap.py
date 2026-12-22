"""Idempotent first-boot setup for the delivery build."""

from __future__ import annotations

import shutil
from pathlib import Path

import database as db
from config import settings
from import_legacy_export import import_snapshot
from import_master_data import import_master

ROOT = Path(__file__).resolve().parent
LEGACY_SNAPSHOT = ROOT / "migration" / "legacy_export.json"
MASTER_WORKBOOK = ROOT / "reference" / "master_catalog.xlsx"
BUNDLED_MEDIA = ROOT / "migration" / "media"


def _count(table: str) -> int:
    conn = db.get_connection()
    try:
        row = conn.execute(f'SELECT COUNT(*) AS count FROM "{table}"').fetchone()
        return int((row or {}).get("count", 0))
    finally:
        conn.close()


def _copy_bundled_media() -> int:
    if not BUNDLED_MEDIA.is_dir():
        return 0
    copied = 0
    for source in BUNDLED_MEDIA.rglob("*"):
        if not source.is_file():
            continue
        relative = source.relative_to(BUNDLED_MEDIA)
        target = settings.storage_dir / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists():
            shutil.copy2(source, target)
            copied += 1
    return copied


def bootstrap() -> dict[str, object]:
    result: dict[str, object] = {"legacy_imported": False, "media_copied": 0, "master_imported": False}
    db.init_db()

    if settings.bootstrap_legacy_snapshot and LEGACY_SNAPSHOT.is_file():
        # Import only into a genuinely fresh database. Existing production data is
        # never overwritten or merged implicitly on later restarts.
        if _count("customers") == 0 and _count("messages") == 0:
            result["media_copied"] = _copy_bundled_media()
            result["legacy_counts"] = import_snapshot(LEGACY_SNAPSHOT)
            result["legacy_imported"] = True

    if settings.bootstrap_master_data and MASTER_WORKBOOK.is_file():
        result["master_result"] = import_master(MASTER_WORKBOOK)
        result["master_imported"] = True

    return result
