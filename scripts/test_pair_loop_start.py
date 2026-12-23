#!/usr/bin/env python3
import json
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_support import NO_LEDGER, fake_ledger  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "pair-loop.py")


def git(repo, *args):
    return subprocess.run(["git", "-c", "user.email=t@t.t", "-c", "user.name=t",
                            "-c", "commit.gpgsign=false", "-C", repo, *args],
                           capture_output=True, text=True, check=False)


class TestPairLoopStart(unittest.TestCase):
    def setUp(self):
        self.repo = tempfile.mkdtemp()
        git(self.repo, "init", "-q")
        with open(os.path.join(self.repo, "a.txt"), "w") as f:
            f.write("x")
        git(self.repo, "add", "a.txt")
        git(self.repo, "commit", "-q", "-m", "init")
        self.env = dict(os.environ, HOME=tempfile.mkdtemp())

    def _run(self, *args):
        return subprocess.run([sys.executable, SCRIPT, *args], cwd=self.repo,
                              capture_output=True, text=True, env=self.env)

    def test_start_creates_manifest_and_handoff_file(self):
        r = self._run("start", "--task", "fix the bug")
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)
        self.assertTrue(os.path.exists(out["manifest_path"]))
        self.assertTrue(os.path.exists(out["handoff_path"]))

    def test_start_refuses_on_dirty_tree(self):
        with open(os.path.join(self.repo, "dirty.txt"), "w") as f:
            f.write("uncommitted")
        r = self._run("start", "--task", "x")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("dirty", r.stderr.lower())

    def test_budget_check_ok_when_no_config(self):
        r = self._run("start", "--task", "x")
        run_id = json.loads(r.stdout)["run_id"]
        r2 = self._run("budget-check", "--run", run_id)
        self.assertEqual(r2.returncode, 0, r2.stderr)
        out = json.loads(r2.stdout)
        self.assertIsNone(out["level"])

    def test_start_with_pi_coder_reports_default_budget(self):
        os.makedirs(os.path.join(self.env["HOME"], ".100xprism"), exist_ok=True)
        with open(os.path.join(self.env["HOME"], ".100xprism", "config.json"), "w") as f:
            json.dump({"pair_loop": {"coder": "pi", "reviewer": "pi",
                                     "coder_provider": "anthropic",
                                     "reviewer_provider": "google"}}, f)
        r = self._run("start", "--task", "x")
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)
        self.assertEqual(out["per_run_usd"], 5)

    def test_start_refuses_pi_same_provider_before_writing_state(self):
        os.makedirs(os.path.join(self.env["HOME"], ".100xprism"), exist_ok=True)
        with open(os.path.join(self.env["HOME"], ".100xprism", "config.json"), "w") as f:
            json.dump({"pair_loop": {"coder": "pi", "reviewer": "pi",
                                     "coder_provider": "google",
                                     "reviewer_provider": "google"}}, f)
        r = self._run("start", "--task", "x")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("different providers", r.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.repo, "HANDOFF.md")))

    def _budget_check(self, path, limit=None):
        os.makedirs(os.path.join(self.env["HOME"], ".100xprism"), exist_ok=True)
        with open(os.path.join(self.env["HOME"], ".100xprism", "config.json"), "w") as f:
            json.dump({"budget": {"per_run_usd": limit}}, f)
        if os.path.exists(os.path.join(self.repo, "HANDOFF.md")):
            os.unlink(os.path.join(self.repo, "HANDOFF.md"))
        run_id = json.loads(self._run("start", "--task", "x").stdout)["run_id"]
        self.env["PATH"] = path
        r = self._run("budget-check", "--run", run_id)
        return r.returncode, json.loads(r.stdout)

    def test_budget_check_levels(self):
        for spent, level, code in ((7.9, None, 0), (8.0, "warn", 0), (10.0, "alert", 2)):
            with self.subTest(spent=spent):
                self.assertEqual(self._budget_check(fake_ledger(total=spent), 10),
                                 (code, {"level": level, "spent": spent, "limit": 10}))

    def test_a_limit_that_cannot_be_checked_stops_the_loop(self):
        code, out = self._budget_check(NO_LEDGER, 10)
        self.assertEqual((code, out["level"], out["spent"]), (2, "unknown", None))
        self.assertIn("prism-ledger is not installed", out["reason"])
        code, out = self._budget_check(NO_LEDGER)  # nothing to enforce
        self.assertEqual((code, out["level"]), (0, None))


if __name__ == "__main__":
    unittest.main()
