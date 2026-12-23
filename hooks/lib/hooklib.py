"""Shared helpers for 100xprism first-party hooks.

Every hook is a small python3 script invoked by Claude Code with a JSON event on
stdin. This module centralises the three things they all need: reading that event,
talking to git, and the gate-cache token contract that ties /gate to the
gate-on-commit hook.

The gate-cache token is the git tree id of every file in the working tree that git
would track: tracked, staged and untracked, by content. Any edit changes it. Staging or
committing those same files does not, so one pass covers the commit and its push.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

# One global cache file: the tokens of the last trees that passed, newest first. A token
# identifies exact content, so passes for several repos or worktrees can sit side by side.
CACHE_FILE = Path(os.path.expanduser("~/.100xprism/gate-cache"))
CACHE_SIZE = 20


def read_event() -> dict:
    """Parse the hook event JSON from stdin. Returns {} on empty / malformed input
    so a misfire never crashes the user's commit."""
    try:
        raw = sys.stdin.read()
    except (OSError, ValueError):
        return {}
    if not raw.strip():
        return {}
    try:
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except json.JSONDecodeError:
        return {}


def tool_input(event: dict) -> dict:
    ti = event.get("tool_input")
    return ti if isinstance(ti, dict) else {}


def event_cwd(event: dict) -> str:
    cwd = event.get("cwd")
    return cwd if isinstance(cwd, str) and cwd else os.getcwd()


def git(args: list[str], cwd: str, env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args], cwd=cwd, capture_output=True, text=True, check=False, env=env
    )


def repo_root(cwd: str) -> str | None:
    if not os.path.isdir(cwd):
        return None
    r = git(["rev-parse", "--show-toplevel"], cwd)
    return r.stdout.strip() if r.returncode == 0 and r.stdout.strip() else None


def gate_state_token(root: str) -> str | None:
    """Tree id of the working tree's content, or None if git cannot work it out.

    Built in a throwaway index and object folder, so the user's index and repo are untouched.
    """
    def path_of(name: str) -> str:
        return os.path.join(root, git(["rev-parse", "--git-path", name], root).stdout.strip())

    with tempfile.TemporaryDirectory() as tmp:
        index, objects = os.path.join(tmp, "index"), os.path.join(tmp, "objects")
        os.mkdir(objects)
        try:
            shutil.copy2(path_of("index"), index)  # keeps git's stat cache, so unchanged files are not re-read
        except FileNotFoundError:
            pass  # a repo with nothing staged yet
        env = {**os.environ, "GIT_INDEX_FILE": index, "GIT_OBJECT_DIRECTORY": objects,
               "GIT_ALTERNATE_OBJECT_DIRECTORIES": path_of("objects")}
        if git(["add", "-A"], root, env).returncode != 0:
            return None
        tree = git(["write-tree"], root, env)
        return (tree.stdout.strip() or None) if tree.returncode == 0 else None


def head_token(root: str) -> str | None:
    """Tree id of what HEAD contains: what a push sends."""
    r = git(["rev-parse", "--verify", "--quiet", "HEAD^{tree}"], root)
    return (r.stdout.strip() or None) if r.returncode == 0 else None


def read_cache() -> list[str]:
    try:
        return CACHE_FILE.read_text().split()
    except OSError:
        return []


def write_cache(token: str) -> None:
    CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
    kept = [t for t in read_cache() if t != token][:CACHE_SIZE - 1]
    CACHE_FILE.write_text("\n".join([token, *kept]) + "\n")


# --- reading git commands out of a shell command line

_SHELLS = {"sh", "bash", "zsh", "dash"}
_WRAPPERS = {"command", "exec", "sudo", "env", "time", "nohup", "then", "do", "else", "if", "while", "!", "{"}
_GIT_OPTIONS_WITH_VALUE = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path", "--config-env"}
_ASSIGNMENT = re.compile(r"^([A-Za-z_]\w*)=(.*)$", re.S)
_HEREDOC = re.compile(
    r"(?m)^(?P<line>.*?<<-?[ \t]*(?P<q>['\"]?)(?P<tag>\w+)(?P=q).*)\n(?P<body>(?:.*\n)*?)[ \t]*(?P=tag)[ \t]*$")


