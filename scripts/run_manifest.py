#!/usr/bin/env python3
"""
run_manifest.py — schema v1 reader/writer for pair-loop runs.

Manifest files live at ~/.100xprism/handoff-runs/<run-id>.json, one per pair-loop
run, written incrementally (atomic rename) by the pair-loop skill so a crashed run
still leaves a usable partial manifest. prism-ledger reads the rounds to work out
what a run cost (see _ledger.py).
"""
import glob
import json
import os
import tempfile
from datetime import datetime, timezone

HOME = os.path.expanduser("~")
RUNS_DIR = os.path.join(HOME, ".100xprism", "handoff-runs")
SCHEMA_VERSION = 1


def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def new_manifest(run_id, task, cwd, branch, coder, reviewer, reviewer_fallback=False):
    return {
        "v": SCHEMA_VERSION, "run_id": run_id, "task": task, "cwd": cwd,
        "branch": branch, "pr": None, "coder": coder, "reviewer": reviewer,
        "reviewer_fallback": reviewer_fallback, "rounds": [],
        "outcome": {"verdict": None, "rounds": 0, "merged": None},
    }


def manifest_path(run_id):
    return os.path.join(RUNS_DIR, f"{run_id}.json")


def save_manifest(manifest):
    os.makedirs(RUNS_DIR, exist_ok=True)
    path = manifest_path(manifest["run_id"])
    fd, tmp = tempfile.mkstemp(dir=RUNS_DIR, prefix=".tmp-")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2)
    os.replace(tmp, path)


def load_manifest(run_id_or_path):
    path = run_id_or_path if str(run_id_or_path).endswith(".json") else manifest_path(run_id_or_path)
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def list_manifests():
    return sorted(glob.glob(os.path.join(RUNS_DIR, "*.json")))


def add_round(manifest, role, tool, session_id=None):
    """Start a new round (paired coder+reviewer rounds share the same `n`;
    a fresh coder round after a reviewer verdict starts the next `n`)."""
    if not manifest["rounds"]:
        n = 1
    else:
        last = manifest["rounds"][-1]
        n = last["n"] if (last["role"] == "coder" and role == "reviewer") else last["n"] + 1
    round_ = {"n": n, "role": role, "tool": tool, "session_id": session_id,
              "started": _now(), "ended": None}
    manifest["rounds"].append(round_)
    save_manifest(manifest)
    return round_


def close_round(manifest, round_, **fields):
    round_["ended"] = _now()
    round_.update(fields)
    save_manifest(manifest)


def close_run(manifest, verdict, merged=None):
    manifest["outcome"] = {
        "verdict": verdict,
        "rounds": manifest["rounds"][-1]["n"] if manifest["rounds"] else 0,
        "merged": merged,
    }
    save_manifest(manifest)
