"""Ask prism-ledger what a pair-loop run cost and which models its sessions used.

prism-ledger owns the log parsers and the price table. pair-loop works without it, but cannot
measure spend or compare models; callers must say so rather than assume zero cost or independence.
"""
import json
import os
import shutil
import subprocess

INSTALL_HINT = ("Install or update it: `uv tool install --upgrade prism-ledger` "
                "(or `pipx install --force prism-ledger`).")
TIMEOUT_SECONDS = 600  # the first scan of a long history can take minutes; later ones take about a second


class Unavailable(RuntimeError):
    """prism-ledger is missing, too old, or could not read the logs."""


def _binary():
    # uv and pipx install here, which a tool started from the desktop may not have on PATH.
    local = os.path.join(os.path.expanduser("~"), ".local", "bin", "prism-ledger")
    return shutil.which("prism-ledger") or (local if os.access(local, os.X_OK) else None)


def run_cost(manifest):
    """{"total", "coder", "reviewer", "sessions": {id: {"model", "cost_usd"}}} for these rounds."""
    binary = _binary()
    if not binary:
        raise Unavailable(f"prism-ledger is not installed. {INSTALL_HINT}")
    try:
        result = subprocess.run([binary, "run-cost"], input=json.dumps(manifest), capture_output=True,
                                text=True, timeout=TIMEOUT_SECONDS)
    except (OSError, subprocess.SubprocessError) as exc:
        raise Unavailable(f"prism-ledger did not answer ({type(exc).__name__}).") from exc
    if result.returncode != 0:
        lines = (result.stderr or "").strip().splitlines()
        reason = lines[-1] if lines else f"exit {result.returncode}"
        raise Unavailable(f"prism-ledger run-cost failed: {reason}. {INSTALL_HINT}")
    try:
        answer = json.loads(result.stdout)
        float(answer["total"])
        dict(answer["sessions"])
    except (ValueError, KeyError, TypeError) as exc:
        raise Unavailable("prism-ledger run-cost gave an answer pair-loop does not understand.") from exc
    return answer
