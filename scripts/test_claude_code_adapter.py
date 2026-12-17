#!/usr/bin/env python3
import io
import json
import os
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "adapters"))
import adapters.claude_code as claude_code


def _line(role, content, usage=None, session_id="s1", ts="2026-07-09T10:00:00Z",
          is_sidechain=False, attribution_skill=None):
    msg = {"role": role, "content": content, "model": "claude-sonnet-4-5-20251001"}
    if usage:
        msg["usage"] = usage
    o = {"type": role, "message": msg, "sessionId": session_id, "timestamp": ts,
         "isSidechain": is_sidechain}
    if attribution_skill:
        o["attributionSkill"] = attribution_skill
    return json.dumps(o) + "\n"


class TestClaudeCodeAdapter(unittest.TestCase):
    def _write(self, lines):
        fd, path = tempfile.mkstemp(suffix=".jsonl")
        with os.fdopen(fd, "w") as f:
            f.writelines(lines)
        self.addCleanup(os.remove, path)
        return path

    def test_basic_token_aggregation(self):
        path = self._write([
            _line("user", "hi", usage=None),
            _line("assistant", "hello", usage={"input_tokens": 100, "output_tokens": 50,
                                                "cache_read_input_tokens": 10,
                                                "cache_creation_input_tokens": 5}),
        ])
        s = claude_code.parse_file(path)
        self.assertEqual(s["totals"], {"input": 100, "output": 50, "cache_read": 10, "cache_write": 5})
        self.assertEqual(s["session_id"], "s1")

    def test_sidechain_tokens_split_from_main(self):
        path = self._write([
            _line("assistant", "main work", usage={"input_tokens": 100, "output_tokens": 10,
                                                     "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0},
                  is_sidechain=False),
            _line("assistant", "subagent work", usage={"input_tokens": 40, "output_tokens": 5,
                                                         "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0},
                  is_sidechain=True),
        ])
        s = claude_code.parse_file(path)
        self.assertEqual(s["main_tokens"]["input"], 100)
        self.assertEqual(s["subagent_tokens"]["input"], 40)

    def test_attribution_skill_is_used_directly(self):
        path = self._write([
            _line("assistant", "doing skill work", usage={"input_tokens": 200, "output_tokens": 20,
                                                            "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0},
                  attribution_skill="superpowers:brainstorming"),
        ])
        s = claude_code.parse_file(path)
        self.assertEqual(s["by_skill"]["superpowers:brainstorming"]["input"], 200)
        self.assertIn("superpowers:brainstorming", s["skill_exact"])
        self.assertEqual(s["skill_invocations"]["superpowers:brainstorming"], 1)

    def test_command_name_fallback_segments_when_no_attribution_skill(self):
        path = self._write([
            _line("user", "<command-name>/model</command-name>\n<command-message>model</command-message>"),
            _line("assistant", "switched model", usage={"input_tokens": 30, "output_tokens": 5,
                                                          "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}),
        ])
        s = claude_code.parse_file(path)
        self.assertEqual(s["by_skill"]["/model"]["input"], 30)
        self.assertNotIn("/model", s["skill_exact"])

    def test_attribution_skill_interrupts_marker_segment_then_marker_resumes(self):
        # A `<command-name>` marker opens a boundary-heuristic segment. A line
        # with a real `attributionSkill` in the middle of that segment must be
        # credited exactly to its own skill (not the marker), and must NOT
        # clear the carried-forward marker state — the marker resumes crediting
        # on the next line that has no attributionSkill and no new marker.
        path = self._write([
            _line("user", "<command-name>/model</command-name>\n<command-message>model</command-message>"),
            _line("assistant", "switched model", usage={"input_tokens": 30, "output_tokens": 3,
                                                          "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}),
            _line("assistant", "invoking skill", usage={"input_tokens": 200, "output_tokens": 20,
                                                          "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0},
                  attribution_skill="superpowers:brainstorming"),
            _line("assistant", "back to model work", usage={"input_tokens": 15, "output_tokens": 2,
                                                              "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}),
        ])
        s = claude_code.parse_file(path)
        # exact-attribution line goes only to its own skill's bucket
        self.assertEqual(s["by_skill"]["superpowers:brainstorming"]["input"], 200)
        self.assertIn("superpowers:brainstorming", s["skill_exact"])
        # the marker's bucket is unaffected by the attributionSkill line's usage
        # and resumes on the line after it: 30 (before) + 15 (after) = 45
        self.assertEqual(s["by_skill"]["/model"]["input"], 45)
        self.assertNotIn("/model", s["skill_exact"])

    def test_two_command_markers_in_sequence_second_marker_takes_over(self):
        # Two different `<command-name>` markers appear one after another;
        # usage after the second marker must go to the second marker's key,
        # not leak into the first marker's bucket.
        path = self._write([
            _line("user", "<command-name>/model</command-name>\n<command-message>model</command-message>"),
            _line("assistant", "switched model", usage={"input_tokens": 10, "output_tokens": 1,
                                                          "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}),
            _line("user", "<command-name>/commit</command-name>\n<command-message>commit</command-message>"),
            _line("assistant", "committing", usage={"input_tokens": 25, "output_tokens": 4,
                                                      "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}),
        ])
        s = claude_code.parse_file(path)
        self.assertEqual(s["by_skill"]["/model"]["input"], 10)
        self.assertEqual(s["by_skill"]["/commit"]["input"], 25)
        self.assertNotIn("/commit", s["skill_exact"])
        self.assertNotIn("/model", s["skill_exact"])

    def test_by_day_model_breakdown(self):
        path = self._write([
            _line("assistant", "x", usage={"input_tokens": 10, "output_tokens": 1,
                                            "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0},
                  ts="2026-07-09T10:00:00Z"),
        ])
        s = claude_code.parse_file(path)
        self.assertEqual(s["by_day_model"]["2026-07-09"]["claude-sonnet-4-5-20251001"]["input"], 10)

    def test_scan_adds_metadata_and_caches(self):
        tmp = tempfile.mkdtemp()
        proj_dir = os.path.join(tmp, "-Users-x-proj")
        os.makedirs(proj_dir)
        path = os.path.join(proj_dir, "sess1.jsonl")
        with open(path, "w") as f:
            f.write(_line("assistant", "x", usage={"input_tokens": 10, "output_tokens": 1,
                                                     "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}))
        orig_source, orig_cache = claude_code.SOURCE_DIR, claude_code.CACHE_FILE
        claude_code.SOURCE_DIR = tmp
        claude_code.CACHE_FILE = os.path.join(tmp, "cache.json")
        try:
            summaries = claude_code.scan(verbose=False)
            self.assertEqual(len(summaries), 1)
            self.assertEqual(summaries[0]["tool"], "claude-code")
            self.assertEqual(summaries[0]["projdir"], "-Users-x-proj")
            # second scan should hit cache (mtime/size unchanged) and return identical data
            summaries2 = claude_code.scan(verbose=False)
            self.assertEqual(summaries2[0]["totals"], summaries[0]["totals"])
        finally:
            claude_code.SOURCE_DIR, claude_code.CACHE_FILE = orig_source, orig_cache



def _response_line(msg_id, request_id, usage, block="text", session_id="s1", **extra):
    o = {"type": "assistant", "sessionId": session_id, "requestId": request_id,
         "timestamp": "2026-12-17T10:00:00Z",
         "message": {"id": msg_id, "role": "assistant", "model": "claude-opus-5-5",
                     "content": [{"type": block, block: "x"}], "usage": usage}}
    o.update(extra)
    return json.dumps(o) + "\n"


USAGE = {"input_tokens": 2, "output_tokens": 172, "cache_read_input_tokens": 30979,
         "cache_creation_input_tokens": 0}


class TestUsageCountedOncePerResponse(unittest.TestCase):
    """Claude Code writes one API response as one line per content block, each
    repeating the full usage; forks copy earlier turns marked forkedFrom."""

    def _parse(self, lines):
        fd, path = tempfile.mkstemp(suffix=".jsonl")
        with os.fdopen(fd, "w") as f:
            f.writelines(lines)
        self.addCleanup(os.remove, path)
        return claude_code.parse_file(path)

    def test_split_response_lines_count_once(self):
        s = self._parse([_response_line("msg_1", "req_1", USAGE, "thinking"),
                         _response_line("msg_1", "req_1", USAGE, "text")])
        self.assertEqual(s["totals"], {"input": 2, "output": 172, "cache_read": 30979, "cache_write": 0})
        self.assertEqual(s["msgs"], 1)
        self.assertEqual(s["by_day_model"]["2026-12-17"]["claude-opus-5-5"]["output"], 172)

    def test_later_line_of_a_response_credits_only_growth(self):
        partial = dict(USAGE, output_tokens=40)
        s = self._parse([_response_line("msg_1", "req_1", partial, "thinking"),
                         _response_line("msg_1", "req_1", USAGE, "text"),
                         _response_line("msg_2", "req_2", USAGE)])
        self.assertEqual(s["totals"]["output"], 344)
        self.assertEqual(s["totals"]["cache_read"], 61958)
        self.assertEqual(s["msgs"], 2)

    def test_forked_copies_are_not_counted(self):
        fork = {"forkedFrom": {"sessionId": "orig", "messageUuid": "u"}, "requestSessionId": "orig"}
        s = self._parse([_response_line("msg_old", "req_old", USAGE, session_id="fork", **fork),
                         _response_line("msg_new", "req_new", USAGE, session_id="fork")])
        self.assertEqual(s["totals"]["output"], 172)
        self.assertEqual(s["msgs"], 1)

    def test_split_response_across_incremental_checkpoints(self):
        first, state = claude_code._parse_records([json.loads(_response_line("msg_1", "req_1", USAGE, "thinking"))])
        second, _ = claude_code._parse_records([json.loads(_response_line("msg_1", "req_1", USAGE, "text"))],
                                               state=json.loads(json.dumps(state)), summary=first)
        self.assertEqual(second["totals"]["output"], 172)
        self.assertEqual(second["msgs"], 1)


if __name__ == "__main__":
    unittest.main()


class TestEdgePaths(unittest.TestCase):
    """Content shapes, cache failures and scan reporting that real logs rarely hit."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.saved = (claude_code.SOURCE_DIR, claude_code.CACHE_FILE, claude_code.RECENT_RESPONSES)
        claude_code.SOURCE_DIR = os.path.join(self.tmp, "projects")
        claude_code.CACHE_FILE = os.path.join(self.tmp, "cache.json")

    def tearDown(self):
        claude_code.SOURCE_DIR, claude_code.CACHE_FILE, claude_code.RECENT_RESPONSES = self.saved

    def test_classify_counts_every_content_shape(self):
        comp = {key: 0 for key in ("model_output", "prompts", "code_authored", "tool_calls",
                                   "files_read", "logs", "other_results")}
        names = {"r": "Read", "b": "Bash", "o": "WebFetch"}
        claude_code._classify("user", ["abc", 7, {"type": "tool_result", "tool_use_id": "r",
                                                   "content": [{"text": "1234"}, "skip"]},
                                       {"type": "tool_result", "tool_use_id": "b", "content": "12345"},
                                       {"type": "tool_result", "tool_use_id": "o", "content": {"k": 1}}],
                              comp, names)
        claude_code._classify("assistant", {"not": "a list"}, comp, names)
        self.assertEqual((comp["prompts"], comp["files_read"], comp["logs"]), (3, 4, 5))
        self.assertEqual(comp["other_results"], len(json.dumps({"k": 1})))
        self.assertEqual(claude_code._extract_text(None), "")

    def test_only_recent_responses_are_remembered(self):
        claude_code.RECENT_RESPONSES = 2
        path = os.path.join(self.tmp, "s.jsonl")
        with open(path, "w") as f:
            for n in range(4):
                f.write(_response_line(f"msg_{n}", f"req_{n}", USAGE))
        state = claude_code.parse_incremental(path)["state"]
        self.assertEqual(list(state["responses"]), ["msg_2|req_2", "msg_3|req_3"])

    def test_cache_that_is_not_an_object_is_ignored(self):
        with open(claude_code.CACHE_FILE, "w") as f:
            f.write("[]")
        with unittest.mock.patch("sys.stderr", new_callable=io.StringIO) as err:
            self.assertEqual(claude_code.load_cache(), {})
        self.assertIn("cache root is not an object", err.getvalue())

    def test_unwritable_cache_warns_and_continues(self):
        claude_code.CACHE_FILE = os.path.join(self.tmp, "missing-dir", "cache.json")
        with unittest.mock.patch("sys.stderr", new_callable=io.StringIO) as err:
            claude_code.save_cache({})
        self.assertIn("could not write claude_code cache", err.getvalue())

    def test_scan_survives_missing_and_vanishing_files_and_reports_progress(self):
        self.assertEqual(claude_code.scan(), [])  # no projects folder at all
        project = os.path.join(claude_code.SOURCE_DIR, "-Users-x-proj")
        os.makedirs(project)
        with open(os.path.join(project, "a.jsonl"), "w") as f:
            f.write(_response_line("m", "r", USAGE))
        os.symlink(os.path.join(self.tmp, "gone.jsonl"), os.path.join(project, "dangling.jsonl"))
        calls = []
        with unittest.mock.patch("sys.stderr", new_callable=io.StringIO) as err, \
                unittest.mock.patch.object(claude_code, "FULL_SCAN_SECONDS", 0):
            summaries = claude_code.scan(verbose=True, progress=lambda *a: calls.append(a))
        self.assertEqual(len(summaries), 1)
        self.assertIn("1 re-parsed", err.getvalue())
        self.assertEqual(calls[0], (0, 2, 0, 0))
        self.assertEqual(calls[-1], (2, 2, 1, 1))

    def test_scan_reports_progress_every_200_parses(self):
        project = os.path.join(claude_code.SOURCE_DIR, "-Users-x-proj")
        os.makedirs(project)
        for n in range(200):
            with open(os.path.join(project, f"{n}.jsonl"), "w") as f:
                f.write(_response_line(f"m{n}", f"r{n}", USAGE, session_id=f"s{n}"))
        with unittest.mock.patch("sys.stderr", new_callable=io.StringIO) as err:
            claude_code.scan(verbose=True)
        self.assertIn("parsed 200 new/changed claude transcripts", err.getvalue())

    def test_scan_skips_a_project_that_cannot_be_read(self):
        os.makedirs(os.path.join(claude_code.SOURCE_DIR, "p"))
        real = os.scandir

        class Entry:
            def __init__(self, entry):
                self.entry, self.path = entry, entry.path

            def is_dir(self):
                return True

            def stat(self):
                raise OSError("gone")

        with unittest.mock.patch.object(claude_code.os, "scandir", lambda d: [Entry(e) for e in real(d)]):
            self.assertEqual(claude_code.scan(), [])
