#!/usr/bin/env python3
"""Tests for scripts/factory.py: DAG analysis, vendor argv/stream parsing, and full offline factory runs
driven by scripts/fixtures/fake_claude.py (real git worktrees and merges, no model calls)."""
import contextlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPT = HERE / "factory.py"
FAKE = HERE / "fixtures" / "fake_claude.py"
spec = importlib.util.spec_from_file_location("factory", SCRIPT)
fx = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fx)


def git(repo, *args):
    return subprocess.run(["git", "-c", "user.email=t@t.t", "-c", "user.name=t", "-c", "commit.gpgsign=false",
                           "-C", str(repo), *args], capture_output=True, text=True, check=False)


def task(i, deps=(), **kw):
    return {"id": i, "deps": list(deps), "branch": f"feat/{i}", "brief": f"do {i}", **kw}


class TestDag(unittest.TestCase):
    def test_validate_catches_cycles_unknown_deps_duplicates_and_bad_tools(self):
        cfg = {"tasks": [task("a", ["b"]), task("b", ["a"])]}
        self.assertTrue(any("cycle" in e for e in fx.validate(cfg)))
        cfg = {"tasks": [task("a", ["zz"])]}
        self.assertTrue(any("unknown dep" in e for e in fx.validate(cfg)))
        cfg = {"tasks": [task("a"), {**task("b"), "branch": "feat/a"}]}
        self.assertTrue(any("duplicate branch" in e for e in fx.validate(cfg)))
        cfg = {"tasks": [task("a", agents={"review": {"tool": "nope"}})]}
        self.assertTrue(any("unknown agent tool" in e for e in fx.validate(cfg)))
        cfg = {"tasks": [task("a", agents={"review": {"tool": "mine"}})], "vendors": {"mine": {"bin": "mine"}}}
        self.assertEqual(fx.validate(cfg), [])

    def test_analyse_waves_critical_path_and_capped_makespan(self):
        cfg = {"max_parallel": 2, "tasks": [task("a", estimate=1), task("b", ["a"], estimate=3),
                                            task("c", ["a"], estimate=1), task("d", ["a"], estimate=1),
                                            task("e", ["b", "c"], estimate=1)]}
        an = fx.analyse(cfg)
        self.assertEqual(an["waves"], [["a"], ["b", "c", "d"], ["e"]])
        self.assertEqual(an["critical_path"], ["a", "b", "e"])
        self.assertEqual(an["critical_path_length"], 5)
        # cap 2: a | b,c | b,d | e  -> 1 + 3 + 1 = 5
        self.assertEqual(an["simulated_makespan"], 5)
        self.assertEqual(an["simulated_speedup"], round(7 / 5, 2))

    def test_warnings_flag_self_review_and_concurrent_overlap(self):
        cfg = {"agents": {"impl": {"tool": "claude", "model": "opus"}, "review": {"tool": "claude", "model": "opus"}},
               "tasks": [task("a", touches=["src/db/"]), task("b", touches=["src/db/kits.ts"]),
                         task("c", ["a"], touches=["src/db/"])]}
        w = fx.warnings(cfg)
        self.assertTrue(any("same model" in x for x in w))
        self.assertTrue(any("a and b" in x for x in w))
        self.assertFalse(any("a and c" in x for x in w))  # c depends on a: never concurrent


class TestVendors(unittest.TestCase):
    def test_argv_shapes_per_vendor(self):
        cfg = {"permission_mode": "auto", "allow_unsandboxed": ["cursor"]}
        a = fx.build_argv(cfg, {"tool": "claude", "model": "opus"}, "P", write=True, add_dirs=["/s"],
                          session="S1")
        self.assertEqual(a[:1], ["claude"])
        self.assertIn("--session-id", a)
        self.assertEqual(a[-2:], ["--", "P"])
        r = fx.build_argv(cfg, {"tool": "claude", "model": "opus"}, "P", write=True, session="S1", resume=True)
        self.assertIn("--resume", r)
        c = fx.build_argv(cfg, {"tool": "codex", "model": "gpt-x"}, "P", write=True, add_dirs=["/s"])
        self.assertEqual(c[:3], ["codex", "exec", "--json"])
        self.assertIn('sandbox_mode="workspace-write"', c)
        self.assertEqual(c[-1], "P")
        cr = fx.build_argv(cfg, {"tool": "codex"}, "P", write=True, session="T9", resume=True)
        self.assertEqual(cr[1:3], ["exec", "resume"])
        self.assertEqual(cr[-2:], ["T9", "P"])
        ro = fx.build_argv(cfg, {"tool": "codex"}, "P", write=False)
        self.assertIn('sandbox_mode="read-only"', ro)
        cu = fx.build_argv(cfg, {"tool": "cursor", "model": "gpt-5"}, "P", write=True, session="C1", resume=True)
        self.assertEqual(cu[0], "cursor-agent")
        self.assertIn("--force", cu)
        self.assertIn("--resume", cu)
        pi = fx.build_argv(cfg, {"tool": "pi", "model": "m", "provider": "openrouter"}, "P", write=False,
                           session="/x.jsonl")
        self.assertEqual(pi[:2], ["pi", "-p"])
        self.assertIn("--provider", pi)
        self.assertIn("--session", pi)

    def test_vendor_overrides_and_custom_cli_are_configurable(self):
        cfg = {"vendors": {"codex": {"bin": "/opt/codex"},
                           "mycli": {"bin": "mycli", "base": ["run"], "model": ["--llm", "{model}"],
                                     "prompt": ["--prompt", "{prompt}"]}}}
        self.assertEqual(fx.build_argv(cfg, {"tool": "codex"}, "P", write=True)[0], "/opt/codex")
        self.assertEqual(fx.build_argv(cfg, {"tool": "mycli", "model": "k2", "args": ["--fast"]}, "P", write=True),
                         ["mycli", "run", "--llm", "k2", "--fast", "--prompt", "P"])

    def test_agent_resolution_precedence(self):
        cfg = {"impl_model": "legacy", "agents": {"impl": {"tool": "codex", "model": "g"}}}
        self.assertEqual(fx.agent_for(cfg, "impl"), {"tool": "codex", "model": "g"})
        t = {"agents": {"impl": {"tool": "cursor", "model": "k"}}}
        self.assertEqual(fx.agent_for(cfg, "impl", t)["tool"], "cursor")
        self.assertEqual(fx.agent_for({"impl_model": "opus"}, "impl"), {"tool": "claude", "model": "opus"})

    def test_parse_stream_claude_codex_cursor_pi(self):
        cl = [json.dumps({"type": "system", "session_id": "s1"}),
              json.dumps({"type": "result", "result": "R", "total_cost_usd": 1.25, "duration_ms": 10})]
        d = fx.parse_stream(cl)
        self.assertEqual((d["session"], d["text"], d["cost_usd"], d["ended"]), ("s1", "R", 1.25, True))
        cx = [json.dumps({"type": "thread.started", "thread_id": "t1"}),
              json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "hi"}}),
              json.dumps({"type": "turn.completed", "usage": {"input_tokens": 10, "output_tokens": 5}})]
        d = fx.parse_stream(cx)
        self.assertEqual((d["session"], d["text"], d["tokens"], d["ended"]), ("t1", "hi", 15, True))
        pi = [json.dumps({"type": "agent_end", "messages": [
            {"role": "assistant", "content": [{"type": "text", "text": "done"}]}]})]
        self.assertEqual(fx.parse_stream(pi)["text"], "done")

    def test_extract_json_salvages_printed_output(self):
        t = 'blah\n```json\n{"verdict": "APPROVE", "head": "abc", "blocking": []}\n```'
        self.assertEqual(fx.extract_json_with(t, "verdict")["verdict"], "APPROVE")
        self.assertEqual(fx.extract_json_with('ok {"state": "ready_for_review", "head": "x"}', "state")["head"], "x")
        self.assertIsNone(fx.extract_json_with("no json", "verdict"))


