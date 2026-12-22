"""Create a PostgreSQL custom-format backup using pg_dump."""

from __future__ import annotations

import argparse
import subprocess
from datetime import datetime
from pathlib import Path

from config import settings


def backup(destination: str | None = None) -> str:
    target = Path(destination or f"backups/printing_agent_{datetime.now().strftime('%Y%m%d_%H%M%S')}.dump").resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["pg_dump", "--format=custom", "--no-owner", "--file", str(target), settings.database_url],
        check=True,
        timeout=300,
    )
    if not target.is_file() or target.stat().st_size == 0:
        raise RuntimeError("pg_dump produced an empty backup")
    return str(target)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output")
    args = parser.parse_args()
    print(backup(args.output))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
