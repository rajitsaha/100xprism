"""
Codex cost adapter — parses ~/.codex/sessions/**/rollout-*.jsonl.

Verified against a real Codex CLI (v0.142.5) rollout on 2026-07-09: each file is
one session, containing `session_meta` (session_id, cwd), `turn_context`
(per-turn `model`), and `event_msg`/`token_count` events whose
`info.total_token_usage` is a CUMULATIVE running total for the session (non-
decreasing across consecutive events in the sample file — but that was a
single 6-event sample, not a documented API guarantee). Per-event token counts
are therefore deltas between consecutive readings, not the readings
themselves — EXCEPT when a reading's counter is lower than the previous one
(e.g. a context-compaction event resetting `total_token_usage` mid-session),
in which case that reading is treated as a fresh baseline and its own
cumulative values are credited directly, rather than computing a negative
delta against the stale pre-reset baseline (which would silently discard real
usage via clamping).

The first reading of a rollout credits that reading's own usage
(`last_token_usage`), not its running total: a forked sub-agent thread starts
with a counter inherited from the thread it forked from, which that thread
already counted. The same applies after a counter reset.

Sub-agent threads (`session_meta.parent_thread_id`) are their own rollout
files. They carry the root session's `session_id` and are recorded as a
sub-agent contribution (agent id = the thread id) to that session, the way
Claude Code sub-agents are, instead of colliding with the root thread.

Codex's input total includes cache reads and, when reported, cache writes.
The shared pricing module splits that total into the same token buckets used
for Factory turns.
"""
import glob
import json
import os
import sys
from collections import defaultdict

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import _value  # noqa: E402
import pricing  # noqa: E402

from . import Usage, _incremental  # noqa: E402

TOOL = "codex"
HOME = os.path.expanduser("~")
SOURCE_DIR = os.path.join(HOME, ".codex", "sessions")
CACHE_FILE = os.path.join(HOME, ".claude", ".token-dashboard-codex-cache.json")
PARSER_VERSION = 3  # 3: sub-agent threads counted; inherited counters not credited
CACHE_VERSION = 2


def _empty():
    return {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0}


def _add(dst, i, o, cr, cw):
    dst["input"] += i
    dst["output"] += o
    dst["cache_read"] += cr
    dst["cache_write"] += cw


def _parse_records(records, state=None, summary=None):
    """Aggregate one Codex rollout into the same summary shape claude_code.parse_file
    produces (minus fields Codex has no data for: composition, first_fixed,
    subagent/skill attribution)."""
    totals = _empty()
    by_day = defaultdict(_empty)
    by_model = defaultdict(_empty)
    by_day_model = defaultdict(lambda: defaultdict(_empty))
    main_subagent_by_day = defaultdict(lambda: {"main": _empty(), "subagent": _empty()})
    session_id = None
    cwd = None
    current_model = "unknown"
    prev_cum = None
    msgs = 0

    summary = summary or {}
    state = state or {}
    totals = _incremental.restore(totals, summary.get("totals", {}))
    by_day = _incremental.restore(by_day, summary.get("by_day", {}))
    by_model = _incremental.restore(by_model, summary.get("by_model", {}))
    by_day_model = _incremental.restore(by_day_model, summary.get("by_day_model", {}))
    main_subagent_by_day = _incremental.restore(main_subagent_by_day, summary.get("main_subagent_by_day", {}))
    session_id = summary.get("session_id", None)
    agent_id = summary.get("agent_id") or state.get("agent_id")
    cwd = summary.get("cwd", None)
    msgs = summary.get("msgs", 0)
    current_model = state.get("current_model", "unknown")
    prev_cum = state.get("prev_cum", None)
    observed = _incremental.observations(summary)

    for o in records:
        _incremental.observe_activity(observed, o)
        t = o.get("type")
        if t == "session_meta":
            payload = o.get("payload") or {}
            if session_id is None:  # the first session_meta describes this rollout's own thread
                session_id = payload.get("session_id") or payload.get("id")
                if payload.get("parent_thread_id") and payload.get("id"):
                    agent_id = payload["id"]
            cwd = payload.get("cwd") or cwd
            continue
        if t == "turn_context":
            model = (o.get("payload") or {}).get("model")
            if model:
                current_model = model
            continue
        if t != "event_msg":
            continue
        payload = o.get("payload") or {}
        if payload.get("type") != "token_count":
            continue
        last = (payload.get("info") or {}).get("last_token_usage")
        if isinstance(last, dict):
            _incremental.observe_context(observed, last.get("input_tokens"))
        cum = pricing.codex_counters((payload.get("info") or {}).get("total_token_usage"))
        if cum is None:
            continue
        if prev_cum is None or any(cum[key] < prev_cum.get(key, 0) for key in cum):
            # First reading or a counter reset: the running total may include usage
            # inherited from a parent thread, so credit only this reading's own usage.
            delta = pricing.codex_counters(last) if isinstance(last, dict) else None
            delta = cum if delta is None else delta
        else:
            delta = {key: value - prev_cum.get(key, 0) for key, value in cum.items()}
        prev_cum = cum
        if not any(delta.values()):
            continue
        tokens = pricing.normalize_codex_tokens(delta)
        if tokens is None:
            continue
        msgs += 1
        day = (o.get("timestamp") or "")[:10] or "unknown"
        counts = tuple(tokens[key] for key in pricing.TOKEN_KEYS)
        _add(totals, *counts)
        _add(by_model[current_model], *counts)
        _add(by_day[day], *counts)
        _add(by_day_model[day][current_model], *counts)
        _add(main_subagent_by_day[day]["subagent" if agent_id else "main"], *counts)

    aggregate = {
        "totals": totals,
        "by_day": dict(by_day),
        "by_model": dict(by_model),
        "by_day_model": {d: dict(models) for d, models in by_day_model.items()},
        "main_subagent_by_day": {day: dict(buckets) for day, buckets in main_subagent_by_day.items()},
        "comp": {},
        "msgs": msgs,
        "turns": msgs,
        "first_fixed": 0,
        "session_id": session_id,
        "agent_id": agent_id,
        "main_tokens": _empty() if agent_id else dict(totals),
        "subagent_tokens": dict(totals) if agent_id else _empty(),
        "by_skill": {},
        "skill_invocations": {},
        "skill_exact": [],
        "cwd": cwd,
    }
    aggregate.update(observed)
    return aggregate, {"current_model": current_model, "prev_cum": prev_cum, "agent_id": agent_id}


