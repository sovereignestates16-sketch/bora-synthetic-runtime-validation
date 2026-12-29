import test from "node:test";
import assert from "node:assert/strict";
import worker, { Coordinator } from "../src/worker.mjs";

const publisherToken = "publisher-secret-for-test-only";
const workerToken = "worker-secret-for-test-only";
const validTask = {
  task_id: "synthetic-task-001",
  payload: { operation: "sum", values: [2, 3] },
};

function environment({ queueReceiptStatus = 200 } = {}) {
  const calls = [];
  const stub = {
    async fetch(request) {
      assert.ok(request instanceof Request);
      const url = new URL(request.url);
      calls.push({ url, request });
      return new Response(JSON.stringify({ forwarded: url.pathname }), {
        status: url.pathname === "/seed" ? 202 :
          url.pathname === "/queue-received" ? queueReceiptStatus : 200,
        headers: { "content-type": "application/json" },
      });
    },
  };
  return {
    calls,
    env: {
      PILOT_TENANT: "synthetic",
      PILOT_PUBLISHER_TOKEN: publisherToken,
      PILOT_WORKER_TOKEN: workerToken,
      COORDINATOR: { idFromName: name => name, get: () => stub },
    },
  };
}

function request(path, { method = "POST", token, body } = {}) {
  const headers = {};
  if (token) headers.authorization = `Bearer ${token}`;
  if (body !== undefined) headers["content-type"] = "application/json";
  return new Request(`https://pilot.workers.dev${path}`, {
    method,
    headers,
    ...(body === undefined ? {} : { body: JSON.stringify(body) }),
  });
}

test("seed rejects an unauthenticated caller before Durable Object access", async () => {
  const state = environment();
  const response = await worker.fetch(request("/pilot/tasks", { body: validTask }), state.env);
  assert.equal(response.status, 401);
  assert.equal(state.calls.length, 0);
});

test("seed accepts only the allowlisted synthetic sum task", async () => {
  const state = environment();
  const response = await worker.fetch(request("/pilot/tasks", {
    token: publisherToken, body: validTask,
  }), state.env);
  assert.equal(response.status, 202);
  assert.equal(state.calls.length, 1);
  assert.equal(state.calls[0].url.pathname, "/seed");
  assert.deepEqual(await state.calls[0].request.json(), validTask);
});

test("seed rejects non-allowlisted operations and extra payload fields", async () => {
  const state = environment();
  const response = await worker.fetch(request("/pilot/tasks", {
    token: publisherToken,
    body: { task_id: "synthetic-task-002", payload: { operation: "shell", values: [2], cmd: "unsafe" } },
  }), state.env);
  assert.equal(response.status, 400);
  assert.equal(state.calls.length, 0);
});

test("streamed oversized request is rejected before the full body is buffered", async () => {
  const state = environment();
  const body = new ReadableStream({
    start(controller) {
      controller.enqueue(new Uint8Array(4097));
      controller.close();
    },
  });
  const response = await worker.fetch(new Request("https://pilot.workers.dev/pilot/tasks", {
    method: "POST",
    headers: { authorization: `Bearer ${publisherToken}`, "content-type": "application/json" },
    body,
    duplex: "half",
  }), state.env);
  assert.equal(response.status, 413);
  assert.equal(state.calls.length, 0);
});

test("worker claim requires its separate token and validates task ID", async () => {
  const state = environment();
  const unauthorized = await worker.fetch(request("/worker/claim", {
    token: publisherToken, body: { task_id: validTask.task_id },
  }), state.env);
  assert.equal(unauthorized.status, 401);
  const invalid = await worker.fetch(request("/worker/claim", {
    token: workerToken, body: { task_id: "../production" },
  }), state.env);
  assert.equal(invalid.status, 400);
  assert.equal(state.calls.length, 0);
});

