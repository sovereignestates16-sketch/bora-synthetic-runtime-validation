from pathlib import Path
import re
import unittest


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "runtime-validation.yml"
LEASE_WORKFLOW = ROOT / ".github" / "workflows" / "lease-recovery-once.yml"


class RuntimeValidationWorkflowSafetyTests(unittest.TestCase):
    def test_manual_read_only_workflow_has_no_live_credentials_or_cloud_effects(self):
        workflow = WORKFLOW.read_text()
        self.assertIn("workflow_dispatch:", workflow)
        self.assertNotRegex(workflow, r"(?m)^\s+(schedule|push|pull_request|pull_request_target):")
        self.assertIn("permissions:\n  contents: read", workflow)
        self.assertNotIn("secrets.", workflow)
        self.assertNotRegex(workflow, r"(?i)cloudflare_api_token|cf_account_id|wrangler deploy|queues consumer|curl .*cloudflare")
        self.assertNotIn("environment:", workflow)
        self.assertNotIn("actions: write", workflow)

    def test_actions_are_full_sha_pinned_and_versions_are_exact(self):
        workflow = WORKFLOW.read_text()
        action_refs = re.findall(r"(?m)^\s+uses:\s+[^@\s]+@([0-9a-f]+)", workflow)
        self.assertEqual(len(action_refs), 2)
        self.assertTrue(all(len(ref) == 40 for ref in action_refs))
        self.assertIn("actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1", workflow)
        self.assertIn("actions/setup-node@8fccf151e3ba8038c300f83b40c8fd1e94f9c5ce # v7.2.0", workflow)
        self.assertIn("package-manager-cache: false", workflow)
        self.assertNotRegex(workflow, r"(?m)^\s+cache:\s*false\s*$")
        self.assertIn("npm install --global npm@11.12.1", workflow)
        self.assertLess(workflow.index("Pin npm toolchain"), workflow.index("Install dependencies from the committed lockfile"))
        self.assertIn("npm ci --no-audit --no-fund", workflow)
        self.assertNotIn("npm install --package-lock-only", workflow)
        self.assertIn("node-version: 26.15.1", workflow)
        package = (ROOT / "package.json").read_text()
        self.assertIn('"wrangler": "4.176.1"', package)


class LeaseRecoveryWorkflowSafetyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = LEASE_WORKFLOW.read_text()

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

    def test_apr_specific_task_identity_and_duplicate_execution_controls(self):
        self.assertIn("github.run_attempt == 1", self.text)
        self.assertIn("cancel-in-progress: false", self.text)
        self.assertIn("--run-id 202612290343", self.text)
        self.assertNotIn("2026122901", self.text)
        self.assertIn("group: bora-lease-recovery-single-task-${{ github.repository }}", self.text)

    def test_only_named_existing_secrets_and_required_version_input_are_referenced(self):
        references = set(re.findall(r"\$\{\{\s*(?:secrets|vars|inputs)\.([A-Za-z0-9_]+)", self.text))
        self.assertEqual(references, {
            "CLOUDFLARE_ACCOUNT_ID", "CLOUDFLARE_API_TOKEN", "PILOT_BASE_URL",
            "PILOT_PUBLISHER_TOKEN", "PILOT_WORKER_TOKEN", "expected_worker_version",
        })
        self.assertIn("github.sha == inputs.expected_source_commit", self.text)
        self.assertIn("expected_source_commit:", self.text)
        self.assertIn("expected_worker_version:", self.text)
        self.assertIn("required: true", self.text)
        self.assertIn("APR-0341 is a hard prerequisite", self.text)
        self.assertIn("environment: bora-cloud-deploy", self.text)
        self.assertNotIn("vars.CLOUDFLARE_API_TOKEN", self.text)

    def test_wrapper_runs_only_the_reviewed_probe(self):
        run_commands = re.findall(r"(?m)^\s+run:\s*(.+)$", self.text)
        self.assertEqual(run_commands, ["python scripts/lease_recovery_verify.py --live --run-id 202612290343"])
        self.assertNotIn("npm install", self.text)
        self.assertNotIn("git push", self.text)


if __name__ == "__main__":
    unittest.main()
