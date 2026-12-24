"""From the invented transactions to numbers and labels, split by time and by account (Blueprint 10.2)."""

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

import numpy as np
import pyarrow.compute as pc
import pyarrow.parquet as pq
from risk_features import FEATURE_VERSION, FEATURES, Past, Stream, Transfer, vector
from risk_service.domain import Features, Rule, evaluate

type Array = np.ndarray[Any, np.dtype[Any]]
TRAIN, VALIDATION, TEST = range(3)
SHARES: Final = (0.70, 0.85)  # of the days: the end of training and of validation
UNSEEN: Final = 0.2  # share of accounts whose transfers are never in training


@dataclass(frozen=True)
class Data:
    x: Array  # one row for each transfer, columns as in FEATURES
    y: Array  # 1 for fraud
    part: Array  # TRAIN, VALIDATION or TEST
    unseen: Array  # sent by an account that training does not know
    scenario: Array  # name of the kind of fraud, empty for honest
    case: Array  # number of the fraud case, -1 for honest
    fired: Array  # how many rules of the Risk Service matched
    source: str  # hash of the data

    def rows(self, part: int) -> Array:
        chosen = self.part == part
        return np.flatnonzero(chosen & ~self.unseen if part == TRAIN else chosen)


def split(day: Array, days: int, case: Array, account: Array, accounts: int, seed: int) -> tuple[Array, Array]:
    """By time, and 20% of the accounts apart. A fraud case with several transfers or accounts is never divided."""
    part = np.digitize(day, [round(days * s) for s in SHARES])
    apart = np.random.default_rng(seed).random(accounts) < UNSEEN
    unseen = apart[account]
    fraud = case >= 0
    count = int(case.max(initial=-1)) + 1
    first = np.full(count, TEST)
    np.minimum.at(first, case[fraud], part[fraud])
    any_apart = np.zeros(count, dtype=bool)
    np.logical_or.at(any_apart, case[fraud], unseen[fraud])
    part[fraud], unseen[fraud] = first[case[fraud]], any_apart[case[fraud]]
    return part, unseen


def load(folder: Path, rules: list[Rule], seed: int = 1) -> Data:
    """Walks once through all transactions in the order of time, so no row can see a later one."""
    table, labels, accounts = (
        pq.read_table(folder / f"{name}.parquet") for name in ("transactions", "labels", "accounts")
    )
    if not table["transaction_id"].equals(labels["transaction_id"]):
        raise ValueError("labels and transactions do not belong together")
    number = {name: i for i, name in enumerate(accounts["account_id"].to_pylist())}
    stream = Stream()
    for i, opened in enumerate(accounts["opened_at"].cast("int64").to_pylist()):
        stream.open(i, opened)
    at = table["created_at"].cast("int64").to_numpy()
    cents = np.rint(table["amount"].cast("float64").to_numpy() * 100).astype(np.int64).tolist()
    source = [number.get(a, -1) for a in table["source_account_id"].to_pylist()]
    target = [number[a] for a in table["destination_account_id"].to_pylist()]
    paid = pc.equal(table["status"], "COMPLETED").to_pylist()
    rows: list[list[float]] = []
    fired: list[int] = []
    for t, s, d, c, p in zip(at.tolist(), source, target, cents, paid, strict=True):
        if s >= 0:  # money from outside is not assessed
            past: Past = stream.past(t, s, d)
            rows.append(vector(c, t, past))
            fired.append(len(evaluate(Features.of(c, t, past), rules)[1]))
        stream.add(Transfer(t, s, d, c, p))
    asked = np.array(source) >= 0
    case = labels["scenario_id"].fill_null(-1).to_numpy()[asked]
    day = (at[asked] - at[0]) // (86_400 * 10**6)
    manifest = json.loads((folder / "manifest.json").read_text("utf-8"))
    part, unseen = split(day, int(manifest["parameters"]["days"]), case, np.array(source)[asked], len(number), seed)
    content = json.dumps([manifest["files"], FEATURE_VERSION, list(FEATURES), seed], sort_keys=True)
    return Data(
        x=np.array(rows),
        y=labels["is_fraud"].to_numpy()[asked].astype(np.int64),
        part=part,
        unseen=unseen,
        scenario=np.array(labels["scenario"].fill_null("").to_pylist())[asked],
        case=case,
        fired=np.array(fired),
        source=hashlib.sha256(content.encode()).hexdigest(),
    )


def shipped_rules(folder: Path) -> list[Rule]:
    """The rules that the Risk Service starts with, read from its migration."""
    text = (folder / "v0001_initial.sql").read_text("utf-8")
    found = re.findall(r"\('([A-Z_]+)',\s+'(\{.*?\})',\s+'(REVIEW|REJECT)'\)", text)
    if len(found) < 9:
        raise ValueError("the rules were not found in the migration")
    return [Rule(code, 1, json.loads(parameters), action) for code, parameters, action in found]
