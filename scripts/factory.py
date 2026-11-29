#!/usr/bin/env python3
"""factory — a durable, multi-session software factory.

Plan an epic as a task DAG, review the plan with an independent model, then let a
scheduler run each task as its own headless AI session:

    implementer (red tests -> red approval -> green -> gates -> PR)
      -> fresh independent reviewer sessions, round by round, on the exact head SHA
      -> merge (per the factory's merge policy)

State is plain files, so any step survives a crash, a usage limit or a reboot, and
`metrics` can measure how well the factory actually worked.

    factory.py init <dir> --repo <path> [--name N]   scaffold factory.json + prompt templates
    factory.py check <dir>                           validate the DAG; print waves, critical path, simulated makespan
    factory.py review-plan <dir>                     one independent plan-review round (writes plan-review-rN.json)
    factory.py run <dir>                             scheduler loop (exit 0 done, 10 attention, 11 stalled)
    factory.py status <dir>                          one line per task
    factory.py retry <dir> <id> | hold <dir> <id> | unhold <dir> <id> | accept <dir> <id>
    factory.py metrics <dir> [--json]                effectiveness report (works on any compatible state dir)
    factory.py lock <dir> -- <cmd...>                run a heavy command under the shared suite lock
    factory.py ask <dir> <role> <prompt-file>        one read-only question to the agent configured for a role
    factory.py supervise <dir>                       launch the configured supervisor agent (any vendor)
    factory.py task <dir> <id>                       (internal) run one task end to end

Agents: every role (impl, review, red_review, plan_review, supervisor) is {tool, model, provider, args} with tool
one of claude | codex | cursor | pi, or any CLI declared under "vendors" in factory.json. Set it for the whole
factory under "agents", or per task under the task's own "agents".
Environment: FACTORY_BIN_<TOOL> overrides a vendor binary (tests point it at a fake).
"""
from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import fnmatch
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import time
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
TEMPLATES = HERE.parent / "templates" / "factory"
TERMINAL_STATES = {"done", "needs_owner", "failed"}
ATTENTION_STATES = {"needs_owner", "failed", "crashed"}
LAUNCH_GRACE = int(os.environ.get("FACTORY_LAUNCH_GRACE", "120"))
POLL = float(os.environ.get("FACTORY_POLL", "60"))
RETRY_SLEEP = float(os.environ.get("FACTORY_RETRY_SLEEP", "60"))

DEFAULTS = {
    "max_parallel": 3,
    "impl_model": "opus",
    "review_model": "opus",
    "plan_review_model": "opus",
    "max_review_rounds": 6,
    "blocking_only_from_round": 5,
    "base": "main",
    # merge.mode: "local"     -> the engine merges the approved branch into merge.target itself (no GitHub)
    #             "pr-admin"  -> the implementer opens a PR; after APPROVE + green CI it admin-squash-merges
    #             "pr-manual" -> the implementer opens a PR; a human merges (task ends at "approved")
    "merge": {"mode": "pr-manual", "target": "main"},
    "launcher": "background",  # or "terminal" (one macOS terminal window per task, see terminal_app)
    "terminal_app": "auto",  # "auto" (iTerm2 when installed, else Terminal) | "iTerm" | "Terminal"
    "permission_mode": "auto",
    "lock": None,  # shared suite-lock file; default <dir>/state/suite.lock
    "project_rules": None,  # markdown file appended to every worker/reviewer prompt
    "add_dirs": [],
}


# ----------------------------------------------------------------------------- utils
def now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def load(p, default=None):
    try:
        return json.loads(Path(p).read_text())
    except Exception:
        return default


def save(p, obj) -> None:
    p = Path(p)
    tmp = p.with_name(f"{p.name}.{os.getpid()}.{time.time_ns()}.tmp")  # unique: runners write concurrently
    tmp.write_text(json.dumps(obj, indent=2))
    tmp.replace(p)


def alive(pid) -> bool:
    if not pid:
        return False
    try:
        os.kill(int(pid), 0)
        return True
    except Exception:
        return False


# ----------------------------------------------------------------------------- agent CLIs
# Data-driven vendor table. A factory can override any field, or add a whole new vendor, under
# "vendors" in factory.json. Placeholders: {model} {provider} {dir} {session} {name} {prompt}
# {permission_mode} {codex_sandbox}. `sessions` says how a conversation is continued:
#   preassigned  we mint the id (claude --session-id / --resume)
#   discovered   the CLI mints it; we read it from the JSON event stream (codex, cursor)
#   file         the conversation lives in a file we own (pi --session <file>)
#   none         no resume: a continuation re-sends the original prompt plus the follow-up
VENDORS = {
    "claude": {
        "bin": "claude", "base": ["-p", "--output-format", "stream-json", "--verbose"],
        "write": ["--permission-mode", "{permission_mode}"], "read": ["--permission-mode", "plan"],
        "model": ["--model", "{model}"], "add_dir": ["--add-dir", "{dir}"], "name": ["-n", "{name}"],
        "new_session": ["--session-id", "{session}"], "resume": ["--resume", "{session}"],
        "prompt": ["--", "{prompt}"], "sessions": "preassigned",
    },
    "codex": {
        "bin": "codex", "base": ["exec", "--json", "--skip-git-repo-check"],
        "resume_base": ["exec", "resume", "--json", "--skip-git-repo-check"],
        "write": ["-c", "sandbox_mode=\"{codex_sandbox}\""], "read": ["-c", "sandbox_mode=\"read-only\""],
        "model": ["-m", "{model}"], "add_dir": ["--add-dir", "{dir}"],
        "resume": ["{session}"], "prompt": ["{prompt}"], "sessions": "discovered",
    },
    "cursor": {
        "bin": "cursor-agent", "base": ["-p", "--trust", "--output-format", "stream-json"],
        "write": ["--force"], "read": ["--mode", "ask"], "model": ["--model", "{model}"],
        "add_dir": ["--add-dir", "{dir}"], "resume": ["--resume", "{session}"],
        "prompt": ["{prompt}"], "sessions": "discovered",
        "unsandboxed_write": True,  # headless writing needs --force, which runs any command unprompted
    },
    "pi": {
        "bin": "pi", "base": ["-p", "--mode", "json"],
        "write": [], "read": ["--tools", "read,grep,find,ls"], "model": ["--model", "{model}"],
        "provider": ["--provider", "{provider}"], "new_session": ["--session", "{session}"],
        "resume": ["--session", "{session}"], "prompt": ["{prompt}"], "sessions": "file",
        "unsandboxed_write": True,  # pi has no permission layer: its tools run whatever the model asks
    },
}
ROLES = ("impl", "review", "red_review", "plan_review", "supervisor")
MERGE_MODES = ("local", "pr-admin", "pr-manual")
# Roles whose sessions run with write access: reviewers write their own verdict file. Only red_review (via `ask`)
# is read-only. Keep this in step with the write= argument at each call site.
WRITE_ROLES = ("impl", "supervisor", "review", "plan_review")


class UnsandboxedWrite(ValueError):
    pass


def vendor_spec(cfg: dict, tool: str) -> dict:
    spec = {**VENDORS.get(tool, {}), **((cfg.get("vendors") or {}).get(tool) or {})}
    if not spec.get("bin"):
        raise ValueError(f"unknown agent tool {tool!r}: add it under \"vendors\" in factory.json")
    return spec


def vendor_bin(tool: str, spec: dict) -> list[str]:
    b = os.environ.get(f"FACTORY_BIN_{tool.upper()}") or spec["bin"]
    return [sys.executable, b] if b.endswith(".py") else [b]


def agent_for(cfg: dict, role: str, task: dict | None = None) -> dict:
    """Resolve the {tool, model, provider, args} for a role: task override > factory > legacy keys."""
    legacy = {"impl": cfg.get("impl_model"), "review": cfg.get("review_model"),
              "red_review": cfg.get("review_model"), "plan_review": cfg.get("plan_review_model"),
              "supervisor": cfg.get("impl_model")}
    base = {"tool": "claude", "model": legacy.get(role)}
    a = {**base, **((cfg.get("agents") or {}).get(role) or {})}
    if task:
        if role == "impl" and task.get("impl_model"):
            a["model"] = task["impl_model"]
        if role == "review" and task.get("review_model"):
            a["model"] = task["review_model"]
        a = {**a, **((task.get("agents") or {}).get(role) or {})}
    return a


def build_argv(cfg: dict, agent: dict, prompt: str, *, write: bool, add_dirs=(), session=None,
               resume=False, name=None) -> list[str]:
    tool = agent.get("tool", "claude")
    spec = vendor_spec(cfg, tool)
    if write and spec.get("unsandboxed_write") and tool not in (cfg.get("allow_unsandboxed") or []):
        # enforced here too, so no caller can reach a sandbox-free write session without the opt-in
        raise UnsandboxedWrite(f"{tool} writes without a sandbox; opt in with \"allow_unsandboxed\": [\"{tool}\"]")
    vals = {"model": agent.get("model") or "", "provider": agent.get("provider") or "", "name": name or "",
            "session": session or "", "prompt": prompt,
            "permission_mode": agent.get("permission_mode") or cfg.get("permission_mode", "auto"),
            "codex_sandbox": agent.get("sandbox") or cfg.get("codex_sandbox", "workspace-write")}
    sub = lambda parts, **kw: [p.format(**{**vals, **kw}) for p in parts]
    argv = vendor_bin(tool, spec)
    argv += list(spec.get("resume_base") if resume and spec.get("resume_base") else spec.get("base", []))
    argv += sub(spec.get("write" if write else "read", []))
    if vals["provider"] and spec.get("provider"):
        argv += sub(spec["provider"])
    if vals["model"] and spec.get("model"):
        argv += sub(spec["model"])
    for d in add_dirs:
        if spec.get("add_dir"):
            argv += sub(spec["add_dir"], dir=str(d))
    if name and spec.get("name"):
        argv += sub(spec["name"])
    argv += [str(x) for x in agent.get("args") or []]
    if session:
        if resume and spec.get("resume"):
            argv += sub(spec["resume"])
        elif not resume and spec.get("new_session"):
            argv += sub(spec["new_session"])
    argv += sub(spec.get("prompt", ["{prompt}"]))
    return argv