test("worker claim-next requires the worker token and validates an optional synthetic task ID", async () => {
  const state = environment();
  const unauthorized = await worker.fetch(request("/worker/claim-next"), state.env);
  assert.equal(unauthorized.status, 401);
  assert.equal(state.calls.length, 0);

  const authorized = await worker.fetch(request("/worker/claim-next", { token: workerToken }), state.env);
  assert.equal(authorized.status, 200);
  assert.equal(state.calls.length, 1);
  assert.equal(state.calls[0].url.pathname, "/claim-next");
  assert.equal(state.calls[0].request.method, "POST");
  assert.equal(new URL(state.calls[0].request.url).searchParams.has("task_id"), false);

  const targeted = await worker.fetch(request(`/worker/claim-next?task_id=${validTask.task_id}`, {
    token: workerToken,
  }), state.env);
  assert.equal(targeted.status, 200);
  assert.equal(new URL(state.calls[1].request.url).searchParams.get("task_id"), validTask.task_id);
  const invalid = await worker.fetch(request("/worker/claim-next?task_id=../production", {
    token: workerToken,
  }), state.env);
  assert.equal(invalid.status, 400);
  assert.equal(state.calls.length, 2);
});

test("worker claim rejects non-synthetic task IDs", async () => {
  const state = environment();
  const response = await worker.fetch(request("/worker/claim", {
    token: workerToken, body: { task_id: "deal-123" },
  }), state.env);
  assert.equal(response.status, 400);
  assert.equal(state.calls.length, 0);
});

test("worker completion forwards only authenticated, bounded task results", async () => {
  const state = environment();
  const response = await worker.fetch(request("/worker/complete", {
    token: workerToken,
    body: { task_id: validTask.task_id, claim_id: "synthetic-claim-00000001",
      result: { value: 5, worker: "synthetic-python-1" } },
  }), state.env);
  assert.equal(response.status, 200);
  assert.equal(state.calls[0].url.pathname, "/complete");
});

test("worker status forwards a Request with the validated task ID", async () => {
  const state = environment();
  const response = await worker.fetch(request(`/worker/status?task_id=${validTask.task_id}`, {
    method: "GET", token: workerToken,
  }), state.env);
  assert.equal(response.status, 200);
  assert.equal(state.calls.length, 1);
  assert.equal(state.calls[0].url.pathname, "/status");
  assert.equal(state.calls[0].url.searchParams.get("task_id"), validTask.task_id);
  assert.equal(state.calls[0].request.method, "GET");
});

test("unknown routes fail closed", async () => {
  const state = environment();
  const response = await worker.fetch(new Request("https://pilot.workers.dev/anything"), state.env);
  assert.equal(response.status, 404);
  assert.equal(state.calls.length, 0);
});

test("Queue handler acknowledges only after durable receipt", async () => {
  const state = environment();
  let acknowledged = 0;
  let retried = 0;
  await worker.queue({ messages: [
    { body: { task_id: validTask.task_id, delivery_generation: 1 }, ack() { acknowledged += 1; }, retry() { retried += 1; } },
    { body: { task_id: validTask.task_id }, ack() { acknowledged += 1; }, retry() { retried += 1; } },
    { body: { task_id: "deal-123" }, ack() { acknowledged += 1; }, retry() { retried += 1; } },
  ] }, state.env);
  assert.equal(state.calls.length, 2);
  assert.equal(state.calls[0].url.pathname, "/queue-received");
  assert.equal(state.calls[0].request.method, "POST");
  assert.deepEqual(await state.calls[0].request.clone().json(), { task_id: validTask.task_id, delivery_generation: 1 });
  assert.deepEqual(await state.calls[1].request.clone().json(), { task_id: validTask.task_id, delivery_generation: 1 });
  assert.equal(acknowledged, 2);
  assert.equal(retried, 1);

  const unavailable = environment({ queueReceiptStatus: 503 });
  let unacknowledged = 0;
  let retriedWithoutReceipt = 0;
  await worker.queue({ messages: [
    { body: { task_id: validTask.task_id, delivery_generation: 1 }, ack() { unacknowledged += 1; }, retry() { retriedWithoutReceipt += 1; } },
  ] }, unavailable.env);
  assert.equal(unavailable.calls.length, 1);
  assert.equal(unacknowledged, 0);
  assert.equal(retriedWithoutReceipt, 1);
});

