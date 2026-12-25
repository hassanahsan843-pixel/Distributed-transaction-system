"""Checks that the specifications are consistent with each other."""

import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
DOCS = sorted(p for p in [*ROOT.glob("docs/**/*.md"), *ROOT.glob("*.md")] if p.is_file())
CORE = [
    ROOT / "docs/srs/SRS.md",
    ROOT / "docs/architecture/C4-ARCHITECTURE.md",
    ROOT / "docs/implementation/TECHNICAL-BLUEPRINT.md",
    ROOT / "docs/implementation/IMPLEMENTATION-PLAN.md",
]
FENCE = re.compile(r"```.*?```", re.S)

# prefix: (pattern of a definition, pattern of a reference)
IDS = {
    name: (re.compile(definition, re.M), re.compile(reference))
    for name, definition, reference in [
        ("BR", r"^\| (BR-\d+)", r"\bBR-\d+"),
        ("AC", r"^\| (AC-\d+)", r"\bAC-\d+"),
        ("FS", r"^\| (FS-\d+)", r"\bFS-\d+"),
        ("CC", r"^\| (CC-\d+)", r"\bCC-\d+"),
        ("INV", r"^\| (INV-\d+)", r"\bINV-\d+"),
        ("RB", r"^\| (RB-\d+)", r"\bRB-\d+"),
        ("ADR", r"^### (ADR-\d+)", r"\bADR-\d+"),
        ("UC", r"^### (UC-\d+)", r"\bUC-\d+"),
        ("T", r"^\| (T-\d+)", r"\bT-\d\d\b"),
        ("SEC", r"^\| (SEC-\d+)", r"\bSEC-\d+"),
        ("NFR", r"^\| (NFR-[A-Z]+-\d+)", r"\bNFR-[A-Z]+-\d+"),
        ("FR", r"(?:\| |\*\*)(FR-\d+\.\d+)", r"\bFR-\d+\.\d+"),
    ]
}


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def slug(heading: str) -> str:
    text = re.sub(r"[`*]", "", heading.strip().lower())
    return re.sub(r"[^\w\s-]", "", text).replace(" ", "-")


def anchors(path: Path) -> set[str]:
    body = FENCE.sub("", read(path))
    return {slug(m) for m in re.findall(r"^#+ (.+)$", body, re.M)}


@pytest.mark.parametrize("path", DOCS, ids=lambda p: p.name)
def test_relative_links_resolve(path: Path) -> None:
    broken = []
    for link in re.findall(r"\]\(([^)]+)\)", FENCE.sub("", read(path))):
        if re.match(r"[a-z]+:", link):
            continue
        target, _, anchor = link.partition("#")
        file = (path.parent / target).resolve() if target else path
        missing_anchor = anchor and file.suffix == ".md" and anchor not in anchors(file)
        if not file.exists() or missing_anchor:
            broken.append(link)
    assert not broken


@pytest.mark.parametrize("prefix", IDS)
def test_every_referenced_id_is_defined(prefix: str) -> None:
    definition, reference = IDS[prefix]
    defined = set(definition.findall("\n".join(read(p) for p in CORE)))
    used = set(reference.findall("\n".join(read(p) for p in DOCS)))
    assert defined, f"no {prefix} definitions found"
    assert used <= defined, f"undefined: {sorted(used - defined)}"


def test_every_acceptance_criterion_has_evidence_that_exists() -> None:
    page = ROOT / "docs/ACCEPTANCE.md"
    rows = dict(re.findall(r"^\| (AC-\d+) \| (.+) \|$", read(page), re.M))
    assert set(rows) == set(IDS["AC"][0].findall(read(ROOT / "docs/srs/SRS.md")))
    for number, row in rows.items():
        files = [ROOT / name for name in re.findall(r"`([\w./-]+/[\w./-]+)`", row)]
        assert files or "](" in row, f"{number} names nothing"
        assert not [f for f in files if not f.exists()], number
        tests = "\n".join(read(f) for f in files if f.is_file())
        assert not [t for t in re.findall(r"`(test_\w+)`", row) if f"def {t}(" not in tests], number


def test_json_examples_parse() -> None:
    blocks = [b for p in DOCS for b in re.findall(r"```json\n(.*?)```", read(p), re.S)]
    assert blocks
    for block in blocks:
        json.loads(block)


def test_adr_files_match_overview() -> None:
    overview = set(re.findall(r"^### (ADR-\d+)", read(CORE[1]), re.M))
    files = {p.name[:7] for p in (ROOT / "docs/adr").glob("ADR-*.md")}
    index = set(re.findall(r"^\| \[(ADR-\d+)\]", read(ROOT / "docs/adr/README.md"), re.M))
    assert overview <= files
    assert files == index
