# Synthetic Cloudflare pilot

This is a one-task coordination pilot using the synthetic-only Worker, a new Cloudflare Queue, and SQLite-backed Durable Object state. A one-time GitHub Actions standard Ubuntu runner executes the Python sum worker. The pilot does not host JARVIS, Estates OS, an AI model, or a continuous Python worker. It does not prove full MacBook-off operations.

## No-spend preflight and permissions

Before any account action, the CEO must verify in the Cloudflare dashboard that the selected account is on Workers Free and the included limits are available. Do not change plans, enable paid features, configure billing, or continue if any action could require payment. Workers Free includes 100,000 Worker requests/day with 10 ms CPU per request, SQLite Durable Objects only, and 10,000 Queue operations/day; exhausted limits may cause requests/operations to fail. The account's actual plan and remaining quota have not been inspected.

Creating a new Worker through Wrangler requires product-level Workers Admin. Creating/deleting the Queue requires Queues Edit. The GitHub Actions runner does not need or receive Cloudflare account credentials. CEO performs the one-time resource creation/deployment in an authenticated local CLI after approval. If using an API token, it must be scoped to the single account and only Workers Admin plus Queues Edit; revoke it immediately after setup/rollback. Do not paste the account token into chat, source, Actions secrets, shell arguments, or logs. Use distinct random pilot bearer values for the Worker secrets.

## One-time sequence (after the consolidated CEO approval)

1. Create the pilot Queue: `npx wrangler queues create bora-synthetic-cloud-pilot-queue`.
2. Deploy the inert Worker: `npx wrangler deploy --config wrangler.pilot.jsonc`. This sets `workers_dev=true` and `preview_urls=false`; the public endpoint must return 401 for both protected API families until secrets are provisioned.
3. Provision the two bearer values interactively with `npx wrangler secret put PILOT_PUBLISHER_TOKEN --config wrangler.pilot.jsonc` and `npx wrangler secret put PILOT_WORKER_TOKEN --config wrangler.pilot.jsonc`. Do not reveal either value.
4. Set the repository Actions variable `PILOT_BASE_URL` to exactly `https://bora-synthetic-cloud-pilot.sovereignestates16.workers.dev`. The runner rejects every other host, port, path, or query before sending a secret.
5. Add the same two bearer values as repository Actions secrets `PILOT_PUBLISHER_TOKEN` and `PILOT_WORKER_TOKEN`. These are Worker-scoped credentials, not Cloudflare account credentials. GitHub shows secret values only at entry and masks them in logs.
6. Manually dispatch the `One-time synthetic Cloudflare worker rehearsal` workflow once on `main`. The workflow makes no deploy/API-account calls and runs only `python3 scripts/pilot_worker.py` with fixed task data `{operation: sum, values: [2, 3]}`. It waits for a durable Queue receipt, claims the task, computes the sum in Python, completes it, and checks the persisted result/digest. Do not dispatch again under this approval.

If the account plan is not clearly Workers Free, or any step reports billing, paid-feature, or unexpected permission requirements, stop immediately without accepting an upgrade. If the Worker returns anything other than 401 before both secrets are provisioned, stop and roll back.

## Gated auto-wake candidate (not published or activated)

The isolated claim-next candidate adds an authenticated `/worker/claim-next` endpoint and `scripts/pilot_worker_loop.py`. The existing one-task script can target its submitted task through that endpoint; the bounded loop can discover up to ten queued synthetic sum tasks during a four-minute worker cycle. Both use the existing worker-scoped secret and preserve durable receipt, lease, fencing, and completion checks. An empty queue returns after one claim request; at most ten completed tasks require 20 requests per cycle. At 15-minute cadence, the configured ceiling is 1,920 pilot API requests/day if every cycle completes ten tasks, plus independent system traffic. The new `worker-autowake.yml` workflow requests one bounded cycle every 15 minutes, but the job is inert unless a repository owner sets `PILOT_AUTOWAKE_ENABLED=true`. It pins the Ubuntu and Python runtimes, passes only the existing Worker token and exact approved Worker origin into the synthetic loop, and has read-only repository permissions with no deployment credentials. The workflow is an isolated candidate: it is not published or activated.

GitHub scheduled runs are not a guaranteed persistent host: GitHub may delay runs under load, and automatically disables scheduled workflows in public repositories after 60 days without repository activity. Standard GitHub-hosted runners are free for public repositories, but availability and cadence are not an uptime guarantee. A scheduled run also requires an approved workflow change and the existing Worker-scoped secret. No publication or activation is authorized here. Free-tier Cloudflare coordination does not itself execute Python; this candidate reduces manual wakeups but does not prove uninterrupted unattended execution.

The live workers.dev URL is publicly reachable. Cloudflare may expose version URLs when versions are created; preview URLs are explicitly disabled. The test workflow also has the Cloudflare Worker-scoped publisher and worker bearer secrets in its environment for one run. The public routes require those bearer values, enforce the synthetic-only task schema and reveal no secret in output. Do not send any non-synthetic task.

## Rollback

Stop the test and remove GitHub Actions secrets `PILOT_PUBLISHER_TOKEN` and `PILOT_WORKER_TOKEN` plus variable `PILOT_BASE_URL`. Remove both Worker secrets with `npx wrangler secret delete PILOT_PUBLISHER_TOKEN --config wrangler.pilot.jsonc` and `npx wrangler secret delete PILOT_WORKER_TOKEN --config wrangler.pilot.jsonc`. Delete the Worker with `npx wrangler delete --name bora-synthetic-cloud-pilot`, then delete the Queue with `npx wrangler queues delete bora-synthetic-cloud-pilot-queue`. Durable Object storage can remain associated with its namespace and may contain one synthetic receipt; rollback does not claim provider-side storage erasure. Confirm Worker/Queue removal in the dashboard and retain the run and approval records.

## Exit criteria

One GitHub-hosted Python task is durably queued, claimed and completed; the persisted result and SHA-256 match; Queue delivery is acknowledged after receipt; authentication succeeds only with the two secrets; resource usage stays within verified Free limits. This is a synthetic coordination proof only.
