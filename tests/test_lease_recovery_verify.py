import json
import unittest

from scripts.lease_recovery_verify import DEFAULT_BASE_URL, ProbeError, verify_recovery
from scripts.lease_recovery_verify import USER_AGENT


class FakeTransport:
    def __init__(self, *, expected_version="worker-version-1", initial_exists=False,
                 duplicate_seed=False, fresh_receipt=True, split_traffic=False,
                 completion_fails=False, initial_status_code=None):
        self.calls = []
        self.task_exists = initial_exists
        self.seeded = False
        self.claim_count = 0
        self.completed = False
        self.after_claim_statuses = 0
        self.duplicate_seed = duplicate_seed
        self.fresh_receipt = fresh_receipt
        self.completion_fails = completion_fails
        self.initial_status_code = initial_status_code
        active_versions = [
            {"version_id": expected_version, "percentage": 50},
            {"version_id": "worker-version-previous", "percentage": 50},
        ] if split_traffic else [{"version_id": expected_version, "percentage": 100}]
        self.api_version = {"success": True, "result": {"deployments": [
            {"id": "deployment-1", "created_on": "2026-12-29T12:00:00Z", "versions": active_versions}
        ]}}

    def __call__(self, method, url, headers, body, timeout):
        self.calls.append((method, url, headers, body, timeout))
        if url.startswith("https://api.cloudflare.com/client/v4/"):
            return 200, json.dumps(self.api_version).encode()
        if "/worker/status?task_id=" in url:
            if self.initial_status_code is not None and not self.seeded:
                return self.initial_status_code, b'{"error":"edge_denied"}'
            if not self.task_exists:
                return 404, b'{"error":"task_not_found"}'
            if not self.seeded:
                return 200, json.dumps({"status": "queued", "queue_delivered": 1,
                                        "queue_delivery_generation": 1, "queue_received_generation": 1,
                                        "queue_received_at_ms": 1001, "attempts": 0, "fence": 0,
                                        "result": None}).encode()
            if self.completed:
                return 200, json.dumps({"status": "completed", "queue_delivered": 1,
                                        "queue_delivery_generation": 2, "queue_received_generation": 2,
                                        "queue_received_at_ms": 62001, "attempts": 2, "fence": 2,
                                        "result": {"value": 5, "worker": "synthetic-python-1"}}).encode()
            if self.claim_count == 0:
                return 200, json.dumps({"status": "queued", "queue_delivered": 1,
                                        "queue_delivery_generation": 1, "queue_received_generation": 1,
                                        "queue_received_at_ms": 1001, "attempts": 0, "fence": 0,
                                        "result": None}).encode()
            self.after_claim_statuses += 1
            if self.after_claim_statuses == 1:
                return 200, json.dumps({"status": "queued", "queue_delivered": 0,
                                        "queue_delivery_generation": 2, "queue_received_generation": None,
                                        "queue_received_at_ms": None, "attempts": 1, "fence": 1,
                                        "result": None}).encode()
            if self.fresh_receipt:
                return 200, json.dumps({"status": "queued", "queue_delivered": 1,
                                        "queue_delivery_generation": 2, "queue_received_generation": 2,
                                        "queue_received_at_ms": 62001, "attempts": 1, "fence": 1,
                                        "result": None}).encode()
            return 200, json.dumps({"status": "queued", "queue_delivered": 0,
                                    "queue_delivery_generation": 2, "queue_received_generation": None,
                                    "queue_received_at_ms": None, "attempts": 1, "fence": 1,
                                    "result": None}).encode()
        if method == "POST" and url.endswith("/pilot/tasks"):
            self.seeded = True
            self.task_exists = True
            status = 200 if self.duplicate_seed else 202
            return status, json.dumps({"task_id": "synthetic-lease-verify-42",
                                      "duplicate": self.duplicate_seed}).encode()
        if method == "POST" and url.endswith("/worker/claim"):
            self.claim_count += 1
            fence = self.claim_count
            return 200, json.dumps({"claimed": True, "task_id": "synthetic-lease-verify-42",
                                    "fence": fence, "claim_id": f"synthetic-claim-{fence:016d}",
                                    "lease_until_ms": 61000 * fence}).encode()
        if method == "POST" and url.endswith("/worker/complete"):
            if self.completion_fails:
                return 503, b'{"error":"completion_failed"}'
            self.completed = True
            return 200, b'{"completed":true,"status":"completed"}'
        raise AssertionError(f"unexpected request: {method} {url}")


