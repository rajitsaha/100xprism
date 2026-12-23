#!/usr/bin/env python3
"""Run the gate's checks and record a pass for exactly the files they ran on.

The last step of /gate. A pass is recorded only if every command exits 0 and none of them
changed the files, so it is backed by a run and not by a claim. The gate-on-commit hook
(pretooluse-gate.py) then allows that content to be committed and pushed.

Usage:
  python3 gate-pass.py [--repo DIR] -- "npm test" "npm run build"   # run, then record
  python3 gate-pass.py [--repo DIR] --check                         # exit 0 if this content already passed
"""
from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
from hooklib import gate_state_token, read_cache, repo_root, write_cache  # noqa: E402


def fail(message: str) -> int:
    sys.stderr.write(f"gate-pass: {message} Nothing recorded.\n")
    return 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the gate's checks and record a pass.")
    parser.add_argument("--repo", default=".")
    parser.add_argument("--check", action="store_true", help="exit 0 if this content already passed")
    parser.add_argument("commands", nargs="*", help="the checks, one quoted shell command each")
    args = parser.parse_args(argv)

    root = repo_root(args.repo)
    if not root:
        return fail("not inside a git repository.")
    token = gate_state_token(root)
    if not token:
        return fail("git could not read the working tree.")
    if args.check:
        passed = token in read_cache()
        print("gate: passed for this content" if passed else "gate: not passed for this content")
        return 0 if passed else 1
    if not args.commands:
        return fail('give the check commands to run, for example: gate-pass.py -- "npm test".')

    for command in args.commands:
        print(f"▶ {command}", flush=True)
        code = subprocess.run(command, shell=True, cwd=root).returncode
        if code != 0:
            return fail(f"`{command}` failed (exit {code}).")
    if gate_state_token(root) != token:
        return fail("the checks changed files in the repository. Review those changes and run again.")

    write_cache(token)
    print(f"✓ gate pass recorded for {root} ({len(args.commands)} check(s) passed)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