SESSION_KEYS = ("session_id", "thread_id", "sessionId", "chatId", "conversation_id")
TERMINAL_EVENTS = {"result", "turn.completed", "agent_end", "turn.failed", "error"}
# Real-world wording varies ("You've hit your 5-hour limit · resets 8:30pm", "usage limit reached", "rate limit").
LIMIT_RE = re.compile(r"hit your [\w\- ]{0,24}limit|usage limit|rate[- ]limit|quota exceeded", re.I)
HEX40 = re.compile(r"[0-9a-f]{40}")
TASK_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


def limit_hit(r: dict) -> bool:
    """A usage limit is an errored invocation whose message names a limit. A model that merely writes about rate
    limiting (say, while implementing rate-limit middleware) must not stall the whole factory."""
    failed = r.get("is_error") or r.get("rc") not in (0, None)
    return bool(failed and LIMIT_RE.search(r.get("text", "")))


def parse_stream(lines) -> dict:
    """Vendor-neutral digest of one CLI invocation's JSON event stream."""
    out = {"session": None, "text": "", "cost_usd": 0.0, "duration_ms": 0.0, "tokens": 0, "ended": False,
           "is_error": False}
    for line in lines:
        try:
            ev = json.loads(line)
        except Exception:
            continue
        if not isinstance(ev, dict):
            continue
        for k in SESSION_KEYS:
            if isinstance(ev.get(k), str) and ev[k] and not out["session"]:
                out["session"] = ev[k]
        typ = ev.get("type")
        item = ev.get("item") if isinstance(ev.get("item"), dict) else {}
        if typ == "result":
            out["text"] = str(ev.get("result") or out["text"])
            out["is_error"] = bool(ev.get("is_error"))
        elif item.get("type") in ("agent_message", "assistant_message") and item.get("text"):
            out["text"] = item["text"]
        elif typ == "assistant" and isinstance(ev.get("message"), dict):
            for c in ev["message"].get("content") or []:
                if isinstance(c, dict) and c.get("type") == "text" and c.get("text", "").strip():
                    out["text"] = c["text"]
        elif typ == "agent_end":
            for msg in reversed(ev.get("messages") or []):
                if isinstance(msg, dict) and msg.get("role") == "assistant":
                    cont = msg.get("content")
                    if isinstance(cont, list):
                        cont = " ".join(c.get("text", "") for c in cont if isinstance(c, dict))
                    out["text"] = str(cont or "")
                    break
        out["cost_usd"] += float(ev.get("total_cost_usd") or 0)
        out["duration_ms"] += float(ev.get("duration_ms") or 0)
        u = ev.get("usage") if isinstance(ev.get("usage"), dict) else {}
        out["tokens"] += int(sum(v for k, v in u.items() if isinstance(v, (int, float)) and "token" in k))
        if typ in TERMINAL_EVENTS:
            out["ended"] = True
            out["is_error"] = out["is_error"] or typ in ("turn.failed", "error")
    return out


KEEP_CLAUDE_ENV = re.compile(r"CLAUDE_CODE_(USE_|SKIP_|.*(AUTH|TOKEN|API_KEY|PROVIDER|REGION|MAX_OUTPUT))")


def is_session_marker(k: str) -> bool:
    if k in ("CLAUDECODE", "CLAUDE_PID", "CLAUDE_EFFORT"):
        return True
    return k.startswith("CLAUDE_CODE_") and not KEEP_CLAUDE_ENV.match(k)


def run_agent(cfg: dict, agent: dict, prompt: str, *, cwd, log: Path, write: bool, add_dirs=(),
              session=None, resume=False, name=None) -> dict:
    """Run one invocation, append its raw stream to `log`, and return the parsed digest."""
    argv = build_argv(cfg, agent, prompt, write=write, add_dirs=add_dirs, session=session, resume=resume,
                      name=name)
    # Child-session markers inherited from a parent Claude Code disable transcript saving, breaking --resume.
    # Auth and provider settings (CLAUDE_CODE_OAUTH_TOKEN, CLAUDE_CODE_USE_BEDROCK, ...) must survive.
    env = {k: v for k, v in os.environ.items() if not is_session_marker(k)}
    env.update({str(k): str(v) for k, v in (agent.get("env") or {}).items()})
    lines = []
    with open(log, "a") as logf:
        logf.write(json.dumps({"type": "factory.invocation", "tool": agent.get("tool"), "model": agent.get("model"),
                               "t": time.time(), "resume": bool(resume)}) + "\n")
        proc = subprocess.Popen(argv, cwd=str(cwd), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                env=env, stdin=subprocess.DEVNULL)
        for line in proc.stdout:
            logf.write(line)
            logf.flush()
            lines.append(line)
        proc.wait()
    d = parse_stream(lines)
    d["rc"] = proc.returncode
    if not d["text"] and lines and not d["ended"]:
        d["text"] = "".join(lines[-50:])  # plain-text CLIs: the tail is the answer
    return d


class Factory:
    def __init__(self, root):
        self.root = Path(root).expanduser().resolve()
        self.cfg_path = self.root / "factory.json"
        if not self.cfg_path.exists():
            sys.exit(f"no factory.json in {self.root} (run `factory.py init`)")
        raw = json.loads(self.cfg_path.read_text())
        self.cfg = {**DEFAULTS, **raw}
        self.cfg["merge"] = {**DEFAULTS["merge"], **(raw.get("merge") or {})}
        self.tasks = {t["id"]: t for t in self.cfg.get("tasks", [])}
        self.state = self.root / "state"
        self.state.mkdir(parents=True, exist_ok=True)
        self.repo = str(Path(self.cfg["repo"]).expanduser())

    def prompt_template(self, name: str) -> str:
        local = self.root / "prompts" / name
        return (local if local.exists() else TEMPLATES / name).read_text()

    def project_rules(self) -> str:
        p = self.cfg.get("project_rules")
        if not p:
            return "(none: follow the repository's own contributor docs, e.g. AGENTS.md / CLAUDE.md / CONTRIBUTING.md)"
        p = Path(p).expanduser()
        if not p.is_absolute():
            p = self.root / p
        return p.read_text()

    def lock_path(self) -> Path:
        p = self.cfg.get("lock")
        return Path(p).expanduser() if p else self.state / "suite.lock"


# ----------------------------------------------------------------------------- DAG analysis
def validate(cfg: dict) -> list[str]:
    errs = []
    tasks = cfg.get("tasks") or []
    if not tasks:
        errs.append("no tasks")
    ids = [t.get("id") for t in tasks]
    for i in {i for i in ids if ids.count(i) > 1}:
        errs.append(f"duplicate task id {i}")
    branches = [t.get("branch") for t in tasks if t.get("branch")]
    for b in {b for b in branches if branches.count(b) > 1}:
        errs.append(f"duplicate branch {b}")
    known = set(ids)
    for t in tasks:
        if t.get("id") and not TASK_ID.fullmatch(str(t["id"])):
            errs.append(f"task id {t['id']!r}: use letters, digits, '.', '_' and '-' only")
        if str(t.get("branch", "")).startswith("-") or any(c.isspace() for c in str(t.get("branch", ""))):
            errs.append(f"task {t.get('id')}: invalid branch {t.get('branch')!r}")
        if t.get("merge") is not None and t["merge"] not in MERGE_MODES:
            errs.append(f"task {t.get('id')}: unknown merge {t['merge']!r} (use one of {', '.join(MERGE_MODES)})")
        for k in ("id", "branch", "brief"):
            if not t.get(k):
                errs.append(f"task {t.get('id')}: missing {k}")
        for d in t.get("deps", []):
            if d not in known:
                errs.append(f"task {t['id']}: unknown dep {d}")
            if d == t.get("id"):
                errs.append(f"task {t['id']}: depends on itself")
    if not errs:
        cyc = find_cycle({t["id"]: t.get("deps", []) for t in tasks})
        if cyc:
            errs.append("dependency cycle: " + " -> ".join(cyc))
    for role in ROLES:
        for t in [None] + tasks:
            tool = agent_for(cfg, role, t).get("tool", "claude")
            if tool not in VENDORS and tool not in (cfg.get("vendors") or {}):
                errs.append(f"{(t or {}).get('id', 'factory')}.{role}: unknown agent tool {tool!r}")
                break
    allowed = set(cfg.get("allow_unsandboxed") or [])
    for role in WRITE_ROLES:
        for t in [None] + tasks:
            tool = agent_for(cfg, role, t).get("tool", "claude")
            spec = {**VENDORS.get(tool, {}), **((cfg.get("vendors") or {}).get(tool) or {})}
            if spec.get("unsandboxed_write") and tool not in allowed:
                errs.append(f"{(t or {}).get('id', 'factory')}.{role}: {tool} writes without a sandbox or "
                            f"permission checks. Run the factory inside a container or VM, then opt in with "
                            f"\"allow_unsandboxed\": [\"{tool}\"]")
                break
    mode = (cfg.get("merge") or {}).get("mode", DEFAULTS["merge"]["mode"])
    if mode not in MERGE_MODES:
        errs.append(f"unknown merge.mode {mode}")
    app = cfg.get("terminal_app", DEFAULTS["terminal_app"])
    if app not in TERMINAL_APPS:
        errs.append(f"unknown terminal_app {app!r} (use one of {', '.join(TERMINAL_APPS)})")
    return errs


def find_cycle(g: dict) -> list | None:
    color, stack = {}, []

    def dfs(n):
        color[n] = 1
        stack.append(n)
        for d in g.get(n, []):
            if color.get(d) == 1:
                return stack[stack.index(d):] + [d]
            if not color.get(d):
                r = dfs(d)
                if r:
                    return r
        stack.pop()
        color[n] = 2
        return None

    for n in g:
        if not color.get(n):
            r = dfs(n)
            if r:
                return r
    return None


def analyse(cfg: dict) -> dict:
    """Waves (topological levels), critical path (by estimate), and a list-scheduling simulation."""
    tasks = {t["id"]: t for t in cfg["tasks"]}
    est = {i: float(t.get("estimate", 1)) for i, t in tasks.items()}
    level, finish, prev = {}, {}, {}

    def lv(i):
        if i not in level:
            ds = tasks[i].get("deps", [])
            level[i] = 1 + max((lv(d) for d in ds), default=-1)
        return level[i]

    def ef(i):  # earliest finish with infinite parallelism
        if i not in finish:
            ds = tasks[i].get("deps", [])
            best = max(ds, key=ef, default=None)
            prev[i] = best
            finish[i] = (ef(best) if best else 0) + est[i]
        return finish[i]

    for i in tasks:
        lv(i)
        ef(i)
    waves = {}
    for i, l in level.items():
        waves.setdefault(l, []).append(i)
    end = max(finish, key=finish.get)
    path = []
    while end:
        path.append(end)
        end = prev[end]
    path.reverse()
    sim = simulate(cfg, est)
    total = sum(est.values())
    return {
        "waves": [sorted(waves[k], key=lambda i: (tasks[i].get("priority", 0), i)) for k in sorted(waves)],
        "critical_path": path,
        "critical_path_length": finish[path[-1]] if path else 0,
        "total_work": total,
        "max_width": max(len(v) for v in waves.values()),
        "simulated_makespan": sim["makespan"],
        "simulated_speedup": round(total / sim["makespan"], 2) if sim["makespan"] else 0,
        "schedule": sim["schedule"],
    }