class Harness(unittest.TestCase):
    """A temp repo plus a factory dir, driven through the real CLI with the fake agent."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        (self.repo / "README").write_text("x\n")
        git(self.repo, "add", "README")
        git(self.repo, "commit", "-q", "-m", "init")
        self.fdir = self.tmp / "factory"
        self.env = dict(os.environ, FACTORY_BIN_CLAUDE=str(FAKE), FACTORY_BIN_CODEX=str(FAKE),
                        FACTORY_POLL="0.2", FACTORY_STAGGER="0", FACTORY_RETRY_SLEEP="0.1",
                        FACTORY_RESUME_SLEEP="0.1", FACTORY_LAUNCH_GRACE="30",
                        GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t.t", GIT_COMMITTER_NAME="t",
                        GIT_COMMITTER_EMAIL="t@t.t")

    def factory(self, tasks, plan, **cfg):
        r = self.cli("init", str(self.fdir), "--repo", str(self.repo))
        self.assertEqual(r.returncode, 0, r.stderr)
        c = json.loads((self.fdir / "factory.json").read_text())
        c.update({"tasks": tasks, "merge": {"mode": "local", "target": "main"}, "max_parallel": 2,
                  "launcher": "background", **cfg})
        (self.fdir / "factory.json").write_text(json.dumps(c))
        self.env["FAKE_PLAN"] = json.dumps(plan)

    def cli(self, *args, timeout=120):
        return subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True, env=self.env,
                              timeout=timeout)



class FactoryRun(Harness):
    """Full offline factory runs: scheduler -> runners -> fake agent sessions -> local merges."""

    def test_dag_runs_in_order_with_review_rounds_salvage_and_mixed_vendors(self):
        tasks = [task("a"), task("b", ["a"]), task("c", ["a"], agents={"impl": {"tool": "codex", "model": "gx"}}),
                 task("d", ["b", "c"])]
        plan = {"b": {"verdicts": ["REQUEST_CHANGES", "APPROVE"]}, "c": {"impl": "print", "review": "print"}}
        self.factory(tasks, plan, agents={"impl": {"tool": "claude", "model": "opus"},
                                          "review": {"tool": "codex", "model": "gpt-review"}})
        self.assertEqual(self.cli("check", str(self.fdir)).returncode, 0)
        r = self.cli("run", str(self.fdir))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        # every task merged into main, in dependency order
        files = git(self.repo, "ls-tree", "--name-only", "main").stdout.split()
        for t in "abcd":
            self.assertIn(f"{t}.txt", files)
        # main is checked out in the user's repo: it must be fast-forwarded, never left stale
        self.assertEqual(git(self.repo, "status", "--porcelain", "--untracked-files=no").stdout, "")
        for t in "abcd":
            self.assertTrue((self.repo / f"{t}.txt").exists())
        d_res = json.loads((self.fdir / "state" / "d" / "result.json").read_text())
        self.assertIn("b.txt", d_res["summary"])  # d branched after b and c merged
        self.assertIn("c.txt", d_res["summary"])
        # codex sessions were resumed by the id the CLI minted
        meta_c = json.loads((self.fdir / "state" / "c" / "meta.json").read_text())
        self.assertTrue(meta_c["sessions"]["impl"]["id"].startswith("fake-thread-"))
        self.assertEqual(meta_c["sessions"]["impl"]["tool"], "codex")
        m = json.loads(self.cli("metrics", str(self.fdir), "--json").stdout)
        self.assertEqual(m["tasks_completed"], 4)
        self.assertEqual(m["first_pass_approval_pct"], 75.0)
        self.assertEqual(m["mean_rounds_to_approve"], 1.25)
        self.assertEqual(m["blocking_defects_caught"], 1)
        self.assertGreaterEqual(m["salvaged_outputs"], 2)  # c printed both its result and its verdict
        self.assertEqual(m["autonomy_rate_pct"], 100.0)
        self.assertGreater(m["tokens"] if "tokens" in m else sum(t["tokens"] for t in m["tasks"]), 0)

    def test_needs_owner_raises_attention_and_hold_stalls_only_dependents(self):
        tasks = [task("a"), task("p", impl_model="x"), task("q", ["p"])]
        self.factory(tasks, {"p": {"impl": "needs_owner"}})
        r = self.cli("run", str(self.fdir))
        self.assertEqual(r.returncode, 10, r.stdout)
        att = json.loads((self.fdir / "state" / "attention.json").read_text())
        self.assertEqual(att["p"]["owner_actions"], ["decide price"])
        self.cli("hold", str(self.fdir), "p")
        r = self.cli("run", str(self.fdir))
        self.assertEqual(r.returncode, 11, r.stdout)  # a finishes; q waits behind held p
        st = self.cli("status", str(self.fdir)).stdout
        self.assertRegex(st, r"a\s+done")
        self.assertRegex(st, r"q\s+pending")

    def test_hidden_holdout_failure_sends_task_back_then_passes(self):
        # holdout passes only once the implementer's second pass exists on the branch
        tasks = [task("h", holdout="grep -q 'pass 2' h.txt")]
        self.factory(tasks, {})
        r = self.cli("run", str(self.fdir))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        m = json.loads(self.cli("metrics", str(self.fdir), "--json").stdout)
        self.assertEqual(m["holdout_failures"], 1)
        self.assertEqual(m["tasks"][0]["rounds"], 2)
        worker = (self.fdir / "prompts" / "worker.md").read_text()
        self.assertNotIn("grep -q", worker)  # the check is never shown to the implementer

    def test_overlapping_tasks_are_serialised(self):
        tasks = [task("x", touches=["src/"]), task("y", touches=["src/a.py"]), task("z", touches=["docs/"])]
        self.factory(tasks, {})
        r = self.cli("run", str(self.fdir))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        h = {t: json.loads((self.fdir / "state" / t / "status.json").read_text())["history"] for t in "xy"}
        x_end, y_start = h["x"][-1]["t"], h["y"][0]["t"]
        self.assertGreaterEqual(y_start, x_end - 0.01)

    def test_account_usage_limit_is_a_wait_not_a_crash(self):
        # Regression for a real run: two parallel workers hit "You've hit your 5-hour limit" together, the old
        # runner counted each as a crash, and both tasks failed after 3 tries. They must wait and finish.
        self.env["FACTORY_LIMIT_SLEEP"] = "0.2"
        self.factory([task("u1"), task("u2")], {"u1": {"limit_once": True}, "u2": {"limit_once": True}})
        r = self.cli("run", str(self.fdir))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        m = json.loads(self.cli("metrics", str(self.fdir), "--json").stdout)
        self.assertEqual(m["tasks_completed"], 2)
        self.assertEqual(m["usage_limit_waits"], 2)
        self.assertEqual(m["crash_retries"], 0)
        self.assertEqual(m["orchestration_failures"], 0)
        self.assertTrue(fx.LIMIT_RE.search("You've hit your 5-hour limit · resets 8:30pm"))

    def test_dirty_target_checkout_blocks_merge_instead_of_corrupting_it(self):
        self.factory([task("w")], {})
        (self.repo / "README").write_text("local edit\n")  # owner has uncommitted work on main
        r = self.cli("run", str(self.fdir))
        self.assertEqual(r.returncode, 10, r.stdout)
        st = json.loads((self.fdir / "state" / "w" / "status.json").read_text())
        self.assertEqual(st["state"], "needs_owner")
        self.assertEqual((self.repo / "README").read_text(), "local edit\n")
        self.assertNotIn("w.txt", git(self.repo, "ls-tree", "--name-only", "main").stdout)

    def test_plan_review_round_records_verdicts(self):
        self.factory([task("a")], {"_plan": {"verdicts": ["REQUEST_CHANGES", "APPROVE"]}})
        r1 = self.cli("review-plan", str(self.fdir))
        self.assertEqual(r1.returncode, 5)
        r2 = self.cli("review-plan", str(self.fdir))
        self.assertEqual(r2.returncode, 0, r2.stderr)
        m = json.loads(self.cli("metrics", str(self.fdir), "--json").stdout)
        self.assertEqual([p["verdict"] for p in m["plan_reviews"]], ["REQUEST_CHANGES", "APPROVE"])

    def test_pr_manual_dependents_wait_for_the_human_merge(self):
        # Regression: `approved` used to unblock dependents, so b branched from main without a's unmerged code.
        self.factory([task("a"), task("b", ["a"])], {}, merge={"mode": "pr-manual", "target": "main"})
        p = subprocess.Popen([sys.executable, str(SCRIPT), "run", str(self.fdir)], stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, text=True, env=self.env)
        try:
            status = self.fdir / "state" / "a" / "status.json"
            deadline = time.time() + 60
            while time.time() < deadline:
                if status.exists() and json.loads(status.read_text()).get("state") == "approved":
                    break
                time.sleep(0.1)
            time.sleep(1)  # several scheduler polls with a approved but unmerged
            self.assertFalse((self.fdir / "state" / "b" / "launched").exists(), "b launched before a merged")
            self.assertIsNone(p.poll(), "the scheduler must wait for the merge, not exit")
            git(self.repo, "merge", "-q", "--no-ff", "-m", "human merges a", "feat/a")  # the human merge
            out, _ = p.communicate(timeout=60)
        finally:
            if p.poll() is None:
                p.kill()
        self.assertEqual(p.returncode, 0, out)
        self.assertIn("WAITING: merge the approved PR(s) of a", out)
        self.assertEqual(json.loads(status.read_text())["state"], "done")
        b_res = json.loads((self.fdir / "state" / "b" / "result.json").read_text())
        self.assertIn("a.txt", b_res["summary"])  # b branched after a reached main
        self.assertEqual(json.loads((self.fdir / "state" / "b" / "status.json").read_text())["state"], "approved")

    def test_terminal_launcher_prefers_iterm_and_can_be_pinned(self):
        cmd = "python3 factory.py task /f t1"
        self.assertIn('tell application "iTerm"', fx.terminal_script("iTerm", cmd))
        self.assertIn(f'write text "{cmd}"', fx.terminal_script("iTerm", cmd))
        self.assertEqual(fx.terminal_script("Terminal", cmd), f'tell application "Terminal" to do script "{cmd}"')
        saved = fx.ITERM_APP
        try:
            fx.ITERM_APP = Path(self.tmp)  # exists
            self.assertEqual(fx.terminal_app({}), "iTerm")
            fx.ITERM_APP = self.tmp / "missing.app"
            self.assertEqual(fx.terminal_app({"terminal_app": "auto"}), "Terminal")
            self.assertEqual(fx.terminal_app({"terminal_app": "iTerm"}), "iTerm")
        finally:
            fx.ITERM_APP = saved
        self.assertTrue(any("terminal_app" in e for e in fx.validate({"tasks": [task("a")], "terminal_app": "xterm"})))

    def test_lock_runs_command_and_returns_its_code(self):
        self.factory([task("a")], {})
        self.assertEqual(self.cli("lock", str(self.fdir), "--", "sh", "-c", "exit 3").returncode, 3)


class FactoryEdgeRuns(Harness):
    """Recovery paths: stale reviews, owner replies, crashes, conflicts, round limits, pr-admin merges."""

    def test_stale_approve_is_not_counted_and_the_task_still_merges(self):
        self.factory([task("s")], {"s": {"stale_once": True}})
        r = self.cli("run", str(self.fdir))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        sd = self.fdir / "state" / "s"
        self.assertTrue((sd / "review-r1.stale.json").exists())
        m = json.loads(self.cli("metrics", str(self.fdir), "--json").stdout)
        self.assertEqual(m["tasks"][0]["rounds"], 1)  # the stale review is not a round
        self.assertEqual(json.loads((sd / "status.json").read_text())["state"], "done")

    def test_owner_reply_resumes_a_needs_owner_task(self):
        self.factory([task("p")], {"p": {"impl": "needs_owner"}})
        self.assertEqual(self.cli("run", str(self.fdir)).returncode, 10)
        (self.fdir / "state" / "p" / "owner_reply.txt").write_text("price is $10")
        self.assertIn("reset to pending", self.cli("retry", str(self.fdir), "p").stdout)
        r = self.cli("run", str(self.fdir))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        m = json.loads(self.cli("metrics", str(self.fdir), "--json").stdout)
        self.assertEqual(m["tasks"][0]["owner_replies"], 1)  # counted once, not once per record
        self.assertTrue(list((self.fdir / "state" / "p").glob("owner_reply.used.*.txt")))

    def test_a_session_that_never_writes_its_result_fails_after_three_crashes(self):
        self.factory([task("c")], {"c": {"impl": "crash"}})
        r = self.cli("run", str(self.fdir), timeout=300)
        self.assertEqual(r.returncode, 10, r.stdout)
        st = json.loads((self.fdir / "state" / "c" / "status.json").read_text())
        self.assertEqual(st["state"], "failed")
        self.assertIn("3x without output", st["reason"])

    def test_merge_conflict_goes_back_to_fix_then_merges(self):
        self.factory([task("x", conflict=True), task("y", conflict=True)],
                     {"x": {"conflict": True}, "y": {"conflict": True}})
        r = self.cli("run", str(self.fdir))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        m = json.loads(self.cli("metrics", str(self.fdir), "--json").stdout)
        self.assertEqual(m["merge_conflicts"], 1)
        files = git(self.repo, "ls-tree", "--name-only", "main").stdout.split()
        self.assertTrue({"x.txt", "y.txt", "shared.txt"} <= set(files))

    def test_no_approve_within_max_rounds_needs_the_owner(self):
        self.factory([task("r", max_review_rounds=1)], {"r": {"verdicts": ["REQUEST_CHANGES"]}})
        self.assertEqual(self.cli("run", str(self.fdir)).returncode, 10)
        st = json.loads((self.fdir / "state" / "r" / "status.json").read_text())
        self.assertEqual((st["state"], st["reason"]), ("needs_owner", "no APPROVE after 1 review rounds"))

    def test_pr_admin_hands_the_merge_to_the_implementer(self):
        self.factory([task("m")], {}, merge={"mode": "pr-admin", "target": "main"})
        r = self.cli("run", str(self.fdir))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        res = json.loads((self.fdir / "state" / "m" / "result.json").read_text())
        self.assertEqual(res["summary"], "merged by the fake")
        out = self.cli("metrics", str(self.fdir)).stdout  # the human-readable report
        self.assertIn("Factory:", out)
        self.assertIn("first-pass approval 100.0%", out)


class MoreRuns(Harness):
    def test_pr_admin_merge_step_can_ask_for_a_re_review(self):
        self.factory([task("m")], {"m": {"merge": "moved"}}, merge={"mode": "pr-admin", "target": "main"})
        self.assertEqual(self.cli("run", str(self.fdir)).returncode, 0)
        m = json.loads(self.cli("metrics", str(self.fdir), "--json").stdout)
        self.assertEqual((m["tasks"][0]["state"], m["tasks"][0]["rounds"]), ("done", 2))  # re-reviewed

    def test_pr_admin_merge_step_can_hand_back_to_the_owner(self):
        self.factory([task("n")], {"n": {"merge": "needs_owner"}}, merge={"mode": "pr-admin", "target": "main"})
        self.assertEqual(self.cli("run", str(self.fdir)).returncode, 10)
        st = json.loads((self.fdir / "state" / "n" / "status.json").read_text())
        self.assertEqual((st["state"], st["owner_actions"]), ("needs_owner", ["fix main"]))

    def test_local_merge_moves_the_ref_when_the_target_is_not_checked_out(self):
        git(self.repo, "checkout", "-q", "-b", "elsewhere")
        self.factory([task("e")], {})
        self.assertEqual(self.cli("run", str(self.fdir)).returncode, 0)
        self.assertIn("e.txt", git(self.repo, "ls-tree", "--name-only", "main").stdout)
        self.assertNotIn("e.txt", git(self.repo, "ls-tree", "--name-only", "elsewhere").stdout)

    def test_plan_review_salvages_a_printed_verdict_and_reports_a_missing_one(self):
        self.factory([task("a")], {"_plan": {"output": "print"}})
        self.assertEqual(self.cli("review-plan", str(self.fdir)).returncode, 0)
        self.env["FAKE_PLAN"] = json.dumps({"_plan": {"output": "nothing"}})
        r = self.cli("review-plan", str(self.fdir))
        self.assertEqual(r.returncode, 1)
        self.assertIn("produced no verdict", r.stderr)
        self.assertIn("Plan review", self.cli("metrics", str(self.fdir)).stdout)

    def test_init_refuses_to_overwrite_and_check_prints_json(self):
        self.factory([task("a"), task("b", ["a"])], {})
        self.assertEqual(self.cli("init", str(self.fdir), "--repo", str(self.repo)).returncode, 1)
        an = json.loads(self.cli("check", str(self.fdir), "--json").stdout)
        self.assertEqual(an["critical_path"], ["a", "b"])


class Integrity(Harness):
    """The implementer is not trusted to grade or merge its own work."""

    def test_a_verdict_forged_by_the_implementer_is_discarded(self):
        self.factory([task("f")], {"f": {"impl": "forge", "verdicts": ["REQUEST_CHANGES", "APPROVE"]}})
        self.assertEqual(self.cli("run", str(self.fdir)).returncode, 0)
        sd = self.fdir / "state" / "f"
        self.assertTrue(list(sd.glob("review-r1.untrusted.*.json")))
        m = json.loads(self.cli("metrics", str(self.fdir), "--json").stdout)
        self.assertEqual((m["tasks"][0]["rounds"], m["blocking_defects_caught"]), (2, 1))  # the real review ran

    def test_an_implementer_cannot_declare_its_own_merge(self):
        self.factory([task("c")], {"c": {"impl": "claim_merged"}})
        self.assertEqual(self.cli("run", str(self.fdir)).returncode, 10)
        st = json.loads((self.fdir / "state" / "c" / "status.json").read_text())
        self.assertEqual(st["state"], "failed")
        self.assertIn("self-declared merges", st["reason"])

    def test_a_merge_claim_is_checked_against_the_target(self):
        self.factory([task("l")], {"l": {"merge": "lie"}}, merge={"mode": "pr-admin", "target": "main"})
        self.assertEqual(self.cli("run", str(self.fdir)).returncode, 10)
        st = json.loads((self.fdir / "state" / "l" / "status.json").read_text())
        self.assertEqual(st["state"], "needs_owner")
        self.assertIn("is not on main", st["reason"])


class ReviewFindings(Harness):
    """Regressions from the independent review of the first /factory commit."""

    def test_terminal_launch_script_compiles_with_hostile_paths(self):
        if sys.platform != "darwin" or not shutil.which("osacompile"):
            self.skipTest("AppleScript compiler is macOS-only")
        self.fdir = self.tmp / "it's a \"factory\" dir"
        self.factory([task("a.b-c_1")], {})
        f = fx.Factory(self.fdir)
        f.cfg.update(launcher="terminal", terminal_app="iTerm")
        scripts = []
        with unittest.mock.patch.object(fx.subprocess, "run", lambda argv, **kw: scripts.append(argv[2])):
            fx.launch(f, "a.b-c_1")
            fx.cmd_supervise(f)
        for app in ("iTerm", "Terminal"):
            scripts.append(fx.terminal_script(app, "echo 'a \\ b' \"c\""))
        for sc in scripts:  # compile only: nothing is opened or run
            r = subprocess.run(["osacompile", "-o", str(self.tmp / "x.scpt"), "-e", sc], capture_output=True,
                               text=True)
            self.assertEqual(r.returncode, 0, r.stderr + sc)

    def test_validate_rejects_unsafe_ids_branches_and_task_merge_modes(self):
        errs = fx.validate({"tasks": [task("../x"), {**task("y"), "branch": "-rf"},
                                      task("z", merge="manual"), task("ok", merge="local")]})
        self.assertTrue(any("task id '../x'" in e for e in errs), errs)
        self.assertTrue(any("invalid branch '-rf'" in e for e in errs), errs)
        self.assertTrue(any("unknown merge 'manual'" in e for e in errs), errs)
        self.assertFalse(any("task ok" in e for e in errs), errs)

    def test_usage_limits_come_from_errors_not_from_prose(self):
        prose = {"text": "Implemented the rate-limit middleware and its tests.", "rc": 0, "is_error": False}
        self.assertFalse(fx.limit_hit(prose))
        self.assertTrue(fx.limit_hit({"text": "You've hit your 5-hour limit", "rc": 1}))
        self.assertTrue(fx.limit_hit({"text": "usage limit reached", "rc": 0, "is_error": True}))

    def test_child_sessions_keep_auth_and_provider_env(self):
        for k in ("CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX",
                  "CLAUDE_CODE_SKIP_BEDROCK_AUTH", "ANTHROPIC_API_KEY"):
            self.assertFalse(fx.is_session_marker(k), k)
        for k in ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_SSE_PORT", "CLAUDE_PID"):
            self.assertTrue(fx.is_session_marker(k), k)

    def test_a_held_task_with_a_live_runner_keeps_its_slot(self):
        self.factory([task("h")], {})
        f = fx.Factory(self.fdir)
        sd = self.fdir / "state" / "h"
        sd.mkdir(parents=True)
        (sd / "status.json").write_text(json.dumps({"state": "implementing", "pid": os.getpid()}))
        (sd / "hold").touch()
        self.assertEqual(fx.task_state(f, "h")[0], "implementing")
        r = self.cli("retry", str(self.fdir), "h")
        self.assertEqual(r.returncode, 1)
        self.assertIn("still running", r.stderr)
        (sd / "status.json").write_text(json.dumps({"state": "implementing", "pid": None}))
        self.assertEqual(fx.task_state(f, "h")[0], "held")

    def test_retry_after_running_out_of_rounds_grants_more(self):
        self.factory([task("r", max_review_rounds=1)], {"r": {"verdicts": ["REQUEST_CHANGES", "APPROVE"]}})
        self.assertEqual(self.cli("run", str(self.fdir)).returncode, 10)
        self.assertIn("granted 2 more", self.cli("retry", str(self.fdir), "r").stdout)
        r = self.cli("run", str(self.fdir))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_a_head_that_never_matches_stops_after_a_short_streak(self):
        self.factory([task("n")], {"n": {"impl": "no_head"}})
        r = self.cli("run", str(self.fdir))
        self.assertEqual(r.returncode, 10, r.stdout)
        sd = self.fdir / "state" / "n"
        st = json.loads((sd / "status.json").read_text())
        self.assertEqual(st["state"], "needs_owner")
        self.assertIn("3 times in a row", st["reason"])
        self.assertFalse(list(sd.glob("review-r*.json")))  # no review was spent on an unknown head
        self.assertEqual(json.loads((sd / "meta.json").read_text())["phase"], "fix")  # retry resumes the fix

    def test_salvage_ignores_json_that_is_not_a_result(self):
        sample = 'Here is the reducer:\n```json\n{"state": "loading", "items": []}\n```'
        self.assertIsNone(fx.extract_json_with(sample, "state"))
        self.assertEqual(fx.extract_json_with(sample + '\n{"state": "ready_for_review", "head": "x"}',
                                              "state")["state"], "ready_for_review")
        self.assertIsNone(fx.extract_json_with('{"verdict": "maybe"}', "verdict"))

    def test_only_one_scheduler_holds_the_lock(self):
        import fcntl
        self.factory([task("a")], {})
        f = fx.Factory(self.fdir)
        with open(f.state / "scheduler.lock", "a") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            r = self.cli("run", str(self.fdir))
        self.assertEqual(r.returncode, 3)
        self.assertIn("another scheduler", r.stderr)

    def test_retrying_an_approved_task_keeps_it_approved(self):
        self.factory([task("a")], {}, merge={"mode": "pr-manual", "target": "main"})
        self.assertEqual(self.cli("run", str(self.fdir)).returncode, 0)
        self.cli("retry", str(self.fdir), "a")
        self.assertEqual(self.cli("task", str(self.fdir), "a").returncode, 0)
        st = json.loads((self.fdir / "state" / "a" / "status.json").read_text())
        self.assertEqual(st["state"], "approved")

    def test_a_pr_merged_after_new_commits_goes_to_the_owner(self):
        self.factory([task("a"), task("b", ["a"])], {}, merge={"mode": "pr-manual", "target": "main"})
        f = fx.Factory(self.fdir)
        bindir = self.tmp / "bin"
        bindir.mkdir()
        (bindir / "gh").write_text("#!/bin/sh\necho '{\"state\": \"MERGED\", \"headRefName\": \"feat/a\", "
                                   "\"headRefOid\": \"cafe\", \"mergeCommit\": {\"oid\": \"m1\"}}'\n")
        (bindir / "gh").chmod(0o755)
        (self.fdir / "state" / "a").mkdir(parents=True)
        states, detail = {"a": "approved", "b": "pending"}, {"a": {"pr": 3, "head": "beef"}, "b": {}}
        with unittest.mock.patch.dict(os.environ, {"PATH": f"{bindir}{os.pathsep}{os.environ['PATH']}"}):
            self.assertEqual(fx.promote_merged(f, states, detail), [])
        self.assertEqual(states["a"], "needs_owner")
        st = json.loads((self.fdir / "state" / "a" / "status.json").read_text())
        self.assertIn("commits landed after the review", st["reason"])
        self.assertIn("`accept a`", st["owner_actions"][0])
        r = self.cli("accept", str(self.fdir), "a")  # the owner's way out, no hand-edited state
        self.assertEqual(r.returncode, 0, r.stderr)
        st = json.loads((self.fdir / "state" / "a" / "status.json").read_text())
        self.assertEqual((st["state"], st["summary"]), ("done", "accepted by the owner"))
        self.assertTrue(fx.unblocks_dependents(fx.task_state(f, "a")[0]))
        self.assertEqual(self.cli("accept", str(self.fdir), "a").returncode, 1)  # done is not acceptable twice

    def test_holdout_setup_installs_what_the_check_needs(self):
        self.factory([task("s", holdout="test -f built.txt", holdout_setup="touch built.txt")], {})
        r = self.cli("run", str(self.fdir))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_a_broken_holdout_goes_to_the_owner_not_the_implementer(self):
        self.factory([task("x", holdout="no-such-command-xyz"), task("y", holdout="true", holdout_setup="false")],
                     {})
        self.assertEqual(self.cli("run", str(self.fdir)).returncode, 10)
        for tid, why in (("x", "not found"), ("y", "holdout_setup failed")):
            st = json.loads((self.fdir / "state" / tid / "status.json").read_text())
            self.assertEqual(st["state"], "needs_owner", tid)
            self.assertIn(why, st["reason"])
        m = json.loads(self.cli("metrics", str(self.fdir), "--json").stdout)
        self.assertEqual(m["holdout_failures"], 0)  # not counted as defects that passed review

    def test_a_timed_out_holdout_kills_its_children(self):
        self.factory([task("t")], {})
        f = fx.Factory(self.fdir)
        tk = fx.Task(f, "t")
        pidfile = self.tmp / "child.pid"
        tk.t.update(holdout=f"sleep 60 & echo $! > {pidfile}; wait", holdout_timeout=1)
        head = git(self.repo, "rev-parse", "main").stdout.strip()
        ok, out, owner = tk.run_holdout(head)
        self.assertEqual((ok, owner), (False, False))
        self.assertIn("timed out", out)
        time.sleep(0.2)
        self.assertFalse(fx.alive(int(pidfile.read_text())))

    def test_an_untracked_clash_in_the_checkout_is_the_owners_not_a_conflict(self):
        self.factory([task("e")], {})
        (self.repo / "e.txt").write_text("mine, untracked\n")  # the merge would overwrite it
        self.assertEqual(self.cli("run", str(self.fdir)).returncode, 10)
        st = json.loads((self.fdir / "state" / "e" / "status.json").read_text())
        self.assertEqual(st["state"], "needs_owner")
        self.assertIn("untracked files", st["reason"])
        m = json.loads(self.cli("metrics", str(self.fdir), "--json").stdout)
        self.assertEqual(m["merge_conflicts"], 0)

    def test_retry_refuses_a_task_that_is_still_launching(self):
        self.factory([task("a")], {})
        sd = self.fdir / "state" / "a"
        sd.mkdir(parents=True)
        (sd / "launched").touch()
        r = self.cli("retry", str(self.fdir), "a")
        self.assertEqual(r.returncode, 1)
        self.assertIn("still starting", r.stderr)

    def test_limit_text_late_in_plain_output_is_found(self):
        self.assertTrue(fx.limit_hit({"text": "x\n" * 800 + "Error: usage limit reached", "rc": 1}))

    def test_holdout_runs_in_its_own_worktree_and_cleans_up(self):
        self.factory([task("h", holdout="test \"$(git rev-parse --abbrev-ref HEAD)\" = HEAD")], {})
        r = self.cli("run", str(self.fdir))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)  # detached at the approved head
        self.assertFalse((self.fdir / "wt" / "_holdout-h").exists())


class TestCommands(Harness):
    """The CLI surface and the pieces a full run does not reach, exercised in-process where possible."""

    def test_cli_check_status_hold_and_scheduler_guards(self):
        self.factory([task("a", agents={"impl": {"tool": "claude", "model": "opus"}}), task("b", ["a"])], {},
                     agents={"impl": {"tool": "claude", "model": "opus"}, "review": {"tool": "claude",
                                                                                   "model": "opus"}})
        out = self.cli("check", str(self.fdir)).stdout
        self.assertIn("critical path (2.0): a -> b", out)
        self.assertIn("override a.impl: claude:opus", out)
        self.assertIn("WARN", out)  # same-model self-review
        self.assertIn("a held", self.cli("hold", str(self.fdir), "a").stdout)
        self.assertRegex(self.cli("status", str(self.fdir)).stdout, r"a\s+held")
        self.assertIn("a unheld", self.cli("unhold", str(self.fdir), "a").stdout)
        (self.fdir / "state" / "scheduler.pid").write_text(str(os.getpid()))
        self.assertEqual(self.cli("run", str(self.fdir)).returncode, 3)
        (self.fdir / "state" / "scheduler.pid").unlink()
        c = json.loads((self.fdir / "factory.json").read_text())
        c["tasks"].append(task("z", ["nope"]))
        (self.fdir / "factory.json").write_text(json.dumps(c))
        self.assertEqual(self.cli("run", str(self.fdir)).returncode, 4)
        bad = self.cli("check", str(self.fdir))
        self.assertEqual(bad.returncode, 1)
        self.assertIn("unknown dep nope", bad.stdout)

    def test_alive_parse_stream_and_project_rules(self):
        self.assertFalse(fx.alive(None))
        self.assertTrue(fx.alive(os.getpid()))
        self.assertFalse(fx.alive("not-a-pid"))
        lines = ["not json", "[1, 2]", json.dumps({"type": "assistant", "message": {
            "content": [{"type": "text", "text": "from the assistant"}]}})]
        self.assertEqual(fx.parse_stream(lines)["text"], "from the assistant")
        self.factory([task("a")], {}, project_rules="rules.md")
        (self.fdir / "rules.md").write_text("be kind")
        self.assertEqual(fx.Factory(self.fdir).project_rules(), "be kind")

    def test_merged_into_target_asks_gh_first(self):
        self.factory([task("a"), task("b", ["a"])], {}, merge={"mode": "pr-manual", "target": "main"})
        f = fx.Factory(self.fdir)
        bindir = self.tmp / "bin"
        bindir.mkdir()
        gh = bindir / "gh"
        gh.write_text("#!/bin/sh\necho \"$FAKE_GH\"\n")
        gh.chmod(0o755)
        env = {"PATH": f"{bindir}{os.pathsep}{os.environ['PATH']}"}
        merged = {"state": "MERGED", "mergeCommit": {"oid": "abc123"}, "headRefName": "feat/a",
                  "headRefOid": "deadbeef"}
        with unittest.mock.patch.dict(os.environ, {**env, "FAKE_GH": json.dumps({**merged, "headRefName": "x"})}):
            self.assertIsNone(fx.merged_into_target(f, "a", {"pr": 7, "head": "deadbeef"}))  # another PR
        with unittest.mock.patch.dict(os.environ, {**env, "FAKE_GH": json.dumps({**merged, "headRefOid": "cafe"})}):
            with self.assertRaises(fx.MergedUnreviewed):  # this PR, merged at an unreviewed head
                fx.merged_into_target(f, "a", {"pr": 7, "head": "deadbeef"})
        with unittest.mock.patch.dict(os.environ, {**env, "FAKE_GH": json.dumps(merged)}):
            self.assertEqual(fx.merged_into_target(f, "a", {"pr": 7, "head": "deadbeef"}), "abc123")
            states, detail = {"a": "approved", "b": "pending"}, {"a": {"pr": 7}, "b": {}}
            (self.fdir / "state" / "a").mkdir(parents=True, exist_ok=True)
            self.assertEqual(fx.promote_merged(f, states, detail), ["a"])
            self.assertEqual(states["a"], "done")
        with unittest.mock.patch.dict(os.environ, {**env, "FAKE_GH": "not json"}):
            self.assertIsNone(fx.merged_into_target(f, "a", {"pr": 7, "head": "deadbeef"}))
        with unittest.mock.patch.dict(os.environ, {**env, "FAKE_GH": '{"state": "OPEN"}'}):
            self.assertIsNone(fx.merged_into_target(f, "a", {"pr": 7, "head": "deadbeef"}))
        self.assertIsNone(fx.merged_into_target(f, "a", {}))  # no PR, no head: nothing to look for

    def test_ask_and_supervise_use_the_configured_agent(self):
        self.factory([task("a")], {}, agents={"supervisor": {"tool": "claude", "model": "sonnet"}})
        f = fx.Factory(self.fdir)
        q = self.tmp / "q.md"
        q.write_text("FACTORY-ROLE: plan-review OUT=%s ROUND=1" % (self.tmp / "ans.json"))
        with unittest.mock.patch.dict(os.environ, {"FACTORY_BIN_CLAUDE": str(FAKE)}):
            self.assertEqual(fx.cmd_ask(f, "red_review", str(q), str(self.repo)), 0)
        with unittest.mock.patch.dict(os.environ, {"FACTORY_BIN_CLAUDE": "/usr/bin/true"}):
            self.assertEqual(fx.cmd_supervise(f), 0)
        f.cfg["launcher"] = "terminal"
        f.cfg["terminal_app"] = "iTerm"
        calls = []
        with unittest.mock.patch.object(fx.subprocess, "run", lambda argv, **kw: calls.append(argv)):
            self.assertEqual(fx.cmd_supervise(f), 0)
            fx.launch(f, "a")
        self.assertEqual(len(calls), 2)
        self.assertTrue(all(c[0] == "osascript" and 'tell application "iTerm"' in c[2] for c in calls))

    def test_lock_waits_for_the_holder(self):
        import fcntl
        self.factory([task("a")], {})
        lock = fx.Factory(self.fdir).lock_path()
        fd = os.open(lock, os.O_RDWR | os.O_CREAT)
        fcntl.flock(fd, fcntl.LOCK_EX)
        p = subprocess.Popen([sys.executable, str(SCRIPT), "lock", str(self.fdir), "--", "true"],
                             stderr=subprocess.PIPE, text=True, env=self.env)
        try:
            first = p.stderr.readline()  # blocks until the child reports that it is waiting: no timing race
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)
        p.communicate(timeout=60)
        self.assertEqual(p.returncode, 0)
        self.assertIn("waiting for", first)


class TestUnits(unittest.TestCase):
    """Validation, vendor and parsing branches that need no factory run."""

    def test_validate_reports_every_kind_of_bad_input(self):
        self.assertEqual(fx.validate({"tasks": []}), ["no tasks"])
        errs = fx.validate({"tasks": [{"id": "a", "branch": "b1"}, {"id": "a", "branch": "b1", "brief": "x"},
                                      {"id": "s", "branch": "b2", "brief": "x", "deps": ["s"]}],
                            "merge": {"mode": "yolo"}})
        for want in ("duplicate task id a", "duplicate branch b1", "task a: missing brief", "s: depends on itself",
                     "unknown merge.mode yolo"):
            self.assertTrue(any(want in e for e in errs), (want, errs))
        with self.assertRaises(ValueError):
            fx.vendor_spec({"vendors": {"mine": {"base": []}}}, "mine")  # a custom vendor needs a bin

    def test_unsandboxed_vendors_need_an_explicit_opt_in_to_write(self):
        base = {"tasks": [task("a")], "agents": {"impl": {"tool": "cursor"}}}
        errs = fx.validate(base)
        self.assertTrue(any("factory.impl: cursor writes without a sandbox" in e for e in errs), errs)
        self.assertEqual(fx.validate({**base, "allow_unsandboxed": ["cursor"]}), [])
        per_task = {"tasks": [task("a", agents={"supervisor": {"tool": "pi"}})]}
        self.assertTrue(any("a.supervisor: pi" in e for e in fx.validate(per_task)))
        # reviewers write their verdict file, so they need the opt-in too; red_review is the read-only role
        rev = fx.validate({"tasks": [task("a")], "agents": {"review": {"tool": "cursor"},
                                                            "plan_review": {"tool": "pi"}}})
        self.assertTrue(any("factory.review: cursor" in e for e in rev), rev)
        self.assertTrue(any("factory.plan_review: pi" in e for e in rev), rev)
        self.assertEqual(fx.validate({"tasks": [task("a")], "agents": {"red_review": {"tool": "cursor"}}}), [])
        # and enforced where the argv is built, whatever the caller
        with self.assertRaises(fx.UnsandboxedWrite):
            fx.build_argv({}, {"tool": "pi"}, "p", write=True)
        self.assertIn("--force", fx.build_argv({"allow_unsandboxed": ["cursor"]}, {"tool": "cursor"}, "p", write=True))
        fx.build_argv({}, {"tool": "cursor"}, "p", write=False)  # read-only needs no opt-in

    def test_legacy_review_model_and_pi_argv_and_agent_end_text(self):
        self.assertEqual(fx.agent_for({}, "review", {"review_model": "haiku"})["model"], "haiku")
        argv = fx.build_argv({}, {"tool": "pi", "model": "m"}, "hi", write=False, add_dirs=["/x"], session="s1")
        self.assertNotIn("--add-dir", argv)  # pi has no add-dir flag
        ev = {"type": "agent_end", "messages": [{"role": "user", "content": "q"},
                                                {"role": "assistant", "content": [{"type": "text", "text": "a"}]}]}
        self.assertEqual(fx.parse_stream([json.dumps(ev)])["text"], "a")

    def test_missing_factory_and_unknown_task_exit_cleanly(self):
        tmp = Path(tempfile.mkdtemp())
        with self.assertRaises(SystemExit):
            fx.Factory(tmp)
        (tmp / "factory.json").write_text(json.dumps({"repo": str(tmp), "tasks": [task("a")],
                                                      "project_rules": str(tmp / "abs.md")}))
        (tmp / "abs.md").write_text("absolute rules")
        f = fx.Factory(tmp)
        self.assertEqual(f.project_rules(), "absolute rules")
        with self.assertRaises(SystemExit):
            fx.Task(f, "nope")

    def test_usage_limit_wait_reads_the_reset_time(self):
        tmp = Path(tempfile.mkdtemp())
        (tmp / "factory.json").write_text(json.dumps({"repo": str(tmp), "tasks": [task("a")]}))
        t = fx.Task(fx.Factory(tmp), "a")
        hour = time.localtime().tm_hour
        past = (hour - 1) % 24
        with unittest.mock.patch.dict(os.environ, {"FACTORY_LIMIT_SLEEP": "0"}):
            for text in (f"hit your limit · resets {past % 12 or 12}{'am' if past < 12 else 'pm'}",
                         f"hit your limit · resets {(hour + 1) % 12 or 12}:30{'am' if (hour + 1) % 24 < 12 else 'pm'}",
                         "usage limit reached"):
                t.sleep_until_reset(text)
        self.assertEqual(t.meta["usage_limit_waits"], 3)
        self.assertTrue((tmp / "state" / "usage_limit.json").exists())

    def test_main_dispatches_ask_and_supervise(self):
        tmp = Path(tempfile.mkdtemp())
        (tmp / "factory.json").write_text(json.dumps({"repo": str(tmp), "tasks": [task("a")]}))
        q = tmp / "q.md"
        q.write_text("FACTORY-ROLE: plan-review OUT=%s ROUND=1" % (tmp / "ans.json"))
        with unittest.mock.patch.dict(os.environ, {"FACTORY_BIN_CLAUDE": "/usr/bin/true"}), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(fx.main(["ask", str(tmp), "review", str(q), "--cwd", str(tmp)]), 0)
            self.assertEqual(fx.main(["supervise", str(tmp)]), 0)


class TestLegacyMetrics(unittest.TestCase):
    def test_metrics_read_a_pre_factory_state_dir(self):
        root = Path(tempfile.mkdtemp())
        (root / "tasks.json").write_text(json.dumps({"tasks": [task("t1"), task("t2")]}))
        for tid, verdicts, state in (("t1", ["APPROVE"], "done"), ("t2", ["REQUEST_CHANGES"], "failed")):
            sd = root / "state" / tid
            sd.mkdir(parents=True)
            (sd / "status.json").write_text(json.dumps({"state": state}))
            for i, v in enumerate(verdicts, 1):
                (sd / f"review-r{i}.json").write_text(json.dumps({"verdict": v, "blocking": [1] * (v != "APPROVE")}))
            (sd / "impl.log").write_text(json.dumps({"type": "result", "total_cost_usd": 2.0, "duration_ms": 3.6e6})
                                         + "\n")
        m = fx.compute_metrics(root)
        self.assertEqual((m["tasks_completed"], m["tasks_failed"]), (1, 1))
        self.assertEqual(m["first_pass_approval_pct"], 50.0)
        self.assertEqual(m["cost_usd"], 4.0)
        self.assertEqual(m["blocking_defects_caught"], 1)


if __name__ == "__main__":
    unittest.main()
