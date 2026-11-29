---
name: factory
description: Software factory for a multi-PR epic — decompose the spec into a task DAG, get the plan independently approved, schedule parallel headless agent sessions (any vendor or model per role) in separate worktrees, hold owner decisions, and measure throughput, defects caught and cost. Not for a single change.
category: engineering
tier: on-demand
slash_command: /factory
allowed-tools: Bash Read Edit Write Grep Glob Agent
---

# Factory — plan, run and measure an epic as parallel agent sessions

A **software factory** turns an approved spec into merged PRs:

```
spec / architecture / design  ──►  task DAG  ──►  independent plan review (rounds until APPROVE)
      ──►  scheduler: up to N tasks at once, each in its own git worktree + headless session
            implementer:  red tests → independent red approval → green → gates → PR
            reviewer:     FRESH session per round, exact head SHA, different model family
            holdout:      hidden acceptance check the implementer never sees
            merge:        local | admin after APPROVE + green CI | human
      ──►  needs_owner holds (spend, flags, legal, pricing); independent lanes keep going
      ──►  metrics: did the factory actually work?
```

The engine is `~/100xprism/scripts/factory.py`. All state lives in plain files, so a crash, a usage limit or a reboot resumes where it stopped.

In AI-DLC terms this covers **Construction** fully and **Inception** partially; **Operations** (deploy, monitor) is out of scope. Its review loop is the evaluator-optimizer pattern. Its scheduler runs a static DAG, and humans re-plan.

## When to use it

- **Use it** for an epic of 4+ PR-sized tasks with real dependencies, where parallel lanes save wall-clock time.
- **Don't use it** for a single change. Use `/pair-loop` (one coder ↔ reviewer loop) or just do the work. The factory's fixed cost (plan review, a session per task, review rounds) only pays off across several tasks.

## 1 — Plan (you + the user)

1. Read the spec, architecture and design docs. If none exist, write them first (`/spec`) and get them approved.
2. Scaffold:
   ```bash
   python3 ~/100xprism/scripts/factory.py init ~/.100xprism/factory/<epic> --repo <repo-path>
   ```
3. Write `factory.json`. Each task is one reviewable PR:
   ```json
   {"id": "t1-evidence", "priority": 1, "deps": ["t0-baseline"], "branch": "feat/t1-evidence",
    "estimate": 2, "touches": ["backend/app/agents/research.py", "scripts/"],
    "brief": "Self-contained: scope, files, interfaces, acceptance tests, what is OUT of scope.",
    "holdout": "pytest tests/acceptance/test_t1.py -q"}
   ```
   - **Briefs are the whole context.** The implementer sees only its brief and the repo. Name the contract a later task depends on, and say which task owns each shared table, interface or key.
   - **`touches`** declares the files a task will edit. The scheduler never runs two overlapping tasks at once, and `check` warns about them.
   - **`holdout`** is a hidden acceptance command. It runs after APPROVE, on the approved head, and is never shown to the implementer. This counters an agent grading its own homework.
     - It runs in a clean detached worktree, so only tracked files exist there. Put dependency installs or builds in `holdout_setup` (per task or factory-wide), for example `npm ci`.
     - A setup failure, or a command that is not found, goes to the owner, not the implementer. A timeout kills the check's whole process group.
     - The check is hidden only by convention. A writing agent can read `factory.json` unless the factory runs in a sandbox, so keep holdout scripts outside the repo.
   - **Owner-gated work** (spend, flag flips, infrastructure, legal, pricing) stays out of the DAG. List it for the user instead.
4. Choose the agents. Each role picks any vendor and model, factory-wide or per task:
   ```json
   "agents": {
     "impl":        {"tool": "claude", "model": "opus"},
     "review":      {"tool": "codex",  "model": "gpt-5.5"},
     "red_review":  {"tool": "cursor", "model": "gpt-5"},
     "plan_review": {"tool": "codex"},
     "supervisor":  {"tool": "claude", "model": "sonnet"}
   }
   ```
   - `tool` is `claude`, `codex`, `cursor`, `pi`, or any CLI you declare under `"vendors"`. Each vendor has a data-driven argv template, overridable field by field.
   - `provider` (pi) and `args` (extra CLI flags) are optional. A task can override any role under its own `"agents"`.
   - cursor and pi write without a sandbox (cursor needs `--force` to write headlessly; pi has no permission layer). `check` refuses them in any writing role (`impl`, `supervisor`, and `review` and `plan_review`, which write their verdict files) until you run the factory inside a container or VM and opt in with `"allow_unsandboxed": ["cursor"]`. Only `red_review` runs read-only.
   - **Review with a different model family than the implementer.** LLM judges favour their own output, and fresh context does not remove that bias. `check` warns when the two match.
   - Put cheaper models on docs-only tasks and the strongest on risky ones.
