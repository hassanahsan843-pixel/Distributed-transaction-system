"""The first migration of each service is exactly the design in the Blueprint."""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
BLUEPRINT = (ROOT / "docs/implementation/TECHNICAL-BLUEPRINT.md").read_text("utf-8")
MIGRATIONS = sorted(ROOT.glob("services/*/src/*/migrations/v0001_initial.sql"))


@pytest.mark.parametrize("path", MIGRATIONS, ids=lambda p: p.parts[-5])
def test_initial_migration_matches_the_design(path: Path) -> None:
    database = path.parts[-3].replace("_service", "_db")
    blocks = re.findall(r"```sql\n-- db: ([^\n]*)\n(.*?)```", BLUEPRINT, re.S)
    design = "".join(b for names, b in blocks if names == "all" or database in names.split(", "))
    assert path.read_text("utf-8").split("\n", 1)[1] == design