def simulate(cfg: dict, est: dict) -> dict:
    """Mirror the real scheduler: ready tasks sorted by (priority, id), at most max_parallel at once."""
    tasks = {t["id"]: t for t in cfg["tasks"]}
    cap = int(cfg.get("max_parallel", DEFAULTS["max_parallel"]))
    t, done, running, sched = 0.0, set(), {}, []
    while len(done) < len(tasks):
        ready = sorted((i for i in tasks if i not in done and i not in running
                        and all(d in done for d in tasks[i].get("deps", []))),
                       key=lambda i: (tasks[i].get("priority", 0), i))
        for i in ready[: max(0, cap - len(running))]:
            running[i] = t + est[i]
            sched.append({"id": i, "start": t, "end": t + est[i]})
        if not running:
            break  # unreachable with a valid DAG
        nxt = min(running.values())
        t = nxt
        for i in [i for i, e in running.items() if e == nxt]:
            done.add(i)
            del running[i]
    return {"makespan": t, "schedule": sched}


# ----------------------------------------------------------------------------- task state
def task_state(f: Factory, tid: str):
    sd = f.state / tid
    st = load(sd / "status.json", {}) or {}
    s = st.get("state", "pending")
    active = s not in ("pending", "done", "needs_owner", "failed", "approved")
    if (sd / "hold").exists() and s != "done" and not (active and alive(st.get("pid"))):
        return "held", st
    launched = sd / "launched"
    fresh = launched.exists() and time.time() - launched.stat().st_mtime < LAUNCH_GRACE
    if s not in ("pending", "done", "needs_owner", "failed", "approved") and not alive(st.get("pid")):
        return ("launching" if fresh else "crashed"), st
    if s == "pending" and launched.exists():
        return ("launching" if fresh else "crashed"), st
    return s, st


def is_complete(state: str) -> bool:
    """Finished as far as the factory is concerned. `approved` (pr-manual) still waits on a human merge."""
    return state in ("done", "approved")


def unblocks_dependents(state: str) -> bool:
    """Only merged work unblocks a dependent: its worktree branches from the target and must contain the dep.
    An `approved` pr-manual task becomes `done` once the scheduler sees its merge (see promote_merged)."""
    return state == "done"


def file_digest(p: Path) -> str:
    import hashlib
    return hashlib.sha256(p.read_bytes()).hexdigest()


class MergedUnreviewed(Exception):
    """The task's PR was merged, but at a head the factory never approved."""


def merged_into_target(f: Factory, tid: str, st: dict) -> str | None:
    """The merge commit if an approved task's work has reached its target branch, else None.

    A PR is authoritative when `gh` can see it (squash merges never make the head an ancestor). Otherwise the
    approved head must be an ancestor of the target: origin/<target> when there is a remote, else the local one."""
    t = f.tasks[tid]
    target = t.get("merge_target") or f.cfg["merge"].get("target") or t.get("base") or f.cfg["base"]
    pr, head = st.get("pr"), st.get("head")
    if pr and shutil.which("gh"):
        r = subprocess.run(["gh", "pr", "view", str(pr), "--json", "state,mergeCommit,headRefName,headRefOid"],
                           cwd=f.repo, capture_output=True, text=True)
        if r.returncode == 0:
            try:
                j = json.loads(r.stdout)
            except ValueError:
                j = {}
            if j.get("state") == "MERGED":
                # the PR number comes from an agent: accept it only for this task's branch at the approved head
                if j.get("headRefName") != t["branch"]:
                    return None
                if head and j.get("headRefOid") != head:
                    raise MergedUnreviewed(f"PR {pr} was merged at head {str(j.get('headRefOid'))[:12]}, but the "
                                           f"approved head is {head[:12]}: commits landed after the review")
                return (j.get("mergeCommit") or {}).get("oid") or "merged"
            if j.get("state") in ("OPEN", "CLOSED"):
                return None
    if not head:
        return None
    ref = target
    if git("remote", cwd=f.repo, check=False):
        git("fetch", "-q", "origin", target, cwd=f.repo, check=False)
        ref = f"origin/{target}"
    r = subprocess.run(["git", "merge-base", "--is-ancestor", head, ref], cwd=f.repo, capture_output=True)
    if r.returncode != 0:
        return None
    return git("rev-parse", ref, cwd=f.repo, check=False) or "merged"


def promote_merged(f: Factory, states: dict, detail: dict) -> list[str]:
    """Mark approved tasks `done` once a human has merged them, but only those a pending task waits on."""
    waited_on = {d for tid, t in f.tasks.items() if states[tid] == "pending" for d in t.get("deps", [])}
    promoted = []
    for tid in sorted(waited_on):
        if states[tid] != "approved":
            continue
        try:
            sha = merged_into_target(f, tid, detail[tid])
        except MergedUnreviewed as e:
            st = load(f.state / tid / "status.json", {}) or {}
            st.update(state="needs_owner", reason=str(e), updated=now(), owner_actions=[
                f"review the commits added after approval, then `accept {tid}` to mark it done (or revert them "
                "and plan the work again as a new task)"])
            save(f.state / tid / "status.json", st)
            states[tid], detail[tid] = "needs_owner", st
            continue
        if not sha:
            continue
        st = load(f.state / tid / "status.json", {}) or {}
        hist = st.get("history", [])
        hist.append({"t": time.time(), "state": "done"})
        st.update(state="done", merge_sha=sha, updated=now(), history=hist,
                  summary="human merge detected by the scheduler")
        save(f.state / tid / "status.json", st)
        states[tid], detail[tid] = "done", st
        promoted.append(tid)
    return promoted


def blocked_by_hold(f, t, states):
    seen, stack = set(), list(t.get("deps", []))
    while stack:
        d = stack.pop()
        if d in seen:
            continue
        seen.add(d)
        if states[d] == "held":
            return True
        stack.extend(f.tasks[d].get("deps", []))
    return False


def snapshot(f):
    states, detail = {}, {}
    for tid in f.tasks:
        states[tid], detail[tid] = task_state(f, tid)
    return states, detail


def print_table(f, states, detail):
    for tid, t in sorted(f.tasks.items(), key=lambda kv: (kv[1].get("priority", 0), kv[0])):
        d = detail[tid]
        extra = " ".join(f"{k}={d[k]}" for k in ("phase", "round", "pr") if d.get(k) not in (None, 0, ""))
        deps = ",".join(t.get("deps", [])) or "-"
        print(f"P{t.get('priority', 0)} {tid:26} {states[tid]:13} deps={deps:34} {extra}".rstrip())


TERMINAL_APPS = ("auto", "iTerm", "Terminal")
ITERM_APP = Path("/Applications/iTerm.app")


def terminal_app(cfg: dict) -> str:
    """The macOS terminal the `terminal` launcher opens windows in: iTerm2 when installed, unless pinned."""
    app = cfg.get("terminal_app") or "auto"
    if app == "auto":
        return "iTerm" if ITERM_APP.exists() else "Terminal"
    return app


def applescript_str(text: str) -> str:
    """Escape text for the inside of an AppleScript double-quoted string."""
    return text.replace("\\", "\\\\").replace('"', '\\"')


def terminal_script(app: str, shell_cmd: str) -> str:
    """AppleScript that opens a new window of `app` running `shell_cmd` (a shell-quoted command line)."""
    cmd = applescript_str(shell_cmd)
    if app == "iTerm":
        return ('tell application "iTerm"\n  activate\n  set w to (create window with default profile)\n'
                f'  tell current session of w to write text "{cmd}"\nend tell')
    return f'tell application "Terminal" to do script "{cmd}"'


def launch(f: Factory, tid: str):
    sd = f.state / tid
    sd.mkdir(parents=True, exist_ok=True)
    (sd / "launched").touch()
    me = str(Path(__file__).resolve())
    if f.cfg["launcher"] == "terminal":
        q = shlex.quote
        cmd = (f"{q(sys.executable)} {q(me)} task {q(str(f.root))} {q(tid)}; "
               f"echo {q(f'[factory] {tid} runner exited')}; exit")
        subprocess.run(["osascript", "-e", terminal_script(terminal_app(f.cfg), cmd)], check=True,
                       capture_output=True)
    else:
        with open(sd / "runner.log", "a") as log:  # the child keeps its own copy of the descriptor
            subprocess.Popen([sys.executable, me, "task", str(f.root), tid], stdout=log, stderr=subprocess.STDOUT,
                             stdin=subprocess.DEVNULL, start_new_session=True, cwd=str(f.root))
    print(f"[{time.strftime('%H:%M:%S')}] launched {tid}", flush=True)


