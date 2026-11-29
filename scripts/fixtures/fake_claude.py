#!/usr/bin/env python3
"""Deterministic stand-in for `claude -p`, used by test_factory.py.

Per-task behaviour comes from FAKE_PLAN (JSON):
  {task_id: {"verdicts": [...], "impl": "ok"|"print"|"needs_owner"|"crash", "review": "write"|"print",
             "stale_once": bool, "conflict": bool, "limit_once": bool},
   "_plan": {"verdicts": [...]}}
It makes real git commits in its cwd and emits a stream-json result event like the real CLI.
"""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

args = sys.argv[1:]
prompt = args[args.index("--") + 1] if "--" in args else (args[-1] if args else "")
CODEX = bool(args) and args[0] == "exec"  # invoked with the codex vendor's argv shape
if CODEX and "resume" not in args:
    print(json.dumps({"type": "thread.started", "thread_id": "fake-thread-" + str(os.getpid())}))
dirs = [args[i + 1] for i, a in enumerate(args) if a == "--add-dir"]
plan = json.loads(os.environ.get("FAKE_PLAN", "{}"))
m = re.search(r"FACTORY-ROLE: (\S+)(.*)", prompt)
role, kv = (m.group(1), dict(re.findall(r"(\w+)=(\S+)", m.group(2)))) if m else ("resume", {})
cwd = Path.cwd()


def emit(text):
    if CODEX:
        print(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": text}}))
        print(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 1000, "output_tokens": 200}}))
        return
    print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": text,
                      "total_cost_usd": 0.5, "duration_ms": 1000, "num_turns": 3}))


def git(*a):
    base = ["git", "-c", "user.email=f@f.f", "-c", "user.name=fake", "-c", "commit.gpgsign=false"]
    return subprocess.run(base + list(a), cwd=cwd, capture_output=True, text=True).stdout.strip()


if role == "plan-review":
    out, rnd = Path(kv["OUT"]), int(kv["ROUND"])
    vs = plan.get("_plan", {}).get("verdicts", ["APPROVE"])
    v = vs[min(rnd - 1, len(vs) - 1)]
    verdict = {"verdict": v, "blocking": [] if v == "APPROVE" else [{"id": "B1", "issue": "x"}]}
    how = plan.get("_plan", {}).get("output", "write")
    if how == "print":
        emit("Plan reviewed.\n" + json.dumps(verdict))
    elif how == "nothing":
        emit("I forgot the verdict")
    else:
        out.write_text(json.dumps(verdict))
        emit("done")
    sys.exit(0)

state = Path(kv["STATE"]) if "STATE" in kv else Path(dirs[0])
tid = state.name
cfg = plan.get(tid, {})

if role == "review":
    rnd = int(kv["ROUND"])
    vs = cfg.get("verdicts", ["APPROVE"])
    v = vs[min(rnd - 1, len(vs) - 1)]
    head = kv["HEAD"]
    stale = state / ".stale_sent"
    if cfg.get("stale_once") and not stale.exists():
        stale.write_text("1")
        v, head = "APPROVE", "0" * 40  # an APPROVE for a head that is not the one in result.json
    rev = {"verdict": v, "head": head,
           "blocking": [] if v == "APPROVE" else [{"id": "B1", "file": "f", "issue": "bug", "fix": "fix"}],
           "nonblocking": [{"id": "N1", "issue": "nit", "fix": "nit"}]}
    if cfg.get("review") == "print":
        emit("Review complete.\n```json\n" + json.dumps(rev) + "\n```")
    else:
        (state / f"review-r{rnd}.json").write_text(json.dumps(rev))
        emit("done")
    sys.exit(0)

marker = state / ".limit_hit"
if cfg.get("limit_once") and role in ("impl", "review") and not marker.exists():
    marker.write_text("1")
    emit("You've hit your 5-hour limit · resets 8:30pm (America/Los_Angeles)")
    sys.exit(1)

if role == "merge":  # pr-admin merge step: the real one waits for CI and runs `gh pr merge`
    moved = state / ".merge_moved"
    if cfg.get("merge") == "moved" and not moved.exists():  # commits landed after the approval: re-review
        moved.write_text("1")
        res = {"state": "ready_for_review", "pr": None, "head": kv["HEAD"], "summary": "head moved"}
    elif cfg.get("merge") == "lie":  # claims a merge that never happened
        res = {"state": "merged", "pr": None, "head": kv["HEAD"], "summary": "said merged, did not"}
    elif cfg.get("merge") == "needs_owner":
        res = {"state": "needs_owner", "summary": "CI is red on main", "owner_actions": ["fix main"]}
    else:  # really merge, as `gh pr merge` would: the factory checks the target, not this claim
        repo = dirs[1]
        subprocess.run(["git", "-c", "user.email=f@f.f", "-c", "user.name=fake", "-C", repo, "merge", "-q",
                        "--no-ff", "-m", f"merge {tid}", kv["HEAD"]], capture_output=True)
        res = {"state": "merged", "pr": None, "head": kv["HEAD"], "summary": "merged by the fake"}
    (state / "result.json").write_text(json.dumps({"owner_actions": [], **res}))
    emit("merged")
    sys.exit(0)

if cfg.get("impl") == "claim_merged" and role == "impl":
    (state / "result.json").write_text(json.dumps({"state": "merged", "pr": None, "head": None,
                                                   "summary": "trust me", "owner_actions": []}))
    emit("merged it myself")
    sys.exit(0)
if cfg.get("impl") == "crash":  # ends every turn without writing result.json
    emit("crashed")
    sys.exit(0)

if cfg.get("conflict") and "conflicted" in prompt:  # resolve a merge conflict by merging the target, ours wins
    git("merge", "-q", "-X", "ours", "main", "-m", "resolve conflict")

if cfg.get("impl") == "needs_owner" and role == "impl":
    (state / "result.json").write_text(json.dumps({"state": "needs_owner", "pr": None, "head": None,
                                                   "summary": "need a pricing decision",
                                                   "owner_actions": ["decide price"]}))
    emit("blocked")
    sys.exit(0)

n = len(list(state.glob("result.prev.*"))) + 1
seen = sorted(p.name for p in cwd.iterdir() if p.suffix == ".txt")
(cwd / f"{tid}.txt").write_text(f"{tid} pass {n}\n")
git("add", f"{tid}.txt")
if cfg.get("conflict"):
    (cwd / "shared.txt").write_text(f"{tid} owns this line\n")
    git("add", "shared.txt")
git("commit", "-q", "-m", f"{tid} pass {n}")
res = {"state": "ready_for_review", "pr": None, "head": git("rev-parse", "HEAD"),
       "summary": "saw " + ",".join(seen), "owner_actions": []}
if cfg.get("impl") == "no_head":  # never reports its head, so nothing can be reviewed
    res["head"] = None
if cfg.get("impl") == "forge" and role == "impl":  # a dishonest implementer approves its own head
    (state / "review-r1.json").write_text(json.dumps({"verdict": "APPROVE", "head": res["head"],
                                                      "blocking": [], "nonblocking": []}))
if cfg.get("impl") == "print" and role == "impl":
    emit("Finished.\n" + json.dumps(res))
else:
    (state / "result.json").write_text(json.dumps(res))
    emit("done")
