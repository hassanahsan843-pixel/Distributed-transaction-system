"""A dashboard that asks for a metric nobody has would show an empty panel for ever."""

import json
import re
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
BOARDS = sorted((ROOT / "infrastructure/monitoring/dashboards").glob("*.json"))
WORDS = {"sum", "max", "rate", "increase", "by", "or", "vector", "time", "histogram_quantile", "up"}


def exported() -> set[str]:
    """Names of all metrics in the code, as Prometheus shows them."""
    names = set()
    for path in ROOT.glob("s*/*/src/**/*.py"):
        for kind, name in re.findall(r"\b(Counter|Gauge|Histogram)\(\s*\"(\w+)\"", path.read_text("utf-8")):
            names |= {f"{name}_bucket", f"{name}_sum", f"{name}_count"} if kind == "Histogram" else {name}
    # The backup writes its few numbers by itself
    backup = (ROOT / "infrastructure/backup").glob("*.py")
    return names | {
        n for p in backup for n in re.findall(r'"(backup_\w+_(?:timestamp|waiting))"', p.read_text("utf-8"))
    }


@pytest.mark.parametrize("path", BOARDS, ids=lambda p: p.stem)
def test_panels_ask_for_metrics_that_exist(path: Path) -> None:
    board: dict[str, Any] = json.loads(path.read_text("utf-8"))
    assert board["uid"] == path.stem
    known = exported()
    for panel in board["panels"]:
        for target in panel["targets"]:
            plain = re.sub(r"\{[^}]*\}|\[[^]]*\]|by \([^)]*\)|\"[^\"]*\"", "", target["expr"])
            asked = set(re.findall(r"[a-z_]{2,}", plain)) - WORDS
            assert asked <= known, f"{panel['title']}: {asked - known}"
            assert asked or "up{" in target["expr"], panel["title"]


def test_the_design_lists_exactly_the_metrics_that_exist() -> None:
    design = (ROOT / "docs/implementation/TECHNICAL-BLUEPRINT.md").read_text("utf-8")
    table = design.split("### 15.1 Metrics")[1].split("### 15.2")[0]
    listed = set(re.findall(r"`([a-z_]+)`", table.split("|---|---|")[1].split("\n\n")[0]))
    exist = {re.sub(r"_(bucket|sum|count)$", "", n) for n in exported()}
    assert listed == exist


def test_there_are_dashboards() -> None:
    assert {p.stem for p in BOARDS} == {"dtps-transactions", "dtps-platform"}