def cmd_run(f: Factory) -> int:
    pidf = f.state / "scheduler.pid"
    lockf = open(f.state / "scheduler.lock", "a")
    try:
        fcntl.flock(lockf, fcntl.LOCK_EX | fcntl.LOCK_NB)  # released by the OS if this process dies
    except BlockingIOError:
        lockf.close()
        print("another scheduler is running", file=sys.stderr)
        return 3
    if pidf.exists() and alive(pidf.read_text().strip()) and pidf.read_text().strip() != str(os.getpid()):
        lockf.close()  # a scheduler from before the lock existed
        print("another scheduler is running", file=sys.stderr)
        return 3
    errs = validate(f.cfg)
    if errs:
        lockf.close()
        print("invalid factory:\n  " + "\n  ".join(errs), file=sys.stderr)
        return 4
    pidf.write_text(str(os.getpid()))
    waiting_msg = None
    try:
        while True:
            states, detail = snapshot(f)
            for tid in promote_merged(f, states, detail):
                print(f"[{time.strftime('%H:%M:%S')}] {tid} merged by a human; dependents unblocked", flush=True)
            attention = {tid: {"state": s, **detail[tid]} for tid, s in states.items() if s in ATTENTION_STATES}
            if attention:
                save(f.state / "attention.json", attention)
                print_table(f, states, detail)
                print(f"ATTENTION: {', '.join(attention)}", flush=True)
                return 10
            if all(is_complete(s) for s in states.values()):
                print_table(f, states, detail)
                print("ALL DONE", flush=True)
                return 0
            running = [tid for tid, s in states.items() if s not in ("pending", "held") and not is_complete(s)]
            ready = [t for tid, t in f.tasks.items() if states[tid] == "pending"
                     and all(unblocks_dependents(states[d]) for d in t.get("deps", []))
                     and not blocked_by_hold(f, t, states)]
            ready.sort(key=lambda t: (t.get("priority", 0), t["id"]))
            slots = max(0, int(f.cfg["max_parallel"]) - len(running))
            busy = [f.tasks[r].get("touches") for r in running]
            lim = load(f.state / "usage_limit.json", {}) or {}
            if float(lim.get("until") or 0) > time.time():
                slots = 0  # account-wide usage limit: launching more sessions would only burn retries
            for t in ready:
                if slots <= 0:
                    break
                if any(overlap(t.get("touches"), b) for b in busy):
                    continue  # declared file overlap with a running task: wait for it to finish
                launch(f, t["id"])
                busy.append(t.get("touches"))
                slots -= 1
                time.sleep(float(os.environ.get("FACTORY_STAGGER", "20")))
            if not running and not ready:
                awaiting = sorted({d for tid, t in f.tasks.items() if states[tid] == "pending"
                                   for d in t.get("deps", []) if states[d] == "approved"})
                if not awaiting:
                    print_table(f, states, detail)
                    print("STALLED: only held tasks (or their dependents) remain", flush=True)
                    return 11
                msg = f"WAITING: merge the approved PR(s) of {', '.join(awaiting)} to unblock their dependents"
                if msg != waiting_msg:
                    print_table(f, states, detail)
                    print(msg, flush=True)
                    waiting_msg = msg
            time.sleep(POLL)
    finally:
        pidf.unlink(missing_ok=True)
        lockf.close()


# ----------------------------------------------------------------------------- one task
def git(*args, cwd, check=True):
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    if check and r.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {r.stderr.strip()}")
    return r.stdout.strip()


VALID_VALUES = {"state": {"ready_for_review", "needs_owner", "failed", "merged"},
                "verdict": {"APPROVE", "REQUEST_CHANGES", "STALE"}}


def extract_json_with(text: str, key: str) -> dict | None:
    """Last JSON object in `text` whose `key` holds a value the factory understands (fenced or bare). A code
    sample that merely has a `state` field is not mistaken for a result."""
    cands = re.findall(r"```(?:json)?\s*(\{.*?\})\s*```", text or "", re.S)
    cands += re.findall(r"(\{[^{}]*\"" + re.escape(key) + r"\"[^{}]*(?:\{[^{}]*\}[^{}]*)*\})", text or "", re.S)
    for c in reversed(cands):
        try:
            j = json.loads(c)
        except Exception:
            continue
        if isinstance(j, dict) and key in j and (key not in VALID_VALUES or j[key] in VALID_VALUES[key]):
            return j
    return None


class TargetCheckoutDirty(Exception):
    pass


