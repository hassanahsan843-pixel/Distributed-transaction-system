"""After a restart, a request can reach the address of another service. It must not get a final answer there."""

import httpx
import pytest
from dtps_kit.web import create_app
from fastapi import APIRouter

calls: list[str] = []
router = APIRouter()


@router.post("/api/v1/transactions")
async def handle() -> None:
    calls.append("called")


async def ready() -> None:
    return None


@pytest.mark.parametrize(
    ("meant", "path", "status"),
    [
        ("transaction", "/api/v1/transactions", 200),
        ("transaction-service", "/api/v1/transactions", 200),
        (None, "/api/v1/transactions", 200),
        ("account", "/api/v1/transactions", 503),
        ("ledger-service", "/internal/v1/holds", 503),
        ("transaction", "/api/v1/nothing", 404),
    ],
)
async def test_only_the_right_service_answers(meant: str | None, path: str, status: int) -> None:
    calls.clear()
    transport = httpx.ASGITransport(app=create_app("transaction-service", [router], ready))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        answer = await http.post(path, headers={"X-DTPS-Service": meant} if meant else {})
    assert answer.status_code == status
    assert calls == (["called"] if status == 200 else [])
