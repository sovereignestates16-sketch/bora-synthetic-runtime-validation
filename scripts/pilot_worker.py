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

USER_AGENT = (
    "BoraSyntheticPilot/1.0 "
    "(+https://github.com/sovereignestates16-sketch/"
    "bora-synthetic-runtime-validation)"
)


def _safe_http_error_detail(error, redactions=()):
    """Return bounded response metadata without logging response/request secrets."""
    allowed_headers = ("cf-ray", "cf-mitigated", "server", "content-type")
    details = [f"HTTP {error.code}"]
    headers = error.headers or {}
    normalized_headers = {
        str(name).lower(): value for name, value in headers.items()
    }
    for name in allowed_headers:
        value = normalized_headers.get(name)
        if value:
            # Treat response headers as attacker-controlled. Emit only values
            # matching narrow formats so a reflected bearer token cannot enter
            # CI logs even through an otherwise allowlisted header.
            raw_value = " ".join(str(value).split()).lower()
            if any(
                secret and (
                    str(secret).lower() in raw_value or
                    raw_value in str(secret).lower()
                )
                for secret in redactions
            ):
                continue
            if name == "cf-ray" and re.fullmatch(r"[a-f0-9]{16}-[a-z]{3}", raw_value):
                safe_value = raw_value
            elif name == "cf-mitigated" and raw_value == "challenge":
                safe_value = raw_value
            elif name == "server" and raw_value in {"cloudflare", "nginx", "envoy"}:
                safe_value = raw_value
            elif name == "content-type" and raw_value in {
                "application/json", "application/problem+json", "text/html",
            }:
                safe_value = raw_value
            else:
                continue
            details.append(f"{name}={safe_value}")
    return "; ".join(details)


def request_json(base_url, path, token, method="GET", body=None):
    data = None if body is None else json.dumps(body, separators=(",", ":")).encode()
    request = Request(
        base_url + path,
        data=data,
        method=method,
        headers={
            "Authorization": "Bearer " + token,
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
            **({"Content-Type": "application/json"} if data is not None else {}),
        },
    )
    try:
        with urlopen(request, timeout=5) as response:
            return response.status, json.loads(response.read())
    except HTTPError as error:
        # Do not include the response body, arbitrary headers, request headers,
        # or the bearer token in CI logs. The allowlist gives enough evidence
        # to distinguish common edge challenges while remaining fail-closed.
        try:
            detail = _safe_http_error_detail(error, redactions=(token,))
        finally:
            error.close()
        raise RuntimeError(
            "pilot request rejected: " + detail
        ) from None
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
        base_url, f"/worker/claim-next?task_id={task_id}", worker_token, "POST",
    )
    if (status != 200 or claim.get("claimed") is not True or claim.get("task_id") != task_id or
            claim.get("payload") != payload):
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