class LeaseRecoveryVerifyTests(unittest.TestCase):
    def inputs(self, transport):
        now = [1000]
        sleeps = []

        def sleep(seconds):
            sleeps.append(seconds)
            now[0] += int(seconds * 1000)

        return dict(run_id="42", expected_worker_version="worker-version-1", account_id="a" * 32,
                    api_token="synthetic-cf-token", publisher_token="synthetic-publisher-token",
                    worker_token="synthetic-worker-token", transport=transport,
                    now_ms=lambda: now[0], sleep=sleep), now, sleeps

    def test_one_task_requeues_with_fresh_receipt_then_completes_same_task(self):
        transport = FakeTransport()
        args, now, sleeps = self.inputs(transport)
        result = verify_recovery(**args)

        self.assertEqual(result["task_id"], "synthetic-lease-verify-42")
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["attempts"], 2)
        self.assertEqual(result["fence"], 2)
        self.assertEqual(result["queue_delivery_generation"], 2)
        self.assertGreater(result["fresh_receipt_at_ms"], result["initial_receipt_at_ms"])
        self.assertTrue(result["completed"])
        paths = [call[1].split("?", 1)[0] for call in transport.calls]
        self.assertEqual(paths.count(DEFAULT_BASE_URL + "/pilot/tasks"), 1)
        self.assertEqual(paths.count(DEFAULT_BASE_URL + "/worker/claim"), 2)
        self.assertEqual(paths.count(DEFAULT_BASE_URL + "/worker/complete"), 1)
        completion_call = next(call for call in transport.calls if call[1].endswith("/worker/complete"))
        completion_body = json.loads(completion_call[3])
        self.assertEqual(completion_body, {
            "task_id": "synthetic-lease-verify-42",
            "claim_id": "synthetic-claim-0000000000000002",
            "result": {"value": 5, "worker": "synthetic-python-1"},
        })
        self.assertGreaterEqual(now[0], 62000)
        self.assertGreaterEqual(len(sleeps), 2)
        worker_calls = [call for call in transport.calls if call[1].startswith(DEFAULT_BASE_URL)]
        self.assertTrue(worker_calls)
        for _, _, headers, _, _ in worker_calls:
            self.assertEqual(headers["User-Agent"], USER_AGENT)
        initial_status_call = next(call for call in worker_calls if "/worker/status?task_id=" in call[1])
        self.assertEqual(initial_status_call[2]["Authorization"], "Bearer synthetic-worker-token")
        self.assertEqual(initial_status_call[2]["Accept"], "application/json")
        seed_call = next(call for call in worker_calls if call[1].endswith("/pilot/tasks"))
        self.assertEqual(seed_call[2]["Authorization"], "Bearer synthetic-publisher-token")
        self.assertEqual(seed_call[2]["Content-Type"], "application/json")
        self.assertEqual(seed_call[2]["User-Agent"], USER_AGENT)

    def test_pre_submit_403_stops_without_task_mutation(self):
        transport = FakeTransport(initial_status_code=403)
        args, _, _ = self.inputs(transport)
        args["run_id"] = "2026122901"
        with self.assertRaisesRegex(ProbeError, "pre-submit task check returned HTTP 403"):
            verify_recovery(**args)
        initial_status_call = next(call for call in transport.calls if "/worker/status?task_id=" in call[1])
        self.assertEqual(initial_status_call[2]["User-Agent"], USER_AGENT)
        self.assertEqual(initial_status_call[2]["Authorization"], "Bearer synthetic-worker-token")
        self.assertFalse(any(method == "POST" and url.endswith("/pilot/tasks")
                             for method, url, *_ in transport.calls))
        self.assertFalse(any(method == "POST" and url.startswith(DEFAULT_BASE_URL)
                             for method, url, *_ in transport.calls))

    def test_worker_version_mismatch_stops_before_task_submission(self):
        transport = FakeTransport(expected_version="different-worker-version")
        args, _, _ = self.inputs(transport)
        with self.assertRaisesRegex(ProbeError, "version"):
            verify_recovery(**args)
        self.assertFalse(any(call[1].endswith("/pilot/tasks") for call in transport.calls))

    def test_split_traffic_stops_before_task_submission(self):
        transport = FakeTransport(split_traffic=True)
        args, _, _ = self.inputs(transport)
        with self.assertRaisesRegex(ProbeError, "version"):
            verify_recovery(**args)
        self.assertFalse(any(call[1].endswith("/pilot/tasks") for call in transport.calls))

    def test_existing_task_id_stops_without_resubmission(self):
        transport = FakeTransport(initial_exists=True)
        args, _, _ = self.inputs(transport)
        args["run_id"] = "2026122901"
        with self.assertRaisesRegex(ProbeError, "may already exist"):
            verify_recovery(**args)
        self.assertTrue(any(call[1].endswith("/worker/status?task_id=synthetic-lease-verify-2026122901")
                            for call in transport.calls))
        self.assertFalse(any(call[1].endswith("/pilot/tasks") for call in transport.calls))

    def test_duplicate_or_uncertain_submission_is_not_retried(self):
        transport = FakeTransport(duplicate_seed=True)
        args, _, _ = self.inputs(transport)
        with self.assertRaisesRegex(ProbeError, "not a fresh accepted task"):
            verify_recovery(**args)
        self.assertEqual(sum(call[1].endswith("/pilot/tasks") for call in transport.calls), 1)
        self.assertFalse(any(call[1].endswith("/worker/claim") for call in transport.calls))

    def test_missing_fresh_receipt_stops_before_second_claim_completion_or_resubmit(self):
        transport = FakeTransport(fresh_receipt=False)
        args, _, _ = self.inputs(transport)
        args["recovery_wait_ms"] = 2000
        with self.assertRaisesRegex(ProbeError, "not verified"):
            verify_recovery(**args)
        paths = [call[1].split("?", 1)[0] for call in transport.calls]
        self.assertEqual(paths.count(DEFAULT_BASE_URL + "/pilot/tasks"), 1)
        self.assertNotIn(DEFAULT_BASE_URL + "/worker/complete", paths)

    def test_completion_failure_is_not_retried(self):
        transport = FakeTransport(completion_fails=True)
        args, _, _ = self.inputs(transport)
        with self.assertRaisesRegex(ProbeError, "HTTP 503"):
            verify_recovery(**args)
        paths = [call[1].split("?", 1)[0] for call in transport.calls]
        self.assertEqual(paths.count(DEFAULT_BASE_URL + "/worker/claim"), 2)
        self.assertEqual(paths.count(DEFAULT_BASE_URL + "/worker/complete"), 1)

    def test_unapproved_base_url_fails_before_any_network_call(self):
        transport = FakeTransport()
        args, _, _ = self.inputs(transport)
        args["base_url"] = "https://example.com"
        with self.assertRaisesRegex(ProbeError, "approved synthetic pilot"):
            verify_recovery(**args)
        self.assertEqual(transport.calls, [])


if __name__ == "__main__":
    unittest.main()
