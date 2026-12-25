# RB-09: a release, and the way back

**Alerts:** any that starts within an hour after a release.

## What happens in a release

1. `main.yml` builds the images once, signs them, and tests them in a cluster of its own.
2. A tag like `v1.2.3` starts `release.yml`. It takes the same images by their digests and waits for the approval of a person.
3. Migrations run first. They only add, so the version before goes on working with the new structure.
4. The services change in five stages, those that are called before those that call them. In each, new pods replace the old ones one by one. An old pod goes only when a new one is ready.
5. The release is asked for ten minutes whether it works. If too much fails, it goes back by itself.

`scripts/cluster.sh deploy TAG` does steps 3 and 4 by hand, and also goes back by itself.

## Impact of a bad release

Pods that never become ready get no requests, so people do not notice them. A version that starts and gives wrong answers is worse: the alerts and the ten minutes are there for it.

## Go back

```sh
scripts/cluster.sh kubectl -n dtps-app get pods          # who is not ready?
helm -n dtps-app history dtps                            # which revision was good?
helm -n dtps-app rollback dtps REVISION --wait
scripts/cluster.sh smoke
```

`helm` needs `KUBECONFIG=.cluster/dtps.kubeconfig`. Each stage has a revision. In a hurry, go to the good one directly. Under load, go back one revision after another, as `deploy` does: then fewer processes start at the same time.

Never undo a migration. If the new structure itself is wrong, write the next migration.

## Verification

- `scripts/cluster.sh smoke` says `usable`.
- **Compare now** in **Operations → Reconciliation** gives `PASSED`.
- No transaction is stuck: see [RB-02](RB-02-STUCK-TRANSACTIONS.md).

`scripts/cluster-test.sh rollback` carries out this runbook with a broken version while people send money.