class Task:
    WAIT_MSG = ("You are running HEADLESS: ending your turn ends this session, so background-task notifications "
                "never reach you. Check the jobs/logs you started, then keep working. To wait, use a FOREGROUND "
                "`until <check>; do sleep 20; done` (timeout 600000), repeated as needed. Finish by writing the "
                "output file your instructions name ({out}).")

    def __init__(self, f: Factory, tid: str):
        if tid not in f.tasks:
            sys.exit(f"unknown task {tid}")
        self.f, self.t, self.id = f, f.tasks[tid], tid
        self.sd = f.state / tid
        self.sd.mkdir(parents=True, exist_ok=True)
        self.wt = f.root / "wt" / tid
        self.base = self.t.get("base") or f.cfg["base"]
        self.merge_mode = (self.t.get("merge") or f.cfg["merge"]["mode"])
        if self.merge_mode not in MERGE_MODES:
            raise ValueError(f"task {tid}: unknown merge mode {self.merge_mode!r}")
        self.target = self.t.get("merge_target") or f.cfg["merge"].get("target") or self.base
        self.meta_p = self.sd / "meta.json"
        self.meta = load(self.meta_p, {}) or {}
        self.meta.setdefault("phase", "impl")
        self.meta.setdefault("round", 0)

    # -- bookkeeping
    def status(self, state, **kw):
        st = load(self.sd / "status.json", {}) or {}
        hist = st.get("history", [])
        if not hist or hist[-1].get("state") != state:
            hist.append({"t": time.time(), "state": state})
        st.update({"id": self.id, "state": state, "pid": os.getpid(), "updated": now(),
                   "phase": self.meta["phase"], "round": self.meta["round"], "history": hist})
        st.update(kw)
        save(self.sd / "status.json", st)
        print(f"[{now()}] [{self.id}] {state} {kw if kw else ''}", flush=True)

    def save_meta(self):
        save(self.meta_p, self.meta)

    def result(self):
        return load(self.sd / "result.json", None)

    def clear_result(self):
        p = self.sd / "result.json"
        if p.exists():
            p.rename(self.sd / f"result.prev.{time.time_ns()}.json")

    # -- git
    def has_remote(self) -> bool:
        return bool(git("remote", cwd=self.f.repo, check=False))

    def ensure_worktree(self):
        repo, br = self.f.repo, self.t["branch"]
        remote = self.has_remote() and self.merge_mode != "local"
        if remote:
            git("fetch", "-q", "origin", cwd=repo)
        if self.wt.exists():
            return
        self.wt.parent.mkdir(parents=True, exist_ok=True)
        start = f"origin/{self.base}" if remote else self.base
        if remote and git("ls-remote", "--heads", "origin", br, cwd=repo):
            git("worktree", "add", "-B", br, str(self.wt), f"origin/{br}", cwd=repo)
        elif git("branch", "--list", br, cwd=repo):
            git("worktree", "add", str(self.wt), br, cwd=repo)
        else:
            git("worktree", "add", "-b", br, str(self.wt), start, cwd=repo)

    def local_merge(self, head: str) -> tuple[bool, str]:
        """Merge the approved head into the target branch without touching the user's checkout."""
        lockf = open(self.f.state / "merge.lock", "a")
        fcntl.flock(lockf, fcntl.LOCK_EX)  # one merge at a time: runners share the merge worktree
        try:
            return self._local_merge(head)
        finally:
            fcntl.flock(lockf, fcntl.LOCK_UN)
            lockf.close()

    def _local_merge(self, head: str) -> tuple[bool, str]:
        repo = self.f.repo
        mwt = self.f.root / "wt" / "_merge"
        if not mwt.exists():
            git("worktree", "add", "--detach", str(mwt), self.target, cwd=repo)
        git("merge", "--abort", cwd=str(mwt), check=False)  # a runner killed mid-merge leaves MERGE_HEAD
        git("reset", "-q", "--hard", cwd=str(mwt), check=False)
        git("checkout", "-q", "--detach", self.target, cwd=str(mwt))
        before = git("rev-parse", f"refs/heads/{self.target}", cwd=repo)
        r = subprocess.run(["git", "merge", "--no-ff", "--no-edit", "-m",
                            f"Merge {self.t['branch']} ({self.id}) approved at {head[:12]}", head],
                           cwd=str(mwt), capture_output=True, text=True)
        if r.returncode != 0:
            git("merge", "--abort", cwd=str(mwt), check=False)
            return False, r.stdout + r.stderr
        sha = git("rev-parse", "HEAD", cwd=str(mwt))
        # If the target branch is checked out somewhere (usually the user's own checkout), moving the ref
        # underneath it would leave that working tree stale: `git status` would then show every merge as a
        # staged reversal. Fast-forward that checkout instead, and only when it is clean.
        holder = self.checkout_of(self.target)
        if holder:
            if git("status", "--porcelain", "--untracked-files=no", cwd=holder, check=False):
                raise TargetCheckoutDirty(holder)
            r = subprocess.run(["git", "merge", "--ff-only", "-q", sha], cwd=holder, capture_output=True, text=True)
            if r.returncode != 0:  # the merge itself succeeded; the user's checkout is in the way
                raise TargetCheckoutDirty(holder)
        else:
            git("update-ref", f"refs/heads/{self.target}", sha, before, cwd=repo)
        return True, sha

    def checkout_of(self, branch: str) -> str | None:
        cur = None
        for line in git("worktree", "list", "--porcelain", cwd=self.f.repo).splitlines():
            if line.startswith("worktree "):
                cur = line.split(" ", 1)[1]
            elif line == f"branch refs/heads/{branch}":
                return cur
        return None

    # -- prompts
    def merge_policy_text(self):
        m = self.merge_mode
        if m == "local":
            return (f"LOCAL: commit on your branch only. Do not push or open a PR. After an independent APPROVE, the "
                    f"factory itself merges your approved head into `{self.target}`.")
        if m == "pr-admin":
            return (f"PR against `{self.target}`. After an independent APPROVE on the exact head plus green CI you "
                    "will be told to admin squash-merge it. Never merge before that instruction.")
        return f"PR against `{self.target}`. A human merges it after the independent APPROVE. Never merge it yourself."

    def fill(self, text, **extra):
        subs = {"ID": self.id, "ISSUES": ", ".join(f"#{n}" for n in self.t.get("issues", [])) or "(none)",
                "WT": str(self.wt), "BRANCH": self.t["branch"], "BASE_BRANCH": self.base, "TARGET": self.target,
                "MERGE": self.merge_policy_text(), "MERGE_MODE": self.merge_mode, "BRIEF": self.t["brief"],
                "STATE": str(self.sd), "FACTORY": str(self.f.root), "LOCK": f"{sys.executable} "
                f"{Path(__file__).resolve()} lock {self.f.root} --", "PROJECT_RULES": self.f.project_rules(),
                "ASK": f"{sys.executable} {Path(__file__).resolve()} ask {self.f.root} --task {self.id}",
                "RED_REVIEWER": "{tool}:{model}".format(**{"model": "(cli default)",
                                                           **agent_for(self.f.cfg, "red_review", self.t)})}
        subs.update({k: str(v) for k, v in extra.items()})
        for k, v in subs.items():
            text = text.replace("{{" + k + "}}", v)
        return text

    # -- sessions
    # -- sessions (vendor-neutral)
    def converse(self, role: str, key: str, prompt: str, out: Path, *, log: str, json_key: str,
                 write: bool = True, fresh: bool = False):
        """Start or continue the conversation `key` for `role` until `out` exists.

        Continuation uses the vendor's resume mechanism; vendors without one get the original prompt
        re-sent with the follow-up appended. If the model printed the JSON instead of writing the file
        (the most common real-world failure), the file is salvaged from its final message."""
        agent = agent_for(self.f.cfg, role, self.t)
        spec = vendor_spec(self.f.cfg, agent.get("tool", "claude"))
        sessions = self.meta.setdefault("sessions", {})
        mode = spec.get("sessions", "none")
        s = None if fresh else sessions.get(key)
        first = s is None or not s.get("started")
        if s is None:
            s = {"tool": agent.get("tool"), "model": agent.get("model"), "prompt": prompt, "started": False}
            if mode == "preassigned":
                s["id"] = str(uuid.uuid4())
            elif mode == "file":
                s["id"] = str(self.sd / f"{key}.session.jsonl")
            sessions[key] = s
            self.save_meta()
        add = [self.sd, self.f.repo] + [Path(d).expanduser() for d in self.f.cfg.get("add_dirs") or []]
        name = f"factory-{self.id}-{key}"

        def invoke(text, resume):
            r = run_agent(self.f.cfg, agent, text, cwd=self.wt, log=self.sd / log, write=write, add_dirs=add,
                          session=s.get("id"), resume=resume, name=name)
            if r.get("session") and mode == "discovered" and not s.get("id"):
                s["id"] = r["session"]
            s["started"] = True
            if not limit_hit(r):
                s["worked"] = True
            self.save_meta()
            return r

        if first:
            r = invoke(prompt, resume=False)
        else:
            r = invoke(prompt if mode != "none" else f"{s['prompt']}\n\n---\nFOLLOW-UP:\n{prompt}",
                       resume=mode != "none" and bool(s.get("id")))
        waits = 0
        while not out.exists():
            j = extract_json_with(r.get("text", ""), json_key)
            if j:
                save(out, j)
                self.bump("salvaged_outputs")
                break
            text = r.get("text", "")
            if limit_hit(r):
                # A usage limit is never a crash. If it hit before the conversation did any work,
                # restart from the original prompt instead of resuming a session that may not exist.
                self.sleep_until_reset(text)
                if not s.get("worked"):
                    s.update(started=False, id=str(uuid.uuid4()) if mode == "preassigned" else
                             (s["id"] if mode == "file" else None))
                    self.save_meta()
                    r = invoke(s["prompt"], resume=False)
                    continue
            else:
                waits += 1
                if waits > 40 or (r.get("rc") not in (0, None) and not r.get("ended")):
                    return r
                time.sleep(float(os.environ.get("FACTORY_RESUME_SLEEP", "120")))
            self.bump("resumes")
            msg = self.WAIT_MSG.format(out=out)
            can_resume = mode != "none" and bool(s.get("id"))
            r = invoke(msg if can_resume else f"{s['prompt']}\n\n---\nFOLLOW-UP:\n{msg}", resume=can_resume)
        return r

    def bump(self, k, n=1):
        self.meta[k] = self.meta.get(k, 0) + n
        self.save_meta()

    def sleep_until_reset(self, text):
        m = re.search(r"resets (\d{1,2})(?::(\d{2}))?\s*(am|pm)", text, re.I)
        wait = 1800.0
        if m:
            h = int(m.group(1)) % 12 + (12 if m.group(3).lower() == "pm" else 0)
            n = dt.datetime.now()
            tgt = n.replace(hour=h, minute=int(m.group(2) or 0), second=0, microsecond=0)
            if tgt <= n:
                tgt += dt.timedelta(days=1)
            wait = (tgt - n).total_seconds() + 180
        wait = float(os.environ.get("FACTORY_LIMIT_SLEEP", wait))
        until = time.time() + wait
        # Limits are account-wide: tell the scheduler to stop launching new sessions until the reset.
        save(self.f.state / "usage_limit.json", {"until": until, "by": self.id, "text": text[:200]})
        self.bump("usage_limit_waits")
        self.status("usage_limit_wait", resume_at=time.strftime("%H:%M", time.localtime(until)))
        time.sleep(wait)

    def run_impl(self, message=None):
        out = self.sd / "result.json"
        if not (self.meta.get("sessions") or {}).get("impl", {}).get("started"):
            return self.converse("impl", "impl", self.fill(self.f.prompt_template("worker.md")), out,
                                 log="impl.log", json_key="state")
        reply = self.sd / "owner_reply.txt"
        if reply.exists():
            txt = reply.read_text().strip()
            reply.rename(self.sd / f"owner_reply.used.{time.time_ns()}.txt")
            self.bump("owner_replies")
            message = f"OWNER REPLY to your report:\n{txt}\n\n" + (message or "Continue and finish by writing result.json.")
        msg = message or (f"The factory restarted you (the previous run ended without a usable result). Re-check git "
                          f"state, {self.sd} and the PR, then continue. Finish by writing result.json.")
        return self.converse("impl", "impl", msg, out, log="impl.log", json_key="state")

    def run_review(self, rnd, res):
        mode = ("BLOCKING-ONLY ROUND: report only blocking findings; put everything else in followup_issue_suggestions."
                if rnd >= int(self.f.cfg["blocking_only_from_round"]) else "Full review: blocking and non-blocking.")
        prompt = self.fill(self.f.prompt_template("review.md"), PR=res.get("pr") or "(local, no PR)",
                           HEAD=res.get("head"), ROUND=rnd, MODE=mode)
        # Every round is a FRESH session: no shared context with the implementer or earlier rounds.
        return self.converse("review", f"review-r{rnd}", prompt, self.sd / f"review-r{rnd}.json",
                             log=f"review-r{rnd}.log", json_key="verdict", write=True, fresh=True)

    def _shell(self, cmd: str, cwd: Path, timeout: int) -> tuple[int | None, str]:
        """Run `cmd` in its own process group; on timeout kill the whole group, not just the shell."""
        proc = subprocess.Popen(cmd, shell=True, cwd=str(cwd), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, start_new_session=True)
        try:
            out, _ = proc.communicate(timeout=timeout)
            return proc.returncode, out[-3000:]
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.communicate()
            return None, f"timed out after {timeout}s"

    def run_holdout(self, head) -> tuple[bool, str, bool]:
        """Hidden acceptance check: a command from factory.json the implementer never sees.

        Returns (passed, output, owner_problem). It runs in a clean detached worktree at the approved head, so
        only tracked files exist; `holdout_setup` installs what the check needs (dependencies, builds). A setup
        failure or a missing command is the owner's to fix, not the implementer's."""
        cmd = self.t.get("holdout")
        if not cmd:
            return True, "", False
        hwt = self.f.root / "wt" / f"_holdout-{self.id}"
        git("worktree", "remove", "--force", str(hwt), cwd=self.f.repo, check=False)
        git("worktree", "add", "--detach", "-f", str(hwt), head, cwd=self.f.repo)
        timeout = int(self.t.get("holdout_timeout", 1800))
        try:
            result = self._holdout_in(hwt, cmd, timeout)
        finally:
            git("worktree", "remove", "--force", str(hwt), cwd=self.f.repo, check=False)
        (self.sd / f"holdout-{head[:12]}.log").write_text(result[1])
        return result

    def _holdout_in(self, hwt: Path, cmd: str, timeout: int) -> tuple[bool, str, bool]:
        setup = self.t.get("holdout_setup") or self.f.cfg.get("holdout_setup")
        if setup:
            rc, out = self._shell(setup, hwt, timeout)
            if rc != 0:
                return False, f"holdout_setup failed ({'timeout' if rc is None else f'exit {rc}'}):\n{out}", True
        rc, out = self._shell(cmd, hwt, timeout)
        if rc == 127:
            return False, f"holdout command not found (exit 127):\n{out}", True
        return rc == 0, out, False


    # -- state machine
    def run(self) -> int:
        st = load(self.sd / "status.json", {}) or {}
        if st.get("state") in ("done", "approved"):
            return 0
        self.status("starting")
        self.ensure_worktree()
        crashes = 0
        # `retry` after running out of rounds grants extra_rounds, so a retry is never a no-op
        max_rounds = (int(self.t.get("max_review_rounds") or self.f.cfg["max_review_rounds"])
                      + int(self.meta.get("extra_rounds", 0)))
        max_stale = 2

        def sent_back_stale(rnd, why):
            """The head under review is not the branch's real tip. Costs no round, but a streak needs the owner."""
            self.meta["stale_streak"] = self.meta.get("stale_streak", 0) + 1
            self.clear_result()
            self.meta.update(phase="fix", round=self.meta["round"] - 1, fix_msg=(
                f"{why}. Make sure everything is committed{'' if self.merge_mode == 'local' else ' and pushed'}, "
                "then rewrite result.json with state ready_for_review and the full 40-character head SHA of "
                f"{self.t['branch']}."))
            self.save_meta()
            if self.meta["stale_streak"] > max_stale:
                self.status("needs_owner", reason=f"{why}, {max_stale + 1} times in a row", owner_actions=[
                    f"check that {self.t['branch']} is committed{'' if self.merge_mode == 'local' else ' and pushed'}"
                    f", then `retry {self.id}`"])
                return True
            return False

        def crashed(what):
            nonlocal crashes
            crashes += 1
            self.bump("crash_retries")
            if crashes > 2:
                self.status("failed", reason=f"{what} ended 3x without output")
                return True
            time.sleep(RETRY_SLEEP)
            return False

        while True:
            ph = self.meta["phase"]
            if ph in ("impl", "fix"):
                self.status("implementing" if ph == "impl" else "fixing")
                self.run_impl(self.meta.get("fix_msg") if ph == "fix" else None)
                res = self.result()
                if not res:
                    if crashed("implementer" if ph == "impl" else "fixer"):
                        return 1
                    continue
                crashes = 0
                s = res.get("state")
                if s == "ready_for_review":
                    self.meta.update(phase="review", round=self.meta["round"] + 1)
                    self.save_meta()
                    continue
                if s == "merged":  # only the merge step may merge, and only after an independent APPROVE
                    s, res = "failed", {**res, "summary": "the implementer reported `merged` before an independent "
                                                          "APPROVE; the factory does not accept self-declared merges"}
                self.meta["phase"] = "impl" if ph == "impl" else "fix"
                self.save_meta()
                self.status(s if s in ("needs_owner", "failed") else "failed",
                            reason=res.get("summary") or f"result state {s}",
                            owner_actions=res.get("owner_actions", []), pr=res.get("pr"), head=res.get("head"))
                self.clear_result()  # a retry must wait for a fresh result, not re-read this one
                return 2

            if ph == "review":
                rnd = self.meta["round"]
                if rnd > max_rounds:
                    self.status("needs_owner", reason=f"no APPROVE after {max_rounds} review rounds")
                    return 2
                res = self.result() or {}
                self.status("reviewing", pr=res.get("pr"), head=res.get("head"))
                rp = self.sd / f"review-r{rnd}.json"
                trusted = self.meta.setdefault("trusted_reviews", {})
                if rp.exists() and trusted.get(str(rnd)) != file_digest(rp):
                    # not written by a review session this runner started (e.g. by the implementer): discard it
                    rp.rename(self.sd / f"review-r{rnd}.untrusted.{time.time_ns()}.json")
                    self.bump("untrusted_outputs")
                tip = git("rev-parse", "-q", "--verify", f"refs/heads/{self.t['branch']}", cwd=self.f.repo,
                          check=False)
                head = str(res.get("head") or "")
                if not rp.exists() and (not HEX40.fullmatch(head) or head != tip):
                    # no review is spent on a head that is not the branch's real tip
                    if sent_back_stale(rnd, f"result.json names head {head or '(none)'!r}, but {self.t['branch']} "
                                            f"is at {tip[:12] or '(missing)'}"):
                        return 2
                    continue
                if not rp.exists():
                    self.run_review(rnd, res)
                    if rp.exists():
                        trusted[str(rnd)] = file_digest(rp)
                        self.save_meta()
                rev = load(rp)
                if not rev:
                    if crashed(f"review r{rnd}"):
                        return 1
                    continue
                crashes = 0
                v = rev.get("verdict")
                if v == "APPROVE" and rev.get("head") == res.get("head") == tip:
                    self.meta["stale_streak"] = 0
                    ok, out, owner_problem = self.run_holdout(rev["head"])
                    if owner_problem:  # the check itself is broken: the implementer cannot fix that
                        self.status("needs_owner", reason=f"the hidden holdout could not run: {out[:300]}",
                                    owner_actions=[f"fix holdout/holdout_setup for {self.id} in factory.json, then "
                                                   f"`retry {self.id}`"])
                        return 2
                    if not ok:
                        self.bump("holdout_failures")
                        self.clear_result()
                        self.meta.update(phase="fix", fix_msg=(
                            f"Your approved head {rev['head']} failed the factory's hidden acceptance check (you "
                            f"cannot see the check itself). Output tail:\n{out[-1500:]}\nFind and fix the root "
                            "cause, add a test that pins it, rerun the suites, commit, and write result.json "
                            "(ready_for_review, new head). A fresh review follows."))
                        self.save_meta()
                        continue
                    self.meta.update(phase="merge", approved_head=rev["head"])
                    self.save_meta()
                    continue
                if v == "STALE" or (v == "APPROVE"):
                    rp.rename(self.sd / f"review-r{rnd}.stale.json")
                    if sent_back_stale(rnd, f"The reviewer saw a head that does not match result.json (see "
                                            f"{self.sd}/review-r{rnd}.stale.json)"):
                        return 2
                    continue
                self.clear_result()
                self.meta["stale_streak"] = 0
                self.meta["fix_msg"] = self.fill(self.f.prompt_template("fix.md"), ROUND=rnd,
                                                 HEAD=rev.get("head"), FINDINGS=str(rp))
                self.meta["phase"] = "fix"
                self.save_meta()
                continue

            if ph == "merge":
                head = self.meta["approved_head"]
                res = self.result() or {}
                if self.merge_mode == "pr-manual":
                    self.meta["phase"] = "approved"
                    self.save_meta()
                    self.status("approved", pr=res.get("pr"), head=head,
                                summary="independent APPROVE recorded; waiting for a human merge")
                    return 0
                self.status("merging")
                if self.merge_mode == "local":
                    try:
                        ok, info = self.local_merge(head)
                    except TargetCheckoutDirty as e:
                        self.status("needs_owner", reason=f"{self.target} is checked out at {e} with local changes "
                                    "(uncommitted, or untracked files the merge would overwrite); the approved merge "
                                    "was NOT applied", owner_actions=[
                                        f"commit, stash or move the changes in {e}, then `retry {self.id}`"])
                        return 2
                    if ok:
                        save(self.sd / "result.json", {**res, "state": "merged", "merge_sha": info})
                        self.meta["phase"] = "done"
                        self.save_meta()
                        continue
                    self.bump("merge_conflicts")
                    self.meta.update(phase="fix", fix_msg=(
                        f"Merging your approved head into {self.target} conflicted:\n{info[:2000]}\nRebase your branch "
                        f"onto {self.target}, resolve, rerun the affected suites, commit, and write result.json "
                        "(ready_for_review with the new head). A re-review follows."))
                    self.clear_result()
                    self.save_meta()
                    continue
                self.clear_result()
                self.run_impl(self.fill(self.f.prompt_template("merge.md"), HEAD=head, PR=res.get("pr")))
                res = self.result()
                if not res:
                    if crashed("merge step"):
                        return 1
                    continue
                if res.get("state") == "merged":
                    try:
                        sha = merged_into_target(self.f, self.id, {"pr": res.get("pr"), "head": head})
                    except MergedUnreviewed as e:
                        self.status("needs_owner", reason=str(e), owner_actions=[
                            f"review the commits added after approval, then `accept {self.id}` to mark it done "
                            "(or revert them and plan the work again as a new task)"])
                        return 2
                    if not sha:
                        self.status("needs_owner", reason=f"the merge step reported merged, but approved head "
                                    f"{head[:12]} is not on {self.target}", owner_actions=[
                                        f"check PR {res.get('pr')} and {self.target}, then `retry {self.id}`"])
                        return 2
                    save(self.sd / "result.json", {**res, "merge_sha": sha})
                    self.meta["phase"] = "done"
                    self.save_meta()
                    continue
                if res.get("state") == "ready_for_review":
                    self.meta.update(phase="review", round=self.meta["round"] + 1)
                    self.save_meta()
                    continue
                self.status(res.get("state", "failed"), reason=res.get("summary"),
                            owner_actions=res.get("owner_actions", []))
                return 2

            if ph == "approved":
                res = self.result() or {}
                self.status("approved", pr=res.get("pr"), head=self.meta.get("approved_head"),
                            summary="independent APPROVE recorded; waiting for a human merge")
                return 0

            if ph == "done":
                res = self.result() or {}
                self.status("done", pr=res.get("pr"), head=res.get("head"), summary=res.get("summary"),
                            merge_sha=res.get("merge_sha"))
                if not git("status", "--porcelain", cwd=str(self.wt), check=False):
                    git("worktree", "remove", str(self.wt), cwd=self.f.repo, check=False)
                return 0

            self.status("failed", reason=f"unknown phase {ph}")
            return 1


