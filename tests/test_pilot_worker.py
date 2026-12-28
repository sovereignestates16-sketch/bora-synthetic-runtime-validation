import contextlib
import hashlib
import io
import json
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(__file__))
sys.path.insert(0, ROOT)
from scripts import pilot_worker


class PilotWorkerTests(unittest.TestCase):
    def test_remote_worker_completes_only_fixed_synthetic_sum(self):
        calls = []
        result = {"value": 5, "worker": "synthetic-python-1"}
        digest = hashlib.sha256(json.dumps(result, sort_keys=True, separators=(",", ":")).encode()).hexdigest()

        def fake_request(base, path, token, method="GET", body=None):
            calls.append((base, path, token, method, body))
            if path == "/pilot/tasks":
                self.assertEqual(body["payload"], {"operation": "sum", "values": [2, 3]})
                return 202, {"task_id": body["task_id"]}
            if path == "/worker/status?task_id=synthetic-pilot-123":
                if not any(c[1] == "/worker/complete" for c in calls):
                    return 200, {"queue_delivered": True}
                return 200, {"status": "completed", "result": result, "result_sha256": digest}
            if path == "/worker/claim":
                return 200, {"claimed": True, "claim_id": "0123456789abcdef", "payload": {"operation": "sum", "values": [2, 3]}}
            if path == "/worker/complete":
                self.assertEqual(body["result"], result)
                return 200, {"completed": True, "result_sha256": digest}
            self.fail(f"unexpected path {path}")

        env = {"PILOT_BASE_URL": "https://bora-synthetic-cloud-pilot.exampleacct.workers.dev", "PILOT_PUBLISHER_TOKEN": "publisher-test-secret",
               "PILOT_WORKER_TOKEN": "worker-test-secret", "GITHUB_RUN_ID": "123"}
        output = io.StringIO()
        with patch.dict(os.environ, env, clear=True), patch.object(pilot_worker, "request_json", side_effect=fake_request), contextlib.redirect_stdout(output):
            pilot_worker.main()
        self.assertEqual(len(calls), 5)
        self.assertNotIn("publisher-test-secret", output.getvalue())
        self.assertNotIn("worker-test-secret", output.getvalue())

    def test_worker_identity_matches_coordinator_completion_contract(self):
        source = Path(ROOT, "src/worker.mjs").read_text(encoding="utf-8")
        self.assertIn('body.result.worker !== "synthetic-python-1"', source)
        self.assertIn('"worker": "synthetic-python-1"',
                      Path(ROOT, "scripts/pilot_worker.py").read_text(encoding="utf-8"))

    def test_rejects_other_or_ambiguous_workers_dev_origins_before_any_request(self):
        for origin in ("https://example.com", "https://attacker.workers.dev",
                       "https://bora-synthetic-cloud-pilot.extra.attacker.workers.dev",
                       "https://bora-synthetic-cloud-pilot.exampleacct.workers.dev:8443",
                       "https://bora-synthetic-cloud-pilot.exampleacct.workers.dev/other"):
            env = {"PILOT_BASE_URL": origin, "PILOT_PUBLISHER_TOKEN": "p",
                   "PILOT_WORKER_TOKEN": "w", "GITHUB_RUN_ID": "123"}
            with self.subTest(origin=origin):
                with patch.dict(os.environ, env, clear=True), patch.object(pilot_worker, "request_json") as request:
                    with self.assertRaises(SystemExit):
                        pilot_worker.main()
                    request.assert_not_called()


if __name__ == "__main__":
    unittest.main()
