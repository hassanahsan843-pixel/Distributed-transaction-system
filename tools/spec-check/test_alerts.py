"""Alerts, their design, their tests and their runbooks belong together."""

import re
from pathlib import Path

import yaml
from test_dashboards import exported

ROOT = Path(__file__).resolve().parents[2]
MONITORING, RUNBOOKS = ROOT / "infrastructure/monitoring", ROOT / "docs/runbooks"
RULES = [r for g in yaml.safe_load((MONITORING / "alerts.yaml").read_text("utf-8"))["groups"] for r in g["rules"]]
WORDS = {
    "sum",
    "max",
    "rate",
    "increase",
    "time",
    "absent_over_time",
    "histogram_quantile",
    "clamp_min",
    "up",
    "or",
    "and",
    "unless",
    "by",
    "on",
}


def test_the_design_lists_every_alert_with_its_severity_and_runbook() -> None:
    design = (ROOT / "docs/implementation/TECHNICAL-BLUEPRINT.md").read_text("utf-8")
    table = design.split("### 15.5 Alerts")[1].split("### 15.6")[0]
    listed = {
        name: (severity, book)
        for name, severity, book in re.findall(r"^\| `(\w+)` \|.*\| (.+?) \| (RB-\d+) \|$", table, re.M)
    }
    variants = {"ErrorBudgetBurnsFast": "ApiErrorRateHigh", "DlqNotEmptyForMoneyOrAudit": "DlqNotEmpty"}
    for rule in RULES:
        name = variants.get(rule["alert"], rule["alert"])
        severity, book = listed[name]
        assert rule["labels"]["severity"] in severity.lower(), rule["alert"]
        assert rule["labels"]["runbook"] == book, rule["alert"]
    assert set(listed) == {r["alert"] for r in RULES} - set(variants)


def test_every_alert_is_tested_and_its_runbook_names_it() -> None:
    tests = yaml.safe_load((MONITORING / "alerts_test.yaml").read_text("utf-8"))["tests"]
    checks = [c for t in tests for c in t["alert_rule_test"]]
    for rule in RULES:
        name = rule["alert"]
        assert {bool(c["exp_alerts"]) for c in checks if c["alertname"] == name} == {True, False}, name
        (book,) = RUNBOOKS.glob(f"{rule['labels']['runbook']}-*.md")
        assert f"`{name}`" in book.read_text("utf-8"), f"{book.name} does not mention {name}"


def test_alerts_and_runbooks_ask_for_metrics_that_exist() -> None:
    questions = {r["alert"]: r["expr"] for r in RULES}
    for book in RUNBOOKS.glob("RB-*.md"):
        for n, question in enumerate(re.findall(r"```promql\n(.*?)```", book.read_text("utf-8"), re.S)):
            questions[f"{book.name} {n}"] = question
    for name, question in questions.items():
        plain = re.sub(r"\{[^}]*\}|\[[^]]*\]|\b(by|on) \([^)]*\)|\"[^\"]*\"", "", question)
        asked = set(re.findall(r"[a-z_]{2,}", plain)) - WORDS - {"topk"}
        assert asked <= exported(), f"{name}: {asked - exported()}"
