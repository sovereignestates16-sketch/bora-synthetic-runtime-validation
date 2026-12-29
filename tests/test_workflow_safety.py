import re
import unittest
from pathlib import Path


WORKFLOW = Path(__file__).resolve().parents[1] / ".github/workflows/lease-recovery-once.yml"


class WorkflowSafetyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = WORKFLOW.read_text()

    def test_manual_dispatch_only_read_only_permissions_and_no_deploy_surface(self):
        self.assertRegex(self.text, r"(?m)^on:\s*$")
        self.assertRegex(self.text, r"(?m)^  workflow_dispatch:\s*$")
        for forbidden in ("schedule:", "push:", "pull_request:", "workflow_run:", "wrangler deploy",
                          "cloudflare deploy", "actions: write", "contents: write"):
            self.assertNotIn(forbidden, self.text.lower())
        self.assertRegex(self.text, r"(?m)^permissions:\n  contents: read\s*$")

    def test_all_actions_are_full_sha_pinned_and_git_credentials_are_not_persisted(self):
        uses = re.findall(r"(?m)^\s+uses:\s+([^\s]+)", self.text)
        self.assertEqual(len(uses), 2)
        for reference in uses:
            self.assertRegex(reference, r"^[^@]+@[0-9a-f]{40}(?:\s+#\s+v[0-9.]+)?$")
        self.assertIn("persist-credentials: false", self.text)
        self.assertIn("python-version: 3.12.10", self.text)
        self.assertIn("runs-on: ubuntu-24.04", self.text)

    def test_single_fixed_task_identity_and_duplicate_execution_controls(self):
        self.assertIn("github.run_attempt == 1", self.text)
        self.assertIn("cancel-in-progress: false", self.text)
        self.assertIn('GITHUB_RUN_ID: "2026122901"', self.text)
        self.assertIn("group: bora-lease-recovery-single-task-${{ github.repository }}", self.text)

    def test_only_named_existing_secrets_and_required_version_input_are_referenced(self):
        references = set(re.findall(r"\$\{\{\s*(?:secrets|vars|inputs)\.([A-Za-z0-9_]+)", self.text))
        self.assertEqual(references, {
            "CLOUDFLARE_ACCOUNT_ID", "CLOUDFLARE_API_TOKEN", "PILOT_BASE_URL",
            "PILOT_PUBLISHER_TOKEN", "PILOT_WORKER_TOKEN", "expected_worker_version",
        })
        self.assertIn("expected_worker_version:", self.text)
        self.assertIn("required: true", self.text)
        self.assertIn("APR-0341 is a hard prerequisite", self.text)
        self.assertNotIn("vars.CLOUDFLARE_API_TOKEN", self.text)

    def test_wrapper_runs_only_the_reviewed_probe(self):
        run_commands = re.findall(r"(?m)^\s+run:\s*(.+)$", self.text)
        self.assertEqual(run_commands, ["python scripts/lease_recovery_verify.py --live"])
        self.assertNotIn("npm install", self.text)
        self.assertNotIn("git push", self.text)


if __name__ == "__main__":
    unittest.main()
