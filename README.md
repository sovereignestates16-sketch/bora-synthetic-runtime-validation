# Synthetic Workers runtime validation

This repository contains only a small synthetic Worker and tests. It has no production imports, customer or deal records, Cloudflare account identifiers, real credentials, or deployment workflow. The Wrangler config contains two fixed, clearly synthetic bearer-token fixtures used only to exercise local authentication.

The manual GitHub Actions job creates an npm lockfile from the exact Wrangler version in `package.json`, installs from that lockfile, then runs the Worker tests and a local `wrangler dev --local` integration test. The integration test waits for the Queue consumer to persist delivery in the local SQLite-backed Durable Object before it claims and completes the task. The lockfile is generated and consumed within that single validation job. The job has no Cloudflare credentials and does not create or deploy remote resources.

## Local commands

With Node 26.15.1 and npm 11.12.1 installed:

```sh
npm install --package-lock-only --ignore-scripts --no-audit --no-fund
npm ci --no-audit --no-fund
npm test
```

`npm test` runs the Worker API unit tests and the local Durable Object/Queue binding rehearsal. The runtime test starts Wrangler in local mode, sends one synthetic task through local HTTP, verifies claim and completion in SQLite-backed Durable Object storage, then terminates the local process.

The GitHub workflow is manual only. Its token permission is read-only repository contents. It does not read secrets, upload artifacts, use environments, run on a schedule, or call deployment commands.
