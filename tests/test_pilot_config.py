import json
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class PilotConfigTests(unittest.TestCase):
    def test_cloud_config_is_public_but_has_no_plaintext_auth_values(self):
        config = json.loads((ROOT / "wrangler.pilot.jsonc").read_text())
        self.assertTrue(config["workers_dev"])
        self.assertFalse(config["preview_urls"])
        self.assertEqual(config["name"], "bora-synthetic-cloud-pilot")
        self.assertEqual(config["vars"], {"PILOT_TENANT": "synthetic"})
        self.assertEqual(config["queues"]["producers"][0]["queue"],
                         "bora-synthetic-cloud-pilot-queue")
        self.assertEqual(config["queues"]["consumers"][0]["queue"],
                         "bora-synthetic-cloud-pilot-queue")
        self.assertEqual(config["durable_objects"]["bindings"][0]["class_name"], "Coordinator")

    def test_local_validation_config_remains_non_deploying(self):
        config = json.loads((ROOT / "wrangler.jsonc").read_text())
        self.assertFalse(config["workers_dev"])
        self.assertEqual(config["name"], "bora-synthetic-runtime-validation")

    def test_pilot_instructions_hard_stop_on_paid_plan_and_disclose_residual_storage(self):
        text = (ROOT / "PILOT.md").read_text().lower()
        self.assertIn("workers free", text)
        self.assertIn("stop immediately", text)
        self.assertIn("durable object storage can remain", text)
        self.assertIn("does not prove full macbook-off", text)
        self.assertIn("workers admin", text)
        self.assertIn("queues edit", text)
        self.assertIn("version urls", text)

    def test_remote_workflow_is_dispatch_only_and_has_no_cloudflare_account_token(self):
        workflow = (ROOT / ".github/workflows/cloud-pilot-once.yml").read_text()
        self.assertIn("workflow_dispatch:", workflow)
        self.assertNotIn("schedule:", workflow)
        self.assertNotIn("wrangler deploy", workflow)
        self.assertNotIn("CLOUDFLARE_API_TOKEN", workflow)
        self.assertIn("secrets.PILOT_PUBLISHER_TOKEN", workflow)
        self.assertIn("secrets.PILOT_WORKER_TOKEN", workflow)
        self.assertIn("permissions:\n  contents: read", workflow)
        self.assertIn("python3 scripts/pilot_worker.py", workflow)

    def test_python_worker_uses_fixed_synthetic_payload(self):
        worker = (ROOT / "scripts/pilot_worker.py").read_text()
        self.assertIn('{"operation": "sum", "values": [2, 3]}', worker)
        self.assertIn('task_id = f"synthetic-pilot-{run_id}"', worker)
        self.assertNotIn("eval(", worker)


if __name__ == "__main__":
    unittest.main()