class SeedSQLFake {
  constructor() {
    this.tasks = new Map();
    this.outbox = new Map();
    this.schema = {
      outbox: ["task_id", "attempts", "sent_at_ms"],
      queue_receipts: ["task_id", "received_at_ms"],
    };
  }

  exec(statement, ...args) {
    const sql = statement.replace(/\s+/g, " ").trim().toUpperCase();
    if (sql.startsWith("CREATE TABLE IF NOT EXISTS")) return { toArray: () => [] };
    if (sql.startsWith("SELECT O.TASK_ID,T.FENCE FROM OUTBOX O JOIN TASKS T")) return { toArray: () => [] };
    const pragma = sql.match(/^PRAGMA TABLE_INFO\((OUTBOX|QUEUE_RECEIPTS)\)$/);
    if (pragma) return { toArray: () => this.schema[pragma[1].toLowerCase()].map(name => ({ name })) };
    const alter = sql.match(/^ALTER TABLE (OUTBOX|QUEUE_RECEIPTS) ADD COLUMN DELIVERY_GENERATION/);
    if (alter) {
      this.schema[alter[1].toLowerCase()].push("delivery_generation");
      return { toArray: () => [] };
    }
    if (sql.startsWith("SELECT PAYLOAD_SHA256, STATUS, FENCE FROM TASKS WHERE TASK_ID = ?")) {
      const row = this.tasks.get(args[0]);
      return { toArray: () => row ? [{ payload_sha256: row.payload_sha256, status: row.status, fence: row.fence }] : [] };
    }
    if (sql.startsWith("SELECT PAYLOAD_SHA256, STATUS FROM TASKS WHERE TASK_ID = ?")) {
      const row = this.tasks.get(args[0]);
      return { toArray: () => row ? [{ payload_sha256: row.payload_sha256, status: row.status }] : [] };
    }
    if (sql.startsWith("SELECT * FROM TASKS WHERE TASK_ID = ?")) {
      const row = this.tasks.get(args[0]);
      return { toArray: () => row ? [row] : [] };
    }
    if (sql.startsWith("SELECT SENT_AT_MS,DELIVERY_GENERATION FROM OUTBOX WHERE TASK_ID = ?")) {
      const row = this.outbox.get(args[0]);
      return { toArray: () => row ? [{ sent_at_ms: row.sent_at_ms, delivery_generation: row.delivery_generation }] : [] };
    }
    if (sql.startsWith("INSERT INTO TASKS")) {
      this.tasks.set(args[0], { task_id: args[0], payload_json: args[1], payload_sha256: args[2],
        status: "queued", attempts: 0, fence: 0, created_at_ms: args[3], updated_at_ms: args[4] });
      return { toArray: () => [] };
    }
    if (sql.startsWith("INSERT INTO OUTBOX")) {
      this.outbox.set(args[0], { sent_at_ms: null, delivery_generation: args[1] ?? 1 });
      return { toArray: () => [] };
    }
    throw new Error(`unsupported fake SQL statement: ${statement}`);
  }
}

function coordinatorContext({ failFirstAlarm = false } = {}) {
  const sql = new SeedSQLFake();
  const state = {
    storage: {
      sql,
      alarmCalls: 0,
      async setAlarm() {
        this.alarmCalls += 1;
        if (failFirstAlarm && this.alarmCalls === 1) throw new Error("synthetic alarm failure");
      },
      transactionSync(operation) {
        const beforeTasks = new Map(sql.tasks);
        const beforeOutbox = new Map(sql.outbox);
        try { return operation(); } catch (error) {
          sql.tasks = beforeTasks;
          sql.outbox = beforeOutbox;
          throw error;
        }
      },
    },
    blockConcurrencyWhile(operation) { return operation(); },
  };
  return state;
}

