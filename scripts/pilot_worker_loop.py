#!/usr/bin/env python3
"""Bounded synthetic worker that discovers queued tasks through claim-next."""

import hashlib
import json
import os
import re
import time
from urllib.parse import urlparse

try:
    from .pilot_worker import request_json
except ImportError:  # direct script invocation by Actions
    from pilot_worker import request_json

DEFAULT_MAX_SECONDS = 240
DEFAULT_MAX_TASKS = 10
DEFAULT_IDLE_SECONDS = 2


def _positive_int(value, name, maximum):
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        raise SystemExit(f"{name} must be an integer") from None
    if parsed < 1 or parsed > maximum:
        raise SystemExit(f"{name} must be between 1 and {maximum}")
    return parsed


def _origin(raw):
    base = (raw or "").rstrip("/")
    parsed = urlparse(base)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.port is not None or
            parsed.username is not None or parsed.password is not None or
            parsed.path or parsed.query or parsed.fragment or
            not re.fullmatch(
                r"bora-synthetic-cloud-pilot\.(?:[a-z0-9]|[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9]))\.workers\.dev",
                parsed.hostname,
            )):
        raise SystemExit("PILOT_BASE_URL must be this pilot Worker HTTPS origin only")
    return base


def run_worker(base, token, *, max_seconds=DEFAULT_MAX_SECONDS, max_tasks=DEFAULT_MAX_TASKS,
               idle_seconds=DEFAULT_IDLE_SECONDS, request=request_json, sleep=time.sleep,
               monotonic=time.monotonic):
    if not token:
        raise SystemExit("worker token is required")
    if not 1 <= max_seconds <= 240:
        raise SystemExit("max_seconds must be between 1 and 240")
    if not 1 <= max_tasks <= 10:
        raise SystemExit("max_tasks must be between 1 and 10")
    if not 1 <= idle_seconds <= 10:
        raise SystemExit("idle_seconds must be between 1 and 10")

    deadline = monotonic() + max_seconds
    completed_count = 0
    while completed_count < max_tasks and monotonic() < deadline:
        status, claim = request(base, "/worker/claim-next", token, "POST")
        if status != 200 or not isinstance(claim, dict):
            raise SystemExit("claim-next failed")
        if claim.get("empty") is True:
            sleep(min(idle_seconds, max(0, deadline - monotonic())))
            continue
        task_id = claim.get("task_id")
        payload = claim.get("payload")
        claim_id = claim.get("claim_id")
        if (claim.get("claimed") is not True or not isinstance(task_id, str) or
                not re.fullmatch(r"synthetic-[A-Za-z0-9:_-]{1,150}", task_id) or
                not isinstance(payload, dict) or set(payload) != {"operation", "values"} or
                payload.get("operation") != "sum"):
            raise SystemExit("claim payload is not an allowed synthetic task")
        values = payload.get("values")
        if (not isinstance(values, list) or not 1 <= len(values) <= 10 or
                any(not isinstance(value, int) or isinstance(value, bool) or
                    not -1000 <= value <= 1000 for value in values) or
                not isinstance(claim_id, str) or not 16 <= len(claim_id) <= 128):
            raise SystemExit("claim payload is not an allowed synthetic task")

        result = {"value": sum(values), "worker": "synthetic-python-1"}
        status, receipt = request(base, "/worker/complete", token, "POST", {
            "task_id": task_id, "claim_id": claim_id, "result": result,
        })
        digest = hashlib.sha256(json.dumps(result, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        if (status != 200 or not isinstance(receipt, dict) or receipt.get("completed") is not True or
                receipt.get("result_sha256") != digest):
            raise SystemExit("completion receipt did not verify")
        completed_count += 1
    return completed_count


def main():
    base = _origin(os.environ.get("PILOT_BASE_URL", ""))
    token = os.environ.get("PILOT_WORKER_TOKEN", "")
    max_seconds = _positive_int(os.environ.get("PILOT_WORKER_MAX_SECONDS", str(DEFAULT_MAX_SECONDS)),
                                "PILOT_WORKER_MAX_SECONDS", 240)
    max_tasks = _positive_int(os.environ.get("PILOT_WORKER_MAX_TASKS", str(DEFAULT_MAX_TASKS)),
                              "PILOT_WORKER_MAX_TASKS", 10)
    completed_count = run_worker(base, token, max_seconds=max_seconds, max_tasks=max_tasks)
    print(f"PASS bounded synthetic worker cycle: {completed_count} task(s) completed")


if __name__ == "__main__":
    main()
