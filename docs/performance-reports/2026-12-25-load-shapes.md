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

LONG_LOADS

## What follows for operation

- Watch the age of the oldest open workflow, not only the processor. It is the first number that shows too much load, and `SagaStuck` tells a person.
- More than one machine is needed for more than about 30 transfers per second. The services keep no state, so they can run many times. The database has not been the limit so far.