def _strip_heredocs(cmd: str) -> str:
    """Drop heredoc text, which is data, unless a shell is going to run it."""
    def replace(m: re.Match) -> str:
        words = re.findall(r"[\w./-]+", m["line"].split("<<")[0])
        runs = any(os.path.basename(w) in _SHELLS for w in words)
        line = re.sub(r"<<-?[ \t]*['\"]?\w+['\"]?", "", m["line"])
        return line + ("\n" + m["body"] if runs else "")
    return _HEREDOC.sub(replace, cmd)


def _split(cmd: str) -> list[list[str]]:
    """Simple commands, as word lists. Raises ValueError on unbalanced quotes."""
    separators = ";&|()\n`"
    lexer = shlex.shlex(cmd.replace("\\\n", " "), posix=True, punctuation_chars=separators)
    lexer.whitespace, lexer.whitespace_split, lexer.commenters = " \t\r", True, ""
    commands: list[list[str]] = [[]]
    for token in lexer:
        if token and set(token) <= set(separators):
            commands.append([])
        else:
            commands[-1].append(token)
    return [c for c in commands if c]


def git_calls(cmd: str, cwd: str) -> list[tuple[str, str]]:
    """(subcommand, directory) for each git command that `cmd` would run.

    Looks at commands, not words: text in a quoted argument, commit message or heredoc is not
    a call. Follows `cd`, `git -C`, simple variables, `sh -c` and `$(...)`. It reads what an
    agent writes in good faith; it is not a barrier against someone hiding a command.
    """
    calls: list[tuple[str, str]] = []
    variables = dict(os.environ)

    def expand(word: str) -> str:
        return os.path.expanduser(re.sub(r"\$\{?(\w+)\}?", lambda m: variables.get(m[1], m[0]), word))

    def go(base: str, word: str) -> str:
        target = expand(word)
        return base if "$" in target else os.path.normpath(os.path.join(base, target))

    for words in _split(_strip_heredocs(cmd)):
        for word in words:  # "$(git push)" stays one quoted word
            for inner in re.findall(r"\$\(([^()]*)\)", word):
                calls += git_calls(inner, cwd)
        while words and (words[0] in _WRAPPERS or _ASSIGNMENT.match(words[0])):
            assigned = _ASSIGNMENT.match(words[0])
            if assigned:
                variables[assigned[1]] = expand(assigned[2])
            words = words[1:]
        if not words:
            continue
        name, args = os.path.basename(words[0]), words[1:]
        if name == "cd":
            cwd = go(cwd, args[0] if args else "~")
        elif name == "eval":
            calls += git_calls(" ".join(args), cwd)
        elif name in _SHELLS:
            flag = next((i for i, a in enumerate(args) if re.fullmatch(r"-[a-z]*c", a)), None)
            if flag is not None and flag + 1 < len(args):
                calls += git_calls(args[flag + 1], cwd)
        elif name == "git":
            where, i = cwd, 0
            while i < len(args) and args[i].startswith("-"):
                if args[i] in _GIT_OPTIONS_WITH_VALUE:
                    if args[i] == "-C" and i + 1 < len(args):
                        where = go(where, args[i + 1])
                    i += 1
                i += 1
            if i < len(args):
                calls.append((args[i], where))
    return calls


def allow() -> int:
    """Defer to Claude Code's normal permission flow (no decision)."""
    return 0


def block(reason: str) -> int:
    """Block the tool call. stderr is surfaced to Claude as the reason."""
    sys.stderr.write(reason.rstrip() + "\n")
    return 2


def auto_approve(reason: str) -> int:
    """Emit a PreToolUse allow decision so the call runs without a prompt."""
    print(json.dumps({
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "allow",
            "permissionDecisionReason": reason,
        }
    }))
    return 0
