"""Prepares customers for the load test and reports what the databases say afterwards. See scripts/benchmark.sh."""

import asyncio
import json
import sys
import time
from pathlib import Path

import httpx
import psycopg
from e2e.client import (
    GATEWAY,
    administrator,
    customer,
    database,
    employee,
    frequency_rules,
    funded_account,
    reset_limits,
)
from invariants import check_ledger, check_transactions

WORK = Path("/work")


async def prepare() -> None:
    frequency_rules(False)  # 12 customers send everything. The script switches the rules on again
    await reset_limits()
    async with httpx.AsyncClient(base_url=GATEWAY, timeout=20) as http:
        admin = await administrator(http)
        operator = await employee(http, admin, "FINANCE")
        people = []
        for _ in range(12):
            await reset_limits()
            person = await customer(http, admin)
            account = await funded_account(person, operator, "10000.00")
            people.append({"account": account, "token": person.headers["Authorization"]})
    (WORK / "people.json").write_text(json.dumps(people), "utf-8")


def report() -> None:
    metrics = json.loads((WORK / "k6.json").read_text("utf-8"))

    def value(name: str, step: str, key: str) -> float:
        return float(metrics.get(f"{name}{{scenario:{step}}}", {}).get("values", {}).get(key, 0))

    steps = [name.split(":", 1)[1].rstrip("}") for name in metrics if name.startswith("accepted{")]
    with psycopg.connect(database("transaction"), autocommit=True) as connection:
        deadline = time.monotonic() + 90
        opened = "SELECT count(*) FROM saga_instances WHERE status IN ('RUNNING','COMPENSATING')"
        while (left := connection.execute(opened).fetchone()) != (0,) and time.monotonic() < deadline:
            time.sleep(0.5)
        print("open workflows at the end:", left)
        print("| Offered/s | Not sent | Accepted | Completed | Completed/s | Accept p95 / p99 ms | Done p50 / p95 s |")
        print("|---|---|---|---|---|---|---|")
        for step in sorted(steps, key=lambda s: int(s.removeprefix("rate_"))):
            row = connection.execute(
                """SELECT count(*) FILTER (WHERE status = 'COMPLETED'),
                          count(*) / extract(epoch FROM max(completed_at) - min(created_at)),
                          percentile_cont(0.5) WITHIN GROUP (ORDER BY extract(epoch FROM completed_at - created_at)),
                          percentile_cont(0.95) WITHIN GROUP (ORDER BY extract(epoch FROM completed_at - created_at))
                     FROM transactions WHERE description = %s AND created_at > now() - interval '10 minutes'""",
                (step,),
            ).fetchone()
            assert row is not None
            done, rate, p50, p95 = (float(x or 0) for x in row)
            duration = [value("http_req_duration", step, k) for k in ("p(95)", "p(99)")]
            print(
                f"| {step.removeprefix('rate_')} | {value('dropped_iterations', step, 'count'):.0f}"
                f" | {value('accepted', step, 'count'):.0f} | {done:.0f} | {rate:.1f}"
                f" | {duration[0]:.0f} / {duration[1]:.0f} | {p50:.2f} / {p95:.2f} |"
            )
    violations = check_ledger(database("ledger")) + check_transactions(database("ledger"), database("transaction"))
    print("invariant violations:", violations)
    sys.exit(bool(violations))


if __name__ == "__main__":
    match sys.argv[1]:
        case "prepare":
            asyncio.run(prepare())
        case "rules":
            frequency_rules(True)
        case _:
            report()