test("duplicate seed re-arms an outbox left unscheduled by alarm failure", async () => {
  const state = coordinatorContext({ failFirstAlarm: true });
  const coordinator = new Coordinator(state, {});
  const request = () => new Request("https://coordinator.internal/seed", {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(validTask),
  });

  const first = await coordinator.fetch(request());
  assert.equal(first.status, 503);
  assert.equal(state.storage.sql.tasks.get(validTask.task_id).status, "queued");
  assert.equal(state.storage.sql.outbox.get(validTask.task_id).sent_at_ms, null);

  const retry = await coordinator.fetch(request());
  assert.equal(retry.status, 200);
  assert.equal(state.storage.alarmCalls, 2);
  assert.equal(state.storage.sql.outbox.get(validTask.task_id).sent_at_ms, null);
});

class RecoverySQLFake {
  constructor(tasks, outbox = new Map(), receipts = new Map()) {
    this.tasks = tasks;
    this.outbox = outbox;
    this.receipts = receipts;
    // Model the existing deployed c8 schema: the constructor must add these two
    // columns exactly once before any request can observe the object.
    this.columns = {
      outbox: new Set(["task_id", "attempts", "sent_at_ms"]),
      queue_receipts: new Set(["task_id", "received_at_ms"]),
    };
  }

