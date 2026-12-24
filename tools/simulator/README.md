# Transaction simulator

Everything here is invented. No person, account or payment is real.

## Offline dataset

```bash
docker run --rm -m 3g -v "$PWD:/workspace" -w /workspace dtps-ml:local \
  python tools/simulator/generate.py --out data/synthetic-datasets/offline
```

It takes about 20 seconds and needs no running system. The folder is not in git, because the same seed gives the same bytes. `manifest.json` holds the parameters, the versions of the libraries and a SHA-256 of each file. Another version of NumPy or PyArrow may give other bytes.

| File | One row for each | Rows with seed 42 |
|---|---|---|
| `users.parquet` | Person, with a profile | 10,000 |
| `accounts.parquet` | Account | 20,000 |
| `transactions.parquet` | Transaction, in the order of time | 1,109,324 |
| `labels.parquet` | Transaction: is it fraud, and of which scenario | 1,109,324 |

`profile`, `scenario`, `scenario_id` and `subtle` say how a row was made. They must never be features of a model.

### What it looks like

Measured with the default parameters:

| Property | Value |
|---|---|
| Completed, refused, failed | 97.7%, 2.3%, 0.07% |
| Fraud | 1.1% of transactions, 2,851 cases, 31% of the fraud made subtle |
| Median transfer: student, high frequency, salaried, small business | 11, 12, 31, 160 USD |
| Transfers between 0:00 and 6:00 | 5% of honest ones, 68% of fraud |
| Refused for lack of money | 2% of honest ones, 30% of fraud |
| Median amount | 21 USD honest, 877 USD fraud |

Amounts are log-normal, so a few are very large. People pay more at weekends, businesses on working days. 4% of people live at night. Each account has eight usual recipients, and 4% of its payments go to somebody else. 5% of people once do something that looks like fraud and is not: a day of shopping, moving nearly all their money, testing a new recipient, or trying again after a refusal.

### Limits

- Fraud here follows five patterns that a person wrote down. Real fraud changes when it is detected. **A model that is good on this data has not shown that it is good on real data.**
- Fraud is easier to find than in reality: it is mostly large and at night.
- There are no devices, places, merchants, currencies, refunds, public holidays or price changes, and people do not know each other.
- All accounts get their first deposit in the first second or when they open. That hour has about 65 times the usual number of rows.
- Balances are exact: replaying the file never gives a negative balance (`tests/test_generate.py`).

## Load on the running system

`scripts/simulate.sh seed 200` registers people and accounts through the API, as customers would. `scripts/simulate.sh load SHAPE SCALE TIME` then sends requests. Arrivals are fixed, so a slow system does not make the test easier.

| Shape | Requests per second at scale 1 | Time at 1 |
|---|---|---|
| `constant` | 500 | 10 min |
| `ramp` | 1 to 1,000 | 15 min |
| `spike` | 100, for a minute 1,000, then 100 again | 3 min |
| `burst` | 1,000 at the same moment, five times | 2.5 min |
| `soak` | 150 | 4 h |
| `retry` | 150, and 30% come up to 6 times with the same key | 10 min |
| `hot` | 150, half of them to the same 10 accounts | 10 min |
| `mixed` | 150, half of them reading | 1 h |

The result is `PASSED` only if the load ran to its end, no workflow is left open, every invariant holds, the analytics equal a direct count, and a full reconciliation passes. Speed is printed, and a person judges it.
