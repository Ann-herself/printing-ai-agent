import importlib
import sys
import types

try:
    import psycopg  # noqa: F401
except ModuleNotFoundError:
    fake = types.ModuleType("psycopg")
    fake.Cursor = object
    fake.IntegrityError = type("IntegrityError", (Exception,), {})
    fake.connect = lambda *a, **k: None
    rows = types.ModuleType("psycopg.rows")
    rows.dict_row = object()
    sys.modules["psycopg"] = fake
    sys.modules["psycopg.rows"] = rows

postgres_compat = importlib.import_module("postgres_compat")
_prepare_sql = postgres_compat._prepare_sql
_qmark_to_psycopg = postgres_compat._qmark_to_psycopg


def test_qmark_translation_ignores_literals():
    sql = "SELECT '?' AS literal, id FROM messages WHERE phone=? AND content='why?'"
    converted = _qmark_to_psycopg(sql)
    assert converted == "SELECT '?' AS literal, id FROM messages WHERE phone=%s AND content='why?'"


def test_insert_or_ignore_becomes_postgres_conflict_and_returning():
    sql, wants_id = _prepare_sql("INSERT OR IGNORE INTO messages(phone,created_at) VALUES (?, ?)")
    assert "INSERT INTO messages" in sql
    assert "ON CONFLICT DO NOTHING" in sql
    assert sql.endswith("RETURNING id")
    assert wants_id is True


def test_admin_session_does_not_expect_identity():
    sql, wants_id = _prepare_sql("INSERT INTO admin_sessions(admin_phone,updated_at) VALUES (?, ?)")
    assert "RETURNING id" not in sql
    assert wants_id is False


def test_begin_immediate_is_normalized():
    sql, _ = _prepare_sql("BEGIN IMMEDIATE")
    assert sql == "BEGIN"
