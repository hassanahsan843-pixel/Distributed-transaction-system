"""Checks API and event contracts against the rules in the Technical Blueprint."""

import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml
from jsonschema import Draft202012Validator, FormatChecker
from openapi_spec_validator import validate
from referencing import Registry, Resource

ROOT = Path(__file__).resolve().parents[2]
API = ROOT / "shared/api-contracts"
EVENTS = ROOT / "shared/event-schemas"
BLUEPRINT = (ROOT / "docs/implementation/TECHNICAL-BLUEPRINT.md").read_text(encoding="utf-8")
SERVICES = sorted(p.stem for p in API.glob("*.yaml") if p.stem != "common")
IDEMPOTENT = {
    "/api/v1/accounts",
    "/api/v1/transactions",
    "/api/v1/transactions/{}/reverse",
    "/api/v1/deposits",
    "/api/v1/adjustments",
}
METHODS = {"get", "post", "put", "patch", "delete"}


def load(name: str) -> dict[str, Any]:
    document: dict[str, Any] = yaml.safe_load((API / f"{name}.yaml").read_text(encoding="utf-8"))
    return document


def operations() -> Iterator[tuple[str, str, str, dict[str, Any]]]:
    for service in SERVICES:
        for path, item in load(service)["paths"].items():
            for method, operation in item.items():
                if method in METHODS:
                    yield service, method, re.sub(r"{\w+}", "{}", path), operation


def has_parameter(operation: dict[str, Any], name: str) -> bool:
    return any(p.get("$ref", "").endswith(f"/{name}") for p in operation["parameters"])


@pytest.mark.parametrize("service", SERVICES)
def test_openapi_is_valid(service: str) -> None:
    validate(load(service), base_uri=(API / f"{service}.yaml").as_uri())


def test_operation_ids_are_unique() -> None:
    ids = [op["operationId"] for *_, op in operations()]
    assert len(ids) == len(set(ids))


def test_every_operation_declares_a_permission() -> None:
    assert not [op["operationId"] for *_, op in operations() if not op.get("x-permission")]


def test_public_operations_are_the_approved_ones() -> None:
    public = {op["operationId"] for *_, op in operations() if op["security"] == []}
    assert public == {
        "registerUser", "verifyEmail", "resendVerification", "login", "requestPasswordReset",
        "confirmPasswordReset", "issueServiceToken", "getJwks",
    }  # fmt: skip


def test_idempotency_key_is_required_exactly_where_specified() -> None:
    keyed = {p for _, m, p, op in operations() if m == "post" and has_parameter(op, "IdempotencyKey")}
    assert keyed == IDEMPOTENT


def test_internal_paths_are_marked_internal() -> None:
    for _, _, path, op in operations():
        needs_service_token = path.startswith("/internal/") and op["operationId"] != "issueServiceToken"
        assert bool(op.get("x-internal")) == needs_service_token, path


def test_request_objects_refuse_unknown_fields() -> None:
    for _, _, path, op in operations():
        schema = op.get("requestBody", {}).get("content", {}).get("application/json", {}).get("schema", {})
        if schema.get("type") == "object":
            assert schema["additionalProperties"] is False, path


def test_paths_match_the_blueprint() -> None:
    section = BLUEPRINT.split("### 4.3 Public endpoints")[1].split("### 4.4")[0]
    later = re.compile(r"/(risk|reviews|admin/reconciliation|reports|analytics|ops/health|ops/metrics)\b|/statements$")
    documented = {
        (m.lower(), "/api/v1" + re.sub(r"{\w+}", "{}", p))
        for m, p in re.findall(r"`(GET|POST|PUT|PATCH|DELETE) (/[^`]+)`", section)
        if not later.search(p)
    }
    internal = BLUEPRINT.split("### 4.5 Internal endpoints")[1].split("## 5.")[0]
    documented |= {
        (m.lower(), re.sub(r"{\w+}", "{}", p))
        for m, p in re.findall(r"`(GET|POST) (/internal/[^`]+)` \((?:Account|Ledger|Identity)\)", internal)
    }
    contract = {(m, p) for _, m, p, _ in operations() if not p.startswith("/.well-known")}
    assert contract == documented


# --- events ---------------------------------------------------------------

SCHEMAS = {p: json.loads(p.read_text(encoding="utf-8")) for p in sorted(EVENTS.glob("*/v*.json"))}
REGISTRY: Registry[Any] = Registry().with_resources([(s["$id"], Resource.from_contents(s)) for s in SCHEMAS.values()])
EVENT_FILES = [p for p in SCHEMAS if p.parent.name not in {"common", "envelope"}]


@pytest.mark.parametrize("path", EVENT_FILES, ids=lambda p: p.parent.name)
def test_event_schema_and_example(path: Path) -> None:
    schema = SCHEMAS[path]
    Draft202012Validator.check_schema(schema)
    assert schema["title"] == path.parent.name == schema["properties"]["event_type"]["const"]
    validator = Draft202012Validator(schema, registry=REGISTRY, format_checker=FormatChecker())
    for example in schema["examples"]:
        validator.validate(example)
        broken = {**example, "data": {}}
        assert not validator.is_valid(broken), "schema accepts an event without data"


def test_events_match_the_catalogue() -> None:
    section = BLUEPRINT.split("### 5.4 Catalogue")[1].split("### 5.5")[0]
    catalogue = set(re.findall(r"`([a-z]+\.[a-z_]+)`", section))
    later_phases = {e for e in catalogue if e.split(".")[0] in {"risk", "reconciliation"}}
    assert {p.parent.name for p in EVENT_FILES} == catalogue - later_phases


def test_events_carry_no_personal_data() -> None:
    forbidden = {"email", "full_name", "password", "token", "secret", "phone"}
    for path in EVENT_FILES:
        assert not forbidden & set(SCHEMAS[path]["properties"]["data"]["properties"]), path.parent.name


def test_transaction_statuses_agree_everywhere() -> None:
    contract = set(load("transaction")["components"]["schemas"]["TransactionStatus"]["enum"])
    srs = (ROOT / "docs/srs/SRS.md").read_text(encoding="utf-8")
    documented = set(re.findall(r"^\| `([A-Z_]+)` \| (?:No|Yes)", srs.split("### 4.2")[1].split("### 4.3")[0], re.M))
    rows = BLUEPRINT.split("INSERT INTO transaction_transitions VALUES")[1].split(";")[0]
    database = set(re.findall(r"'([A-Z_]+)'", rows))
    assert contract == documented == database
