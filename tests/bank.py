"""Account, Ledger and Transaction Service together in one process, with real databases and a network that can fail.

Without `risk=True`, every transfer is approved by a stand-in, so that tests of money do not depend on rules.
"""

import asyncio
import json
import random
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Any
from uuid import UUID

import httpx
from account_service.main import service as account_service
from dtps_kit.db import execute, fetch_all
from dtps_kit.ids import decode, encode, new_id
from invariants import Violation, check_ledger, check_transactions
from ledger_service.main import service as ledger_service
from risk_service.main import service as risk_service
from support import Running, as_service, keys, plain_url, running, signed_in
from transaction_service.main import service as transaction_service
from transaction_service.saga import Worker

FINANCE = signed_in("FINANCE")
CHECKER = signed_in("FINANCE")


class Network(httpx.AsyncBaseTransport):
    """Calls the other services directly. `fault` may lose a request or its answer."""

    def __init__(self, hosts: dict[str, httpx.ASGITransport]) -> None:
        self._hosts = hosts
        self.fault: Callable[[httpx.Request], str | None] = lambda _: None
        self.risk_decision = "APPROVE"

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if request.url.host == "identity":
            if request.url.path.startswith("/internal/v1/sessions/"):
                return httpx.Response(200, json={"active": True})
            asked = json.loads(request.content)
            token = keys().service_token("transaction-service", asked["audience"], asked["scopes"])
            return httpx.Response(200, json={"access_token": token, "expires_in": 300})
        fault = self.fault(request)
        if fault == "lose_request":
            raise httpx.ConnectError("lost request")
        if request.url.host == "risk" and "risk" not in self._hosts:
            answer = {"result": self.risk_decision, "mode": "RULES_ONLY", "score": None}
            return httpx.Response(200, json=answer)
        response = await self._hosts[request.url.host].handle_async_request(request)
        content = b"".join([part async for part in response.stream])  # type: ignore[union-attr]
        if fault == "lose_answer":
            raise httpx.ReadTimeout("lost answer")
        return httpx.Response(response.status_code, headers=response.headers, content=content)


