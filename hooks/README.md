# 100xprism — First-party enforcing hooks

These hooks turn the repo's headline guarantees from prose into enforcement. They are
**opt-in**: `100xprism install` offers a *Hooks* component with a per-hook toggle; re-run
it any time to change the selection. `100xprism update` refreshes hooks you already
enabled but never enables new ones. Nothing here runs unless you enable it.

All hooks are plain `python3` scripts (no third-party deps) that read the Claude Code
hook event from stdin. They live at `~/100xprism/hooks/` after install and are wired into
`~/.claude/settings.json` by the generator command `python3 adapters/lib/modules.py
emit-hooks` — the same idempotent-merge pattern used for plugins.

| Hook | Event · matcher | Default | What it does |
|------|-----------------|---------|--------------|
| `pretooluse-gate.py` | PreToolUse · `Bash` | **on** | Blocks `git commit` / `git push` unless `/gate` recorded a pass for that content. |
| `pretooluse-secret-scan.py` | PreToolUse · `Write\|Edit\|MultiEdit` | **on** | Blocks writes containing obvious credentials (API keys, private keys, high-entropy secrets). |
| `posttooluse-lint.py` | PostToolUse · `Write\|Edit\|MultiEdit` | off | Advisory lint-on-save; never blocks. |
| `permission-router.py` | PreToolUse · `Bash` | off | Auto-approves known read-only commands; optionally routes ambiguous ones to a model. |

## The gate ↔ commit contract

`/gate` ends by running the project's checks through `gate-pass.py`, for example
`gate-pass.py -- "npm test" "npm run build"`. If every command exits 0 and none of them
changed a file, it records the content they ran on in `~/.100xprism/gate-cache`: a git tree
id of all tracked, staged and untracked files. The last 20 passes are kept.

`pretooluse-gate.py` then checks, in the repository the git command targets:

- **commit** — the working tree must match a recorded pass.
- **push** — the content of HEAD, which is what a push sends, must match a recorded pass.

Editing any file needs a new pass. Staging and committing do not, so one pass covers a
commit and its push. A commit that leaves out some of the checked files cannot be pushed.

The hook parses the command line, so text that only mentions a commit (a heredoc, a quoted
string, `git log --grep`) is not blocked. It keeps an agent honest about running the gate. It
is not a security boundary: a check command can be a stand-in, and a command can be disguised.

## Runtime escape hatches

- `HOOK_SECRET_SCAN=off` — disable the secret scan for the current session.
- `HOOK_LINT_ON_SAVE=off` — silence lint-on-save.
- `HOOK_ROUTER_MODEL=claude-haiku-5-5` — enable the router's optional model tier (needs
  the `claude` CLI); leave unset to use the deterministic allowlist only.

## Adding / changing hooks

Edit `hooks.manifest.json` (the single source of truth), then re-run `emit-hooks`. The
merge is idempotent and declarative: enabled hooks are ensured present, disabled hooks
are removed — re-running never duplicates entries.

Hook docs: <https://docs.claude.com/en/docs/claude-code/hooks>
