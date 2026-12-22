"""One-time import of the preserved legacy data snapshot into PostgreSQL.

Runtime never uses SQLite.  ``migration/legacy_export.json`` is a neutral JSON
snapshot created during finalization so the existing customers/messages/rules/media
can be carried forward safely.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import database as db
from config import settings


TABLE_ORDER = [
    "customers",
    "messages",
    "products",
    "prices",
    "admin_rules",
    "knowledge",
    "media",
    "orders",
    "pending_admin_questions",
    "conversations",
    "admin_actions",
    "reminders",
    "system_events",
    "admin_sessions",
    "pending_confirmations",
    "webhook_jobs",
    "product_suggestions",
]

IDENTITY_TABLES = [t for t in TABLE_ORDER if t != "admin_sessions"]


def _safe_ident(name: str) -> str:
    if not name.replace("_", "").isalnum():
        raise ValueError(f"Unsafe SQL identifier: {name}")
    return name


def import_snapshot(path: Path) -> dict[str, int]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if payload.get("format") != "laith-press-postgres-migration-v1":
        raise ValueError("Unsupported migration snapshot")
    tables = payload.get("tables") or {}

    db.init_db()
    conn = db.get_connection()
    counts: dict[str, int] = {}
    try:
        for table in TABLE_ORDER:
            rows = tables.get(table) or []
            if not rows:
                counts[table] = 0
                continue
            table_name = _safe_ident(table)
            inserted = 0
            for row in rows:
                if not isinstance(row, dict) or not row:
                    continue
                columns = [_safe_ident(str(c)) for c in row.keys()]
                placeholders = ",".join("?" for _ in columns)
                col_sql = ",".join(f'"{c}"' for c in columns)
                if table == "media" and row.get("file_path"):
                    stored = str(row["file_path"]).replace("\\", "/")
                    prefix = "/data/media/"
                    if stored.startswith(prefix):
                        row = dict(row)
                        row["file_path"] = str((settings.storage_dir / stored[len(prefix):]).resolve())
                values = tuple(row[c] for c in row.keys())
                cur = conn.execute(
                    f'INSERT INTO "{table_name}" ({col_sql}) VALUES ({placeholders}) ON CONFLICT DO NOTHING',
                    values,
                )
                if cur.rowcount > 0:
                    inserted += 1
            counts[table] = inserted

        # Explicit IDs came from the old system. Move every identity sequence past
        # the imported maximum so new rows cannot collide.
        for table in IDENTITY_TABLES:
            table_name = _safe_ident(table)
            conn.execute(
                f"""
                SELECT setval(
                    pg_get_serial_sequence('{table_name}', 'id'),
                    COALESCE(MAX(id), 1),
                    MAX(id) IS NOT NULL
                ) AS sequence_value
                FROM "{table_name}"
                """
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return counts


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--file",
        default=str(Path(__file__).resolve().parent / "migration" / "legacy_export.json"),
    )
    args = parser.parse_args()
    counts = import_snapshot(Path(args.file).expanduser().resolve())
    print("LEGACY DATA IMPORTED INTO POSTGRESQL")
    for table in TABLE_ORDER:
        print(f"- {table}: {counts.get(table, 0)} inserted")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
