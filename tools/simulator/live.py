"""Fills the running platform with invented people through its public API, and judges a load test.

Called by scripts/simulate.sh with one of these:

seed      registers people, confirms their addresses, opens accounts and pays in. Continues where it stopped
tokens    signs in the people who will send money during a load test
compare   one reconciliation run. Prints its result and what it found
settle    waits for the end of all work, then checks invariants, analytics and reconciliation
"""

import asyncio
import json
import random
import sys
import time
from collections import Counter
from contextlib import suppress
from pathlib import Path
from typing import Any

import httpx
import psycopg
from e2e.client import (
    GATEWAY,
    ORIGIN,
    PASSWORD,
    Person,
    administrator,
    analytics_agree,
    database,
    employee,
    frequency_rules,
    link_token,
    reset_limits,
)
from invariants import check_ledger, check_transactions
from redis.exceptions import RedisError

WORK = Path("/work")
WORLD, DONE = WORK / "world.json", WORK / "done.jsonl"
PATIENCE = 180  # seconds for one step of one person


async def no_limits() -> None:
    """One address registers everybody, which the limits are made to prevent."""
    while True:
        with suppress(RedisError, OSError):
            await reset_limits()
        await asyncio.sleep(0.3)


async def ask(http: httpx.AsyncClient, method: str, path: str, person: Person | None = None, **request: Any) -> Any:
    """Repeats until there is a clear answer. Repeating is safe, because every command has a key."""
    end, pause = time.monotonic() + PATIENCE, 0.2
    headers = request.pop("headers", {})
    while True:
        answer = None
        with suppress(httpx.TransportError):
            answer = await http.request(method, path, headers=headers | (person.headers if person else {}), **request)
        if answer is not None and answer.status_code == 401 and person:
            await sign_in(http, person)
        elif answer is not None and answer.status_code not in {429, 500, 502, 503, 504}:
            return answer
        if time.monotonic() > end:
            raise TimeoutError(f"{method} {path}: {answer.text if answer is not None else 'no answer'}")
        await asyncio.sleep(pause + random.uniform(0, pause))  # noqa: S311
        pause = min(pause * 2, 5)


async def sign_in(http: httpx.AsyncClient, person: Person) -> httpx.Response:
    body = {"email": person.email, "password": person.password}
    answer: httpx.Response = await ask(http, "POST", "/api/v1/auth/login", json=body)
    if answer.status_code == 200:
        person.headers = {"Authorization": f"Bearer {answer.json()['access_token']}"}
    return answer


async def settle_person(http: httpx.AsyncClient, finance: Person, number: int, given: dict[str, Any], run: str) -> Any:
    person = Person(http, f"sim-{run}-{number}@example.com", PASSWORD)
    # A person who was interrupted half-way may be registered already. Then the login says so
    if (await sign_in(http, person)).status_code != 200:
        body = {"email": person.email, "full_name": f"Simulated Person {number}", "password": PASSWORD}
        await ask(http, "POST", "/api/v1/users", json=body)
        token = await asyncio.wait_for(link_token(person.email, "Confirm your address"), PATIENCE)
        await ask(http, "POST", "/api/v1/auth/verify-email", json={"token": token})
        found = await sign_in(http, person)
        if found.status_code != 200:
            raise RuntimeError(f"{person.email} cannot sign in: {found.text}")
    accounts = {}
    for index, amount in given["accounts"].items():
        key = {"Idempotency-Key": f"simulated-account-{run}-{index}"}
        body = {"type": "CHECKING", "currency": "USD", "display_name": f"Account {index}"}
        opened = await ask(http, "POST", "/api/v1/accounts", person, json=body, headers=key)
        if opened.status_code != 201:
            raise RuntimeError(f"account {index}: {opened.status_code} {opened.text}")
        account = accounts[index] = opened.json()["id"]
        end = time.monotonic() + PATIENCE
        while (await ask(http, "GET", f"/api/v1/accounts/{account}", person)).json()["status"] != "ACTIVE":
            if time.monotonic() > end:
                raise TimeoutError(f"account {account} does not become active")
            await asyncio.sleep(0.3)
        deposit = {"account_id": account, "amount": amount, "currency": "USD", "reason": "Opening deposit",
                   "external_reference": f"sim-{run}-{index}"}  # fmt: skip
        paid = await ask(http, "POST", "/api/v1/deposits", finance, json=deposit, headers=key)
        if paid.status_code != 202:
            raise RuntimeError(f"deposit {index}: {paid.status_code} {paid.text}")
    return {"number": number, "email": person.email, "accounts": accounts}


def finished() -> dict[int, dict[str, Any]]:
    if not DONE.exists():
        return {}
    return {p["number"]: p for p in map(json.loads, DONE.read_text("utf-8").splitlines())}