# ----------------------------------------------------------------------------- plan review
def cmd_review_plan(f: Factory) -> int:
    rounds = sorted(int(m.group(1)) for p in f.root.glob("plan-review-r*.json")
                    if (m := re.match(r"plan-review-r(\d+)\.json$", p.name)))
    rnd = (rounds[-1] + 1) if rounds else 1
    prev = "\n".join(str(f.root / f"plan-review-r{r}.json") for r in rounds) or "(none)"
    out = f.root / f"plan-review-r{rnd}.json"
    errs = validate(f.cfg)
    if errs:
        print("invalid factory:\n  " + "\n  ".join(errs), file=sys.stderr)
        return 4
    a = analyse(f.cfg)
    warns = warnings(f.cfg)
    prompt = (f.prompt_template("plan-review.md")
              .replace("{{FACTORY}}", str(f.root)).replace("{{ROUND}}", str(rnd)).replace("{{PREVIOUS}}", prev)
              .replace("{{OUT}}", str(out)).replace("{{REPO}}", f.repo)
              .replace("{{SOURCES}}", "\n".join(f"- {s}" for s in f.cfg.get("sources", [])) or "(none listed)")
              .replace("{{ANALYSIS}}", json.dumps({**{k: v for k, v in a.items() if k != "schedule"},
                                                   "warnings": warns}, indent=1)))
    agent = agent_for(f.cfg, "plan_review")
    r = run_agent(f.cfg, agent, prompt, cwd=f.repo, log=f.root / f"plan-review-r{rnd}.log", write=True,
                  add_dirs=[f.root])
    if not out.exists():
        j = extract_json_with(r.get("text", ""), "verdict")
        if not j:
            print(f"plan review r{rnd} produced no verdict", file=sys.stderr)
            return 1
        save(out, j)
    rev = load(out)
    print(json.dumps({"round": rnd, "verdict": rev.get("verdict"), "blocking": len(rev.get("blocking", [])),
                      "reviewer": f"{agent.get('tool')}:{agent.get('model')}", "file": str(out)}))
    return 0 if rev.get("verdict") == "APPROVE" else 5


def cmd_ask(f: Factory, role: str, prompt_file: str, cwd: str | None, task: str | None = None) -> int:
    """One-shot, read-only question to the agent configured for `role` (used for red-test approval)."""
    agent = agent_for(f.cfg, role, f.tasks.get(task) if task else None)
    prompt = Path(prompt_file).read_text() if prompt_file != "-" else sys.stdin.read()
    log = f.state / f"ask-{role}-{time.time_ns()}.log"
    r = run_agent(f.cfg, agent, prompt, cwd=cwd or os.getcwd(), log=log, write=False, add_dirs=[f.state])
    print(r.get("text", ""))
    return 0 if r.get("rc") in (0, None) else 1


def cmd_supervise(f: Factory) -> int:
    """Launch the configured supervisor agent (any vendor) with the supervisor prompt."""
    agent = agent_for(f.cfg, "supervisor")
    prompt = (f.prompt_template("supervisor.md").replace("{{FACTORY}}", str(f.root))
              .replace("{{SELF}}", f"{sys.executable} {Path(__file__).resolve()}"))
    argv = build_argv(f.cfg, agent, prompt, write=True, add_dirs=[f.root])
    if f.cfg["launcher"] == "terminal":
        cmd = f"cd {shlex.quote(f.repo)}; " + " ".join(shlex.quote(x) for x in argv)
        app = terminal_app(f.cfg)
        subprocess.run(["osascript", "-e", terminal_script(app, cmd)], check=True, capture_output=True)
        print(f"supervisor ({agent.get('tool')}:{agent.get('model')}) launched in a new {app} window")
        return 0
    with open(f.state / "supervisor.log", "a") as log:
        p = subprocess.Popen(argv, cwd=f.repo, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                             start_new_session=True)
    shown = {**agent, "env": sorted(agent["env"])} if agent.get("env") else agent  # names only, never values
    print(json.dumps({"supervisor_pid": p.pid, "agent": shown, "log": str(f.state / "supervisor.log")}))
    return 0