  exec(statement, ...args) {
    const sql = statement.replace(/\s+/g, " ").trim().toLowerCase();
    if (sql.startsWith("create table if not exists")) return { toArray: () => [] };
    if (sql.startsWith("pragma table_info(")) {
      const table = sql.slice("pragma table_info(".length).split(")", 1)[0];
      return { toArray: () => [...this.columns[table]].map(name => ({ name })) };
    }
    if (sql.startsWith("alter table ") && sql.includes(" add column delivery_generation")) {
      const table = sql.split(/\s+/)[2];
      this.columns[table].add("delivery_generation");
      return { toArray: () => [] };
    }
    if (sql.startsWith("select task_id, attempts from tasks where status='running'")) {
      return { toArray: () => [...this.tasks.values()]
        .filter(task => task.status === "running" && task.lease_until_ms <= args[0])
        .map(task => ({ task_id: task.task_id, attempts: task.attempts })) };
    }
    if (sql.startsWith("select o.task_id,t.fence from outbox o join tasks t")) {
      return { toArray: () => [...this.outbox].flatMap(([taskId, outbox]) => {
        const task = this.tasks.get(taskId);
        return task?.status === "queued" && task.fence > 0 && outbox.delivery_generation <= task.fence
          ? [{ task_id: taskId, fence: task.fence }] : [];
      }) };
    }
    if (sql.startsWith("select t.* from tasks t join queue_receipts q") &&
        sql.includes("join outbox o") && sql.includes("delivery_generation=q.delivery_generation")) {
      const selected = [...this.tasks.values()]
        .filter(task => {
          const outbox = this.outbox.get(task.task_id);
          const receipt = this.receipts.get(task.task_id);
          return task.status === "queued" && outbox && receipt &&
            outbox.delivery_generation === receipt.delivery_generation &&
            (!sql.includes("and t.task_id=?") || task.task_id === args[0]);
        })
        .sort((a, b) => (a.created_at_ms ?? 0) - (b.created_at_ms ?? 0) || a.task_id.localeCompare(b.task_id));
      return { toArray: () => selected.length ? [{ ...selected[0] }] : [] };
    }
    if (sql.startsWith("update outbox set attempts=0,sent_at_ms=null,delivery_generation=?")) {
      const row = this.outbox.get(args[1]);
      if (row && row.delivery_generation <= args[2]) {
        Object.assign(row, { attempts: 0, sent_at_ms: null, delivery_generation: args[0] });
      }
      return { toArray: () => [] };
    }
    if (sql.startsWith("select status,attempts,lease_until_ms from tasks where task_id=?")) {
      const task = this.tasks.get(args[0]);
      return { toArray: () => task ? [{ status: task.status, attempts: task.attempts,
        lease_until_ms: task.lease_until_ms }] : [] };
    }
    if (sql.startsWith("update tasks set status='dead'")) {
      const task = this.tasks.get(args[1]);
      if (task?.status === "queued") {
        Object.assign(task, { status: "dead", claim_id: null, lease_until_ms: null, updated_at_ms: args[0] });
      } else if (task?.status === "running" && task.lease_until_ms <= args[2]) {
        Object.assign(task, { status: "dead", claim_id: null, lease_until_ms: null, updated_at_ms: args[0] });
      }
      return { changes: task?.status === "dead" ? 1 : 0, toArray: () => [] };
    }
    if (sql.startsWith("update tasks set status='queued'")) {
      const task = this.tasks.get(args[1]);
      const changed = task?.status === "running" && task.lease_until_ms <= args[2];
      if (changed) Object.assign(task, { status: "queued", claim_id: null, lease_until_ms: null, updated_at_ms: args[0] });
      return { changes: changed ? 1 : 0, toArray: () => [] };
    }
    if (sql.startsWith("update tasks set status='running',attempts=attempts+1,fence=?,claim_id=?")) {
      const task = this.tasks.get(args[4]);
      if (task?.status === "queued") Object.assign(task, {
        status: "running", attempts: task.attempts + 1, fence: args[0], claim_id: args[1],
        lease_until_ms: args[2], updated_at_ms: args[3],
      });
      return { toArray: () => [] };
    }
    if (sql.startsWith("delete from queue_receipts where task_id=? and delivery_generation < ?")) {
      const receipt = this.receipts.get(args[0]);
      if (receipt && receipt.delivery_generation < args[1]) this.receipts.delete(args[0]);
      return { toArray: () => [] };
    }
    if (sql.startsWith("insert into outbox(task_id,attempts,sent_at_ms,delivery_generation)")) {
      const existing = this.outbox.get(args[0]);
      const generation = args[1];
      this.outbox.set(args[0], existing
        ? { ...existing, attempts: 0, sent_at_ms: null, delivery_generation: generation }
        : { attempts: 0, sent_at_ms: null, delivery_generation: generation });
      return { toArray: () => [] };
    }
    if (sql.startsWith("select delivery_generation from outbox where task_id=?")) {
      const row = this.outbox.get(args[0]);
      return { toArray: () => row ? [{ delivery_generation: row.delivery_generation }] : [] };
    }
    if (sql.startsWith("insert into queue_receipts(task_id,delivery_generation,received_at_ms)")) {
      const existing = this.receipts.get(args[0]);
      if (!existing || existing.delivery_generation < args[1]) {
        this.receipts.set(args[0], { delivery_generation: args[1], received_at_ms: args[2] });
      }
      return { toArray: () => [] };
    }
    if (sql.startsWith("select t.task_id,t.status,t.attempts,t.fence,t.result_json,t.result_sha256")) {
      const task = this.tasks.get(args[0]);
      const outbox = this.outbox.get(args[0]);
      const receipt = this.receipts.get(args[0]);
      const freshReceipt = receipt && outbox && receipt.delivery_generation === outbox.delivery_generation ? receipt : null;
      return { toArray: () => task ? [{
        task_id: task.task_id, status: task.status, attempts: task.attempts, fence: task.fence,
        result_json: task.result_json ?? null, result_sha256: task.result_sha256 ?? null,
        created_at_ms: task.created_at_ms ?? 1, updated_at_ms: task.updated_at_ms ?? 1,
        queue_delivery_generation: outbox?.delivery_generation ?? null,
        queue_delivered: freshReceipt ? 1 : 0,
        queue_received_generation: freshReceipt?.delivery_generation ?? null,
        queue_received_at_ms: freshReceipt?.received_at_ms ?? null,
      }] : [] };
    }
    if (sql.startsWith("select task_id,delivery_generation from outbox where sent_at_ms is null")) {
      const entry = [...this.outbox].find(([, item]) => item.sent_at_ms === null);
      return { toArray: () => entry ? [{ task_id: entry[0], delivery_generation: entry[1].delivery_generation }] : [] };
    }
    if (sql.startsWith("select task_id from outbox where sent_at_ms is null")) {
      const entry = [...this.outbox].find(([, item]) => item.sent_at_ms === null);
      return { toArray: () => entry ? [{ task_id: entry[0] }] : [] };
    }
    if (sql.startsWith("update outbox set attempts = attempts + 1, sent_at_ms = ?")) {
      const row = this.outbox.get(args[1]);
      if (row?.delivery_generation === args[2] && row.sent_at_ms === null) {
        Object.assign(row, { attempts: row.attempts + 1, sent_at_ms: args[0] });
      }
      return { toArray: () => [] };
    }
    if (sql.startsWith("update outbox set attempts = attempts + 1 where task_id = ? and delivery_generation = ?")) {
      const row = this.outbox.get(args[0]);
      if (row?.delivery_generation === args[1]) row.attempts += 1;
      return { toArray: () => [] };
    }
    if (sql.startsWith("select min(lease_until_ms) as lease_at from tasks")) {
      const leases = [...this.tasks.values()]
        .filter(task => task.status === "running" && task.lease_until_ms !== null)
        .map(task => task.lease_until_ms);
      return { toArray: () => [{ lease_at: leases.length ? Math.min(...leases) : null }] };
    }
    throw new Error(`unsupported recovery fake SQL: ${statement}`);
  }
}

