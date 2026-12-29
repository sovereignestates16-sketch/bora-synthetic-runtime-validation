const MAX_BODY_BYTES = 4096;
const CLAIM_TTL_MS = 60 * 1000;
const MAX_ATTEMPTS = 3;
const TASK_ID = /^synthetic-[A-Za-z0-9:_-]{1,150}$/;

function json(value, status = 200) {
  return new Response(JSON.stringify(value), {
    status,
    headers: {
      "content-type": "application/json; charset=utf-8",
      "cache-control": "no-store",
      "x-content-type-options": "nosniff",
    },
  });
}

function constantTimeEqual(a, b) {
  if (typeof a !== "string" || typeof b !== "string" || a.length !== b.length) return false;
  let difference = 0;
  for (let i = 0; i < a.length; i += 1) difference |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return difference === 0;
}

function bearerMatches(request, expected) {
  const value = request.headers.get("authorization") || "";
  const prefix = "Bearer ";
  if (!value.startsWith(prefix) || !expected) return false;
  return constantTimeEqual(value.slice(prefix.length), expected);
}

async function readJson(request) {
  const length = Number(request.headers.get("content-length") || "0");
  if (Number.isFinite(length) && length > MAX_BODY_BYTES) throw new Error("body_too_large");
  const reader = request.body?.getReader();
  if (!reader) throw new Error("invalid_json");
  const chunks = [];
  let total = 0;
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      total += value.byteLength;
      if (total > MAX_BODY_BYTES) {
        await reader.cancel().catch(() => {});
        throw new Error("body_too_large");
      }
      chunks.push(value);
    }
  } finally {
    reader.releaseLock();
  }
  const bytes = new Uint8Array(total);
  let offset = 0;
  for (const chunk of chunks) {
    bytes.set(chunk, offset);
    offset += chunk.byteLength;
  }
  let raw;
  try { raw = new TextDecoder("utf-8", { fatal: true }).decode(bytes); } catch {
    throw new Error("invalid_json");
  }
  try {
    const value = JSON.parse(raw);
    if (!value || typeof value !== "object" || Array.isArray(value)) throw new Error();
    return value;
  } catch {
    throw new Error("invalid_json");
  }
}

function canonicalJson(value) {
  if (value === null || typeof value !== "object") return JSON.stringify(value);
  if (Array.isArray(value)) return `[${value.map(canonicalJson).join(",")}]`;
  return `{${Object.keys(value).sort().map(key => `${JSON.stringify(key)}:${canonicalJson(value[key])}`).join(",")}}`;
}

async function sha256(value) {
  const bytes = new TextEncoder().encode(canonicalJson(value));
  const digest = await crypto.subtle.digest("SHA-256", bytes);
  return [...new Uint8Array(digest)].map(byte => byte.toString(16).padStart(2, "0")).join("");
}

function isSyntheticPayload(value) {
  return Boolean(value && typeof value === "object" && !Array.isArray(value) &&
    Object.keys(value).length === 2 && value.operation === "sum" &&
    Array.isArray(value.values) && value.values.length > 0 && value.values.length <= 10 &&
    value.values.every(item => Number.isSafeInteger(item) && Math.abs(item) <= 1000));
}

function taskId(value) {
  return typeof value === "string" && TASK_ID.test(value);
}

function coordinatorStub(env) {
  return env.COORDINATOR.get(env.COORDINATOR.idFromName(env.PILOT_TENANT));
}