async def seed(parallel: int = 24) -> None:
    world = json.loads(WORLD.read_text("utf-8"))
    given = world["parameters"]
    run = f"{given['seed']}x{given['users']}"
    waiting = [n for n in range(len(world["people"])) if n not in finished()]
    print(f"{len(world['people']) - len(waiting)} people exist, {len(waiting)} to go", flush=True)
    problems: list[str] = []
    started, count = time.monotonic(), 0
    limits = httpx.Limits(max_connections=parallel * 2)
    async with httpx.AsyncClient(base_url=GATEWAY, timeout=20, limits=limits) as http:
        clearing = asyncio.create_task(no_limits())
        finance = await employee(http, await administrator(http), "FINANCE")

        async def worker() -> None:
            nonlocal count
            while waiting and len(problems) < 20:
                number = waiting.pop(0)
                try:
                    done = await settle_person(http, finance, number, world["people"][number], run)
                except (RuntimeError, TimeoutError, KeyError) as error:
                    problems.append(f"person {number}: {error}")
                    continue
                with DONE.open("a", encoding="utf-8") as file:
                    file.write(json.dumps(done) + "\n")
                count += 1
                if count % 250 == 0:
                    print(f"{count} people, {count / (time.monotonic() - started):.1f} per second", flush=True)

        await asyncio.gather(*(worker() for _ in range(parallel)))
        clearing.cancel()
    accounts = sum(len(p["accounts"]) for p in finished().values())
    print(f"{len(finished())} people with {accounts} accounts after {time.monotonic() - started:.0f} s")
    if problems:
        sys.exit("\n".join(problems))


async def tokens(senders: int) -> None:
    """Writes what k6 needs: the most active people with a token, their usual recipients, and all accounts."""
    world, done = json.loads(WORLD.read_text("utf-8"))["people"], finished()
    accounts = {int(i): a for p in done.values() for i, a in p["accounts"].items()}
    chosen = sorted(done, key=lambda n: -world[n]["weight"])[: max(senders * 3, senders)]
    chosen = sorted(random.Random(1).sample(chosen, min(senders, len(chosen))))  # noqa: S311
    everyone = sorted(accounts.values())
    people: list[dict[str, Any]] = []
    limits = httpx.Limits(max_connections=32)
    async with httpx.AsyncClient(base_url=GATEWAY, timeout=30, limits=limits) as http:
        clearing = asyncio.create_task(no_limits())
        turn = asyncio.Semaphore(16)

        async def enter(number: int) -> None:
            person = Person(http, done[number]["email"], PASSWORD)
            async with turn:
                refresh = (await sign_in(http, person)).cookies["dtps_refresh"]
            facts = world[number]
            people.append({
                "email": person.email,
                "token": person.headers["Authorization"],
                "refresh": refresh,
                "account": accounts[number],  # the first account of a person has the number of the person
                "to": [accounts[r] for r in facts["regulars"] if r in accounts] or everyone[:3],
                "weight": facts["weight"],
                "median": facts["median"],
                "spread": facts["spread"],
            })  # fmt: skip

        await asyncio.gather(*(enter(n) for n in chosen))
        clearing.cancel()
    people.sort(key=lambda p: p["email"])
    data = {"at": time.time() * 1000, "password": PASSWORD, "origin": ORIGIN, "people": people, "accounts": everyone}
    (WORK / "load.json").write_text(json.dumps(data), "utf-8")
    (WORK / "k6.json").unlink(missing_ok=True)  # the summary of an earlier load says nothing about the next one
    print(f"{len(people)} people are signed in and send to {len(everyone)} accounts")


def judge_transactions(label: str) -> None:
    with psycopg.connect(database("transaction"), autocommit=True) as connection:
        rows = connection.execute(
            """SELECT status, coalesce(reason_code, ''), count(*) FROM transactions WHERE description = %s
                GROUP BY 1, 2 ORDER BY 3 DESC""",
            (label,),
        ).fetchall()
        times = connection.execute(
            """SELECT count(*), extract(epoch FROM max(completed_at) - min(created_at)),
                      percentile_cont(ARRAY[0.5, 0.95, 0.99]) WITHIN GROUP
                          (ORDER BY extract(epoch FROM completed_at - created_at))
                 FROM transactions WHERE description = %s AND completed_at IS NOT NULL""",
            (label,),
        ).fetchone()
    print("| Status | Reason | Transactions |\n|---|---|---|")
    for status, reason, number in rows:
        print(f"| {status} | {reason} | {number} |")
    print(f"transactions: {sum(row[2] for row in rows)}")
    if times and times[0]:
        p50, p95, p99 = times[2]
        print(f"completed {times[0]} in {times[1]:.0f} s = {times[0] / max(float(times[1]), 1):.1f} per second")
        print(f"time to complete: p50 {p50:.2f} s, p95 {p95:.2f} s, p99 {p99:.2f} s")
    # One full-hour load passed although 84% of its transfers were refused, because the people had no money left
    refused = sum(row[2] for row in rows if row[0] == "REJECTED")
    if refused * 5 > sum(row[2] for row in rows):
        sys.exit("INVALID: more than a fifth of the transfers were refused, so this was no realistic load")