function coordinatorClaimNextRequest(taskId) {
  const url = new URL("https://coordinator.internal/claim-next");
  if (taskId !== undefined) url.searchParams.set("task_id", taskId);
  return new Request(url, { method: "POST" });
}

function coordinatorClaimNext(tasks, outbox, receipts) {
  const sql = new RecoverySQLFake(tasks, outbox, receipts);
  const state = {
    storage: {
      sql,
      transactionSync(operation) { return operation(); },
      async setAlarm(when) { this.alarmAt = when; },
    },
    blockConcurrencyWhile(operation) { return operation(); },
  };
  return { coordinator: new Coordinator(state, {}), storage: state.storage };
}

test("claim-next requires the receipt for the current Queue generation", async () => {
  const task = { task_id: validTask.task_id, payload_json: JSON.stringify(validTask.payload),
    status: "queued", attempts: 1, fence: 1, claim_id: null, lease_until_ms: null,
    created_at_ms: 1, updated_at_ms: 1 };
  const outbox = new Map([[task.task_id, { attempts: 0, sent_at_ms: 1, delivery_generation: 2 }]]);
  const receipts = new Map([[task.task_id, { delivery_generation: 1, received_at_ms: 1 }]]);
  const { coordinator, storage } = coordinatorClaimNext(new Map([[task.task_id, task]]), outbox, receipts);

  const stale = await coordinator.claimNext(coordinatorClaimNextRequest());
  assert.deepEqual(await stale.json(), { empty: true });
  assert.equal(task.status, "queued");

  receipts.set(task.task_id, { delivery_generation: 2, received_at_ms: 2 });
  const fresh = await coordinator.claimNext(coordinatorClaimNextRequest());
  const claim = await fresh.json();
  assert.equal(claim.claimed, true);
  assert.equal(claim.task_id, task.task_id);
  assert.equal(claim.fence, 2);
  assert.deepEqual(claim.payload, validTask.payload);
  assert.equal(storage.alarmAt, claim.lease_until_ms);
});

test("targeted claim-next does not steal an older unrelated synthetic task", async () => {
  const first = { task_id: "synthetic-first", payload_json: JSON.stringify(validTask.payload),
    status: "queued", attempts: 0, fence: 0, claim_id: null, lease_until_ms: null,
    created_at_ms: 1, updated_at_ms: 1 };
  const requested = { task_id: "synthetic-requested", payload_json: JSON.stringify(validTask.payload),
    status: "queued", attempts: 0, fence: 0, claim_id: null, lease_until_ms: null,
    created_at_ms: 2, updated_at_ms: 2 };
  const tasks = new Map([[first.task_id, first], [requested.task_id, requested]]);
  const outbox = new Map([first, requested].map(task => [task.task_id, { attempts: 1, sent_at_ms: 1, delivery_generation: 1 }]));
  const receipts = new Map([first, requested].map(task => [task.task_id, { delivery_generation: 1, received_at_ms: 1 }]));
  const { coordinator } = coordinatorClaimNext(tasks, outbox, receipts);

  const response = await coordinator.claimNext(coordinatorClaimNextRequest(requested.task_id));
  const body = await response.json();

  assert.equal(body.claimed, true);
  assert.equal(body.task_id, requested.task_id);
  assert.equal(first.status, "queued");
  assert.equal(first.attempts, 0);
  assert.equal(requested.status, "running");
});