async function forwardToCoordinator(request, env) {
  return coordinatorStub(env).fetch(request);
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (request.method === "POST" && url.pathname === "/pilot/tasks") {
      if (!bearerMatches(request, env.PILOT_PUBLISHER_TOKEN)) return json({ error: "unauthorized" }, 401);
      let body;
      try { body = await readJson(request); } catch (error) {
        return json({ error: error.message === "body_too_large" ? "body_too_large" : "invalid_json" },
          error.message === "body_too_large" ? 413 : 400);
      }
      if (!taskId(body.task_id) || !isSyntheticPayload(body.payload)) return json({ error: "invalid_synthetic_task" }, 400);
      return forwardToCoordinator(new Request("https://coordinator.internal/seed", {
        method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body),
      }), env);
    }

    if (url.pathname.startsWith("/worker/")) {
      if (!bearerMatches(request, env.PILOT_WORKER_TOKEN)) return json({ error: "unauthorized" }, 401);
      if (request.method === "POST" && url.pathname === "/worker/claim") {
        let body;
        try { body = await readJson(request); } catch (error) {
          return json({ error: error.message === "body_too_large" ? "body_too_large" : "invalid_json" },
            error.message === "body_too_large" ? 413 : 400);
        }
        if (!taskId(body.task_id)) return json({ error: "invalid_task_id" }, 400);
        return forwardToCoordinator(new Request("https://coordinator.internal/claim", {
          method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body),
        }), env);
      }

      if (request.method === "POST" && url.pathname === "/worker/claim-next") {
        const requestedTask = url.searchParams.get("task_id");
        if (requestedTask !== null && !taskId(requestedTask)) return json({ error: "invalid_task_id" }, 400);
        const target = new URL("https://coordinator.internal/claim-next");
        if (requestedTask !== null) target.searchParams.set("task_id", requestedTask);
        return forwardToCoordinator(new Request(target, { method: "POST" }), env);
      }

      if (request.method === "POST" && url.pathname === "/worker/complete") {
        let body;
        try { body = await readJson(request); } catch (error) {
          return json({ error: error.message === "body_too_large" ? "body_too_large" : "invalid_json" },
            error.message === "body_too_large" ? 413 : 400);
        }
        if (!taskId(body.task_id) || typeof body.claim_id !== "string" ||
            body.claim_id.length < 16 || body.claim_id.length > 128 ||
            !body.result || typeof body.result !== "object" || Array.isArray(body.result)) {
          return json({ error: "invalid_completion" }, 400);
        }
        return forwardToCoordinator(new Request("https://coordinator.internal/complete", {
          method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body),
        }), env);
      }

      if (request.method === "GET" && url.pathname === "/worker/status") {
        const id = url.searchParams.get("task_id");
        if (!taskId(id)) return json({ error: "invalid_task_id" }, 400);
        return forwardToCoordinator(new Request(`https://coordinator.internal/status?task_id=${encodeURIComponent(id)}`), env);
      }
      return json({ error: "not_found" }, 404);
    }

    return json({ error: "not_found" }, 404);
  },

  async queue(batch, env) {
    for (const message of batch.messages) {
      const id = message.body?.task_id;
      // c8 Queue deliveries created before this protocol have no generation field;
      // interpret those as generation 1 so deployment does not strand in-flight work.
      const generation = message.body?.delivery_generation === undefined
        ? 1 : message.body.delivery_generation;
      if (!taskId(id) || !Number.isSafeInteger(generation) || generation < 1) {
        message.retry({ delaySeconds: 1 });
        continue;
      }
      const response = await coordinatorStub(env).fetch(new Request("https://coordinator.internal/queue-received", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ task_id: id, delivery_generation: generation }),
      }));
      if (response.ok) message.ack();
      else message.retry({ delaySeconds: 1 });
    }
  },
};

