"""Run safe offline delivery tests. Does not access production PostgreSQL or external APIs."""

from pathlib import Path
import subprocess
import sys


if __name__ == "__main__":
    raise SystemExit(
        subprocess.call([sys.executable, "-m", "pytest", "-q", "tests"], cwd=Path(__file__).resolve().parent)
    )