test("concurrent claim-next requests return a queued task at most once", async () => {
  const task = { task_id: validTask.task_id, payload_json: JSON.stringify(validTask.payload),
    status: "queued", attempts: 0, fence: 0, claim_id: null, lease_until_ms: null,
    created_at_ms: 1, updated_at_ms: 1 };
  const outbox = new Map([[task.task_id, { attempts: 1, sent_at_ms: 1, delivery_generation: 1 }]]);
  const receipts = new Map([[task.task_id, { delivery_generation: 1, received_at_ms: 1 }]]);
  const { coordinator } = coordinatorClaimNext(new Map([[task.task_id, task]]), outbox, receipts);
  const results = await Promise.all([
    coordinator.claimNext(coordinatorClaimNextRequest()),
    coordinator.claimNext(coordinatorClaimNextRequest()),
  ]);
  const bodies = await Promise.all(results.map(response => response.json()));
  assert.equal(bodies.filter(body => body.claimed).length, 1);
  assert.equal(bodies.filter(body => body.empty).length, 1);
  assert.equal(task.attempts, 1);
  assert.equal(task.fence, 1);
});

test("alarm durably requeues an expired claim and republishes its Queue delivery", async () => {
  const task = { task_id: validTask.task_id, status: "running", attempts: 1,
    claim_id: "synthetic-expired-claim", lease_until_ms: Date.now() - 1 };
  const sql = new RecoverySQLFake(new Map([[task.task_id, task]]));
  const sent = [];
  const state = {
    storage: {
      sql,
      transactionSync(operation) { return operation(); },
      async setAlarm(when) { this.alarmAt = when; },
    },
    blockConcurrencyWhile(operation) { return operation(); },
  };
  const coordinator = new Coordinator(state, { TASK_QUEUE: { async send(message) { sent.push(message); } } });

  await coordinator.alarm();

  assert.equal(task.status, "queued");
  assert.equal(task.claim_id, null);
  assert.equal(task.lease_until_ms, null);
  assert.deepEqual(sent, [{ task_id: task.task_id, delivery_generation: 2 }]);
  assert.notEqual(sql.outbox.get(task.task_id).sent_at_ms, null);
  assert.equal(sql.outbox.get(task.task_id).delivery_generation, 2);
});