def parse_file(path):
    """Parse a complete transcript with the legacy tolerant foreground behavior."""
    return _parse_records(_incremental.legacy_records(path), state=None)[0]


def parse_incremental(path, offset=0, state=None, summary=None, observer=None):
    """Parse only complete records after a durable binary checkpoint."""
    return _incremental.parse(path, _parse_records, offset, state, summary, observer=observer)


def load_cache():
    try:
        with open(CACHE_FILE) as f:
            c = json.load(f)
        if c.get("version") == CACHE_VERSION:
            return c.get("files", {})
    except Exception:
        pass
    return {}


def save_cache(files):
    try:
        with open(CACHE_FILE, "w") as f:
            json.dump({"version": CACHE_VERSION, "files": files}, f)
    except Exception as e:
        print(f"warning: could not write codex cache: {e}", file=sys.stderr)


def _project_label(cwd):
    return _value.project_label_for_path(cwd) if cwd else "unknown"


def scan(verbose=False, progress=None):
    """Glob + incrementally parse every Codex rollout. Returns [] if Codex has
    never been used locally (no ~/.codex/sessions dir)."""
    if not os.path.isdir(SOURCE_DIR):
        return []
    cache = load_cache()
    paths = glob.glob(os.path.join(SOURCE_DIR, "**", "*.jsonl"), recursive=True)
    new_cache = {}
    reparsed = 0
    processed = 0
    if progress:
        progress(0, len(paths), 0, 0)
    for p in paths:
        try:
            st = os.stat(p)
        except OSError:
            continue
        prev = cache.get(p)
        if prev and prev.get("mtime") == st.st_mtime and prev.get("size") == st.st_size:
            new_cache[p] = prev
            processed += 1
            if progress and (processed == len(paths) or processed % 25 == 0):
                progress(processed, len(paths), reparsed, processed - reparsed)
            continue
        summary = parse_file(p)
        summary["mtime"] = st.st_mtime
        summary["size"] = st.st_size
        cwd = summary.get("cwd")
        summary["project"] = _project_label(cwd)
        summary["projdir"] = (_value.mangle_path(os.path.abspath(os.path.expanduser(cwd)))
                               if cwd else "unknown")
        summary["tool"] = TOOL
        new_cache[p] = summary
        reparsed += 1
        processed += 1
        if progress and (processed == len(paths) or processed % 25 == 0):
            progress(processed, len(paths), reparsed, processed - reparsed)
    save_cache(new_cache)
    if verbose:
        print(f"codex: scanned {len(paths)} rollouts ({reparsed} re-parsed, "
              f"{len(paths) - reparsed} cached)", file=sys.stderr)
    if progress and processed != len(paths):
        progress(len(paths), len(paths), reparsed, max(0, len(paths) - reparsed))
    return list(new_cache.values())


def iter_dir_days(file_summaries):
    for s in file_summaries:
        projdir = s.get("projdir") or ""
        for day, d in (s.get("by_day") or {}).items():
            yield Usage(projdir, day, d.get("input", 0), d.get("output", 0),
                        d.get("cache_read", 0), d.get("cache_write", 0), TOOL)
