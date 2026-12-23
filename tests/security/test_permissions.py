"""Every route of every service, called without a token and with each role (SEC-01, SEC-02)."""

import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml
from account_service.main import service as account_service
from dtps_kit.auth import PERMISSIONS, ROLES
from dtps_kit.ids import new_id
from dtps_kit.service import Service
from fastapi.dependencies.models import Dependant
from fastapi.routing import APIRoute
from identity_service.main import service as identity_service
from ledger_service.main import service as ledger_service
from notification_service.main import service as notification_service
from reconciliation_service.main import service as reconciliation_service
from reporting_service.main import service as reporting_service
from risk_service.main import service as risk_service
from support import ORIGIN, PEM, as_service, running, signed_in
from transaction_service.main import service as transaction_service

CONTRACTS = Path(__file__).resolve().parents[2] / "shared/api-contracts"
OPEN = {"public", "refresh-cookie", "client-credentials"}
PREFIXES = {"user": "usr", "account": "acc", "transaction": "txn", "journal": "jrn", "approval": "apr"}
UNUSED = "postgresql+psycopg://nobody@postgres/none"
SERVICES: dict[str, tuple[Service, dict[str, Any]]] = {
    "identity": (identity_service, {"signing_key": PEM, "allowed_origins": [ORIGIN]}),
    "account": (account_service, {}),
    "ledger": (ledger_service, {}),
    "transaction": (transaction_service, {}),
    "notification": (notification_service, {}),
    "reporting": (reporting_service, {"s3_access_key": "x", "s3_secret_key": "x"}),
    "risk": (risk_service, {}),
    "reconciliation": (reconciliation_service, {"ledger_database_url": UNUSED, "transaction_database_url": UNUSED}),
}


def guards(dependant: Dependant) -> Iterator[Any]:
    for dependency in dependant.dependencies:
        if hasattr(dependency.call, "permission"):
            yield dependency.call
        yield from guards(dependency)


def declared(service: Service) -> dict[tuple[str, str], list[str]]:
    return {
        (method, route.path): [guard.permission for guard in guards(route.dependant)]
        for router in service.routers
        for route in router.routes
        if isinstance(route, APIRoute)
        for method in route.methods or ()
    }


def contract(name: str) -> dict[tuple[str, str], str]:
    paths = yaml.safe_load((CONTRACTS / f"{name}.yaml").read_text("utf-8"))["paths"]
    methods = {"get", "post", "put", "patch", "delete"}
    return {(m.upper(), p): o["x-permission"] for p, ops in paths.items() for m, o in ops.items() if m in methods}


def example_url(path: str) -> str:
    def identifier(match: re.Match[str]) -> str:
        value = new_id().hex
        return f"{PREFIXES[match[1]]}_{value}" if match[1] in PREFIXES else value

    return re.sub(r"\{(\w+)_id\}", identifier, path)


@pytest.mark.docker
@pytest.mark.parametrize("name", SERVICES)
async def test_routes_match_the_contract_and_refuse_everyone_else(name: str) -> None:
    service, settings = SERVICES[name]
    async with running(service, **settings) as app:
        found = declared(service)
        expected = {k: [v] for k, v in contract(name).items()}
        assert found == expected, "each route has exactly the one permission of its contract"

        for (method, path), (permission,) in found.items():
            if permission in OPEN:
                continue
            url = example_url(path)
            body: Any = {} if method in {"POST", "PUT", "PATCH"} else None

            async def status(headers: dict[str, str], request: Any = (method, url), body: Any = body) -> int:
                return int((await app.http.request(*request, json=body, headers=headers)).status_code)

            where = f"{method} {path}"
            assert await status({}) == 401, where
            if path.startswith("/internal/"):
                assert await status(as_service(service.name, "other:scope")) == 403, where
                assert await status(as_service("other-service", permission)) == 401, where
                assert await status(signed_in(*ROLES)) == 401, f"{where} must refuse users"
                assert await status(as_service(service.name, permission)) not in {401, 403, 500}, where
                continue
            assert await status(as_service(service.name, permission)) == 401, f"{where} must refuse services"
            assert await status(signed_in()) == 403, f"{where} without a role"
            for role in sorted(ROLES):
                answer = await status(signed_in(role))
                if role in PERMISSIONS[permission]:
                    assert answer not in {401, 403, 500}, f"{where} for {role}"
                else:
                    assert answer == 403, f"{where} for {role}"


def test_only_expected_routes_need_no_token() -> None:
    paths = {p for n in SERVICES for (_, p), permission in contract(n).items() if permission in OPEN}
    assert {p for p in paths if p.startswith("/internal/")} == {"/internal/v1/service-token"}
    assert all(p.startswith(("/api/v1/auth/", "/api/v1/users", "/.well-known/", "/internal/")) for p in paths)