5. Validate:
   ```bash
   python3 ~/100xprism/scripts/factory.py check <dir>
   ```
   `check` reports waves, the critical path, simulated makespan and speedup under `max_parallel`, the agent resolved for each role, and warnings. Fix every error.

## 2 — Independent plan review (converge before launching)

```bash
python3 ~/100xprism/scripts/factory.py review-plan <dir>   # exit 0 APPROVE, 5 REQUEST_CHANGES
```

- The reviewer checks dependency correctness, coverage of every source requirement, slice size, concurrency hotspots, owner gates, brief contradictions and model choice. It writes `plan-review-rN.json`.
- Fix every blocking finding in `factory.json`, then run another round. Launch only on a clean APPROVE of the current plan.
- If the same point is still disputed after about 3 rounds, take both positions to the user.
- Plan defects are the cheapest defects you will ever fix. In practice, dependency edges, contract ownership and split briefs are where they hide.

## 3 — Run

```bash
python3 ~/100xprism/scripts/factory.py run <dir>        # scheduler; exit 0 done, 10 attention, 11 stalled
python3 ~/100xprism/scripts/factory.py supervise <dir>  # or: hand the loop to the configured supervisor agent
```

- **Launchers.** `"launcher": "background"` runs detached processes with logs. `"terminal"` opens one macOS window per task, in iTerm2 when it is installed and Terminal otherwise. Pin the app with `"terminal_app": "iTerm"` or `"Terminal"`.
- **Suite lock.** Heavy suites go through `factory.py lock <dir> -- <cmd>`. Point `"lock"` at a shared file when several factories share a machine.
- **Usage limits.** A limit is account-wide, so it is a wait, never a crash. The factory stops launching new sessions until the reset, then resumes.
- **Missing output.** If a session prints its result or verdict JSON instead of writing the file, the factory salvages it.
- **Merge policy** (`"merge": {"mode": ..., "target": ...}`):
  - `local`: the engine merges the approved head itself, under a merge lock.
  - `pr-admin`: the implementer admin-merges after APPROVE plus green CI. Use it only when the owner has authorised that.
  - `pr-manual`: the task ends at `approved` and a human merges. Dependents wait until the scheduler sees that merge (through `gh`, or the approved head reaching the target), then start from the merged target.

When the scheduler exits with 10, read `state/attention.json`:

| State | Action |
|---|---|
| transient crash | `retry <id>` (the phase and session are kept) |
| defect with an unambiguous fix | write `state/<id>/owner_reply.txt`, then `retry <id>` |
| `needs_owner` | `hold <id>`, tell the user exactly what is needed; never guess owner decisions |
| merged at an unreviewed head | the owner reviews the added commits, then `accept <id>` (marks it done) |

Then restart `run`. `status <dir>` prints one line per task.

## 4 — Measure

```bash
python3 ~/100xprism/scripts/factory.py metrics <dir> [--json]
```

| Metric | What it tells you |
|---|---|
| completion rate, `orchestration_failures` | Tasks that failed because of the factory itself (lost output, crashes), not the code. Drive this to 0. |
| first-pass approval, mean rounds to approve | Brief and implementer quality. Track the trend against your own baseline; no external benchmark exists. |
| blocking defects caught before merge | The value review adds. Spot-check a sample for reviewer precision. |
| hidden-acceptance failures | Defects that passed review. A non-zero count means the reviewer missed something. |
| autonomy rate, owner replies | How much human time the run consumed. |
| cost per completed task, review cost share | Economics. Agentic multi-session work uses many times the tokens of chat. |
| makespan, avg concurrency vs `check`'s simulated speedup | Whether parallelism paid off. |
| merge conflicts | Whether `touches` and the DAG kept concurrent lanes apart. |

Report the numbers honestly to the user, including what the factory did not measure: post-merge stability, human minutes outside owner gates, and reviewer false positives.

## Rules

- Never merge outside the configured policy. Never turn on flags or apply infrastructure from a task. Never run paid live evaluations without the owner.
- Briefs and prompts must not leak private data into public repos or vendors the user has not approved.
- Edit `factory.json` only for tasks that have not launched. A launched task keeps its brief. Send corrections through `owner_reply.txt`.