def warnings(cfg: dict) -> list[str]:
    """Non-fatal plan smells: self-review, overlapping concurrent tasks, missing holdouts."""
    w = []
    tasks = {t["id"]: t for t in cfg.get("tasks", [])}
    for t in tasks.values():
        i, r = agent_for(cfg, "impl", t), agent_for(cfg, "review", t)
        if (i.get("tool"), i.get("model")) == (r.get("tool"), r.get("model")):
            w.append(f"{t['id']}: implementer and reviewer are the same model ({i.get('tool')}:{i.get('model')}); "
                     "LLM judges favour their own output, so prefer a different model family for review")
    anc = {}

    def ancestors(i):
        if i not in anc:
            anc[i] = set()
            for d in tasks[i].get("deps", []):
                anc[i] |= {d} | ancestors(d)
        return anc[i]

    ids = sorted(tasks)
    for x in range(len(ids)):
        for y in range(x + 1, len(ids)):
            a, b = ids[x], ids[y]
            if a in ancestors(b) or b in ancestors(a):
                continue
            ov = overlap(tasks[a].get("touches"), tasks[b].get("touches"))
            if ov:
                w.append(f"{a} and {b} may run concurrently and both touch {ov}; the scheduler will serialise them")
    return w


def overlap(p1, p2) -> str | None:
    for a in p1 or []:
        for b in p2 or []:
            a2, b2 = a.rstrip("/*"), b.rstrip("/*")
            if a2 == b2 or a2.startswith(b2 + "/") or b2.startswith(a2 + "/") or \
                    fnmatch.fnmatch(a2, b) or fnmatch.fnmatch(b2, a):
                return f"{a} ~ {b}"
    return None



# ----------------------------------------------------------------------------- metrics
def session_results(logfile: Path) -> list[dict]:
    """One digest per CLI invocation in a log. Factory logs mark invocations; legacy logs split on result events."""
    try:
        lines = logfile.read_text(errors="ignore").splitlines()
    except Exception:
        return []
    chunks, cur, marked = [], [], any('"factory.invocation"' in l for l in lines[:5])
    for line in lines:
        if marked and '"factory.invocation"' in line:
            if cur:
                chunks.append(cur)
            cur = []
            continue
        cur.append(line)
        if not marked and ('"type":"result"' in line or '"type": "result"' in line):
            chunks.append(cur)
            cur = []
    if cur and (marked or any('"type"' in l for l in cur)):
        chunks.append(cur)
    out = []
    for c in chunks:
        d = parse_stream(c)
        if d["ended"] or d["cost_usd"] or d["tokens"]:
            d["total_cost_usd"] = d["cost_usd"]
            out.append(d)
    return out


def task_metrics(sd: Path, tid: str, deps: list) -> dict:
    st = load(sd / "status.json", {}) or {}
    meta = load(sd / "meta.json", {}) or {}
    logs = sorted(sd.glob("*.log"))
    sess = {p.name: session_results(p) for p in logs}
    impl = [r for n, rs in sess.items() if not n.startswith("review") and n != "runner.log" for r in rs]
    rev = [r for n, rs in sess.items() if n.startswith("review") for r in rs]
    cost = lambda rs: round(sum(float(r.get("total_cost_usd") or 0) for r in rs), 2)
    busy = lambda rs: sum(float(r.get("duration_ms") or 0) for r in rs) / 3.6e6
    toks = lambda rs: sum(int(r.get("tokens") or 0) for r in rs)
    reviews = []
    for p in sorted(sd.glob("review-r*.json"), key=lambda p: int(re.findall(r"\d+", p.name)[0])):
        if ".stale" in p.name or ".untrusted" in p.name:
            continue
        r = load(p, {}) or {}
        reviews.append({"round": int(re.findall(r"\d+", p.name)[0]), "verdict": r.get("verdict"),
                        "blocking": len(r.get("blocking") or []), "nonblocking": len(r.get("nonblocking") or [])})
    hist = st.get("history") or []
    times = [h["t"] for h in hist]
    if not times:  # legacy state dirs: approximate from file times
        fs = [p for p in sd.iterdir() if p.is_file()]
        if fs:
            times = [min(getattr(p.stat(), "st_birthtime", p.stat().st_mtime) for p in fs),
                     max(p.stat().st_mtime for p in fs)]
    approved_r = next((r["round"] for r in reviews if r["verdict"] == "APPROVE"), None)
    return {
        "id": tid, "state": st.get("state", "pending"), "deps": deps, "pr": st.get("pr"),
        "rounds": len(reviews), "approved_round": approved_r, "reviews": reviews,
        "blocking_found": sum(r["blocking"] for r in reviews),
        "nonblocking_found": sum(r["nonblocking"] for r in reviews),
        "red_approved": (sd / "red-approval.md").exists(),
        "sessions": len(impl) + len(rev), "impl_cost_usd": cost(impl), "review_cost_usd": cost(rev),
        "cost_usd": cost(impl + rev), "tokens": toks(impl + rev), "impl_tokens": toks(impl),
        "review_tokens": toks(rev), "busy_hours": round(busy(impl + rev), 2),
        "start": min(times) if times else None, "end": max(times) if times else None,
        "wall_hours": round((max(times) - min(times)) / 3600, 2) if len(times) > 1 else 0,
        "crash_retries": meta.get("crash_retries", 0), "resumes": meta.get("resumes", 0),
        "salvaged_outputs": meta.get("salvaged_outputs", 0), "merge_conflicts": meta.get("merge_conflicts", 0),
        "holdout_failures": meta.get("holdout_failures", 0),
        "usage_limit_waits": meta.get("usage_limit_waits", 0),
        "agents": sorted({f"{v.get('tool')}:{v.get('model')}" for v in (meta.get("sessions") or {}).values()}),
        # each reply is both counted in meta and kept as a used file; older state dirs only have the files
        "owner_replies": max(meta.get("owner_replies", 0), len(list(sd.glob("owner_reply.used.*")))),
        "reason": st.get("reason"),
    }


def concurrency(intervals) -> tuple[float, float]:
    """(makespan_hours, average concurrency) over [start, end] intervals."""
    iv = [(s, e) for s, e in intervals if s and e and e > s]
    if not iv:
        return 0.0, 0.0
    span = max(e for _, e in iv) - min(s for s, _ in iv)
    return round(span / 3600, 2), round(sum(e - s for s, e in iv) / span, 2) if span else 0.0


def compute_metrics(root: Path) -> dict:
    root = Path(root)
    cfgp = root / "factory.json" if (root / "factory.json").exists() else root / "tasks.json"
    cfg = load(cfgp, {}) or {}
    tasks = cfg.get("tasks", [])
    state_dir = root / "state"
    per = [task_metrics(state_dir / t["id"], t["id"], t.get("deps", [])) for t in tasks
           if (state_dir / t["id"]).exists()]
    started = [m for m in per if m["sessions"] or m["state"] != "pending"]
    done = [m for m in started if m["state"] in ("done", "approved")]
    reviewed = [m for m in started if m["rounds"]]
    first_pass = [m for m in reviewed if m["approved_round"] == 1]
    approved = [m for m in reviewed if m["approved_round"]]
    span, conc = concurrency([(m["start"], m["end"]) for m in started])
    cost = round(sum(m["cost_usd"] for m in started), 2)
    autonomous = [m for m in done if not m["owner_replies"]]
    plan_reviews = []
    for p in sorted(root.glob("plan-review-r*.json")):
        r = load(p, {}) or {}
        plan_reviews.append({"file": p.name, "verdict": r.get("verdict"), "blocking": len(r.get("blocking") or [])})
    pct = lambda a, b: round(100 * a / b, 1) if b else None
    return {
        "factory": str(root), "tasks_planned": len(tasks), "tasks_started": len(started),
        "tasks_completed": len(done), "tasks_failed": sum(m["state"] in ("failed", "crashed") for m in started),
        "tasks_needs_owner": sum(m["state"] == "needs_owner" for m in started),
        "completion_rate_pct": pct(len(done), len(started)),
        "autonomy_rate_pct": pct(len(autonomous), len(done)),
        "first_pass_approval_pct": pct(len(first_pass), len(reviewed)),
        "mean_rounds_to_approve": round(sum(m["approved_round"] for m in approved) / len(approved), 2)
        if approved else None,
        "blocking_defects_caught": sum(m["blocking_found"] for m in started),
        "nonblocking_findings": sum(m["nonblocking_found"] for m in started),
        "red_tests_approved_pct": pct(sum(m["red_approved"] for m in started), len(started)),
        "cost_usd": cost, "review_cost_share_pct": pct(sum(m["review_cost_usd"] for m in started), cost),
        "cost_per_completed_task_usd": round(cost / len(done), 2) if done else None,
        "sessions": sum(m["sessions"] for m in started),
        "tokens": sum(m["tokens"] for m in started),
        "review_tokens": sum(m["review_tokens"] for m in started),
        "crash_retries": sum(m["crash_retries"] for m in started),
        "salvaged_outputs": sum(m["salvaged_outputs"] for m in started),
        "merge_conflicts": sum(m["merge_conflicts"] for m in started),
        "holdout_failures": sum(m["holdout_failures"] for m in started),
        "usage_limit_waits": sum(m["usage_limit_waits"] for m in started),
        "orchestration_failures": sum(m["state"] in ("failed", "crashed") and bool(
            re.search(r"without output|without result|no verdict|runner exception", m["reason"] or "")) for m in started),
        "makespan_hours": span, "avg_concurrency": conc,
        "busy_hours": round(sum(m["busy_hours"] for m in started), 2),
        "plan_reviews": plan_reviews, "tasks": per,
    }


