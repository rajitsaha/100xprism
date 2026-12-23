#!/usr/bin/env python3
"""PreToolUse(Bash) — block `git commit` / `git push` unless /gate passed.

/gate records a pass for the exact content it checked (hooks/gate-pass.py). At commit time
this hook compares the working tree with those passes; at push time it compares HEAD, which
is what a push sends. It judges the repository the git command targets, not the session's.

Exit 0 = allow (not a commit/push, not a git repo, or the gate passed for this content).
Exit 2 = block with an explanation Claude sees.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
from hooklib import (  # noqa: E402
    allow, block, event_cwd, gate_state_token, git_calls, head_token, read_cache, read_event,
    repo_root, tool_input,
)


def gated_calls(cmd: str, cwd: str) -> list[tuple[str, str]]:
    if not re.search(r"\bgit\b", cmd):
        return []
    try:
        calls = git_calls(cmd, cwd)
    except ValueError:  # unbalanced quotes: go by the words, and err towards checking
        calls = [(m, cwd) for m in re.findall(r"\bgit\b[^&|;\n]*?\s(commit|push)\b", cmd)]
    return [(sub, where) for sub, where in calls if sub in ("commit", "push")]


def main() -> int:
    event = read_event()
    cmd = tool_input(event).get("command", "")
    if not isinstance(cmd, str):
        return allow()

    passed = set(read_cache())
    committing: set[str] = set()  # commit and push in one line: HEAD is about to become the working tree
    for sub, where in gated_calls(cmd, event_cwd(event)):
        root = repo_root(where)
        if not root:
            continue  # not a git repo — nothing to gate
        if sub == "commit":
            committing.add(root)
        token = gate_state_token(root) if root in committing else head_token(root)
        if token and token in passed:
            continue
        what = "these files" if root in committing else "the commit you are pushing"
        return block(
            f"⛔ 100xprism gate hook: the quality gate has not passed for {what}.\n"
            f"   repo: {root}\n"
            "   Run /gate and let ALL gates pass, then retry the commit/push.\n"
            "   (Any edit after a pass needs a new one. Staging and committing do not.)"
        )
    return allow()


if __name__ == "__main__":
    sys.exit(main())
