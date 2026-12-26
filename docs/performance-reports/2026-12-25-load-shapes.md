# Load of every shape

Date: 2026-12-24 and 25. Code: `7ebe553` for the ramp, the burst and the first long load, `adf69ec` for the others.

**Result: no shape of load lost money, created money or paid twice. Too much load is refused with 429 or 503, and what was accepted ends, but then late. Above about 27 transfers per second, one machine cannot give an answer in time.**

## Conditions

Each load has a virtual machine of GitHub Actions with 4 processors of its own. The whole system and k6 share it. So a rate that k6 could not send is a limit of the machine as well, not only of the system. Before each load, 900 transfers in one minute warm the system up. After it, everything must end, the invariants must hold, the analytics must equal a direct count, and a full reconciliation must pass.

The rates are smaller than in the Blueprint (9.3), because one machine completes about 40 transfers per second at most ([Throughput](2026-12-25-throughput.md)). The shapes are the same.

## Results

| Load | Accepted | Refused | To completion p50 / p95 | Money |
|---|---|---|---|---|
| **Ramp:** from 1 to 150 per second in 15 minutes | 12,221 | 2,799 × 429, 12,010 × 503 | 130 / 199 s | right |
| **Spike:** ten times the load within a second, for one minute | 4,134 | 3,657 × 503 | 28 / 40 s | right |
| **Burst:** 400 people at the same moment, five times | 1,010 | 956 × 429, 34 × 503 | 3.1 / 5.0 s | right |
| **Hot account:** 24 per second, most of them to a few accounts | 8,641 | 0 | 0.12 / 0.27 s | right |
| **Retries:** clients that repeat their requests | 6,480 | 0 | 0.28 / 0.67 s | right |
| **Three hours** at 20 per second, after the corrections below | 216,000 | 0 | 0.06 / 0.16 s | right |

- **Ramp:** the time to completion begins to grow at about 27 per second. A long queue is the price for accepting work that the machine cannot do in time. Accepted transfers all ended.
- **Spike:** k6 could not send 6,828 of the planned requests, because all its 400 connections waited for answers. 18 transfers waited for a review at the end, as the risk rules ask for.
- **Retries:** 12,081 accepted answers belong to 6,480 transfers. No repetition made a second one.
- Limits for one address in the gateway (100 per second) refuse a part of the ramp, spike and burst. All load comes from one address here, which real customers do not do.

## What the long load found

The first load of several hours did **not** pass. After 159,414 accepted transfers, some workflows did not end any more, and the reconciliation reported it. The money was reserved and not lost. Three faults were behind it, and none of them shows in a load of a few minutes:

| Fault | Effect | Correction (`adf69ec`) |
|---|---|---|
| A call that was cut off from outside kept its connection for ever | After 20 of them, a service could not call any other until its next start | The time limits are those of the HTTP library, which gives the connection back |
| Sign-ins waited in a queue without end | Identity had no memory left and was killed | 30 wait, others get 503 and can try again |
| Counting the events that wait to be sent read the whole table | The database had more to do with every hour | An index for exactly this question |

The simulated people were corrected too: many ran out of money (70,333 transfers completed, most others were refused for missing money), and their sessions ended. That is why this load is not compared with the later ones by its rates.

### The second long load: slower with every hour

Three hours with the corrections. It did **not** pass either. 203,371 transfers were accepted, 12,630 requests got 503, and 27,381 accepted transfers failed because another service did not answer in time. Half of the transfers took longer than 32 seconds. No rule was violated, and the reconciliation passed: the money was right, but the system was too slow.

A load of 72 minutes with measurements inside the database showed what grows:

| | After 10 minutes | After 30 minutes | After 70 minutes |
|---|---|---|---|
| The question for the past of an account, for each transfer | 1.5 ms | 8.7 ms | 20.6 ms |
| Pages that it reads | 140 | 643 | 1,710 |

- **The risk history added up every transfer of an account again for each new one.** All other expensive statements stayed about the same. The history is read from sums for each hour now. Measured alone, this was not clearly faster, so only a long load can show whether it is enough.
- **The Kafka consumers kept too many waiting events in memory.** The reporting process was at its limit of 320 MB. With smaller queues it needs about 185 MB. The load of 72 minutes ran with this correction and passed: 86,395 accepted, 6 refused, half completed within 0.3 seconds.

### Three hours that pass

20 transfers per second for three hours, from 400 people. The second run also has the corrections that the logs of the cluster tests led to ([Kubernetes](2026-12-25-kubernetes.md)): work in the background waits longer for a database connection, and the read models and emails store many events in one database transaction.

| | Before | With the risk history and smaller queues | With all corrections |
|---|---|---|---|
| Accepted | 203,371 | 215,997 | 216,000 |
| Refused | 12,630 | 4 | 0 |
| Accepted, and failed because a service did not answer | 27,381 | 0 | 0 |
| To completion p50 / p95 | 31.9 / 504 s | 0.12 / 0.45 s | 0.06 / 0.16 s |
| Analytics complete after the load | not within 15 minutes | 5 s | 4 s |
| Violated rules | 0 | 0 | 0 |

In the last run, 739 transfers were refused because the person had not enough money, as they should be. The time to completion was the same in the first and in the last ten minutes. Each run had another machine, so a part of the difference can come from that.

**Once more on the final version,** 2026-12-26, commit `21fd776`: 215,997 accepted, 4 refused, none failed, p50 0.09 s and p95 0.24 s, analytics complete after 4 s, no rule violated. On the same day the load of one hour with 10,000 people and 20,000 accounts passed: 41,532 transfers accepted, none refused with 503, p50 0.07 s and p95 0.27 s, analytics complete after 1 s. Ten requests of 82,801 were refused as not signed in (401). The cause was not looked into.

**What still grows:** the question for the past of an account took 0.5 ms at the beginning and about 5 ms after three hours, 8 and 11 ms in two other runs. It reads single transfers of the last two hours, and it needs pages that no longer fit into the memory of the database. It should be watched in a real system.

## What follows for operation

- Watch the age of the oldest open workflow, not only the processor. It is the first number that shows too much load, and `SagaStuck` tells a person.
- More than one machine is needed for more than about 30 transfers per second. The services keep no state, so they can run many times. The database has not been the limit so far.
