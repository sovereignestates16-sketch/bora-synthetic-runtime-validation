# Synthetic Workers runtime validation

This repository contains only a small synthetic Worker and tests. It has no production imports, customer or deal records, Cloudflare account identifiers, real credentials, or deployment workflow. The Wrangler config contains two fixed, clearly synthetic bearer-token fixtures used only to exercise local authentication.

The manual GitHub Actions job installs the pinned dependencies from `package-lock.json`, then runs the Worker tests and a local `wrangler dev --local` integration test. The integration test waits for the Queue consumer to persist delivery in the local SQLite-backed Durable Object before it claims and completes the task. The job has no Cloudflare credentials and does not create or deploy remote resources.

## Local commands

With Node 26.15.1 and npm 11.12.1 installed:

```sh
npm install --package-lock-only --ignore-scripts --no-audit --no-fund
npm ci --no-audit --no-fund
npm test
```

`npm test` runs the Worker API unit tests and the local Durable Object/Queue binding rehearsal. The runtime test starts Wrangler in local mode, sends one synthetic task through local HTTP, verifies claim and completion in SQLite-backed Durable Object storage, then terminates the local process.

The local runtime validation and one-time pilot workflows are manual only and do not deploy. `worker-autowake.yml` is a separate scheduled worker candidate, guarded by the repository variable `PILOT_AUTOWAKE_ENABLED=true`; with the variable unset, the scheduled job does not start and does not receive its Worker token. The candidate has read-only repository permissions, does not use the publisher token, and runs the bounded synthetic claim-next loop. It is not published or activated. GitHub scheduling can be delayed and is not a persistent-host guarantee; see `PILOT.md`.

## Remote worker polling contract

The claim-next API is `POST /worker/claim-next`, authenticated with the existing worker-scoped bearer token. It returns the oldest queued synthetic task only after that task has a durable Queue receipt, or `{ "empty": true }`. The Durable Object assigns the existing fenced lease transactionally and schedules an alarm for lease recovery. A task-specific `task_id` query may be supplied by the one-task rehearsal; a continuous poller can omit it.

`scripts/pilot_worker_loop.py` is a bounded synthetic worker cycle: at most 10 tasks and 240 seconds. It uses only the worker token, accepts only the exact approved Worker origin and synthetic sum schema, verifies each durable completion receipt and prints aggregate counts only. An empty queue stops after one claim request, limiting idle quota use. The opt-in `worker-autowake.yml` can start this loop every 15 minutes after separate owner activation; it does not provide continuous hosting, provider failover, business-data access, process supervision or secret management.

Lease recovery clears the previous attempt's Queue receipt transactionally with requeueing. The polling worker cannot claim the retry until a fresh delivery is durably received. This endpoint and loop are a tested adapter contract, not persistent hosting or guaranteed automatic wakeup.