export class Coordinator {
  constructor(ctx, env) {
    this.ctx = ctx;
    this.env = env;
    this.sql = ctx.storage.sql;
    this.ready = ctx.blockConcurrencyWhile(async () => {
      this.sql.exec(`CREATE TABLE IF NOT EXISTS tasks (
        task_id TEXT PRIMARY KEY,
        payload_json TEXT NOT NULL,
        payload_sha256 TEXT NOT NULL,
        status TEXT NOT NULL CHECK(status IN ('queued','running','completed','dead')),
        attempts INTEGER NOT NULL,
        fence INTEGER NOT NULL,
        claim_id TEXT,
        lease_until_ms INTEGER,
        result_json TEXT,
        result_sha256 TEXT,
        created_at_ms INTEGER NOT NULL,
        updated_at_ms INTEGER NOT NULL
      )`);
      this.sql.exec(`CREATE TABLE IF NOT EXISTS outbox (
        task_id TEXT PRIMARY KEY,
        attempts INTEGER NOT NULL DEFAULT 0,
        sent_at_ms INTEGER,
        delivery_generation INTEGER NOT NULL DEFAULT 1
      )`);
      this.sql.exec(`CREATE TABLE IF NOT EXISTS queue_receipts (
        task_id TEXT PRIMARY KEY,
        received_at_ms INTEGER NOT NULL,
        delivery_generation INTEGER NOT NULL DEFAULT 1
      )`);
      // Existing SQLite-backed Durable Objects receive a backward-compatible
      // additive schema upgrade. No class or namespace migration is involved.
      for (const table of ["outbox", "queue_receipts"]) {
        const columns = this.sql.exec(`PRAGMA table_info(${table})`).toArray();
        if (!columns.some(column => column.name === "delivery_generation")) {
          this.sql.exec(`ALTER TABLE ${table} ADD COLUMN delivery_generation INTEGER NOT NULL DEFAULT 1`);
        }
      }
      // c8 may already have a queued-after-claim row with a stale receipt. Its
      // schema cannot distinguish that receipt from the initial generation, so
      // fence these legacy rows forward and make them pending exactly once.
      this.ctx.storage.transactionSync(() => {
        const legacyRetries = this.sql.exec(`SELECT o.task_id,t.fence FROM outbox o
          JOIN tasks t ON t.task_id=o.task_id
          WHERE t.status='queued' AND t.fence>0 AND o.delivery_generation<=t.fence`).toArray();
        for (const row of legacyRetries) {
          const generation = row.fence + 1;
          this.sql.exec(`UPDATE outbox SET attempts=0,sent_at_ms=NULL,delivery_generation=?
            WHERE task_id=? AND delivery_generation<=?`, generation, row.task_id, row.fence);
          this.sql.exec("DELETE FROM queue_receipts WHERE task_id=? AND delivery_generation < ?",
            row.task_id, generation);
        }
      });
    });
  }

  async fetch(request) {
    await this.ready;
    const url = new URL(request.url);
    if (request.method === "POST" && url.pathname === "/seed") return this.seed(request);
    if (request.method === "POST" && url.pathname === "/claim") return this.claim(request);
    if (request.method === "POST" && url.pathname === "/claim-next") return this.claimNext(request);
    if (request.method === "POST" && url.pathname === "/complete") return this.complete(request);
    if (request.method === "POST" && url.pathname === "/queue-received") return this.queueReceived(request);
    if (request.method === "GET" && url.pathname === "/status") return this.status(url);
    return json({ error: "not_found" }, 404);
  }

  async seed(request) {
    let body;
    try { body = await readJson(request); } catch {
      return json({ error: "invalid_json" }, 400);
    }
    if (!taskId(body.task_id) || !isSyntheticPayload(body.payload)) return json({ error: "invalid_synthetic_task" }, 400);
    const payloadJson = canonicalJson(body.payload);
    const payloadHash = await sha256(body.payload);
    const now = Date.now();
    try {
      const outcome = this.ctx.storage.transactionSync(() => {
        const existing = this.sql.exec("SELECT payload_sha256, status, fence FROM tasks WHERE task_id = ?", body.task_id).toArray()[0];
        if (existing) {
          if (existing.payload_sha256 !== payloadHash) return { conflict: true };
          let outbox = this.sql.exec("SELECT sent_at_ms,delivery_generation FROM outbox WHERE task_id = ?", body.task_id).toArray()[0];
          if (!outbox && existing.status === "queued") {
            const generation = Math.max(1, existing.fence + 1);
            this.sql.exec("INSERT INTO outbox(task_id, attempts, sent_at_ms, delivery_generation) VALUES (?, 0, NULL, ?)",
              body.task_id, generation);
            outbox = { sent_at_ms: null, delivery_generation: generation };
          }
          return { duplicate: true, status: existing.status,
            pending_delivery: existing.status === "queued" && (!outbox || outbox.sent_at_ms === null) };
        }
        this.sql.exec(`INSERT INTO tasks
          (task_id,payload_json,payload_sha256,status,attempts,fence,created_at_ms,updated_at_ms)
          VALUES (?, ?, ?, 'queued', 0, 0, ?, ?)`, body.task_id, payloadJson, payloadHash, now, now);
        this.sql.exec("INSERT INTO outbox(task_id, attempts, sent_at_ms, delivery_generation) VALUES (?, 0, NULL, 1)", body.task_id);
        return { created: true, pending_delivery: true };
      });
      if (outcome.conflict) return json({ error: "idempotency_conflict" }, 409);
      if (outcome.pending_delivery) await this.ctx.storage.setAlarm(now + 10);
      return json({ task_id: body.task_id, ...outcome }, outcome.duplicate ? 200 : 202);
    } catch {
      return json({ error: "task_seed_failed" }, 503);
    }
  }