class Bank:
    def __init__(
        self, accounts: Running, ledger: Running, transactions: Running, network: Network, risk: Running | None = None
    ) -> None:
        self.risk = risk
        self._delivered: dict[str, int] = {}
        self.accounts, self.ledger, self.transactions, self.network = accounts, ledger, transactions, network
        self.http = transactions.http

    # People and money

    async def account(self, funds: str | None = None, owner: UUID | None = None, daily: str = "25000.00") -> str:
        """An active account in all three databases. Opening accounts has its own tests."""
        identifier, owner = new_id(), owner or new_id()
        async with self.accounts.resources.db.transaction() as connection:
            await execute(
                connection,
                """INSERT INTO verified_users (user_id, status, masked_name, version) VALUES (:id, 'ACTIVE', 'A', 1)
                   ON CONFLICT DO NOTHING""",
                id=owner,
            )
            await execute(
                connection,
                """INSERT INTO accounts (id, owner_id, account_number, type, currency, display_name, owner_masked_name,
                                         status, daily_limit, per_transfer_limit)
                   VALUES (:id, :owner, :number, 'CHECKING', 'USD', 'x', 'A', 'ACTIVE', CAST(:daily AS numeric),
                           least(10000, CAST(:daily AS numeric)))""",
                id=identifier,
                owner=owner,
                number=f"{random.randrange(10**11, 10**12)}",
                daily=daily,
            )
        async with self.ledger.resources.db.transaction() as connection:
            await execute(
                connection,
                """INSERT INTO ledger_accounts (id, kind, code, owner_id, normal_side, currency)
                   VALUES (:id, 'CUSTOMER', :code, :owner, 'CREDIT', 'USD')""",
                id=identifier,
                code=f"CUSTOMER_{identifier.hex}",
                owner=owner,
            )
            await execute(connection, "INSERT INTO balance_projections (ledger_account_id) VALUES (:id)", id=identifier)
        await self.transactions.change(
            "INSERT INTO account_refs (account_id, owner_id, status, currency, version)"
            " VALUES (:id, :owner, 'ACTIVE', 'USD', 1)",
            id=identifier,
            owner=owner,
        )
        account = encode("acc", identifier)
        self_owner[account] = owner
        if funds:
            await self.fund(account, funds)
        return account

    async def fund(self, account: str, amount: str) -> None:
        """Paid in directly at the ledger, with a finished deposit in the Transaction Service."""
        transaction = new_id()
        answer = await self.ledger.http.post(
            "/internal/v1/journals",
            json={
                "transaction_id": encode("txn", transaction),
                "journal_type": "DEPOSIT",
                "debit_account_id": "acc_00000000000070008000000000000001",
                "credit_account_id": account,
                "amount": amount,
                "currency": "USD",
                "reverses_journal_id": None,
                "correlation_id": str(uuid.uuid4()),
                "description": None,
            },
            headers=as_service("ledger-service", "ledger:post"),
        )
        assert answer.json()["result"] == "POSTED", answer.text
        async with self.transactions.resources.db.transaction() as connection:
            await execute(
                connection,
                """INSERT INTO transactions (id, type, source_account_id, destination_account_id, destination_owner_id,
                                             amount, currency, initiated_by, correlation_id, expires_at)
                   VALUES (:id, 'DEPOSIT', '00000000-0000-7000-8000-000000000001', :to, :owner,
                           CAST(:amount AS numeric), 'USD', :id, :id, now())""",
                id=transaction,
                to=decode("acc", account),
                owner=self_owner[account],
                amount=amount,
            )
            for status in ("VALIDATING", "RISK_CHECK", "PROCESSING", "POSTED", "COMPLETED"):
                await execute(
                    connection,
                    """UPDATE transactions SET status = :status, version = version + 1, journal_id = :journal,
                              completed_at = now() WHERE id = :id""",
                    status=status,
                    journal=decode("jrn", answer.json()["journal_id"]),
                    id=transaction,
                )

    def owner(self, account: str) -> dict[str, str]:
        return signed_in("CUSTOMER", user=self_owner[account])

    async def send(
        self, source: str, target: str, amount: str, key: str | None = None, headers: dict[str, str] | None = None
    ) -> httpx.Response:
        body = {"source_account_id": source, "destination_account_id": target, "amount": amount, "currency": "USD"}
        given = (headers or self.owner(source)) | {"Idempotency-Key": key or uuid.uuid4().hex}
        return await self.http.post("/api/v1/transactions", json=body, headers=given)

    async def transfer(self, source: str, target: str, amount: str) -> str:
        """Repeats with the same key while the service is too busy, as a client must."""
        key = uuid.uuid4().hex
        while (response := await self.send(source, target, amount, key)).status_code == 503:
            await asyncio.sleep(0.2)
        assert response.status_code == 202, response.text
        return str(response.json()["id"])

    async def finance(self, path: str, body: dict[str, Any], headers: dict[str, str] | None = None) -> httpx.Response:
        given = (headers or FINANCE) | {"Idempotency-Key": uuid.uuid4().hex}
        return await self.http.post(f"/api/v1/{path}", json=body, headers=given)

    async def show(self, transaction: str, headers: dict[str, str] | None = None) -> dict[str, Any]:
        response = await self.http.get(f"/api/v1/transactions/{transaction}", headers=headers or FINANCE)
        assert response.status_code == 200, response.text
        return dict(response.json())

    async def outcome(self, transaction: str) -> tuple[str, str | None]:
        found = await self.show(transaction)
        return found["status"], found["reason_code"]

    async def balance(self, account: str) -> str:
        rows = await self.ledger.rows(
            "SELECT posted, held FROM balance_projections WHERE ledger_account_id = :id", id=decode("acc", account)
        )
        assert rows[0].held == 0, "nothing may stay held"
        return f"{rows[0].posted:.2f}"

    # Workflow

    def worker(self, concurrency: int = 16) -> Worker:
        return Worker(
            self.transactions.resources.db, self.transactions.resources.extra["orchestrator"], concurrency, 0.02
        )

    @asynccontextmanager
    async def working(self, workers: int = 1) -> AsyncIterator[None]:
        stop = asyncio.Event()
        tasks = [asyncio.create_task(self.worker().run(stop)) for _ in range(workers)]
        try:
            yield
        finally:
            stop.set()
            await asyncio.gather(*tasks)

    async def settle(self, seconds: float = 150, workers: int = 1) -> None:
        """Works until every workflow has ended. Waiting times between attempts are skipped."""
        async with self.working(workers), asyncio.timeout(seconds):
            while True:
                async with self.transactions.resources.db.transaction() as connection:
                    open_ones = await fetch_all(
                        connection, "SELECT step FROM saga_instances WHERE status IN ('RUNNING','COMPENSATING')"
                    )
                    await execute(
                        connection,
                        """UPDATE saga_instances SET next_attempt_at = now()
                            WHERE status IN ('RUNNING','COMPENSATING') AND locked_until IS NULL
                              AND next_attempt_at > now()""",
                    )
                if not open_ones:
                    return
                await asyncio.sleep(0.03)

    async def deliver(self) -> None:
        """Brings the events of the Transaction and the Risk Service to each other, as Kafka does."""
        assert self.risk
        for sender, receiver in ((self.transactions, self.risk), (self.risk, self.transactions)):
            rows = await sender.rows(
                "SELECT id, event_type, payload FROM outbox_events WHERE id > :last ORDER BY id",
                last=self._delivered.get(sender.resources.name, 0),
            )
            for row in rows:
                await receiver.receive(row.payload)
                self._delivered[sender.resources.name] = row.id

    async def lose_leases(self) -> None:
        """What happens 30 seconds after a worker has died."""
        await self.transactions.change(
            "UPDATE saga_instances SET locked_until = now() - interval '1 s' WHERE locked_until IS NOT NULL"
        )

    def violations(self) -> list[Violation]:
        ledger, transactions = plain_url(self.ledger, "owner"), plain_url(self.transactions, "owner")
        return check_ledger(ledger) + check_transactions(ledger, transactions)


self_owner: dict[str, UUID] = {}


@asynccontextmanager
async def opened(check: bool = True, risk: bool = False, **settings: Any) -> AsyncIterator[Bank]:
    async with AsyncExitStack() as stack:
        accounts = await stack.enter_async_context(running(account_service, pool_size=5))
        ledger = await stack.enter_async_context(running(ledger_service, pool_size=12))
        hosts = {"account": accounts, "ledger": ledger}
        assessor = await stack.enter_async_context(running(risk_service, pool_size=5)) if risk else None
        if assessor:
            hosts["risk"] = assessor
        network = Network({n: httpx.ASGITransport(r.app, raise_app_exceptions=False) for n, r in hosts.items()})
        values = {
            "pool_size": 12,
            "transfers_per_minute": 1_000_000,
            "requests_per_minute": 1_000_000,
            "client_id": "transaction-service",
        }
        transactions = await stack.enter_async_context(
            running(transaction_service, transport=network, **values | settings)
        )
        bank = Bank(accounts, ledger, transactions, network, assessor)
        yield bank
        if check:
            bank.network.fault = lambda _: None
            await bank.settle()
            assert await asyncio.to_thread(bank.violations) == []
