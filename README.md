# Distributed Transaction & Real-Time Processing System

A platform that moves money between accounts through independent services, records it in a double-entry ledger, recovers from failures and explains every transaction. It uses synthetic data and simulated providers only.

**Status:** Phase 4 is built, but its tests on the full stack are not finished ([progress](docs/implementation/IMPLEMENTATION-PLAN.md)). It adds risk rules with reviews, reconciliation, statements and backups. Money moves between accounts through a double-entry ledger, with approvals, cancellation and reversals, and survives crashes of every service. Events become emails, messages in the application, balance history and an audit log that shows changes. This machine completes about 15 transfers per second. The target of 500 is not demonstrated yet, see the [first measurement](docs/performance-reports/2026-12-23-first-measurement.md).

## Documents

| Document | Content |
|---|---|
| [Requirements](docs/srs/SRS.md) | What the system must do |
| [Architecture](docs/architecture/C4-ARCHITECTURE.md) | Services, data ownership, flows |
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
