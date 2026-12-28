#!/usr/bin/env python3
"""Execute exactly one synthetic sum task against the reviewed Cloudflare pilot."""

import hashlib
import json
import os
import re
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen


def request_json(base_url, path, token, method="GET", body=None):
    data = None if body is None else json.dumps(body, separators=(",", ":")).encode()
    request = Request(
        base_url + path,
        data=data,
        method=method,
        headers={
            "Authorization": "Bearer " + token,
            "Accept": "application/json",
            **({"Content-Type": "application/json"} if data is not None else {}),
        },
    )
    try:
        with urlopen(request, timeout=5) as response:
            return response.status, json.loads(response.read())
    except HTTPError as error:
        raise RuntimeError(f"pilot request returned HTTP {error.code}") from None
    except (URLError, TimeoutError) as error:
        raise RuntimeError(f"pilot request failed: {type(error).__name__}") from None


def main():
    base_url = os.environ.get("PILOT_BASE_URL", "").rstrip("/")
    publisher_token = os.environ.get("PILOT_PUBLISHER_TOKEN", "")
    worker_token = os.environ.get("PILOT_WORKER_TOKEN", "")
    run_id = os.environ.get("GITHUB_RUN_ID", "")
    parsed = urlparse(base_url)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.port is not None or
            parsed.username is not None or parsed.password is not None or
            parsed.path or parsed.query or parsed.fragment or
            not re.fullmatch(
                r"bora-synthetic-cloud-pilot\.(?:[a-z0-9]|[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9]))\.workers\.dev",
                parsed.hostname,
            )):
        raise SystemExit("PILOT_BASE_URL must be this pilot Worker HTTPS origin only")
    if not publisher_token or not worker_token or not run_id.isdigit():
        raise SystemExit("pilot secrets and run ID are required")

    task_id = f"synthetic-pilot-{run_id}"
    payload = {"operation": "sum", "values": [2, 3]}
    status, seeded = request_json(
        base_url, "/pilot/tasks", publisher_token, "POST",
        {"task_id": task_id, "payload": payload},
    )
    if status != 202 or seeded.get("task_id") != task_id:
        raise SystemExit("synthetic task was not accepted")

    deadline = time.monotonic() + 20
    while True:
        status, snapshot = request_json(
            base_url, f"/worker/status?task_id={task_id}", worker_token,
        )
        if status != 200:
            raise SystemExit("task status was not available")
        if snapshot.get("queue_delivered") in (1, True):
            break
        if time.monotonic() >= deadline:
            raise SystemExit("Queue receipt was not persisted before timeout")
        time.sleep(0.25)

    status, claim = request_json(
        base_url, "/worker/claim", worker_token, "POST", {"task_id": task_id},
    )
    if status != 200 or claim.get("claimed") is not True or claim.get("payload") != payload:
        raise SystemExit("synthetic task claim failed")

    result = {"value": sum(claim["payload"]["values"]), "worker": "synthetic-python-1"}
    status, complete = request_json(
        base_url, "/worker/complete", worker_token, "POST",
        {"task_id": task_id, "claim_id": claim["claim_id"], "result": result},
    )
    if status != 200 or complete.get("completed") is not True:
        raise SystemExit("synthetic task completion failed")

    canonical = json.dumps(result, sort_keys=True, separators=(",", ":")).encode()
    expected_digest = hashlib.sha256(canonical).hexdigest()
    if complete.get("result_sha256") != expected_digest:
        raise SystemExit("completion digest did not match the Python result")
    status, final = request_json(
        base_url, f"/worker/status?task_id={task_id}", worker_token,
    )
    if (status != 200 or final.get("status") != "completed" or
            final.get("result") != result or final.get("result_sha256") != expected_digest):
        raise SystemExit("persisted completion did not match the Python result")

    print("PASS one synthetic Python task: Queue receipt, claim, sum, completion and SHA-256 verified")


if __name__ == "__main__":
    main()
