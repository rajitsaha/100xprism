---
name: commit
description: Commit staged work with a conventional message after the quality gate passes. Use when the user asks to commit; never commits on a failing gate.
category: lifecycle
tier: on-demand
slash_command: /commit
---

# Commit — Gate → Stage → Commit

Quality gate runs FIRST. **Do NOT commit if any gate fails.** Do NOT ask for permission or skip the gate.

## Phase 0 — Quality Gate (MANDATORY)

```bash
python3 ~/100xprism/hooks/gate-pass.py --check
```

If it says the gate passed for this content, continue. Otherwise run the **gate** workflow, whose last step records the pass that the gate-on-commit hook looks for.

Do NOT proceed until gate reports `✅ ALL GATES PASSED`. If any gate fails → STOP, fix, re-run gate.

---

## Phase 1 — Review changes

```bash
PROJECT_ROOT=$(git rev-parse --show-toplevel)
cd "$PROJECT_ROOT"
git status
git diff --stat
git diff --name-only HEAD 2>/dev/null || true
```

---

## Phase 2 — Update docs (if needed)

Based on what changed, update corresponding documentation:

| Changed files | Doc to update |
|---|---|
| API routes or handlers | API reference doc (README, project instruction file, or `docs/`) |
| CLI commands or flags | CLI reference doc |
| New features or config | README.md or project-equivalent |
| Removed files/features | Remove stale references from all docs |
| `.claude/commands/**` | No doc update needed |

Read the project instruction file for specific doc file paths. Skip if no docs are affected.

---

## Phase 3 — Stage files

Stage only task-related files. Never stage `.env`, `dist/`, `node_modules/`, `venv/`, unrelated work:

```bash
git add -u
# Or stage specific files if -u picks up unrelated changes:
# git add path/to/file1 path/to/file2
git diff --staged --stat
```

---

## Phase 4 — Write and create commit

Use [Conventional Commits](https://www.conventionalcommits.org/). Focus on **why**, not just what.

| Type | When to use |
|---|---|
| `feat` | New feature or capability |
| `fix` | Bug fix |
| `test` | Adding or updating tests |
| `chore` | Tooling, config, scripts, CI |
| `docs` | Documentation only |
| `refactor` | Code change with no behavior change |
| `perf` | Performance improvement |
| `security` | Vulnerability fix |

```bash
git commit -m "$(cat <<'EOF'
<type>(<scope>): <short summary under 72 chars>

- <Key change 1 and why>
- <Key change 2 and why>
EOF
)"
```

Add a co-author trailer only if your tool or the project asks for one, and name the model that did the work.

---

## Phase 5 — Code Review

Review the commit once, with your tool's own review: the `code-review` skill in Claude Code, `codex review --commit HEAD` in Codex. If it has none, read `git diff HEAD~1` yourself for bugs, security problems, and breaks with the project instruction file.

A finding that breaks correctness, safety or the architecture → fix it now in a new commit and re-run the gate. Report the rest; they do not block.

Then record it, so push does not review the same commit again:

```bash
git rev-parse HEAD > ~/.100xprism/review-cache
```

---

## Phase 6 — Verify

```bash
git log --oneline -3
```

---

## Output

```
=== /commit Complete ===
Gate:         ✅ ALL GATES PASSED
Staged files: N
Commit:       <short-hash> <message>
Review:       ✅ No critical issues | ⚠️ N minor notes
Status:       COMMITTED ✅
```
