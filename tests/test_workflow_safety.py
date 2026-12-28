from pathlib import Path
import re
import unittest


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "runtime-validation.yml"


class WorkflowSafetyTests(unittest.TestCase):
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
        self.assertLess(workflow.index("Pin npm toolchain"), workflow.index("Bootstrap a lockfile"))
        self.assertIn("node-version: 26.15.1", workflow)
        package = (ROOT / "package.json").read_text()
        self.assertIn('"wrangler": "4.176.1"', package)


if __name__ == "__main__":
    unittest.main()
