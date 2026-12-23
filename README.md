# Distributed Transaction & Real-Time Processing System

A platform that moves money between accounts through independent services, records it in a double-entry ledger, recovers from failures and explains every transaction. It uses synthetic data and simulated providers only.

**Status:** Phase 0 is complete. Phase 1 has started: the shared kit has money, identifiers, events, outbox, inbox and database handling. No service has been built yet, so there are no performance or reliability results to report.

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

## Check the repository

You need Docker. See [the toolchain check](tools/toolchain-check/README.md).

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md).
