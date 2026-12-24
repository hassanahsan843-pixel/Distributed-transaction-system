"""Makes an invented bank: people, accounts and 180 days of transactions, with labelled fraud. Blueprint 9.1 and 9.2.

The same seed and parameters give the same bytes. See README.md in this folder for the distributions and their limits.

    python tools/simulator/generate.py --out data/synthetic-datasets/offline
"""

import argparse
import hashlib
import json
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Final

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

VERSION: Final = "1"
DAY: Final = 86_400
PROFILES: Final = ("salaried", "student", "small_business", "high_frequency", "dormant", "occasional")
SHARES: Final = (0.45, 0.15, 0.10, 0.05, 0.10, 0.15)
# For each profile: payments a day, median payment, spread of payments, median monthly income
RATE: Final = np.array([0.5, 0.6, 0.8, 5.0, 0.008, 0.1])
MEDIAN: Final = np.array([26.0, 11.0, 170.0, 12.0, 40.0, 60.0])
SPREAD: Final = np.array([0.9, 0.8, 1.1, 0.7, 0.9, 1.0])
INCOME: Final = np.array([3200.0, 900.0, 4500.0, 3600.0, 0.0, 700.0])
SALARIED, STUDENT, BUSINESS, FREQUENT, DORMANT, OCCASIONAL = range(6)
SCENARIOS: Final = ("account_takeover", "pass_through", "small_tests", "dormant_drain", "repeated_failures")
REGULARS: Final = 8
CASH: Final = -1  # deposits come from outside
Array = np.ndarray[Any, np.dtype[Any]]


@dataclass(frozen=True)
class Parameters:
    seed: int = 42
    users: int = 10_000
    accounts: int = 20_000
    days: int = 180
    start: str = "2026-01-01"
    fraud_share: float = 0.01


class Plan:
    """Intended transactions. `share` is a part of the balance at that moment, for people who move what is there."""

    def __init__(self) -> None:
        self._parts: list[tuple[Array, ...]] = []
        self.scenarios: list[tuple[int, bool]] = []

    def add(self, time: Any, source: Any, target: Any, cents: Any, share: Any = 0.0, scenario: int = -1) -> None:
        time = np.atleast_1d(np.asarray(time, dtype=np.float64))
        columns = [
            np.broadcast_to(np.asarray(c), time.shape).astype(kind)
            for c, kind in ((source, np.int64), (target, np.int64), (cents, np.int64), (share, np.float64))
        ]
        self._parts.append((time, *columns, np.full(time.shape, scenario, dtype=np.int64)))

    def __len__(self) -> int:
        return sum(len(part[0]) for part in self._parts)

    def sorted(self) -> list[Array]:
        columns = [np.concatenate(c) for c in zip(*self._parts, strict=True)]
        order = np.argsort(columns[0], kind="stable")
        return [c[order] for c in columns]


def cents(values: Array) -> Array:
    return np.maximum(np.rint(values * 100), 50).astype(np.int64)


def identifiers(rng: np.random.Generator, prefix: str, count: int) -> list[str]:
    raw = rng.bytes(16 * count).hex()
    return [prefix + raw[i * 32 : i * 32 + 32] for i in range(count)]


