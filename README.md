# Distributed Transaction & Real-Time Processing System

A platform that moves money between accounts through independent services, records it in a double-entry ledger, recovers from failures and explains every transaction. It uses synthetic data and simulated providers only.

**Status:** Phases 0 to 8 are done, Phase 9 is built and waits for its last tests and the first release ([progress](docs/implementation/IMPLEMENTATION-PLAN.md)). Money moves between accounts through a double-entry ledger, with approvals, cancellation and reversals, and survives crashes of every service. All records of money are compared every 5 minutes. Customers, administrators and operations staff each have a web application. Risk rules and a trained model stop suspicious transfers and give their reasons ([report](docs/performance-reports/2026-12-25-risk-model.md)). A lost database was restored in 77 seconds ([report](docs/performance-reports/2026-12-24-recovery.md)). One machine with 4 processors completes 30 transfers per second in 0.2 seconds each, and 40 at most. The target of 500 is not met on one machine ([report](docs/performance-reports/2026-12-25-throughput.md)).

## Documents

| Document | Content |
|---|---|
| [Requirements](docs/srs/SRS.md) | What the system must do |
| [Architecture](docs/architecture/C4-ARCHITECTURE.md) | Services, data ownership, flows |
| [Demonstration](docs/DEMONSTRATION.md) | Every claim, with a way to see it and its evidence |
| [Acceptance](docs/ACCEPTANCE.md) | The 19 acceptance criteria and what proves each of them |
| [Technical blueprint](docs/implementation/TECHNICAL-BLUEPRINT.md) | Schemas, APIs, events, algorithms, testing |
| [Implementation plan](docs/implementation/IMPLEMENTATION-PLAN.md) | Phases and exit criteria |
| [Decisions](docs/adr/README.md) | Why the design is the way it is |
| [Threat model](docs/threat-model/THREAT-MODEL.md), [test strategy](docs/test-strategy/TEST-STRATEGY.md) | Living documents |
| [API contracts](shared/api-contracts/README.md), [event schemas](shared/event-schemas/README.md) | Machine-checked contracts |

## Run it

```bash
docker compose --profile core up -d --wait
```

Then see [the local stack guide](docs/runbooks/LOCAL-STACK.md).

## Check the repository

You need Docker. See [the toolchain check](tools/toolchain-check/README.md).

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md).
