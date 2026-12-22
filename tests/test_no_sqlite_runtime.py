from pathlib import Path


def test_runtime_python_does_not_import_sqlite():
    root = Path(__file__).resolve().parents[1]
    runtime_files = [
        root / "database.py",
        root / "postgres_compat.py",
        root / "main.py",
        root / "admin_agent.py",
        root / "bootstrap.py",
    ]
    combined = "\n".join(p.read_text(encoding="utf-8") for p in runtime_files)
    assert "import sqlite3" not in combined
    assert "PRAGMA " not in combined
