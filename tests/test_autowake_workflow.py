from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "worker-autowake.yml"


class AutoWakeWorkflowTests(unittest.TestCase):
    def test_schedule_is_opt_in_and_uses_bounded_claim_next_worker(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn('cron: "*/15 * * * *"', workflow)
        self.assertIn("runs-on: ubuntu-24.04", workflow)
        self.assertIn("actions/setup-python@ece7cb06caefa5fff74198d8649806c4678c61a1", workflow)
        self.assertIn("python-version: 3.12.10", workflow)
        self.assertIn("workflow_dispatch:", workflow)
        self.assertIn("vars.PILOT_AUTOWAKE_ENABLED == 'true'", workflow)
        self.assertIn("github.event.repository.default_branch", workflow)
        self.assertIn("PILOT_WORKER_MAX_SECONDS: \"240\"", workflow)
        self.assertIn("PILOT_WORKER_MAX_TASKS: \"10\"", workflow)
        self.assertIn("python3 scripts/pilot_worker_loop.py", workflow)

    def test_disabled_schedule_cannot_expose_worker_secret_or_write_repository(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("permissions:\n  contents: read", workflow)
        self.assertNotIn("PILOT_PUBLISHER_TOKEN", workflow)
        self.assertNotIn("GITHUB_TOKEN", workflow)
        self.assertNotIn("wrangler deploy", workflow)


if __name__ == "__main__":
    unittest.main(verbosity=2)
