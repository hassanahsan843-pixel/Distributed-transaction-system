# RB-10: change keys and passwords, or one has leaked

These are the commands of the local stack. No secret is ever in the repository: the scan `secrets` checks every change.

## What a leaked secret opens

| Secret | Somebody who has it can |
|---|---|
| Signing key of Identity | Write a token for any person, administrators included. **The worst case** |
| Secret of a service | Call the internal API as this service. The internal API is not reachable from outside |
| Password of a database role | Read and change the data of one service. It cannot change posted entries of the ledger |
| Storage key | Read and write reports, copies of the audit log, or backups, depending on the key |

## A planned change

| What | Command | Effect |
|---|---|---|
| Signing key | `scripts/rotate.sh signing-key` | Takes 2 minutes: the next key is published first, and used when the gateway knows it. Identity restarts twice. Nobody is signed out: tokens of the old key stay valid until they end after 10 minutes |
| All passwords and service secrets | `scripts/rotate.sh passwords` | The system is closed for some minutes. Accepted transfers continue afterwards |

## A secret has leaked

1. Signing key: `scripts/rotate.sh signing-key --leaked`. Tokens of the old key end at once. People stay signed in, because the browser gets a new token by itself.
2. Any other secret: `scripts/rotate.sh passwords`.
3. Find out what was done with it, before the logs are deleted after 7 days:
   - **Administration → Audit log:** logins, role changes and approvals since the time of the leak. For the signing key, look for actions of people who have no login before them.
   - `docker compose run --rm --no-deps reporting verify-audit` proves that nobody changed the audit log itself.
   - **Compare now** in **Operations → Reconciliation** proves that the records of money agree.
4. Suspend accounts that were misused, in **Administration → Users**. This also ends their sessions.
5. Find out how it leaked and close that way. Removing a secret from a file does not remove it from the history of Git.

## By hand

- **Administrator of the database server** (`postgres`): `ALTER ROLE postgres PASSWORD '…'`, then the same value into `postgres/password` and `bootstrap/admin_url` in the volume `dtps_secrets`. A backup from before the change still has the old password. Make a new base backup at once, and keep the old password as long as the old backups.
- **First administrator of the application:** **Forgot password** on the sign-in page, like everybody else.

## Verification

- `docker compose ps` shows every service as healthy, and a transfer completes.
- `scripts/e2e.sh recovery test_rotation.py` carries out all three commands and proves that old tokens and old passwords open nothing.