def print_metrics(m: dict):
    f = lambda v, s="": "—" if v is None else f"{v}{s}"
    print(f"Factory: {m['factory']}")
    print(f"  Tasks       {m['tasks_completed']}/{m['tasks_started']} started completed "
          f"({f(m['completion_rate_pct'], '%')}); planned {m['tasks_planned']}; failed {m['tasks_failed']}; "
          f"needs owner {m['tasks_needs_owner']}")
    print(f"  Quality     first-pass approval {f(m['first_pass_approval_pct'], '%')}; mean rounds to approve "
          f"{f(m['mean_rounds_to_approve'])}; blocking defects caught before merge {m['blocking_defects_caught']} "
          f"(+{m['nonblocking_findings']} non-blocking); red tests independently approved "
          f"{f(m['red_tests_approved_pct'], '%')}")
    print(f"  Autonomy    {f(m['autonomy_rate_pct'], '%')} of completed tasks needed no owner reply; "
          f"{m['crash_retries']} crash retries; {m['salvaged_outputs']} salvaged outputs; "
          f"{m['merge_conflicts']} merge conflicts; {m['holdout_failures']} hidden-acceptance failures; "
          f"{m['usage_limit_waits']} usage-limit waits; {m['orchestration_failures']} failures caused by the "
          "orchestration itself (not the code)")
    print(f"  Throughput  makespan {m['makespan_hours']} h; avg concurrency {m['avg_concurrency']}; "
          f"model busy time {m['busy_hours']} h over {m['sessions']} sessions")
    print(f"  Cost        ${m['cost_usd']} metered; {f(m['review_cost_share_pct'], '%')} of that on review; "
          f"${f(m['cost_per_completed_task_usd'])} per completed task; {m['tokens']:,} tokens reported "
          f"({m['review_tokens']:,} by reviewers). Vendors that report only tokens (e.g. codex) add $0 here.")
    for p in m["plan_reviews"]:
        print(f"  Plan review {p['file']}: {p['verdict']} ({p['blocking']} blocking)")
    print(f"\n  {'task':26} {'state':12} {'rounds':>6} {'verdicts':22} {'blk':>4} {'cost$':>7} {'wall h':>7}")
    for t in m["tasks"]:
        if not (t["sessions"] or t["state"] != "pending"):
            continue
        v = ",".join((r["verdict"] or "?")[:3] for r in t["reviews"]) or "-"
        print(f"  {t['id']:26} {t['state']:12} {t['rounds']:>6} {v:22} {t['blocking_found']:>4} "
              f"{t['cost_usd']:>7} {t['wall_hours']:>7}")


# ----------------------------------------------------------------------------- lock / init / cli
def cmd_lock(f: Factory, argv: list[str]) -> int:
    path = f.lock_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print(f"[factory-lock] waiting for {path}", file=sys.stderr, flush=True)
        fcntl.flock(fd, fcntl.LOCK_EX)
    os.ftruncate(fd, 0)
    os.write(fd, f"pid={os.getpid()} cwd={os.getcwd()} cmd={' '.join(argv)[:200]}".encode())
    try:
        return subprocess.call(argv)
    finally:
        os.ftruncate(fd, 0)
        fcntl.flock(fd, fcntl.LOCK_UN)


def cmd_init(root: Path, repo: str, name: str | None) -> int:
    root.mkdir(parents=True, exist_ok=True)
    if (root / "factory.json").exists():
        print(f"{root}/factory.json already exists", file=sys.stderr)
        return 1
    cfg = {"name": name or root.name, "repo": str(Path(repo).expanduser().resolve()),
           **{k: v for k, v in DEFAULTS.items() if k not in ("lock",)},
           "sources": ["<path to the spec / plan this factory implements>"],
           "tasks": [{"id": "t0-example", "priority": 0, "deps": [], "branch": "feat/t0-example", "estimate": 1,
                      "issues": [], "brief": "Replace with a self-contained brief: scope, files, interfaces, "
                                             "acceptance tests, and what is explicitly out of scope."}]}
    save(root / "factory.json", cfg)
    (root / "prompts").mkdir(exist_ok=True)
    for p in TEMPLATES.glob("*.md"):
        shutil.copy(p, root / "prompts" / p.name)
    print(json.dumps({"factory": str(root), "config": str(root / "factory.json"),
                      "prompts": str(root / "prompts")}))
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="factory.py", description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("init")
    p.add_argument("dir")
    p.add_argument("--repo", required=True)
    p.add_argument("--name")
    p = sub.add_parser("ask")
    p.add_argument("dir")
    p.add_argument("role", choices=ROLES)
    p.add_argument("prompt_file")
    p.add_argument("--cwd")
    p.add_argument("--task")
    for c in ("review-plan", "run", "status", "supervise"):
        sub.add_parser(c).add_argument("dir")
    p = sub.add_parser("check")
    p.add_argument("dir")
    p.add_argument("--json", action="store_true")
    for c in ("retry", "hold", "unhold", "task", "accept"):
        p = sub.add_parser(c)
        p.add_argument("dir")
        p.add_argument("id")
    p = sub.add_parser("metrics")
    p.add_argument("dir")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("lock")
    p.add_argument("dir")
    p.add_argument("argv", nargs=argparse.REMAINDER)
    a = ap.parse_args(argv)

    if a.cmd == "init":
        return cmd_init(Path(a.dir).expanduser().resolve(), a.repo, a.name)
    if a.cmd == "metrics":
        m = compute_metrics(Path(a.dir).expanduser())
        print(json.dumps(m, indent=1)) if a.json else print_metrics(m)
        return 0
    f = Factory(a.dir)
    if a.cmd == "check":
        errs = validate(f.cfg)
        if errs:
            print("INVALID:\n  " + "\n  ".join(errs))
            return 1
        an = analyse(f.cfg)
        if getattr(a, "json", False):
            print(json.dumps(an, indent=1))
            return 0
        print(f"OK: {len(f.tasks)} tasks, {len(an['waves'])} waves, max width {an['max_width']}, "
              f"max_parallel {f.cfg['max_parallel']}")
        for i, w in enumerate(an["waves"]):
            print(f"  wave {i}: {', '.join(w)}")
        print(f"  critical path ({an['critical_path_length']}): {' -> '.join(an['critical_path'])}")
        print(f"  total work {an['total_work']}; simulated makespan {an['simulated_makespan']} "
              f"(speedup x{an['simulated_speedup']} vs serial)")
        for role in ROLES:
            ag = agent_for(f.cfg, role)
            print(f"  agent {role:12} {ag.get('tool')}:{ag.get('model') or '(cli default)'}"
                  + (f" provider={ag['provider']}" if ag.get("provider") else ""))
        for t in f.tasks.values():
            for role in ("impl", "review"):
                if (t.get("agents") or {}).get(role) or t.get(f"{role}_model"):
                    ag = agent_for(f.cfg, role, t)
                    print(f"    override {t['id']}.{role}: {ag.get('tool')}:{ag.get('model')}")
        for w in warnings(f.cfg):
            print(f"  WARN {w}")
        return 0
    if a.cmd == "review-plan":
        return cmd_review_plan(f)
    if a.cmd == "ask":
        return cmd_ask(f, a.role, a.prompt_file, a.cwd, a.task)
    if a.cmd == "supervise":
        return cmd_supervise(f)
    if a.cmd == "run":
        return cmd_run(f)
    if a.cmd == "status":
        print_table(f, *snapshot(f))
        return 0
    if a.cmd == "lock":
        argv2 = a.argv[1:] if a.argv[:1] == ["--"] else a.argv
        return cmd_lock(f, argv2)
    sd = f.state / a.id
    if a.cmd == "retry":
        if a.id not in f.tasks:
            print(f"unknown task {a.id}", file=sys.stderr)
            return 1
        st = load(sd / "status.json", {}) or {}
        if st.get("state") not in ("pending", "done", "needs_owner", "failed", "approved") and alive(st.get("pid")):
            print(f"{a.id} is still running (pid {st['pid']}); a second runner would share its worktree",
                  file=sys.stderr)
            return 1
        launched = sd / "launched"
        if (st.get("state", "pending") == "pending" and launched.exists()
                and time.time() - launched.stat().st_mtime < LAUNCH_GRACE):
            print(f"{a.id} was launched moments ago and is still starting; retry after it reports a state",
                  file=sys.stderr)
            return 1
        for n in ("hold", "launched"):
            (sd / n).unlink(missing_ok=True)
        meta = load(sd / "meta.json", {}) or {}
        t = f.tasks[a.id]
        limit = int(t.get("max_review_rounds") or f.cfg["max_review_rounds"]) + int(meta.get("extra_rounds", 0))
        if meta.get("phase") == "review" and int(meta.get("round", 0)) > limit:
            meta["extra_rounds"] = int(meta.get("extra_rounds", 0)) + 2
            save(sd / "meta.json", meta)
            print(f"{a.id} ran out of review rounds: granted 2 more")
        meta_stale = meta.get("stale_streak", 0)
        if meta_stale:
            meta["stale_streak"] = 0
            save(sd / "meta.json", meta)
        st.update(state="pending", pid=None)
        sd.mkdir(parents=True, exist_ok=True)
        save(sd / "status.json", st)
        print(f"{a.id} reset to pending (phase and session kept; it resumes)")
        return 0
    if a.cmd == "accept":
        # The owner's explicit decision that the work as merged is acceptable (e.g. commits added after approval).
        st = load(sd / "status.json", {}) or {}
        if st.get("state") not in ("needs_owner", "approved"):
            print(f"{a.id} is {st.get('state', 'pending')}; only a needs_owner or approved task can be accepted",
                  file=sys.stderr)
            return 1
        meta = load(sd / "meta.json", {}) or {}
        meta.update(phase="done", owner_replies=int(meta.get("owner_replies", 0)) + 1, owner_accepted=now())
        save(sd / "meta.json", meta)
        hist = st.get("history", [])
        hist.append({"t": time.time(), "state": "done"})
        st.update(state="done", pid=None, updated=now(), history=hist, summary="accepted by the owner")
        save(sd / "status.json", st)
        print(f"{a.id} accepted by the owner: done, dependents unblocked")
        return 0
    if a.cmd == "hold":
        sd.mkdir(parents=True, exist_ok=True)
        (sd / "hold").touch()
        print(f"{a.id} held")
        return 0
    if a.cmd == "unhold":
        (sd / "hold").unlink(missing_ok=True)
        print(f"{a.id} unheld")
        return 0
    if a.cmd == "task":
        t = Task(f, a.id)
        try:
            return t.run()
        except Exception as e:  # surface runner bugs to the scheduler instead of dying silently
            t.status("failed", reason=f"runner exception: {e}")
            return 1
    return 1


if __name__ == "__main__":
    sys.exit(main())