  async alarm() {
    await this.ready;
    const now = Date.now();
    const expired = this.sql.exec(
      "SELECT task_id, attempts FROM tasks WHERE status='running' AND lease_until_ms<=? ORDER BY lease_until_ms,task_id",
      now,
    ).toArray();
    if (expired.length) {
      this.ctx.storage.transactionSync(() => {
        for (const task of expired) {
          const current = this.sql.exec(
            "SELECT status,attempts,lease_until_ms FROM tasks WHERE task_id=?", task.task_id,
          ).toArray()[0];
          if (!current || current.status !== "running" || current.lease_until_ms > now) continue;
          if (current.attempts >= MAX_ATTEMPTS) {
            this.sql.exec(`UPDATE tasks SET status='dead',claim_id=NULL,lease_until_ms=NULL,updated_at_ms=?
              WHERE task_id=? AND status='running' AND lease_until_ms<=?`, now, task.task_id, now);
            continue;
          }
          this.sql.exec(`UPDATE tasks SET status='queued',claim_id=NULL,lease_until_ms=NULL,
            updated_at_ms=? WHERE task_id=? AND status='running' AND lease_until_ms<=?`,
          now, task.task_id, now);
          // Advance the durable delivery generation atomically with requeue.
          // Delayed/duplicate Queue messages from older generations are rejected.
          const generation = task.attempts + 1;
          this.sql.exec("DELETE FROM queue_receipts WHERE task_id=? AND delivery_generation < ?",
            task.task_id, generation);
          this.sql.exec(`INSERT INTO outbox(task_id,attempts,sent_at_ms,delivery_generation) VALUES (?,0,NULL,?)
            ON CONFLICT(task_id) DO UPDATE SET attempts=0,sent_at_ms=NULL,
              delivery_generation=excluded.delivery_generation`, task.task_id, generation);
        }
      });
    }
    const row = this.sql.exec("SELECT task_id,delivery_generation FROM outbox WHERE sent_at_ms IS NULL ORDER BY rowid LIMIT 1").toArray()[0];
    if (!row) {
      await this.scheduleNextAlarm();
      return;
    }
    try {
      await this.env.TASK_QUEUE.send({ task_id: row.task_id, delivery_generation: row.delivery_generation });
      const now = Date.now();
      this.ctx.storage.transactionSync(() => {
        this.sql.exec("UPDATE outbox SET attempts = attempts + 1, sent_at_ms = ? WHERE task_id = ? AND delivery_generation = ? AND sent_at_ms IS NULL",
          now, row.task_id, row.delivery_generation);
      });
    } catch {
      this.ctx.storage.transactionSync(() => {
        this.sql.exec("UPDATE outbox SET attempts = attempts + 1 WHERE task_id = ? AND delivery_generation = ?",
          row.task_id, row.delivery_generation);
      });
      await this.scheduleNextAlarm(30_000);
      return;
    }
    await this.scheduleNextAlarm();
  }

  async scheduleNextAlarm(outboxDelayMs = 10) {
    const now = Date.now();
    const pending = this.sql.exec("SELECT task_id FROM outbox WHERE sent_at_ms IS NULL LIMIT 1").toArray()[0];
    const nextLease = this.sql.exec(
      "SELECT MIN(lease_until_ms) AS lease_at FROM tasks WHERE status='running' AND lease_until_ms IS NOT NULL",
    ).toArray()[0]?.lease_at;
    if (pending) {
      await this.ctx.storage.setAlarm(now + outboxDelayMs);
      return;
    }
    if (Number.isSafeInteger(nextLease)) await this.ctx.storage.setAlarm(Math.max(now + 1, nextLease));
  }

