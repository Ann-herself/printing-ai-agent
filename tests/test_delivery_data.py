"""The public source must support deployments without bundled customer data."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_public_ignore_rules_cover_private_data():
    for filename in (".gitignore", ".dockerignore"):
        rules = (ROOT / filename).read_text(encoding="utf-8").splitlines()
        for entry in (".env", "migration/", "reference/", "storage/", "*.key", "*.pem", "*.xlsx", "*.ogg"):
            assert entry in rules


def test_public_environment_disables_automatic_data_import():
    template = (ROOT / ".env.example").read_text(encoding="utf-8")
    assert "BOOTSTRAP_LEGACY_SNAPSHOT=false" in template
    assert "BOOTSTRAP_MASTER_DATA=false" in template
    assert "ADMIN_1_NUMBER=\n" in template
    assert "ADMIN_2_NUMBER=\n" in template