test("expired lease rejects an old Queue generation and exposes only the fresh retry receipt", async () => {
  const oldReceiptAt = Date.now() - 2_000;
  const task = { task_id: validTask.task_id, status: "running", attempts: 1, fence: 1,
    claim_id: "synthetic-expired-claim", lease_until_ms: Date.now() - 1,
    result_json: null, result_sha256: null };
  const receipts = new Map([[task.task_id, { delivery_generation: 1, received_at_ms: oldReceiptAt }]]);
  const outbox = new Map([[task.task_id, { attempts: 1, sent_at_ms: oldReceiptAt, delivery_generation: 1 }]]);
  const sql = new RecoverySQLFake(new Map([[task.task_id, task]]), outbox, receipts);
  const sent = [];
  const state = {
    storage: {
      sql,
      transactionSync(operation) { return operation(); },
      async setAlarm(when) { this.alarmAt = when; },
    },
    blockConcurrencyWhile(operation) { return operation(); },
  };
  const coordinator = new Coordinator(state, { TASK_QUEUE: { async send(message) { sent.push(message); } } });

  await coordinator.alarm();

  assert.equal(task.status, "queued");
  assert.equal(task.result_json, null, "recovery must not complete the task");
  assert.deepEqual(sent, [{ task_id: task.task_id, delivery_generation: 2 }]);
  assert.equal(outbox.get(task.task_id).delivery_generation, 2, "retry must advance the delivery generation");
  assert.equal(receipts.has(task.task_id), false, "requeue must atomically remove the old receipt");
  assert.notEqual(outbox.get(task.task_id).sent_at_ms, null);

  const beforeReceipt = await coordinator.status(new URL(`https://coordinator.internal/status?task_id=${task.task_id}`));
  const pendingStatus = await beforeReceipt.json();
  assert.equal(pendingStatus.queue_delivered, 0);
  assert.equal(pendingStatus.queue_delivery_generation, 2);
  assert.equal(pendingStatus.queue_received_generation, null);
  assert.equal(pendingStatus.queue_received_at_ms, null);

  const staleReceipt = await coordinator.queueReceived(new Request("https://coordinator.internal/queue-received", {
    method: "POST", headers: { "content-type": "application/json" },
    body: JSON.stringify({ task_id: task.task_id, delivery_generation: 1 }),
  }));
  assert.equal(staleReceipt.status, 200);
  assert.deepEqual(await staleReceipt.json(), { stale_delivery: true });
  assert.equal(receipts.has(task.task_id), false, "stale delivery must not recreate an old-generation receipt");

  const receipt = await coordinator.queueReceived(new Request("https://coordinator.internal/queue-received", {
    method: "POST", headers: { "content-type": "application/json" },
    body: JSON.stringify({ task_id: task.task_id, delivery_generation: 2 }),
  }));
  assert.equal(receipt.status, 200);

  const afterReceipt = await coordinator.status(new URL(`https://coordinator.internal/status?task_id=${task.task_id}`));
  const deliveredStatus = await afterReceipt.json();
  assert.equal(deliveredStatus.queue_delivered, 1);
  assert.equal(deliveredStatus.queue_delivery_generation, 2);
  assert.equal(deliveredStatus.queue_received_generation, 2);
  assert.ok(deliveredStatus.queue_received_at_ms > oldReceiptAt, "retry must have a fresh receipt timestamp");
  assert.equal(deliveredStatus.status, "queued");
  assert.equal(deliveredStatus.result, null);
});

test("legacy schema upgrade fences a queued retry and clears its c8 receipt", async () => {
  const task = { task_id: validTask.task_id, status: "queued", attempts: 1, fence: 1,
    result_json: null, result_sha256: null };
  const oldReceiptAt = Date.now() - 2_000;
  const outbox = new Map([[task.task_id, { attempts: 1, sent_at_ms: oldReceiptAt, delivery_generation: 1 }]]);
  const receipts = new Map([[task.task_id, { delivery_generation: 1, received_at_ms: oldReceiptAt }]]);
  const sql = new RecoverySQLFake(new Map([[task.task_id, task]]), outbox, receipts);
  const state = { storage: { sql, transactionSync(operation) { return operation(); } },
    blockConcurrencyWhile(operation) { return operation(); } };
  const coordinator = new Coordinator(state, {});

  await coordinator.ready;

  assert.equal(outbox.get(task.task_id).delivery_generation, 2);
  assert.equal(outbox.get(task.task_id).sent_at_ms, null);
  assert.equal(receipts.has(task.task_id), false);
});

test("alarm marks an expired claim dead at the configured attempt limit", async () => {
  const task = { task_id: validTask.task_id, status: "running", attempts: 3,
    claim_id: "synthetic-expired-claim", lease_until_ms: Date.now() - 1 };
  const sql = new RecoverySQLFake(new Map([[task.task_id, task]]));
  const state = {
    storage: { sql, transactionSync(operation) { return operation(); }, async setAlarm() {} },
    blockConcurrencyWhile(operation) { return operation(); },
  };
  const coordinator = new Coordinator(state, { TASK_QUEUE: { async send() { assert.fail("dead work must not be republished"); } } });

  await coordinator.alarm();

  assert.equal(task.status, "dead");
  assert.equal(task.claim_id, null);
  assert.equal(task.lease_until_ms, null);
  assert.equal(sql.outbox.has(task.task_id), false);
});
