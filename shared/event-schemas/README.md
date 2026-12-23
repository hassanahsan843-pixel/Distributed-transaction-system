# Event schemas

JSON Schema (2020-12), at `<event_type>/v<version>.json`. Every event extends `envelope/v1.json` and has an example. Rules are in Blueprint section 5.

- Events describe facts that have been committed. They carry the full current state of the aggregate.
- They never contain names, email addresses, tokens or other secrets.
- Compatible change: add an optional field. Anything else needs a new version.
- Consumers ignore unknown fields.

Schemas for risk, reconciliation and notification events are added in the phases that build those services.
