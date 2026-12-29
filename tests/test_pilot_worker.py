import contextlib
import hashlib
import io
import json
import os
import sys
import unittest
from io import BytesIO
from pathlib import Path
from urllib.error import HTTPError
from unittest.mock import Mock
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(__file__))
sys.path.insert(0, ROOT)
from scripts import pilot_worker


class PilotWorkerTests(unittest.TestCase):
    def test_requests_use_descriptive_application_user_agent(self):
        response = Mock()
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        response.status = 200
        response.read.return_value = b'{"ok":true}'
        captured = []

        def capture(request, timeout):
            captured.append(request)
            return response

        with patch.object(pilot_worker, "urlopen", side_effect=capture):
            status, payload = pilot_worker.request_json(
                "https://example.invalid", "/pilot/tasks", "test-token",
            )

        self.assertEqual(status, 200)
        self.assertEqual(payload, {"ok": True})
        self.assertEqual(captured[0].get_header("User-agent"), pilot_worker.USER_AGENT)
        self.assertTrue(captured[0].get_header("User-agent").startswith("BoraSyntheticPilot/1.0 "))
        self.assertNotIn("Mozilla/", captured[0].get_header("User-agent"))

    def test_http_error_logs_only_allowlisted_bounded_metadata(self):
        secret = "publisher-secret-for-redaction-test"
        headers = {
            "CF-Ray": "0123456789abcdef-LAX",
            "CF-Mitigated": "challenge",
            "Server": "cloudflare",
            "Content-Type": "text/html",
            "Set-Cookie": "session=" + secret,
            "X-Debug": "private diagnostic value",
        }
        error = HTTPError(
            "https://example.invalid/pilot/tasks", 403, "Forbidden", headers,
            BytesIO(("response echoed " + secret).encode()),
        )
        with patch.object(pilot_worker, "urlopen", side_effect=error):
            with self.assertRaises(RuntimeError) as raised:
                pilot_worker.request_json(
                    "https://example.invalid", "/pilot/tasks", secret,
                    "POST", {"task_id": "synthetic"},
                )

        message = str(raised.exception)
        self.assertIn("HTTP 403", message)
        self.assertIn("cf-ray=0123456789abcdef-lax", message)
        self.assertIn("cf-mitigated=challenge", message)
        self.assertIn("server=cloudflare", message)
        self.assertNotIn(secret, message)
        self.assertNotIn("response echoed", message)
        self.assertNotIn("Set-Cookie", message)
        self.assertNotIn("private diagnostic value", message)
        self.assertTrue(error.fp.closed)
        error.close()

    def test_http_error_metadata_is_length_bounded(self):
        error = HTTPError(
            "https://example.invalid/pilot/tasks", 403, "Forbidden",
            {"CF-Ray": "0123456789abcdef-LAX"}, BytesIO(b"ignored"),
        )
        with patch.object(pilot_worker, "urlopen", side_effect=error):
            with self.assertRaises(RuntimeError) as raised:
                pilot_worker.request_json(
                    "https://example.invalid", "/pilot/tasks", "test-token",
                )
        self.assertLessEqual(len(str(raised.exception)), 140)
        self.assertTrue(error.fp.closed)
        error.close()

    def test_reflected_secret_in_allowlisted_header_is_not_logged(self):
        secret = "publisher-secret-for-redaction-test"
        error = HTTPError(
            "https://example.invalid/pilot/tasks", 403, "Forbidden",
            {"Server": secret, "CF-Ray": secret, "Content-Type": secret},
            BytesIO(b"ignored"),
        )
        with patch.object(pilot_worker, "urlopen", side_effect=error):
            with self.assertRaises(RuntimeError) as raised:
                pilot_worker.request_json(
                    "https://example.invalid", "/pilot/tasks", secret,
                )
        self.assertEqual(str(raised.exception), "pilot request rejected: HTTP 403")
        self.assertTrue(error.fp.closed)
        error.close()

    def test_partial_token_echo_in_cf_ray_is_not_logged(self):
        echoed_header = "0123456789abcdef-lax"
        secret = "worker-token-prefix-" + echoed_header + "-suffix"
        error = HTTPError(
            "https://example.invalid/pilot/tasks", 403, "Forbidden",
            {"CF-Ray": echoed_header}, BytesIO(b"ignored"),
        )
        with patch.object(pilot_worker, "urlopen", side_effect=error):
            with self.assertRaises(RuntimeError) as raised:
                pilot_worker.request_json(
                    "https://example.invalid", "/pilot/tasks", secret,
                )
        self.assertNotIn(echoed_header, str(raised.exception))
        self.assertTrue(error.fp.closed)
        error.close()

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
            if path == "/worker/claim-next?task_id=synthetic-pilot-123":
                return 200, {"claimed": True, "task_id": "synthetic-pilot-123",
                             "claim_id": "0123456789abcdef", "payload": {"operation": "sum", "values": [2, 3]}}
            if path == "/worker/complete":
                self.assertEqual(body["result"], result)
                return 200, {"completed": True, "result_sha256": digest}
            self.fail(f"unexpected path {path}")

        env = {"PILOT_BASE_URL": "https://bora-synthetic-cloud-pilot.sovereignestates16.workers.dev", "PILOT_PUBLISHER_TOKEN": "publisher-test-secret",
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
                       "https://bora-synthetic-cloud-pilot.attacker.workers.dev",
                       "https://bora-synthetic-cloud-pilot.sovereignestates16.workers.dev:8443",
                       "https://bora-synthetic-cloud-pilot.sovereignestates16.workers.dev/other"):
            env = {"PILOT_BASE_URL": origin, "PILOT_PUBLISHER_TOKEN": "p",
                   "PILOT_WORKER_TOKEN": "w", "GITHUB_RUN_ID": "123"}
            with self.subTest(origin=origin):
                with patch.dict(os.environ, env, clear=True), patch.object(pilot_worker, "request_json") as request:
                    with self.assertRaises(SystemExit):
                        pilot_worker.main()
                    request.assert_not_called()


if __name__ == "__main__":
    unittest.main()
