# Contributing

## Workflow
1. Branch from `main`: `feat/…`, `fix/…`, `docs/…` or `chore/…`.
2. Change the contract or document first if behaviour changes. A new decision needs an ADR.
3. Write the test with the code. See the [test strategy](docs/test-strategy/TEST-STRATEGY.md).
4. Open a pull request. All checks must pass.

Commit messages follow Conventional Commits, for example `feat(ledger): release holds that never existed`, and name the requirement where useful (`FR-05.5`).

## Self-review checklist
- [ ] Can it run twice without a second effect?
- [ ] What happens if the process stops on each line? What if the reply is lost?
- [ ] Is a timeout treated as unknown, never as failed?
- [ ] Is there no network call inside a database transaction?
- [ ] Are locks taken in the documented order?
- [ ] Is money `Decimal` or a string everywhere?
- [ ] Are permission and ownership checked and tested?
- [ ] Do logs and events contain no secrets or personal data?
- [ ] Is the migration compatible with the version now running?
- [ ] Are contracts, documents, metrics and alerts updated?

## Secrets
Never commit them. Use `.env` locally, which Git ignores. If a secret was committed, replace it immediately: removing the commit is not enough.