class Bank:
    def __init__(self, given: Parameters) -> None:
        self.given = given
        streams = np.random.SeedSequence(given.seed).spawn(6)
        people, self._life, self._odd, self._fraud, self._names, self._outcome = map(np.random.default_rng, streams)
        n, m = given.users, given.accounts
        self.profile = people.choice(len(PROFILES), size=n, p=SHARES)
        self.night = people.random(n) < 0.04  # work at night, which must not look like fraud
        # Each person has one account first. The others go to people at random
        self.owner = np.concatenate([np.arange(n), people.integers(0, n, m - n)])
        self.kind = self.profile[self.owner]
        self.main = np.arange(m) < n
        old = people.random(m) < 0.85
        self.opened = np.where(old, -people.uniform(1, 1500, m), people.uniform(0, given.days * 0.8, m)) * DAY
        self.opened[~self.main] = np.maximum(self.opened[~self.main], self.opened[self.owner[~self.main]] + DAY)
        self.old = np.flatnonzero(self.opened < 0)
        self.activity = people.lognormal(-0.18, 0.6, m) * np.where(self.main, 1.0, 0.0)
        shops = self.old[self.kind[self.old] == BUSINESS]
        fame = 1 / np.arange(1, len(shops) + 1) ** 0.8
        self.regulars = np.where(
            people.random((m, REGULARS)) < 0.7,
            people.choice(shops, size=(m, REGULARS), p=fame / fame.sum()),
            people.choice(self.old, size=(m, REGULARS)),
        )
        self.plan = Plan()

    def _clock(self, rng: np.random.Generator, account: Array) -> Array:
        """Seconds after midnight: around noon and in the evening, or shifted for people who work at night."""
        centre = np.where(rng.random(len(account)) < 0.4, 12.5, 18.5)
        hour = rng.normal(centre + np.where(self.night[self.owner[account]], 9.0, 0.0), 2.6) % 24
        return hour * 3600

    def _days(self, rng: np.random.Generator, account: Array) -> Array:
        """A day after the account was opened. People pay more at weekends, businesses on working days."""
        weekday = (
            np.arange(self.given.days) + np.datetime64(self.given.start).astype("datetime64[D]").astype(int) + 3
        ) % 7
        result = np.empty(len(account), dtype=np.int64)
        for business in (False, True):
            weights = np.where(weekday >= 5, 0.25 if business else 1.3, 1.0)
            total = np.concatenate([[0.0], np.cumsum(weights) / weights.sum()])
            chosen = (self.kind[account] == BUSINESS) == business
            first = np.clip(np.ceil(self.opened[account[chosen]] / DAY), 0, self.given.days - 1).astype(int)
            u = total[first] + rng.random(int(chosen.sum())) * (1 - total[first])
            result[chosen] = np.clip(np.searchsorted(total, u, side="right") - 1, 0, self.given.days - 1)
        return result

    def _recipients(self, rng: np.random.Generator, account: Array, time: Array, new: float = 0.04) -> Array:
        place = np.minimum(rng.geometric(0.35, len(account)) - 1, REGULARS - 1)
        target = self.regulars[account, place]
        fresh = rng.random(len(account)) < new
        target[fresh] = rng.integers(0, self.given.accounts, int(fresh.sum()))
        wrong = (target == account) | (self.opened[target] > time)
        target[wrong] = self.old[rng.integers(0, len(self.old), int(wrong.sum()))]
        same = target == account
        target[same] = np.where(account[same] == self.old[0], self.old[1], self.old[0])
        return target

    def ordinary_life(self) -> None:
        rng, given = self._life, self.given
        everybody = np.arange(given.accounts)
        first = np.maximum(self.opened, 0.0)
        # Money that is there at the start, or comes when the account opens
        self.plan.add(first + 1, CASH, everybody, cents(rng.lognormal(np.log(600), 0.9, given.accounts)))
        for month in range(given.days // 30 + 1):
            earning = np.flatnonzero(self.main & (INCOME[self.kind] > 0))
            time = (month * 30 + rng.normal(25, 1.2, len(earning))) * DAY + rng.uniform(7, 10, len(earning)) * 3600
            level = np.random.default_rng([given.seed, 7]).lognormal(0, 0.35, given.accounts)[earning]
            amount = INCOME[self.kind[earning]] * level * rng.normal(1, 0.02, len(earning))
            ok = (time > self.opened[earning]) & (time > 0) & (time < given.days * DAY)
            self.plan.add(time[ok], CASH, earning[ok], cents(amount[ok]))
            # Bills to the same two recipients every month, and savings to an own account
            for bill, middle in ((0, 640.0), (1, 85.0)):
                payers = np.flatnonzero(self.main & np.isin(self.kind, (SALARIED, FREQUENT, BUSINESS)))
                time = (month * 30 + 2 + bill * 9 + rng.normal(0, 0.4, len(payers))) * DAY + 9 * 3600
                ok = (time > np.maximum(self.opened[payers], 0) + DAY) & (time < given.days * DAY)
                payers, time = payers[ok], time[ok]
                target = self.regulars[payers, bill].copy()
                good = target != payers
                size = np.random.default_rng([given.seed, 8, bill]).lognormal(np.log(middle), 0.4, given.accounts)
                self.plan.add(time[good], payers[good], target[good], cents(size[payers[good]]))
        spare = np.flatnonzero(~self.main)
        for month in range(given.days // 30):
            saving = spare[rng.random(len(spare)) < 0.5]
            time = (month * 30 + 27 + rng.random(len(saving))) * DAY
            ok = (time > self.opened[saving] + DAY) & (time < given.days * DAY)
            self.plan.add(time[ok], self.owner[saving[ok]], saving[ok], 0, rng.uniform(0.03, 0.25, int(ok.sum())))

        active = given.days - first / DAY
        payer = np.repeat(everybody, rng.poisson(RATE[self.kind] * self.activity * active))
        time = self._days(rng, payer) * DAY + self._clock(rng, payer)
        amount = rng.lognormal(np.log(MEDIAN[self.kind[payer]]), SPREAD[self.kind[payer]])
        ok = time > first[payer] + 60
        payer, time, amount = payer[ok], time[ok], amount[ok]
        amount[rng.random(len(payer)) < 0.004] *= rng.uniform(8, 30)  # a car, a holiday, a new kitchen
        self.plan.add(time, payer, self._recipients(rng, payer, time), cents(amount))

    def unusual_but_honest(self) -> None:
        """Looks like fraud and is not, so that simple rules cannot separate the two."""
        rng, given = self._odd, self.given
        for person in np.flatnonzero(rng.random(given.users) < 0.05):
            day = rng.uniform(max(self.opened[person] / DAY + 1, 1), given.days - 1)
            start = day * DAY
            what = rng.integers(0, 4)
            if what == 0:  # a day of shopping
                count = int(rng.integers(6, 16))
                time = np.sort(start + rng.uniform(0, 5 * 3600, count))
                target = self._recipients(rng, np.full(count, person), time, new=0.5)
                self.plan.add(time, person, target, cents(rng.lognormal(np.log(35), 0.8, count)))
            elif what == 1:  # moves nearly everything to a new bank or buys a flat
                self.plan.add(start, person, self._recipients(rng, np.array([person]), np.array([start]), 1.0), 0, 0.85)
            elif what == 2:  # tests a new recipient with a small amount, then pays
                target = self._recipients(rng, np.array([person]), np.array([start]), 1.0)[0]
                self.plan.add([start, start + 600], person, target, [100, 0], [0.0, rng.uniform(0.2, 0.7)])
            else:  # forgets the balance and tries again with less
                target = self.regulars[person, 2]
                if target != person:
                    self.plan.add(
                        [start, start + 90, start + 200], person, target, 0, [1.4, 1.1, rng.uniform(0.3, 0.8)]
                    )

    def fraud(self) -> None:
        rng, given = self._fraud, self.given
        wanted, made = given.fraud_share * len(self.plan), 0
        active = np.flatnonzero(self.main & (self.kind != DORMANT) & (self.opened < 0))
        asleep = np.flatnonzero(self.main & (self.kind == DORMANT) & (self.opened < 0))
        mules = self.old[rng.random(len(self.old)) < 0.05]
        while made < wanted:
            number, kind = len(self.plan.scenarios), int(rng.integers(0, len(SCENARIOS)))
            subtle = bool(rng.random() < 0.35)
            victim = int(rng.choice(asleep if kind == 3 else active))
            mule = [int(x) for x in rng.choice(mules, 4, replace=False) if x != victim][:3]
            hour = rng.uniform(8, 20) if subtle else rng.uniform(0, 6)
            start = float(rng.integers(3, given.days - 3)) * DAY + hour * 3600
            pace = 5400.0 if subtle else 420.0

            def steps(count: int, begin: float = start, every: float = pace) -> Array:
                return begin + np.cumsum(rng.exponential(every, count) + 5)

            if kind == 0:
                count = int(rng.integers(2, 6))
                share = rng.uniform(0.06, 0.2, count) if subtle else rng.uniform(0.3, 0.7, count)
                rows = (steps(count), victim, rng.choice(mule[:2], count), 0, share)
            elif kind == 1:
                time = steps(3, every=pace * 2)
                chain = [victim, *mule]
                keep = [rng.uniform(0.25, 0.6), rng.uniform(0.6, 0.85), rng.uniform(0.6, 0.85)]
                rows = (time, np.array(chain[:3]), np.array(chain[1:4]), 0, np.array(keep))
            elif kind == 2:
                count = int(rng.integers(3, 7))
                small = np.concatenate([cents(rng.uniform(0.5, 3, count)), [0]])
                share = np.concatenate([np.zeros(count), [rng.uniform(0.25, 0.4) if subtle else rng.uniform(0.5, 0.9)]])
                rows = (steps(count + 1), victim, mule[0], small, share)
            elif kind == 3:
                count = int(rng.integers(1, 4))
                rows = (steps(count), victim, mule[0], 0, rng.uniform(0.3 if subtle else 0.7, 0.95, count))
            else:
                count = int(rng.integers(3, 6) if subtle else rng.integers(5, 11))
                share = np.concatenate([np.sort(rng.uniform(1.05, 2.5, count))[::-1], [rng.uniform(0.4, 0.8)]])
                rows = (steps(count + 1), victim, mule[0], 0, share)
            self.plan.add(*rows, scenario=number)
            self.plan.scenarios.append((kind, subtle))
            made += len(rows[0])

    def history(self) -> dict[str, Any]:
        """Plays the plan in the order of time. No balance ever becomes negative."""
        rng = self._outcome
        time, source, target, amount, share, scenario = self.plan.sorted()
        inside = time < self.given.days * DAY
        columns = [c[inside] for c in (time, source, target, amount, share, scenario)]
        count = len(columns[0])
        broken = (rng.random(count) < 0.0008).tolist()
        # Most people see that the money is not there, and do not try. Thieves do
        careful = ((rng.random(count) < 0.85) & (columns[5] < 0) & (columns[4] <= 1)).tolist()
        balance = [0] * self.given.accounts
        paid: list[int] = []
        status: list[int] = []
        rows = zip(*(c.tolist() for c in columns[1:5]), broken, careful, strict=True)
        for sender, receiver, fixed, part, fails, looks in rows:
            available = balance[sender] if sender != CASH else fixed
            value = max(int(available * part), 50) if part else fixed
            paid.append(value)
            if value > available:
                status.append(3 if looks else 1)
            elif fails and sender != CASH:
                status.append(2)
            else:
                status.append(0)
                balance[receiver] += value
                if sender != CASH:
                    balance[sender] -= value
        done = {
            "time": columns[0],
            "source": columns[1],
            "target": columns[2],
            "scenario": columns[5],
            "cents": np.array(paid, dtype=np.int64),
            "status": np.array(status, dtype=np.int64),
            "delay": rng.lognormal(np.log(0.4), 0.5, count),
        }
        tried = done["status"] != 3
        return {name: column[tried] for name, column in done.items()}


def money(values: Array) -> pa.Array:
    """Whole cents to decimal(20,2) without floating point."""
    low = values.astype("<i8")
    words = np.empty((len(low), 2), dtype="<i8")
    words[:, 0], words[:, 1] = low, low >> 63
    return pa.Array.from_buffers(pa.decimal128(20, 2), len(low), [None, pa.py_buffer(words.tobytes())])


def picked(names: list[str], index: Array) -> pa.Array:
    """Rows with a negative index are empty."""
    return pa.array(names).take(pa.array(np.where(index < 0, 0, index), mask=index < 0))


def tables(given: Parameters) -> dict[str, pa.Table]:
    bank = Bank(given)
    bank.ordinary_life()
    bank.unusual_but_honest()
    bank.fraud()
    done = bank.history()
    names = bank._names
    users = identifiers(names, "usr_", given.users)
    accounts = identifiers(names, "acc_", given.accounts)
    count = len(done["time"])
    transactions = pa.array(identifiers(names, "txn_", count))
    base = np.datetime64(given.start).astype("datetime64[us]")

    def moment(seconds: Array, mask: Array | None = None) -> pa.Array:
        return pa.array(base + (seconds * 1e6).astype("timedelta64[us]"), pa.timestamp("us", tz="UTC"), mask=mask)

    refused = done["status"] != 0
    scenario = done["scenario"]
    kinds = np.array([k for k, _ in bank.plan.scenarios], dtype=np.int64)
    subtle = np.array([s for _, s in bank.plan.scenarios], dtype=bool)
    known = np.where(scenario < 0, 0, scenario)
    return {
        "users": pa.table({"user_id": users, "profile": picked(list(PROFILES), bank.profile)}),
        "accounts": pa.table(
            {
                "account_id": accounts,
                "user_id": picked(users, bank.owner),
                "opened_at": moment(bank.opened),
                "currency": pa.array(["USD"] * given.accounts),
            }
        ),
        "transactions": pa.table(
            {
                "transaction_id": transactions,
                "created_at": moment(done["time"]),
                "type": pa.array(np.where(done["source"] == CASH, "DEPOSIT", "TRANSFER")),
                "source_account_id": picked(accounts, done["source"]),
                "destination_account_id": picked(accounts, done["target"]),
                "amount": money(done["cents"]),
                "currency": pa.array(["USD"] * count),
                "status": picked(["COMPLETED", "REJECTED", "FAILED"], done["status"]),
                "reason_code": picked(["INSUFFICIENT_FUNDS", "DEPENDENCY_UNAVAILABLE"], done["status"] - 1),
                "completed_at": moment(done["time"] + done["delay"], refused),
            }
        ),
        # Apart from the transactions, so that nobody can use a label as a feature by accident
        "labels": pa.table(
            {
                "transaction_id": transactions,
                "is_fraud": pa.array(scenario >= 0),
                "scenario_id": pa.array(scenario, mask=scenario < 0),
                "scenario": picked(list(SCENARIOS), np.where(scenario < 0, -1, kinds[known])),
                "subtle": pa.array(subtle[known], mask=scenario < 0),
            }
        ),
    }


def write(given: Parameters, out: Path) -> dict[str, Any]:
    """Writes the files and a manifest with their hashes. A folder is complete only when it has a manifest."""
    out.mkdir(parents=True, exist_ok=True)
    (out / "manifest.json").unlink(missing_ok=True)
    files = {}
    for name, table in tables(given).items():
        with tempfile.NamedTemporaryFile(dir=out, delete=False) as handle:
            pq.write_table(table, handle, compression="zstd", row_group_size=250_000)
        path = out / f"{name}.parquet"
        Path(handle.name).chmod(0o644)
        Path(handle.name).replace(path)
        files[path.name] = {"rows": table.num_rows, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
    versions = {"generator": VERSION, "numpy": np.__version__, "pyarrow": pa.__version__}
    manifest = {"parameters": asdict(given), "versions": versions, "files": files}
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", "utf-8")
    return manifest


def live(given: Parameters) -> dict[str, Any]:
    """The same people for the running platform, which gives out its own IDs and does not accept old dates (9.2)."""
    bank = Bank(given)
    rng = np.random.default_rng([given.seed, 9])
    deposits = np.minimum(cents(rng.lognormal(np.log(600), 0.9, given.accounts)), 1_000_000)  # more needs an approval
    owned: list[list[int]] = [[] for _ in range(given.users)]
    for account, person in enumerate(bank.owner.tolist()):
        owned[person].append(account)
    people = [
        {
            "profile": PROFILES[kind],
            "accounts": {str(a): f"{deposits[a] / 100:.2f}" for a in owned[n]},
            "regulars": [r for r in dict.fromkeys(bank.regulars[n].tolist()) if r != n],
            "weight": round(float(RATE[kind] * bank.activity[n]), 4),
            "median": float(MEDIAN[kind]),
            "spread": float(SPREAD[kind]),
        }
        for n, kind in enumerate(bank.profile.tolist())
    ]
    return {"parameters": asdict(given), "people": people}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, required=True, help="a folder, or with --live a file")
    parser.add_argument("--live", action="store_true", help="only the people, for tools/simulator/live.py")
    for name, value in asdict(Parameters()).items():
        parser.add_argument(f"--{name.replace('_', '-')}", type=type(value), default=value)
    given = vars(parser.parse_args())
    out, only_people = given.pop("out"), given.pop("live")
    if only_people:
        out.write_text(json.dumps(live(Parameters(**given))), "utf-8")
        return
    print(json.dumps(write(Parameters(**given), out), indent=2))


if __name__ == "__main__":
    main()
