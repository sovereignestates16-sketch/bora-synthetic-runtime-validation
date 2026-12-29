"""One-shot synthetic lease-recovery probe. Network work is opt-in via CLI only."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from typing import Callable
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


WORKER_NAME = "bora-synthetic-cloud-pilot"
DEFAULT_BASE_URL = "https://bora-synthetic-cloud-pilot.sovereignestates16.workers.dev"
USER_AGENT = (
    "BoraSyntheticPilot/1.0 "
    "(+https://github.com/sovereignestates16-sketch/"
    "bora-synthetic-runtime-validation)"
)
WORKER_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-_]{1,62}$")
RUN_ID_RE = re.compile(r"^[0-9]{1,20}$")
MAX_RESPONSE_BYTES = 64 * 1024
QUEUE_WAIT_MS = 30_000
RECOVERY_WAIT_MS = 180_000
POLL_INTERVAL_MS = 1_000


class ProbeError(RuntimeError):
    """Sanitized, safe-to-print failure; never contains request headers or response bodies."""


def _json_bytes(value: object) -> bytes:
    return json.dumps(value, separators=(",", ":"), sort_keys=True).encode("utf-8")


def _http(method: str, url: str, headers: dict[str, str], body: bytes | None,
          timeout: float, transport: Callable | None = None) -> tuple[int, bytes]:
    if transport is not None:
        return transport(method, url, headers, body, timeout)
    request = Request(url, data=body, headers=headers, method=method)
    try:
        with urlopen(request, timeout=timeout) as response:
            return response.status, response.read(MAX_RESPONSE_BYTES + 1)
    except HTTPError as error:
        try:
            payload = error.read(MAX_RESPONSE_BYTES + 1)
        finally:
            error.close()
        return error.code, payload
    except (URLError, TimeoutError, OSError) as error:
        # Do not include exception text: URL handlers can include request details.
        raise ProbeError(f"network request failed ({type(error).__name__})") from None


def _decode(status: int, payload: bytes, expected_status: int, label: str) -> dict:
    if status != expected_status:
        raise ProbeError(f"{label} returned HTTP {status}; stopped")
    if len(payload) > MAX_RESPONSE_BYTES:
        raise ProbeError(f"{label} response exceeded the local limit; stopped")
    try:
        value = json.loads(payload)
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise ProbeError(f"{label} returned invalid JSON; stopped") from None
    if not isinstance(value, dict):
        raise ProbeError(f"{label} returned an invalid response shape; stopped")
    return value


def _base_url(value: str) -> str:
    if value != DEFAULT_BASE_URL:
        raise ProbeError("base URL must be the approved synthetic pilot Worker; stopped")
    return value


def _active_version(account_id: str, api_token: str, expected_version: str,
                    transport: Callable | None) -> None:
    if not WORKER_ID_RE.fullmatch(account_id):
        raise ProbeError("Cloudflare account ID has an invalid format; stopped")
    url = f"https://api.cloudflare.com/client/v4/accounts/{account_id}/workers/scripts/{WORKER_NAME}/deployments"
    status, payload = _http("GET", url, {"Authorization": f"Bearer {api_token}"}, None, 15, transport)
    result = _decode(status, payload, 200, "Cloudflare deployment preflight")
    api_result = result.get("result")
    deployments = api_result.get("deployments") if isinstance(api_result, dict) else None
    if result.get("success") is not True or not isinstance(deployments, list) or not deployments:
        raise ProbeError("Cloudflare deployment preflight did not return a successful deployment list; stopped")
    latest = max(deployments, key=lambda item: item.get("created_on", "") if isinstance(item, dict) else "")
    versions = latest.get("versions") if isinstance(latest, dict) else None
    active = [item for item in versions if isinstance(item, dict) and item.get("percentage", 0) > 0] \
        if isinstance(versions, list) else []
    if (len(active) != 1 or active[0].get("percentage") != 100 or
            active[0].get("version_id") != expected_version):
        raise ProbeError("active Worker version does not match the approved expected version; stopped before task submission")


def _worker_request(base_url: str, method: str, path: str, token: str,
                    body: dict | None, expected_status: int, label: str,
                    transport: Callable | None) -> dict:
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json",
               "User-Agent": USER_AGENT}
    payload = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        payload = _json_bytes(body)
    status, response = _http(method, base_url + path, headers, payload, 15, transport)
    return _decode(status, response, expected_status, label)


def verify_recovery(*, run_id: str, expected_worker_version: str, account_id: str,
                    api_token: str, publisher_token: str, worker_token: str,
                    base_url: str = DEFAULT_BASE_URL, transport: Callable | None = None,
                    now_ms: Callable[[], int] | None = None,
                    sleep: Callable[[float], None] = time.sleep,
                    queue_wait_ms: int = QUEUE_WAIT_MS,
                    recovery_wait_ms: int = RECOVERY_WAIT_MS) -> dict:
    """Submit one fixed synthetic task, verify alarm requeue, then complete that same task.

    It makes no more than one seed, two claims, and one completion. A rerun uses the same
    task ID and fails closed if that ID already exists, so uncertain submits cannot duplicate work.
    """
    if not RUN_ID_RE.fullmatch(run_id):
        raise ProbeError("workflow run ID must contain decimal digits only; stopped")
    if not expected_worker_version or len(expected_worker_version) > 100:
        raise ProbeError("expected Worker version is missing or invalid; stopped")
    if not api_token or not publisher_token or not worker_token:
        raise ProbeError("a required credential is missing; stopped")
    base_url = _base_url(base_url)
    now = now_ms or (lambda: int(time.time() * 1000))
    task_id = f"synthetic-lease-verify-{run_id}"

    _active_version(account_id, api_token, expected_worker_version, transport)

    # Status 404 is the only acceptable pre-submit state. Any existing task causes a
    # hard stop: do not resubmit or touch the task on a rerun.
    initial_status, initial_body = _http(
        "GET", f"{base_url}/worker/status?task_id={task_id}",
        {"Authorization": f"Bearer {worker_token}", "Accept": "application/json",
         "User-Agent": USER_AGENT}, None, 15, transport)
    if initial_status != 404:
        raise ProbeError(f"pre-submit task check returned HTTP {initial_status}; task may already exist; stopped")
    try:
        missing = json.loads(initial_body)
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise ProbeError("pre-submit task check returned invalid JSON; stopped") from None
    if not isinstance(missing, dict) or missing.get("error") != "task_not_found":
        raise ProbeError("pre-submit task check did not prove the task ID is unused; stopped")

    seed_body = {"task_id": task_id, "payload": {"operation": "sum", "values": [2, 3]}}
    seed_headers = {"Authorization": f"Bearer {publisher_token}", "Accept": "application/json",
                    "Content-Type": "application/json", "User-Agent": USER_AGENT}
    seed_status, seed_response = _http("POST", base_url + "/pilot/tasks", seed_headers,
                                       _json_bytes(seed_body), 15, transport)
    if seed_status not in (200, 202):
        _decode(seed_status, seed_response, 202, "task submission")
    seeded = _decode(seed_status, seed_response, seed_status, "task submission")
    if seed_status != 202 or seeded.get("task_id") != task_id or seeded.get("duplicate") is True:
        raise ProbeError("task submission was not a fresh accepted task; stopped without retry")

    queue_deadline = now() + queue_wait_ms
    first_receipt_at = None
    while now() < queue_deadline:
        status = _worker_request(base_url, "GET", f"/worker/status?task_id={task_id}", worker_token,
                                 None, 200, "initial task status", transport)
        stamp = status.get("queue_received_at_ms")
        if status.get("status") == "queued" and status.get("queue_delivered") in (1, True) \
                and status.get("queue_delivery_generation") == 1 \
                and status.get("queue_received_generation") == 1 \
                and isinstance(stamp, int) and stamp > 0:
            first_receipt_at = stamp
            break
        if status.get("status") not in ("queued", "running"):
            raise ProbeError("task entered an unexpected state before claim; stopped")
        sleep(min(POLL_INTERVAL_MS, max(0, queue_deadline - now())) / 1000)
    if first_receipt_at is None:
        raise ProbeError("initial durable Queue receipt did not arrive before timeout; stopped")

    claim = _worker_request(base_url, "POST", "/worker/claim", worker_token,
                            {"task_id": task_id}, 200, "single task claim", transport)
    if claim.get("claimed") is not True or claim.get("task_id") != task_id or claim.get("fence") != 1 \
            or not isinstance(claim.get("lease_until_ms"), int) \
            or not isinstance(claim.get("claim_id"), str) or len(claim["claim_id"]) < 16:
        raise ProbeError("claim response did not contain a valid running lease; stopped")
    lease_until = claim["lease_until_ms"]

    # Wait until the exact lease expires, with a 1-second safety margin for clock skew.
    delay_ms = max(0, lease_until - now() + 1_000)
    sleep(delay_ms / 1000)
    recovery_deadline = now() + recovery_wait_ms
    while now() < recovery_deadline:
        status = _worker_request(base_url, "GET", f"/worker/status?task_id={task_id}", worker_token,
                                 None, 200, "recovered task status", transport)
        receipt_at = status.get("queue_received_at_ms")
        generation = status.get("queue_delivery_generation")
        if (status.get("status") == "queued" and status.get("attempts") == 1 and status.get("fence") == 1 and
                status.get("queue_delivered") in (1, True) and isinstance(receipt_at, int) and
                isinstance(generation, int) and generation > 1 and
                status.get("queue_received_generation") == generation and
                receipt_at > first_receipt_at and status.get("result") is None):
            fresh_receipt_at = receipt_at
            break
        if status.get("status") not in ("running", "queued") or status.get("result") is not None:
            raise ProbeError("task entered an unexpected or completed state during recovery; stopped")
        sleep(min(POLL_INTERVAL_MS, max(0, recovery_deadline - now())) / 1000)
    else:
        raise ProbeError("lease recovery and fresh Queue receipt were not verified before timeout")

    # Claim the requeued task exactly once, then complete only this same synthetic task.
    retry_claim = _worker_request(base_url, "POST", "/worker/claim", worker_token,
                                  {"task_id": task_id}, 200, "recovered task claim", transport)
    if retry_claim.get("claimed") is not True or retry_claim.get("task_id") != task_id \
            or retry_claim.get("fence") != 2 or not isinstance(retry_claim.get("claim_id"), str) \
            or len(retry_claim["claim_id"]) < 16 or not isinstance(retry_claim.get("lease_until_ms"), int):
        raise ProbeError("recovered claim response did not contain the expected second fence; stopped")
    completion = _worker_request(base_url, "POST", "/worker/complete", worker_token,
                                 {"task_id": task_id, "claim_id": retry_claim["claim_id"],
                                  "result": {"value": 5, "worker": "synthetic-python-1"}},
                                 200, "synthetic task completion", transport)
    if completion.get("completed") is not True:
        raise ProbeError("synthetic task completion was not acknowledged; stopped without retry")
    final = _worker_request(base_url, "GET", f"/worker/status?task_id={task_id}", worker_token,
                            None, 200, "terminal task status", transport)
    if (final.get("status") != "completed" or final.get("attempts") != 2 or final.get("fence") != 2 or
            final.get("result") != {"value": 5, "worker": "synthetic-python-1"} or
            final.get("queue_delivery_generation") != generation or
            final.get("queue_received_generation") != generation):
        raise ProbeError("final completed state did not match the synthetic task and fences; stopped")
    return {"task_id": task_id, "status": "completed", "attempts": 2, "fence": 2,
            "initial_receipt_at_ms": first_receipt_at, "fresh_receipt_at_ms": fresh_receipt_at,
            "queue_delivery_generation": generation, "completed": True,
            "expected_worker_version": expected_worker_version}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="perform the one approved live synthetic probe")
    parser.add_argument("--run-id", default=os.environ.get("GITHUB_RUN_ID", ""))
    parser.add_argument("--expected-worker-version", default=os.environ.get("EXPECTED_WORKER_VERSION", ""))
    args = parser.parse_args(argv)
    if not args.live:
        parser.error("--live is required; no request was sent")
    try:
        result = verify_recovery(
            run_id=args.run_id,
            expected_worker_version=args.expected_worker_version,
            account_id=os.environ.get("CLOUDFLARE_ACCOUNT_ID", ""),
            api_token=os.environ.get("CLOUDFLARE_API_TOKEN", ""),
            publisher_token=os.environ.get("PILOT_PUBLISHER_TOKEN", ""),
            worker_token=os.environ.get("PILOT_WORKER_TOKEN", ""),
            base_url=os.environ.get("PILOT_BASE_URL", DEFAULT_BASE_URL),
        )
    except ProbeError as error:
        print(f"lease recovery probe stopped: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
