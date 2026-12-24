"""The migrations of each service are exactly the design in the Blueprint."""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
BLUEPRINT = (ROOT / "docs/implementation/TECHNICAL-BLUEPRINT.md").read_text("utf-8")
MIGRATIONS = sorted(ROOT.glob("services/*/src/*/migrations/v*.sql"))


@pytest.mark.parametrize("path", MIGRATIONS, ids=lambda p: f"{p.parts[-5]}-{p.stem}")
def test_migration_matches_the_design(path: Path) -> None:
    database = path.parts[-3].replace("_service", "_db")
    # The first migration has the plain name of the database, a later one also its number
    number = path.stem[1:5]
    if number != "0001":
        database += f" ({number})"
    blocks = re.findall(r"```sql\n-- db: ([^\n]*)\n(.*?)```", BLUEPRINT, re.S)
    design = "".join(b for names, b in blocks if (names == "all" and number == "0001") or database in names.split(", "))
    assert path.read_text("utf-8").split("\n", 1)[1] == design