  async claim(request) {
    let body;
    try { body = await readJson(request); } catch {
      return json({ error: "invalid_json" }, 400);
    }
    if (!taskId(body.task_id)) return json({ error: "invalid_task_id" }, 400);
    const now = Date.now();
    try {
      const outcome = this.ctx.storage.transactionSync(() => {
        const row = this.sql.exec("SELECT * FROM tasks WHERE task_id = ?", body.task_id).toArray()[0];
        if (!row) return { missing: true };
        if (row.status === "completed") return { completed: true, result: JSON.parse(row.result_json), result_sha256: row.result_sha256 };
        if (row.status === "dead") return { dead: true };
        if (row.status === "running" && row.lease_until_ms > now) return { busy: true, retry_after_ms: row.lease_until_ms - now };
        if (row.attempts >= MAX_ATTEMPTS) {
          this.sql.exec("UPDATE tasks SET status='dead',updated_at_ms=? WHERE task_id=?", now, body.task_id);
          return { dead: true };
        }
        const fence = row.fence + 1;
        const claimId = crypto.randomUUID();
        const leaseUntil = now + CLAIM_TTL_MS;
        this.sql.exec(`UPDATE tasks SET status='running', attempts=attempts+1, fence=?, claim_id=?,
          lease_until_ms=?, updated_at_ms=? WHERE task_id=?`, fence, claimId, leaseUntil, now, body.task_id);
        return { claimed: true, task_id: body.task_id, claim_id: claimId, fence,
          lease_until_ms: leaseUntil, payload: JSON.parse(row.payload_json) };
      });
      if (outcome.missing) return json({ error: "task_not_found" }, 404);
      if (outcome.busy) return json({ error: "claim_busy", retry_after_ms: outcome.retry_after_ms }, 409);
      if (outcome.dead) return json({ error: "retry_limit" }, 410);
      if (outcome.claimed) await this.scheduleNextAlarm();
      return json(outcome, outcome.completed ? 200 : 200);
    } catch {
      return json({ error: "claim_failed" }, 503);
    }
  }

  async claimNext(request) {
    await this.ready;
    const now = Date.now();
    const requestedTask = new URL(request.url).searchParams.get("task_id");
    if (requestedTask !== null && !taskId(requestedTask)) return json({ error: "invalid_task_id" }, 400);
    try {
      const outcome = this.ctx.storage.transactionSync(() => {
        // Require the receipt for the current outbox generation. A delayed receipt
        // from a previous lease attempt must never authorize a new claim.
        const row = (requestedTask === null
          ? this.sql.exec(`SELECT t.* FROM tasks t
            JOIN queue_receipts q ON q.task_id=t.task_id
            JOIN outbox o ON o.task_id=t.task_id AND o.delivery_generation=q.delivery_generation
            WHERE t.status='queued' ORDER BY t.created_at_ms,t.task_id LIMIT 1`)
          : this.sql.exec(`SELECT t.* FROM tasks t
            JOIN queue_receipts q ON q.task_id=t.task_id
            JOIN outbox o ON o.task_id=t.task_id AND o.delivery_generation=q.delivery_generation
            WHERE t.status='queued' AND t.task_id=? ORDER BY t.created_at_ms,t.task_id LIMIT 1`, requestedTask)
        ).toArray()[0];
        if (!row) return { empty: true };
        if (row.attempts >= MAX_ATTEMPTS) {
          this.sql.exec(`UPDATE tasks SET status='dead',claim_id=NULL,lease_until_ms=NULL,updated_at_ms=?
            WHERE task_id=? AND status='queued'`, now, row.task_id);
          return { empty: true, exhausted: true };
        }
        const fence = row.fence + 1;
        const claimId = crypto.randomUUID();
        const leaseUntil = now + CLAIM_TTL_MS;
        this.sql.exec(`UPDATE tasks SET status='running',attempts=attempts+1,fence=?,claim_id=?,
          lease_until_ms=?,updated_at_ms=? WHERE task_id=? AND status='queued'`,
        fence, claimId, leaseUntil, now, row.task_id);
        return { claimed: true, task_id: row.task_id, claim_id: claimId, fence,
          lease_until_ms: leaseUntil, payload: JSON.parse(row.payload_json) };
      });
      if (outcome.claimed) await this.scheduleNextAlarm();
      return json(outcome);
    } catch {
      return json({ error: "claim_failed" }, 503);
    }
  }

