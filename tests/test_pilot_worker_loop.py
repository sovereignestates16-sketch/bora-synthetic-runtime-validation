import hashlib
import json
import unittest

from scripts import pilot_worker_loop


class PilotWorkerLoopTests(unittest.TestCase):
    def test_bounded_loop_claims_after_idle_and_verifies_completion(self):
        calls = []
        clock = [0.0]
        result = {"value": 5, "worker": "synthetic-python-1"}
        digest = hashlib.sha256(json.dumps(result, sort_keys=True, separators=(",", ":")).encode()).hexdigest()

        def request(base, path, token, method="GET", body=None):
            calls.append((base, path, token, method, body))
            if path == "/worker/claim-next" and calls.count((base, path, token, method, body)) == 1:
                return 200, {"empty": True}
            if path == "/worker/claim-next":
                return 200, {"claimed": True, "task_id": "synthetic-next-1", "claim_id": "0123456789abcdef",
                             "payload": {"operation": "sum", "values": [2, 3]}}
            if path == "/worker/complete":
                self.assertEqual(body["task_id"], "synthetic-next-1")
                self.assertEqual(body["result"], result)
                return 200, {"completed": True, "result_sha256": digest}
            self.fail(f"unexpected request path {path}")

        def sleep(seconds):
            clock[0] += seconds

        completed = pilot_worker_loop.run_worker(
            "https://bora-synthetic-cloud-pilot.exampleacct.workers.dev", "worker-test-token",
            max_seconds=5, max_tasks=1, idle_seconds=1, request=request, sleep=sleep,
            monotonic=lambda: clock[0],
        )

        self.assertEqual(completed, 1)
        self.assertEqual([call[1] for call in calls], ["/worker/claim-next", "/worker/claim-next", "/worker/complete"])
        self.assertTrue(all(call[2] == "worker-test-token" for call in calls))

    def test_loop_rejects_non_allowlisted_task_before_completion(self):
        paths = []

        def request(_base, path, _token, _method="GET", _body=None):
            paths.append(path)
            return 200, {"claimed": True, "task_id": "synthetic-next-1", "claim_id": "0123456789abcdef",
                         "payload": {"operation": "shell", "values": [2, 3]}}

        with self.assertRaises(SystemExit):
            pilot_worker_loop.run_worker(
                "https://bora-synthetic-cloud-pilot.exampleacct.workers.dev", "worker-test-token",
                max_seconds=5, max_tasks=1, request=request, sleep=lambda _seconds: None,
                monotonic=lambda: 0,
            )
        self.assertEqual(paths, ["/worker/claim-next"])

    def test_loop_stops_after_unverified_completion_receipt(self):
        paths = []

        def request(_base, path, _token, _method="GET", _body=None):
            paths.append(path)
            if path == "/worker/claim-next":
                return 200, {"claimed": True, "task_id": "synthetic-next-1", "claim_id": "0123456789abcdef",
                             "payload": {"operation": "sum", "values": [2, 3]}}
            if path == "/worker/complete":
                return 503, {"error": "completion_failed"}
            self.fail(f"unexpected request path {path}")

        with self.assertRaises(SystemExit):
            pilot_worker_loop.run_worker(
                "https://bora-synthetic-cloud-pilot.exampleacct.workers.dev", "worker-test-token",
                max_seconds=5, max_tasks=2, request=request, sleep=lambda _seconds: None,
                monotonic=lambda: 0,
            )
        self.assertEqual(paths, ["/worker/claim-next", "/worker/complete"])

    def test_origin_and_worker_bounds_fail_closed(self):
        with self.assertRaises(SystemExit):
            pilot_worker_loop._origin("https://example.invalid")
        with self.assertRaises(SystemExit):
            pilot_worker_loop.run_worker(
                "https://bora-synthetic-cloud-pilot.exampleacct.workers.dev", "worker-test-token",
                max_seconds=241,
            )


if __name__ == "__main__":
    unittest.main()
