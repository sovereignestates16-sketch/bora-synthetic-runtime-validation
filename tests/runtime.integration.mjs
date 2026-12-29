import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { createServer } from "node:net";

const publisherToken = "synthetic-local-publisher-token";
const workerToken = "synthetic-local-worker-token";
const taskId = "synthetic-runtime-check-001";
const payload = { operation: "sum", values: [2, 3] };

function freePort() {
  return new Promise((resolve, reject) => {
    const server = createServer();
    server.once("error", reject);
    server.listen(0, "127.0.0.1", () => {
      const { port } = server.address();
      server.close(error => error ? reject(error) : resolve(port));
    });
  });
}

async function waitForServer(url, child, output) {
  const deadline = Date.now() + 30_000;
  while (Date.now() < deadline) {
    if (child.startupError) throw child.startupError;
    if (child.exitCode !== null) throw new Error(`Wrangler exited early (${child.exitCode}): ${output.join("")}`);
    try {
      const response = await fetch(`${url}/worker/status?task_id=${taskId}`, {
        headers: { authorization: `Bearer ${workerToken}` },
        signal: AbortSignal.timeout(1000),
      });
      if (response.status === 404 || response.status === 200) return;
    } catch {
      // The local runtime is still starting.
    }
    await new Promise(resolve => setTimeout(resolve, 250));
  }
  throw new Error(`Wrangler did not start: ${output.join("")}`);
}

async function jsonRequest(url, path, { method = "GET", token, body } = {}) {
  const response = await fetch(`${url}${path}`, {
    method,
    headers: {
      ...(token ? { authorization: `Bearer ${token}` } : {}),
      ...(body === undefined ? {} : { "content-type": "application/json" }),
    },
    ...(body === undefined ? {} : { body: JSON.stringify(body) }),
    signal: AbortSignal.timeout(5000),
  });
  return { status: response.status, body: await response.json() };
}

const port = await freePort();
const url = `http://127.0.0.1:${port}`;
const output = [];
const child = spawn(process.execPath, [
  "node_modules/wrangler/bin/wrangler.js", "dev", "--local", "--ip", "127.0.0.1",
  "--port", String(port), "--log-level", "error",
], {
  cwd: process.cwd(),
  env: { ...process.env, WRANGLER_SEND_METRICS: "false", NO_COLOR: "1" },
  stdio: ["ignore", "pipe", "pipe"],
});
child.startupError = null;
child.on("error", error => { child.startupError = error; });
child.stdout.on("data", chunk => output.push(chunk.toString()));
child.stderr.on("data", chunk => output.push(chunk.toString()));

try {
  await waitForServer(url, child, output);

  const seeded = await jsonRequest(url, "/pilot/tasks", {
    method: "POST", token: publisherToken, body: { task_id: taskId, payload },
  });
  assert.equal(seeded.status, 202);
  assert.equal(seeded.body.task_id, taskId);

  const before = await jsonRequest(url, `/worker/status?task_id=${taskId}`, { token: workerToken });
  assert.equal(before.status, 200);
  assert.equal(before.body.status, "queued");

  let queueDelivered = before.body.queue_delivered === 1 || before.body.queue_delivered === true;
  const deliveryDeadline = Date.now() + 20_000;
  while (!queueDelivered && Date.now() < deliveryDeadline) {
    await new Promise(resolve => setTimeout(resolve, 250));
    const snapshot = await jsonRequest(url, `/worker/status?task_id=${taskId}`, { token: workerToken });
    assert.equal(snapshot.status, 200);
    queueDelivered = snapshot.body.queue_delivered === 1 || snapshot.body.queue_delivered === true;
  }
  assert.equal(queueDelivered, true, "local Queue consumer must persist delivery before task execution");

  const claimed = await jsonRequest(url, `/worker/claim-next?task_id=${taskId}`, {
    method: "POST", token: workerToken,
  });
  assert.equal(claimed.status, 200);
  assert.equal(claimed.body.claimed, true);
  assert.equal(claimed.body.task_id, taskId);
  assert.deepEqual(claimed.body.payload, payload);

  const completed = await jsonRequest(url, "/worker/complete", {
    method: "POST", token: workerToken,
    body: { task_id: taskId, claim_id: claimed.body.claim_id,
      result: { value: 5, worker: "synthetic-python-1" } },
  });
  assert.equal(completed.status, 200);
  assert.equal(completed.body.completed, true);
  assert.match(completed.body.result_sha256, /^[a-f0-9]{64}$/);

  const after = await jsonRequest(url, `/worker/status?task_id=${taskId}`, { token: workerToken });
  assert.equal(after.status, 200);
  assert.equal(after.body.status, "completed");
  assert.deepEqual(after.body.result, { value: 5, worker: "synthetic-python-1" });

  const replay = await jsonRequest(url, "/worker/claim", {
    method: "POST", token: workerToken, body: { task_id: taskId },
  });
  assert.equal(replay.status, 200);
  assert.equal(replay.body.completed, true);
  console.log("PASS local Wrangler runtime: Durable Object storage, Queue receipt-gated claim-next, completion, digest and replay");
} finally {
  if (child.exitCode === null) {
    child.kill("SIGTERM");
    let timer;
    await Promise.race([
      new Promise(resolve => child.once("exit", resolve)),
      new Promise(resolve => { timer = setTimeout(resolve, 5000); }),
    ]);
    if (timer) clearTimeout(timer);
    if (child.exitCode === null) child.kill("SIGKILL");
  }
}
