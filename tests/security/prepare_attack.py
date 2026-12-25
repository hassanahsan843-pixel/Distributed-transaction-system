"""Signs in a person with every role, and makes things worth attacking. Run by scripts/attack.sh.

The scanner invents values from the contract, and nearly all are refused as invalid before they reach any logic. So
it gets a copy of the contracts whose examples are real accounts, transfers, reports and requests.
"""
# ruff: noqa: S101

import asyncio
import json
import sys
import uuid
from pathlib import Path
from typing import Any

import httpx
import yaml
from dtps_kit.auth import ROLES
from e2e.client import (
    GATEWAY,
    PASSWORD,
    Person,
    administrator,
    customer,
    employee,
    finished,
    funded_account,
    reset_limits,
    transfer,
    until,
)

CONTRACTS = Path("shared/api-contracts")
# These would end the sign-in of the attacker, and then every later attack stops at the door
LEFT_OUT = ("/api/v1/auth/logout", "/api/v1/auth/logout-all", "/internal/")


def key() -> dict[str, str]:
    return {"Idempotency-Key": uuid.uuid4().hex}


async def objects(attacker: Person, finance: Person, admin: Person) -> dict[str, Any]:
    """One of each thing that has an identifier. The attacker, who has every role, may open all of them."""
    a = await funded_account(attacker, finance, "1000.00")
    b, spare = await funded_account(attacker, finance, "10.00"), await funded_account(attacker, finance, "0.00")
    sent = (await attacker.post("/api/v1/transactions", transfer(a, b, "1.00"), **key())).json()["id"]
    done = await finished(attacker, sent)
    assert done["status"] == "COMPLETED"
    period = {"period_from": "2026-01-01", "period_to": "2026-01-31", "format": "CSV"}
    report = await attacker.post(f"/api/v1/accounts/{a}/statements", period)
    assert report.status_code == 202, report.text
    run = await attacker.post("/api/v1/admin/reconciliation/run")
    assert run.status_code in {202, 409}, run.text
    runs = (await attacker.get("/api/v1/admin/reconciliation")).json()["items"]
    limits = {"per_transfer_limit": "20000.00", "daily_limit": "50000.00", "reason": "Attack scan"}
    version = {"If-Match": (await attacker.get(f"/api/v1/accounts/{b}")).headers["etag"]}
    asked = await admin.post(f"/api/v1/admin/accounts/{b}/limits", limits, **version)
    assert asked.status_code in {200, 202}, asked.text
    body = {
        "account_id": b,
        "direction": "CREDIT_CUSTOMER",
        "amount": "1.00",
        "currency": "USD",
        "reason": "Attack scan",
    }
    adjustment = await finance.post("/api/v1/adjustments", body, **key())
    assert adjustment.status_code == 202, adjustment.text

    async def message() -> Any:
        items = (await attacker.get("/api/v1/notifications")).json()["items"]
        return items[0]["id"] if items else None

    async def first(path: str) -> str | None:
        items = (await attacker.get(path)).json()["items"]
        return str(items[0]["id"]) if items else None

    return {
        "account_id": a,
        "source_account_id": a,
        "destination_account_id": b,
        "spare": spare,
        "account_number": (await attacker.get(f"/api/v1/accounts/{b}")).json().get("account_number"),
        "transaction_id": sent,
        "journal_id": done.get("journal_id"),
        "report_id": report.json()["id"],
        "run_id": runs[0]["id"] if runs else None,
        "notification_id": await until(message, 30),
        "limit_approval": await first("/api/v1/limit-approvals"),
        "transaction_approval": await first("/api/v1/transaction-approvals"),
        "review_id": await first("/api/v1/risk/reviews"),
        "discrepancy_id": await first("/api/v1/admin/reconciliation/discrepancies"),
        "letter_id": await first("/api/v1/ops/dlq"),
        "version": (await attacker.get("/api/v1/risk/models")).json()["items"][0]["version"],
    }


