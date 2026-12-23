#!/usr/bin/env python3
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import run_manifest


class TestRunManifest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self._orig = run_manifest.RUNS_DIR
        run_manifest.RUNS_DIR = self.tmp

    def tearDown(self):
        run_manifest.RUNS_DIR = self._orig

    def test_new_manifest_shape(self):
        m = run_manifest.new_manifest("run1", "fix bug", "/repo", "feat/x", "claude", "codex")
        self.assertEqual(m["v"], 1)
        self.assertEqual(m["rounds"], [])
        self.assertEqual(m["outcome"]["verdict"], None)

    def test_save_and_load_roundtrip(self):
        m = run_manifest.new_manifest("run1", "fix bug", "/repo", "feat/x", "claude", "codex")
        run_manifest.save_manifest(m)
        loaded = run_manifest.load_manifest("run1")
        self.assertEqual(loaded["run_id"], "run1")

    def test_add_round_increments_n_correctly(self):
        m = run_manifest.new_manifest("run1", "t", "/repo", "b", "claude", "codex")
        r1 = run_manifest.add_round(m, "coder", "claude", session_id="s1")
        self.assertEqual(r1["n"], 1)
        run_manifest.close_round(m, r1, findings_addressed=0)
        r2 = run_manifest.add_round(m, "reviewer", "codex", session_id="s2")
        self.assertEqual(r2["n"], 1)  # same round number as its paired coder round
        run_manifest.close_round(m, r2, findings=2, verdict="CHANGES_REQUESTED")
        r3 = run_manifest.add_round(m, "coder", "claude", session_id="s3")
        self.assertEqual(r3["n"], 2)

    def test_partial_manifest_survives_reload(self):
        m = run_manifest.new_manifest("run1", "t", "/repo", "b", "claude", "codex")
        run_manifest.add_round(m, "coder", "claude", session_id="s1")
        reloaded = run_manifest.load_manifest("run1")
        self.assertEqual(len(reloaded["rounds"]), 1)
        self.assertIsNone(reloaded["rounds"][0]["ended"])

    def test_list_manifests_returns_all_saved(self):
        run_manifest.save_manifest(run_manifest.new_manifest("a", "t", "/r", "b", "claude", "codex"))
        run_manifest.save_manifest(run_manifest.new_manifest("b", "t", "/r", "b", "claude", "codex"))
        self.assertEqual(len(run_manifest.list_manifests()), 2)


if __name__ == "__main__":
    unittest.main()
