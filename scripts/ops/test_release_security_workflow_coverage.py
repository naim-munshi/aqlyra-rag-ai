"""Dependency-free release workflow coverage regression."""
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"
REQUIRED_FILES = ['arm64-predeploy.yml','backend-tests.yml','documentation.yml','frontend-deployment.yml','merge-gate.yml','security-static.yml','dependency-audit.yml','isolated-semantic-worker.yml']


class ReleaseSecurityWorkflowCoverageTests(unittest.TestCase):
    def test_required_workflows_run_without_path_filter_for_main_and_release(self):
        for filename in REQUIRED_FILES:
            source = (WORKFLOWS / filename).read_text(encoding="utf-8")
            events = source.split("\npermissions:", 1)[0]
            for event in ("push", "pull_request"):
                with self.subTest(filename=filename, event=event):
                    match = re.search(rf"(?ms)^  {event}:\n(.*?)(?=^  [a-z_]+:|\Z)", events)
                    self.assertIsNotNone(match)
                    block = match.group(1)
                    # Match branch tokens, not substrings of unrelated refs.
                    self.assertRegex(block, r"(?m)(?:^\s*-\s*|\[|,\s*)[\"\']?main[\"\']?(?:\s*(?:,|\]|$))")
                    self.assertRegex(block, r"(?m)(?:^\s*-\s*|\[|,\s*)[\"\']?release/\*\*[\"\']?(?:\s*(?:,|\]|$))")
                    self.assertNotIn("paths:", block)
                    self.assertNotIn("paths-ignore:", block)
                    self.assertNotIn("branches-ignore:", block)

    def test_postgresql_18_and_security_job_names_are_stable(self):
        backend = (WORKFLOWS / "backend-tests.yml").read_text()
        self.assertIn("name: Python 3.13 / PostgreSQL 16", backend)
        self.assertIn("name: PostgreSQL 18 staged tenant RLS acceptance", backend)
        self.assertIn("tests/test_staged_tenant_rls.py", backend)
        security = (WORKFLOWS / "security-static.yml").read_text()
        self.assertIn("bandit -r backend/app -q -lll", security)
        self.assertIn("name: Frontend CSRF, XSS and proxy security regression", security)
        audit = (WORKFLOWS / "dependency-audit.yml").read_text()
        self.assertIn("npm audit --omit=dev --audit-level=high", audit)
        self.assertIn("backend/requirements-voice.txt", audit)
        self.assertIn("backend/requirements.txt", audit)
        merge = (WORKFLOWS / "merge-gate.yml").read_text()
        self.assertIn("python3 -m unittest discover -s scripts/ops", merge)


if __name__ == "__main__":
    unittest.main()
