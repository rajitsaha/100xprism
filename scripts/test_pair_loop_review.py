#!/usr/bin/env python3
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_support import NO_LEDGER, fake_ledger  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "pair-loop.py")
STUB_REVIEWER = os.path.join(HERE, "fixtures", "stub-reviewer.sh")


def git(repo, *args):
    return subprocess.run(["git", "-c", "user.email=t@t.t", "-c", "user.name=t",
                            "-c", "commit.gpgsign=false", "-C", repo, *args],
                           capture_output=True, text=True, check=False)


def _load_pair_loop():
    """pair-loop.py has a hyphen in its name, so it can't be `import`-ed
    normally; load it via importlib for the in-process unit tests below."""
    spec = importlib.util.spec_from_file_location("pair_loop_under_test", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestPairLoopReview(unittest.TestCase):
    def setUp(self):
        self.repo = tempfile.mkdtemp()
        git(self.repo, "init", "-q")
        with open(os.path.join(self.repo, "a.txt"), "w") as f:
            f.write("x")
        git(self.repo, "add", "a.txt")
        git(self.repo, "commit", "-q", "-m", "init")
        self.env = dict(os.environ, HOME=tempfile.mkdtemp(), PATH=NO_LEDGER)

    def _run(self, *args):
        return subprocess.run([sys.executable, SCRIPT, *args], cwd=self.repo,
                              capture_output=True, text=True, env=self.env)

    def test_coder_done_appends_round(self):
        r = self._run("start", "--task", "x")
        run_id = json.loads(r.stdout)["run_id"]
        r2 = self._run("coder-done", "--run", run_id, "--summary", "Implemented the fix.")
        self.assertEqual(r2.returncode, 0, r2.stderr)
        with open(os.path.join(self.repo, "HANDOFF.md")) as f:
            content = f.read()
        self.assertIn("Implemented the fix.", content)

    def test_review_with_stub_reviewer_approved(self):
        r = self._run("start", "--task", "x")
        run_id = json.loads(r.stdout)["run_id"]
        self._run("coder-done", "--run", run_id, "--summary", "done")
        r2 = self._run("review", "--run", run_id, "--reviewer-cmd",
                       json.dumps(["bash", STUB_REVIEWER, "APPROVED"]))
        self.assertEqual(r2.returncode, 0, r2.stderr)
        out = json.loads(r2.stdout)
        self.assertEqual(out["verdict"], "APPROVED")

    def test_review_with_stub_reviewer_changes_requested(self):
        r = self._run("start", "--task", "x")
        run_id = json.loads(r.stdout)["run_id"]
        self._run("coder-done", "--run", run_id, "--summary", "done")
        r2 = self._run("review", "--run", run_id, "--reviewer-cmd",
                       json.dumps(["bash", STUB_REVIEWER, "CHANGES_REQUESTED"]))
        out = json.loads(r2.stdout)
        self.assertEqual(out["verdict"], "CHANGES_REQUESTED")
        self.assertGreaterEqual(len(out["findings"]), 1)

    def test_coder_done_then_review_share_the_same_round_number(self):
        """coder-done + review is one paired round: run_manifest.add_round
        pairs a reviewer round onto a preceding coder round's `n` (companion
        plan's pairing rule). This must hold end-to-end through the CLI, not
        just inside run_manifest's own unit tests."""
        r = self._run("start", "--task", "x")
        run_id = json.loads(r.stdout)["run_id"]
        r1 = self._run("coder-done", "--run", run_id, "--summary", "done")
        coder_round = json.loads(r1.stdout)["round"]
        r2 = self._run("review", "--run", run_id, "--reviewer-cmd",
                       json.dumps(["bash", STUB_REVIEWER, "APPROVED"]))
        self.assertEqual(r2.returncode, 0, r2.stderr)

        sys.path.insert(0, HERE)
        import run_manifest
        orig = run_manifest.RUNS_DIR
        run_manifest.RUNS_DIR = os.path.join(self.env["HOME"], ".100xprism", "handoff-runs")
        try:
            manifest = run_manifest.load_manifest(run_id)
        finally:
            run_manifest.RUNS_DIR = orig
        self.assertEqual(len(manifest["rounds"]), 2)
        self.assertEqual(manifest["rounds"][0]["role"], "coder")
        self.assertEqual(manifest["rounds"][1]["role"], "reviewer")
        self.assertEqual(manifest["rounds"][0]["n"], coder_round)
        self.assertEqual(manifest["rounds"][1]["n"], coder_round)

    def test_review_reasks_once_then_falls_back_on_unparseable_verdict(self):
        """Both reviewer calls return output with no VERDICT line. The CLI must
        invoke the reviewer exactly twice (one re-ask), then synthesize a
        CHANGES_REQUESTED verdict with a synthetic finding rather than crash
        or silently treat the unparseable output as approved."""
        r = self._run("start", "--task", "x")
        run_id = json.loads(r.stdout)["run_id"]
        self._run("coder-done", "--run", run_id, "--summary", "done")

        call_log = os.path.join(self.repo, "calls.log")
        unparseable_reviewer = os.path.join(self.repo, "unparseable-reviewer.sh")
        with open(unparseable_reviewer, "w") as f:
            f.write(
                "#!/usr/bin/env bash\n"
                f"echo call >> {call_log}\n"
                "echo 'this review has no verdict line at all'\n"
            )
        os.chmod(unparseable_reviewer, 0o755)

        r2 = self._run("review", "--run", run_id, "--reviewer-cmd",
                       json.dumps(["bash", unparseable_reviewer]))
        self.assertEqual(r2.returncode, 0, r2.stderr)
        out = json.loads(r2.stdout)
        self.assertEqual(out["verdict"], "CHANGES_REQUESTED")
        self.assertGreaterEqual(len(out["findings"]), 1)
        self.assertTrue(out.get("fallback_used") is not None)  # key present

        with open(call_log) as f:
            calls = [line for line in f.read().splitlines() if line]
        self.assertEqual(len(calls), 2, "reviewer must be invoked exactly twice: "
                          "the original ask + exactly one re-ask")

    def test_review_fails_clearly_when_base_branch_no_longer_exists(self):
        """If manifest['branch'] was deleted/renamed between `start` and
        `review`, `git diff <branch>` exits non-zero. The CLI must surface
        this as a clear failure rather than silently building a review
        prompt with an empty diff (which could come back APPROVED having
        seen no code at all)."""
        r = self._run("start", "--task", "x")
        run_id = json.loads(r.stdout)["run_id"]
        self._run("coder-done", "--run", run_id, "--summary", "done")

        sys.path.insert(0, HERE)
        import run_manifest
        orig = run_manifest.RUNS_DIR
        run_manifest.RUNS_DIR = os.path.join(self.env["HOME"], ".100xprism", "handoff-runs")
        try:
            manifest = run_manifest.load_manifest(run_id)
            manifest["branch"] = "this-branch-does-not-exist"
            run_manifest.save_manifest(manifest)
        finally:
            run_manifest.RUNS_DIR = orig

        r2 = self._run("review", "--run", run_id, "--reviewer-cmd",
                       json.dumps(["bash", STUB_REVIEWER, "APPROVED"]))
        self.assertNotEqual(r2.returncode, 0,
                            "review must fail, not silently produce an empty-diff review")
        self.assertIn("this-branch-does-not-exist", r2.stderr)

    def test_review_does_not_reask_when_first_verdict_parses(self):
        """A parseable first response must NOT trigger a second reviewer call."""
        r = self._run("start", "--task", "x")
        run_id = json.loads(r.stdout)["run_id"]
        self._run("coder-done", "--run", run_id, "--summary", "done")

        call_log = os.path.join(self.repo, "calls.log")
        counting_reviewer = os.path.join(self.repo, "counting-reviewer.sh")
        with open(counting_reviewer, "w") as f:
            f.write(
                "#!/usr/bin/env bash\n"
                f"echo call >> {call_log}\n"
                "echo '1. [correctness] src/foo.py:1 — fine'\n"
                "echo 'VERDICT: APPROVED'\n"
            )
        os.chmod(counting_reviewer, 0o755)

        r2 = self._run("review", "--run", run_id, "--reviewer-cmd",
                       json.dumps(["bash", counting_reviewer]))
        self.assertEqual(r2.returncode, 0, r2.stderr)
        out = json.loads(r2.stdout)
        self.assertEqual(out["verdict"], "APPROVED")

        with open(call_log) as f:
            calls = [line for line in f.read().splitlines() if line]
        self.assertEqual(len(calls), 1, "a parseable first verdict must not trigger a re-ask")

    def test_review_prompt_includes_untracked_file_content(self):
        """`git diff <branch>` never includes untracked (not-yet-`git add`-ed)
        files, but modules/pair-loop/SKILL.md explicitly tells the coder not
        to commit until Step 5 — so a coder round that adds a brand-new file
        (new test, new module) leaves it untracked for the whole loop. The
        reviewer must still see that file's content, not silently review a
        diff that omits it entirely. Verified indirectly: a stub reviewer
        script that `cat`s its stdin (the full prompt) to a file, so the test
        can assert the untracked file's distinctive content made it through."""
        r = self._run("start", "--task", "x")
        run_id = json.loads(r.stdout)["run_id"]
        self._run("coder-done", "--run", run_id, "--summary", "done")

        with open(os.path.join(self.repo, "brand_new_module.py"), "w") as f:
            f.write("DISTINCTIVE_UNTRACKED_MARKER_12345\n")

        captured_prompt = os.path.join(self.repo, "captured_prompt.txt")
        echo_reviewer = os.path.join(self.repo, "echo-reviewer.sh")
        with open(echo_reviewer, "w") as f:
            f.write(
                "#!/usr/bin/env bash\n"
                f"cat > {captured_prompt}\n"
                "echo 'VERDICT: APPROVED'\n"
            )
        os.chmod(echo_reviewer, 0o755)

        r2 = self._run("review", "--run", run_id, "--reviewer-cmd",
                       json.dumps(["bash", echo_reviewer]))
        self.assertEqual(r2.returncode, 0, r2.stderr)

        with open(captured_prompt, encoding="utf-8") as f:
            prompt_seen = f.read()
        self.assertIn("brand_new_module.py", prompt_seen)
        self.assertIn("DISTINCTIVE_UNTRACKED_MARKER_12345", prompt_seen)

    def test_coder_done_captures_codex_session_id_for_codex_coder(self):
        """When pair_loop.coder is configured as 'codex' (a supported,
        documented role swap), coder-done must populate round session_id via
        the newest-Codex-session-file heuristic — not always store None,
        which would force every codex-as-coder round onto the (approximate)
        time-window cost fallback."""
        home = self.env["HOME"]
        os.makedirs(os.path.join(home, ".100xprism"), exist_ok=True)
        with open(os.path.join(home, ".100xprism", "config.json"), "w") as f:
            json.dump({"pair_loop": {"coder": "codex", "reviewer": "claude"}}, f)

        codex_sessions_dir = os.path.join(home, ".codex", "sessions")
        os.makedirs(codex_sessions_dir, exist_ok=True)
        with open(os.path.join(codex_sessions_dir, "rollout-test.jsonl"), "w") as f:
            f.write(json.dumps({"type": "session_meta",
                                "payload": {"session_id": "codex-coder-session-xyz"}}) + "\n")

        r = self._run("start", "--task", "x")
        self.assertEqual(r.returncode, 0, r.stderr)
        run_id = json.loads(r.stdout)["run_id"]

        r2 = self._run("coder-done", "--run", run_id, "--summary", "done")
        self.assertEqual(r2.returncode, 0, r2.stderr)

        sys.path.insert(0, HERE)
        import run_manifest
        orig = run_manifest.RUNS_DIR
        run_manifest.RUNS_DIR = os.path.join(home, ".100xprism", "handoff-runs")
        try:
            manifest = run_manifest.load_manifest(run_id)
        finally:
            run_manifest.RUNS_DIR = orig

        self.assertEqual(manifest["coder"], "codex")
        self.assertEqual(manifest["rounds"][0]["session_id"], "codex-coder-session-xyz")


class TestPairLoopReviewRealFallback(unittest.TestCase):
    """cmd_review()'s fallback attribution, exercised through the REAL
    _installed/select_fallback path (not --reviewer-cmd, which bypasses it
    entirely and so cannot catch this class of bug).

    Regression: cmd_review() used to re-derive "which tool ran" with its own
    hardcoded two-vendor guess, completely independent of what
    reviewer.select_fallback() actually picked inside invoke(). A configured
    codex reviewer falling back to cursor was recorded as "claude" everywhere
    — the manifest, HANDOFF.md, the round, and the printed JSON — because the
    guess only knew "codex" and "not codex". This builds a controlled PATH
    with fake `claude` and `cursor-agent` executables and no `codex`, so the
    real fallback and vendor-attribution code actually runs.
    """

    def setUp(self):
        self.repo = tempfile.mkdtemp()
        git(self.repo, "init", "-q")
        with open(os.path.join(self.repo, "a.txt"), "w") as f:
            f.write("x")
        git(self.repo, "add", "a.txt")
        git(self.repo, "commit", "-q", "-m", "init")

        # A PATH containing ONLY git + fake claude/cursor-agent stubs — no real
        # codex, so `codex` genuinely isn't found, forcing the real fallback.
        self.fake_bin = tempfile.mkdtemp()
        git_dir = os.path.dirname(shutil.which("git"))
        for name in ("claude", "cursor-agent"):
            path = os.path.join(self.fake_bin, name)
            with open(path, "w") as f:
                f.write(f"#!/usr/bin/env bash\necho '{name} ran' >> "
                        f"{self.repo}/who-ran.log\necho 'VERDICT: APPROVED'\n")
            os.chmod(path, 0o755)

        home = tempfile.mkdtemp()
        os.makedirs(os.path.join(home, ".100xprism"), exist_ok=True)
        with open(os.path.join(home, ".100xprism", "config.json"), "w") as f:
            json.dump({"pair_loop": {"coder": "claude", "reviewer": "codex",
                                     "fallback_models": {"cursor": "composer-2.5"}}}, f)

        # /bin must stay on PATH: the stub scripts' `#!/usr/bin/env bash`
        # shebang execs /usr/bin/env directly (kernel resolves that by
        # absolute path), but env then searches ITS OWN process PATH to find
        # bash — omitting /bin here makes every stub fail with
        # "env: bash: No such file or directory", which looks identical to
        # the reviewer producing no output and is easy to misdiagnose as a
        # parser bug instead of a test-harness one.
        self.env = dict(os.environ, HOME=home,
                        PATH=os.pathsep.join([self.fake_bin, git_dir, "/bin", "/usr/bin"]))

    def _run(self, *args):
        return subprocess.run([sys.executable, SCRIPT, *args], cwd=self.repo,
                              capture_output=True, text=True, env=self.env)

    def test_fallback_to_cursor_is_attributed_to_cursor_not_claude(self):
        r = self._run("start", "--task", "x")
        run_id = json.loads(r.stdout)["run_id"]
        self._run("coder-done", "--run", run_id, "--summary", "done")

        r2 = self._run("review", "--run", run_id)
        self.assertEqual(r2.returncode, 0, r2.stderr)
        out = json.loads(r2.stdout)

        self.assertTrue(out["fallback_used"])
        self.assertEqual(out["reviewer_tool"], "cursor",
                         "coder=claude, so select_fallback must prefer cursor "
                         "(multi-vendor, non-coder) over claude (same as coder)")
        self.assertEqual(out["reviewer_model"], "composer-2.5")

        log_path = os.path.join(self.repo, "who-ran.log")
        self.assertTrue(os.path.exists(log_path), "no stub executable ran at all")
        with open(log_path) as f:
            ran = f.read()
        self.assertIn("cursor-agent ran", ran)
        self.assertNotIn("claude ran", ran, "claude must not have been invoked")

        handoff_path = os.path.join(self.repo, "HANDOFF.md")
        with open(handoff_path) as f:
            handoff_text = f.read()
        self.assertIn("cursor", handoff_text.lower())


class TestSessionGuessing(unittest.TestCase):
    """Direct unit tests for the fuzzy session-id detection helpers. These
    monkeypatch the module's directory constants rather than relying on the
    real (and possibly non-empty, concurrently-written-to) ~/.claude/projects
    or ~/.codex/sessions on this machine."""

    def setUp(self):
        self.mod = _load_pair_loop()
        self.tmp = tempfile.mkdtemp()

    def test_guess_claude_session_returns_none_when_no_transcripts(self):
        self.mod.CLAUDE_PROJECTS = self.tmp
        result = self.mod._guess_current_claude_session("/some/repo")
        self.assertIsNone(result)

    def test_guess_claude_session_returns_none_when_project_dir_missing(self):
        self.mod.CLAUDE_PROJECTS = os.path.join(self.tmp, "does-not-exist")
        result = self.mod._guess_current_claude_session("/some/repo")
        self.assertIsNone(result)

    def test_guess_claude_session_picks_newest_transcript(self):
        cwd = "/some/repo"
        mangled = self.mod._mangle_path(os.path.abspath(cwd))
        proj_dir = os.path.join(self.tmp, mangled)
        os.makedirs(proj_dir)
        older = os.path.join(proj_dir, "older-session.jsonl")
        newer = os.path.join(proj_dir, "newer-session.jsonl")
        with open(older, "w") as f:
            f.write("{}")
        time.sleep(0.02)
        with open(newer, "w") as f:
            f.write("{}")

        self.mod.CLAUDE_PROJECTS = self.tmp
        result = self.mod._guess_current_claude_session(cwd)
        self.assertEqual(result, "newer-session")

    def test_guess_codex_session_returns_none_when_no_new_files(self):
        # Must monkeypatch CODEX_SESSIONS to an empty dir here — leaving it
        # pointed at the real ~/.codex/sessions would let this test pick up an
        # unrelated real session from this very development machine and pass
        # for the wrong reason (or flake if a concurrent codex run is active).
        empty_dir = os.path.join(self.tmp, "empty-codex-sessions")
        os.makedirs(empty_dir)
        self.mod.CODEX_SESSIONS = empty_dir
        result = self.mod._guess_current_codex_session({})
        self.assertIsNone(result)

    def test_guess_codex_session_ignores_files_unchanged_since_snapshot(self):
        codex_dir = os.path.join(self.tmp, "codex-sessions")
        os.makedirs(codex_dir)
        path = os.path.join(codex_dir, "rollout-old.jsonl")
        with open(path, "w") as f:
            f.write(json.dumps({"type": "session_meta",
                                "payload": {"session_id": "should-not-be-picked"}}) + "\n")
        mtime = os.path.getmtime(path)

        self.mod.CODEX_SESSIONS = codex_dir
        # before_mtimes snapshot equal to the file's current mtime -> not "new"
        result = self.mod._guess_current_codex_session({path: mtime})
        self.assertIsNone(result)

    def test_guess_codex_session_reads_session_id_from_new_file(self):
        codex_dir = os.path.join(self.tmp, "codex-sessions")
        os.makedirs(codex_dir)
        path = os.path.join(codex_dir, "rollout-new.jsonl")
        with open(path, "w") as f:
            f.write(json.dumps({"type": "session_meta",
                                "payload": {"session_id": "abc-123"}}) + "\n")

        self.mod.CODEX_SESSIONS = codex_dir
        result = self.mod._guess_current_codex_session({})  # empty snapshot -> file is "new"
        self.assertEqual(result, "abc-123")


class TestSameModelConflict(unittest.TestCase):
    """End-to-end: `review` must refuse an APPROVED verdict when the coder's
    and the reviewer's resolved session models match (#93), must leave a
    genuinely-different-model approval alone, and must say so when it cannot tell."""

    def setUp(self):
        self.repo = tempfile.mkdtemp()
        git(self.repo, "init", "-q")
        with open(os.path.join(self.repo, "a.txt"), "w") as f:
            f.write("x")
        git(self.repo, "add", "a.txt")
        git(self.repo, "commit", "-q", "-m", "init")

        self.home = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.home, ".100xprism"), exist_ok=True)
        with open(os.path.join(self.home, ".100xprism", "config.json"), "w") as f:
            json.dump({"pair_loop": {"coder": "claude", "reviewer": "claude"}}, f)
        self.env = dict(os.environ, HOME=self.home)

        # realpath, not abspath: on macOS the tempdir root is itself a symlink
        # (/var -> /private/var), and pair-loop.py's own cwd resolution runs
        # inside the child subprocess, where os.path.abspath(".") calls
        # os.getcwd() — which the kernel already resolves through that
        # symlink. abspath() here (no chdir, no kernel involved) would not,
        # producing a different mangled dir name than the one the subprocess
        # actually looks under.
        mangled = _load_pair_loop()._mangle_path(os.path.realpath(self.repo))
        self.proj_dir = os.path.join(self.home, ".claude", "projects", mangled)
        os.makedirs(self.proj_dir, exist_ok=True)

    def _run(self, *args):
        return subprocess.run([sys.executable, SCRIPT, *args], cwd=self.repo,
                              capture_output=True, text=True, env=self.env)

    _next_mtime = [1700000000]  # monotonically increasing, explicit os.utime — filesystem mtime
                                # granularity (up to 1s on some setups) makes a bare write-order
                                # + sleep() an unreliable way to control "newest transcript" picks

    def _write_transcript(self, session_id):
        path = os.path.join(self.proj_dir, f"{session_id}.jsonl")
        with open(path, "w") as f:
            f.write("{}\n")
        mtime = self._next_mtime[0]
        self._next_mtime[0] += 10
        os.utime(path, (mtime, mtime))

    def _approve(self, path, transcripts=True):
        """One coder round and one approving review. Returns the review's output and the manifest."""
        self.env["PATH"] = path
        r = self._run("start", "--task", "x")
        self.assertEqual(r.returncode, 0, r.stderr)
        started = json.loads(r.stdout)
        if transcripts:
            self._write_transcript("coder-session")
        self._run("coder-done", "--run", started["run_id"], "--summary", "done")
        if transcripts:
            self._write_transcript("reviewer-session")
        r = self._run("review", "--run", started["run_id"], "--reviewer-cmd",
                      json.dumps(["bash", STUB_REVIEWER, "APPROVED"]))
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(started["manifest_path"]) as f:
            return json.loads(r.stdout), json.load(f)

    def test_same_resolved_model_overrides_approval(self):
        out, _ = self._approve(fake_ledger(models={"coder-session": "model-x", "reviewer-session": "model-x"}))
        self.assertEqual(out["verdict"], "CHANGES_REQUESTED")
        self.assertEqual(out["same_model_conflict"], "model-x")
        self.assertTrue(any("model-x" in f["text"] and "93" in f["text"] for f in out["findings"]),
                        out["findings"])

    def test_different_resolved_model_keeps_approval(self):
        out, _ = self._approve(fake_ledger(models={"coder-session": "model-x", "reviewer-session": "model-y"}))
        self.assertEqual(out["verdict"], "APPROVED")
        self.assertIsNone(out["same_model_conflict"])
        self.assertIsNone(out["independence_unverified"])

    def test_approval_stands_but_is_marked_when_the_models_cannot_be_compared(self):
        cases = {"could not be identified": (fake_ledger(), False),
                 "names no model": (fake_ledger(), True), "not installed": (NO_LEDGER, True)}
        for reason, (path, transcripts) in cases.items():
            with self.subTest(reason):
                for name in os.listdir(self.proj_dir):
                    os.unlink(os.path.join(self.proj_dir, name))
                if os.path.exists(os.path.join(self.repo, "HANDOFF.md")):
                    os.unlink(os.path.join(self.repo, "HANDOFF.md"))
                out, manifest = self._approve(path, transcripts)
                self.assertEqual(out["verdict"], "APPROVED")
                self.assertIsNone(out["same_model_conflict"])
                self.assertIn(reason, out["independence_unverified"])
                self.assertIn(reason, _load_pair_loop().render_review_summary(manifest))


if __name__ == "__main__":
    unittest.main()
