"""Safe PostgreSQL schema/readiness smoke check."""
from __future__ import annotations

import database as db

EXPECTED = {
    "customers", "messages", "products", "prices", "admin_rules", "knowledge", "media",
    "orders", "pending_admin_questions", "conversations", "admin_actions", "reminders",
    "system_events", "admin_sessions", "pending_confirmations", "webhook_jobs",
    "product_suggestions", "schema_meta",
}


def main() -> int:
    db.init_db()
    conn = db.get_connection()
    try:
        rows = conn.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_schema=current_schema()"
        ).fetchall()
        found = {row["table_name"] for row in rows}
        missing = sorted(EXPECTED - found)
        if missing:
            print("POSTGRES SMOKE FAILED: missing tables: " + ", ".join(missing))
            return 1
        counts = {}
        for table in ("customers", "messages", "products", "knowledge", "media", "webhook_jobs"):
            row = conn.execute(f'SELECT COUNT(*) AS count FROM "{table}"').fetchone()
            counts[table] = int(row["count"])
        version = conn.execute("SELECT version() AS version").fetchone()["version"]
        print("POSTGRES SMOKE PASSED")
        print("- server: " + str(version).split(",")[0])
        for key, value in counts.items():
            print(f"- {key}: {value}")
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