def judge_requests() -> None:
    path = WORK / "k6.json"
    if not path.exists():
        sys.exit("k6 left no summary, so the load did not run to its end")
    metrics = json.loads(path.read_text("utf-8"))
    codes = Counter({n: int(m["values"]["count"]) for n, m in metrics.items() if n.startswith("answers_")})
    print("answers:", ", ".join(f"{n.removeprefix('answers_')}: {c}" for n, c in sorted(codes.items()) if c))
    for name in ("transfer_ms", "read_ms"):
        if name in metrics:
            print(name, {k: round(v) for k, v in metrics[name]["values"].items()})
    print(f"people who did something: {metrics['people_active']['values']['count']:.0f}")
    dropped = metrics.get("dropped_iterations", {}).get("values", {}).get("count", 0)
    print(f"arrivals that k6 could not send: {dropped:.0f}")
    if metrics.get("wrong_repeats", {}).get("values", {}).get("count", 0):
        sys.exit("a repeated request got another transaction")
    # Refusals are quick and make everything look good, but nobody's money moved
    if codes["answers_401"] * 100 > codes.total():
        sys.exit("people lost their sign-in during the load")


async def settle(label: str) -> None:
    """Gate G6: after the load, everything has ended, every rule holds, and three independent counts agree."""
    judge_requests()
    began = time.monotonic()
    opened = "SELECT count(*) FROM saga_instances WHERE status IN ('RUNNING','COMPENSATING')"
    left = -1
    while time.monotonic() - began < 900:
        with psycopg.connect(database("transaction"), autocommit=True) as connection:
            row = connection.execute(opened).fetchone()
        left = row[0] if row else 0
        if left == 0:
            break
        await asyncio.sleep(1)
    print(f"workflows still open: {left}, after {time.monotonic() - began:.0f} s")
    judge_transactions(label)
    violations = check_ledger(database("ledger")) + check_transactions(database("ledger"), database("transaction"))
    print(f"violated invariants: {len(violations)}", *violations[:10], sep="\n  ")

    agree, began = None, time.monotonic()
    while agree is None and time.monotonic() - began < 900:
        agree = await analytics_agree()
        if agree is None:
            await asyncio.sleep(3)
    print(f"analytics equal a direct count at the source: {bool(agree)}, after {time.monotonic() - began:.0f} s")

    async with httpx.AsyncClient(base_url=GATEWAY, timeout=60) as http:
        await reset_limits()
        began = time.monotonic()
        try:
            finance = await employee(http, await administrator(http), "FINANCE")
            print(f"a new person confirmed the address and signed in after {time.monotonic() - began:.0f} s")
        finally:
            way_of_the_link()
        run = await reconciliation(finance)
    print("reconciliation:", json.dumps(run))
    if left or violations or not agree or run.get("status") != "PASSED":
        sys.exit("NOT PASSED")
    print("PASSED")


def way_of_the_link() -> None:
    """Where the newest email with a link was, and how many others wait."""
    with psycopg.connect(database("identity")) as connection:
        asked = connection.execute(
            """SELECT created_at, published_at FROM outbox_events
                WHERE event_type = 'user.action_token_requested' ORDER BY id DESC LIMIT 1"""
        ).fetchone()
    with psycopg.connect(database("notification")) as connection:
        mail = connection.execute(
            """SELECT created_at, sent_at, attempts FROM notifications
                WHERE template = 'verify_email' ORDER BY created_at DESC LIMIT 1"""
        ).fetchone()
        waiting = connection.execute(
            "SELECT count(*), min(created_at), now() FROM notifications WHERE status = 'PENDING'"
        ).fetchone()
    print("asked for, published:", *map(str, asked or ()))
    print("email written, sent, attempts:", *map(str, mail or ()))
    print("emails that wait, the oldest, now:", *map(str, waiting or ()))


async def reconciliation(finance: Person) -> dict[str, Any]:
    await asyncio.sleep(20)  # a run looks only at what is older than a few seconds
    began = time.monotonic()
    run: dict[str, Any] = (await finance.post("/api/v1/admin/reconciliation/run")).json()
    while run.get("code") == "RUN_IN_PROGRESS" and time.monotonic() - began < 300:  # the scheduled one has just begun
        await asyncio.sleep(5)
        run = (await finance.post("/api/v1/admin/reconciliation/run")).json()
    while run.get("status") == "RUNNING" and time.monotonic() - began < 900:
        await asyncio.sleep(2)
        run = (await finance.get(f"/api/v1/admin/reconciliation/{run['id']}")).json()
    return run


async def compare() -> None:
    async with httpx.AsyncClient(base_url=GATEWAY, timeout=20) as http:
        finance = await employee(http, await administrator(http), "FINANCE")
        run = await reconciliation(finance)
        found = (await finance.get("/api/v1/admin/reconciliation/discrepancies", status="OPEN")).json()["items"]
    print("status:", run.get("status"))
    for each in found:
        print("open:", each["type"], json.dumps(each))


def main() -> None:
    match sys.argv[1:]:
        case ["seed"]:
            asyncio.run(seed())
        case ["tokens", senders]:
            asyncio.run(tokens(int(senders)))
        case ["rules", state]:
            frequency_rules(state == "on")
        case ["compare"]:
            asyncio.run(compare())
        case ["settle", label]:
            asyncio.run(settle(label))
        case _:
            sys.exit(__doc__)


if __name__ == "__main__":
    main()
