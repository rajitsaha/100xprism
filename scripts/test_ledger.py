#!/usr/bin/env python3
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _ledger
from test_support import NO_LEDGER, fake_ledger

MANIFEST = {"cwd": "/repo", "rounds": [{"role": "coder", "tool": "claude", "session_id": "s1"}]}


class TestLedger(unittest.TestCase):
    def ask(self, path, home=None):
        with mock.patch.dict(os.environ, {"PATH": path, "HOME": home or tempfile.mkdtemp()}):
            return _ledger.run_cost(MANIFEST)

    def fails(self, path, text):
        with self.assertRaises(_ledger.Unavailable) as caught:
            self.ask(path)
        self.assertIn(text, str(caught.exception))

    def test_returns_the_answer(self):
        answer = self.ask(fake_ledger(total=1.5, models={"s1": "model-a"}))
        self.assertEqual(answer["total"], 1.5)
        self.assertEqual(answer["sessions"]["s1"]["model"], "model-a")

    def test_finds_a_uv_or_pipx_install_that_is_not_on_path(self):
        home, bindir = tempfile.mkdtemp(), fake_ledger(total=2.0).split(os.pathsep)[0]
        os.makedirs(os.path.join(home, ".local", "bin"))
        os.symlink(os.path.join(bindir, "prism-ledger"), os.path.join(home, ".local", "bin", "prism-ledger"))
        self.assertEqual(self.ask(NO_LEDGER, home)["total"], 2.0)

    def test_says_why_it_has_no_answer(self):
        self.fails(NO_LEDGER, "not installed")
        self.fails(fake_ledger(stderr="invalid choice: 'run-cost'"), "invalid choice")
        self.fails(fake_ledger(raw="not json"), "does not understand")
        self.fails(fake_ledger(raw='{"total": null, "sessions": {}}'), "does not understand")
        with mock.patch.object(_ledger, "TIMEOUT_SECONDS", 0.0001):
            self.fails(fake_ledger(total=1.0), "TimeoutExpired")


if __name__ == "__main__":
    unittest.main()
