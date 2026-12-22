"""Small PostgreSQL compatibility layer for the existing data-access helpers.

The application is PostgreSQL-only at runtime.  The wrapper intentionally keeps the
old ``conn.execute(... ? ...)`` calling style so the business layer can stay compact,
while psycopg handles the real PostgreSQL connection underneath.
"""

from __future__ import annotations

import re
from typing import Any, Iterable

import psycopg
from psycopg.rows import dict_row


_IDENTITY_TABLES = {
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
    "pending_confirmations",
    "webhook_jobs",
    "product_suggestions",
}


def _qmark_to_psycopg(sql: str) -> str:
    """Convert SQLite-style ? parameters to psycopg %s outside quoted strings."""
    out: list[str] = []
    quote: str | None = None
    i = 0
    while i < len(sql):
        ch = sql[i]
        if quote:
            out.append(ch)
            if ch == quote:
                # SQL escapes a quote by doubling it.
                if i + 1 < len(sql) and sql[i + 1] == quote:
                    out.append(sql[i + 1])
                    i += 1
                else:
                    quote = None
            i += 1
            continue
        if ch in {"'", '"'}:
            quote = ch
            out.append(ch)
        elif ch == "?":
            out.append("%s")
        else:
            out.append(ch)
        i += 1
    return "".join(out)


def _prepare_sql(sql: str) -> tuple[str, bool]:
    raw = (sql or "").strip()
    if not raw:
        return raw, False

    if raw.upper() == "BEGIN IMMEDIATE":
        return "BEGIN", False

    ignore_conflict = bool(re.match(r"(?is)^INSERT\s+OR\s+IGNORE\s+INTO\s+", raw))
    if ignore_conflict:
        raw = re.sub(r"(?is)^INSERT\s+OR\s+IGNORE\s+INTO\s+", "INSERT INTO ", raw, count=1)

    raw = raw.rstrip().rstrip(";").rstrip()
    if ignore_conflict and not re.search(r"(?is)\bON\s+CONFLICT\b", raw):
        raw += " ON CONFLICT DO NOTHING"

    match = re.match(r"(?is)^INSERT\s+INTO\s+([A-Za-z_][A-Za-z0-9_]*)\b", raw)
    wants_id = bool(match and match.group(1).lower() in _IDENTITY_TABLES and not re.search(r"(?is)\bRETURNING\b", raw))
    if wants_id:
        raw += " RETURNING id"

    return _qmark_to_psycopg(raw), wants_id


class CursorCompat:
    def __init__(self, cursor: psycopg.Cursor):
        self._cursor = cursor
        self.lastrowid: int | None = None

    @property
    def rowcount(self) -> int:
        return int(self._cursor.rowcount)

    def execute(self, sql: str, params: Iterable[Any] | None = None) -> "CursorCompat":
        prepared, wants_id = _prepare_sql(sql)
        self.lastrowid = None
        self._cursor.execute(prepared, tuple(params or ()))
        if wants_id:
            row = self._cursor.fetchone()
            if row:
                value = row.get("id") if isinstance(row, dict) else row[0]
                self.lastrowid = int(value) if value is not None else None
        return self

    def executemany(self, sql: str, seq_of_params: Iterable[Iterable[Any]]) -> "CursorCompat":
        prepared, wants_id = _prepare_sql(sql)
        if wants_id:
            # executemany + RETURNING is not needed by this project; avoid silently
            # discarding generated IDs.
            prepared = re.sub(r"(?is)\s+RETURNING\s+id\s*$", "", prepared)
        self._cursor.executemany(prepared, [tuple(p) for p in seq_of_params])
        self.lastrowid = None
        return self

    def fetchone(self):
        return self._cursor.fetchone()

    def fetchall(self):
        return self._cursor.fetchall()

    def __iter__(self):
        return iter(self._cursor)

    def close(self) -> None:
        self._cursor.close()


class PostgresConnection:
    def __init__(self, database_url: str):
        self._conn = psycopg.connect(database_url, row_factory=dict_row, autocommit=False, connect_timeout=10)

    def cursor(self) -> CursorCompat:
        return CursorCompat(self._conn.cursor(row_factory=dict_row))

    def execute(self, sql: str, params: Iterable[Any] | None = None) -> CursorCompat:
        cursor = self.cursor()
        return cursor.execute(sql, params)

    def commit(self) -> None:
        self._conn.commit()

    def rollback(self) -> None:
        self._conn.rollback()

    def close(self) -> None:
        self._conn.close()

    @property
    def closed(self) -> bool:
        return bool(self._conn.closed)

    def __enter__(self) -> "PostgresConnection":
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        if exc_type is None:
            self.commit()
        else:
            self.rollback()
        return False


IntegrityError = psycopg.IntegrityError