def with_examples(document: dict[str, Any], common: dict[str, Any], known: dict[str, Any]) -> dict[str, Any]:
    """Puts the real values where the contract has a parameter or a field of that name."""

    def resolve(part: dict[str, Any]) -> dict[str, Any]:
        while "$ref" in part:
            source, _, path = part["$ref"].partition("#/")
            part = common if source else document
            for step in path.split("/"):
                part = part[step]
        return part

    def example(schema: dict[str, Any], name: str, values: dict[str, Any]) -> Any:
        schema = resolve(schema)
        if values.get(name) is not None:
            return values[name]
        if "properties" in schema:
            return {n: example(s, n, values) for n, s in schema["properties"].items()}
        for choice in ("oneOf", "anyOf"):
            if choice in schema:
                return example(schema[choice][0], name, values)
        if "enum" in schema:
            return schema["enum"][0]
        if schema.get("type") == "array":
            return [example(schema["items"], name, values)]
        if schema.get("examples"):
            return schema["examples"][0]
        plain = {"integer": schema.get("minimum", 1), "boolean": True}
        formats = {"date": "2026-01-15", "date-time": "2026-01-15T10:00:00Z", "uuid": str(uuid.uuid4())}
        return plain.get(str(schema.get("type")), formats.get(str(schema.get("format")), "Attack scan"))

    paths = {}
    for path, operations in document["paths"].items():
        if path.startswith(LEFT_OUT):
            continue
        values = dict(known)
        if path.endswith(("/suspend", "/reactivate", "/close")):
            values["account_id"] = known["spare"]
        values["approval_id"] = known["limit_approval" if "limit" in path else "transaction_approval"]
        for operation in operations.values():
            if not isinstance(operation, dict):
                continue
            filled = [dict(resolve(p)) for p in operation.get("parameters", [])]
            for parameter in filled:
                if parameter["name"] == "Idempotency-Key":
                    parameter["example"] = uuid.uuid4().hex
                elif parameter.get("required"):
                    parameter["example"] = example(parameter["schema"], parameter["name"], values)
            operation["parameters"] = filled
            for media in operation.get("requestBody", {}).get("content", {}).values():
                media["example"] = example(media["schema"], "", values)
        paths[path] = operations
    return document | {"paths": paths}


def write(folder: Path, known: dict[str, Any], header: str) -> None:
    common = yaml.safe_load((CONTRACTS / "common.yaml").read_text("utf-8"))
    (folder / "api").mkdir(exist_ok=True)
    for contract in CONTRACTS.glob("*.yaml"):
        document = yaml.safe_load(contract.read_text("utf-8"))
        if contract.name != "common.yaml":
            document = with_examples(document, common, known)
        (folder / "api" / contract.name).write_text(yaml.safe_dump(document, sort_keys=False), "utf-8")
    (folder / "examples.json").write_text(json.dumps(known, indent=1), "utf-8")
    (folder / "header").write_text(header, "utf-8")


async def main(folder: Path) -> None:
    await reset_limits()
    async with httpx.AsyncClient(base_url=GATEWAY, timeout=20) as http:
        admin = await administrator(http)
        attacker, victim = await customer(http, admin), await customer(http, admin)
        path = f"/api/v1/admin/users/{attacker.id}"
        version = {"If-Match": (await admin.get(path)).headers["etag"]}
        body = {"roles": sorted(ROLES), "reason": "Attack scan"}
        answer = await http.put(f"{path}/roles", json=body, headers=admin.headers | version)
        assert answer.status_code == 200, answer.text
        assert (await attacker.login()).status_code == 200
        known = await objects(attacker, await employee(http, admin, "FINANCE"), admin)
        known |= {
            "user_id": victim.id,
            "owner_id": attacker.id,
            "email": attacker.email,
            "password": PASSWORD,
            "If-Match": '"1"',
        }
        known |= {"amount": "1.00", "currency": "USD", "roles": ["CUSTOMER"], "type": None}
        assert (await attacker.login()).status_code == 200  # the token counts its 10 minutes from here
    print("without an example:", sorted(k for k, v in known.items() if v is None))
    write(folder, known, attacker.headers["Authorization"])


if __name__ == "__main__":
    asyncio.run(main(Path(sys.argv[1])))