  async complete(request) {
    let body;
    try { body = await readJson(request); } catch {
      return json({ error: "invalid_json" }, 400);
    }
    if (!taskId(body.task_id) || typeof body.claim_id !== "string" ||
        !body.result || typeof body.result !== "object" || Array.isArray(body.result)) {
      return json({ error: "invalid_completion" }, 400);
    }
    const resultHash = await sha256(body.result);
    const now = Date.now();
    try {
      const outcome = this.ctx.storage.transactionSync(() => {
        const row = this.sql.exec("SELECT * FROM tasks WHERE task_id = ?", body.task_id).toArray()[0];
        if (!row) return { missing: true };
        if (row.status === "completed") {
          if (row.result_sha256 !== resultHash) return { conflict: true };
          return { duplicate: true, status: row.status, result_sha256: row.result_sha256 };
        }
        if (row.status !== "running" || row.claim_id !== body.claim_id || row.lease_until_ms <= now) return { stale: true };
        const payload = JSON.parse(row.payload_json);
        const expected = payload.values.reduce((sum, item) => sum + item, 0);
        if (!Number.isSafeInteger(body.result.value) || body.result.value !== expected ||
            body.result.worker !== "synthetic-python-1" ||
            Object.keys(body.result).sort().join(",") !== "value,worker") return { invalid_result: true };
        const resultJson = canonicalJson(body.result);
        this.sql.exec(`UPDATE tasks SET status='completed', result_json=?, result_sha256=?,
          lease_until_ms=NULL, updated_at_ms=? WHERE task_id=? AND claim_id=? AND fence=?`,
        resultJson, resultHash, now, body.task_id, body.claim_id, row.fence);
        return { completed: true, status: "completed", result_sha256: resultHash };
      });
      if (outcome.missing) return json({ error: "task_not_found" }, 404);
      if (outcome.conflict) return json({ error: "idempotency_conflict" }, 409);
      if (outcome.stale) return json({ error: "claim_stale" }, 409);
      if (outcome.invalid_result) return json({ error: "result_verification_failed" }, 422);
      return json(outcome, 200);
    } catch {
      return json({ error: "completion_failed" }, 503);
    }
  }

  async status(url) {
    const id = url.searchParams.get("task_id");
    if (!taskId(id)) return json({ error: "invalid_task_id" }, 400);
    try {
      const row = this.sql.exec(`SELECT t.task_id,t.status,t.attempts,t.fence,t.result_json,t.result_sha256,
        t.created_at_ms,t.updated_at_ms,o.delivery_generation AS queue_delivery_generation,
        CASE WHEN q.received_at_ms IS NULL THEN 0 ELSE 1 END AS queue_delivered,
        q.delivery_generation AS queue_received_generation,q.received_at_ms AS queue_received_at_ms
        FROM tasks t LEFT JOIN outbox o ON o.task_id=t.task_id
        LEFT JOIN queue_receipts q ON q.task_id=t.task_id AND q.delivery_generation=o.delivery_generation
        WHERE t.task_id=?`, id).toArray()[0];
      if (!row) return json({ error: "task_not_found" }, 404);
      return json({ ...row, result: row.result_json ? JSON.parse(row.result_json) : null });
    } catch {
      return json({ error: "status_failed" }, 503);
    }
  }

  async queueReceived(request) {
    let body;
    try { body = await readJson(request); } catch {
      return json({ error: "invalid_json" }, 400);
    }
    if (!taskId(body.task_id) || !Number.isSafeInteger(body.delivery_generation) || body.delivery_generation < 1) {
      return json({ error: "invalid_queue_delivery" }, 400);
    }
    try {
      const outcome = this.ctx.storage.transactionSync(() => {
        const outbox = this.sql.exec("SELECT delivery_generation FROM outbox WHERE task_id=?", body.task_id).toArray()[0];
        if (!outbox) return { missing: true };
        if (outbox.delivery_generation !== body.delivery_generation) return { stale_delivery: true };
        this.sql.exec(`INSERT INTO queue_receipts(task_id,delivery_generation,received_at_ms) VALUES (?,?,?)
          ON CONFLICT(task_id) DO UPDATE SET delivery_generation=excluded.delivery_generation,
            received_at_ms=excluded.received_at_ms
          WHERE queue_receipts.delivery_generation < excluded.delivery_generation`,
        body.task_id, body.delivery_generation, Date.now());
        return { received: true };
      });
      if (outcome.missing) return json({ error: "task_not_found" }, 404);
      if (outcome.stale_delivery) return json({ stale_delivery: true }, 200);
      return json(outcome, 200);
    } catch {
      return json({ error: "queue_receipt_failed" }, 503);
    }
  }
}
