"""
Tests for the two hooks.

The Stop hook is where the "every five turns" rule lives, so most of these
tests are about counting and the bookmark. No real process is ever launched:
we pass a fake `spawn` and inspect what it was asked to run.

    python -m unittest test_hooks -v
"""

import io
import json
import os
import tempfile
import unittest
from pathlib import Path

import db
import hook_start
import hook_stop


def turn(text="hello"):
    return {"type": "user", "message": {"role": "user", "content": text}}


def reply(text="ok"):
    return {"type": "assistant",
            "message": {"role": "assistant", "content": [{"type": "text", "text": text}]}}


def tool_result():
    return {"type": "user", "message": {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": "t", "content": "big noisy output"}]}}


class HookTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name) / "store"
        os.environ["TINYMEM_HOME"] = str(self.home)
        self.transcript = Path(self.tmp.name) / "t.jsonl"
        self.spawned = []

    def tearDown(self):
        os.environ.pop("TINYMEM_HOME", None)
        self.tmp.cleanup()

    def write_transcript(self, *objects):
        self.transcript.write_text(
            "\n".join(json.dumps(o) for o in objects), encoding="utf-8"
        )

    def payload(self, **over):
        base = {
            "session_id": "s1",
            "transcript_path": str(self.transcript),
            "cwd": "/myapp",
            "hook_event_name": "Stop",
        }
        base.update(over)
        return base

    def fake_spawn(self, args):
        self.spawned.append(args)

    def stop(self, payload=None):
        return hook_stop.run(payload or self.payload(), spawn=self.fake_spawn)

    def watermark(self):
        conn = db.connect()
        try:
            return db.get_watermark(conn, "s1")
        finally:
            conn.close()


class ReadHookInputTests(unittest.TestCase):
    def test_reads_json(self):
        data = hook_stop.read_hook_input(io.StringIO('{"session_id": "s1"}'))
        self.assertEqual(data, {"session_id": "s1"})

    def test_broken_json_gives_empty_dict(self):
        self.assertEqual(hook_stop.read_hook_input(io.StringIO("not json")), {})

    def test_empty_stdin_gives_empty_dict(self):
        self.assertEqual(hook_stop.read_hook_input(io.StringIO("")), {})

    def test_json_that_is_not_an_object_gives_empty_dict(self):
        self.assertEqual(hook_stop.read_hook_input(io.StringIO("[1,2]")), {})


class StopHookCountingTests(HookTestCase):
    def test_does_nothing_below_the_threshold(self):
        self.write_transcript(turn(), reply(), turn(), reply())
        reason = self.stop()
        self.assertIn("only 2", reason)
        self.assertEqual(self.spawned, [])
        self.assertEqual(self.watermark(), 0)

    def test_fires_at_exactly_five_turns(self):
        self.write_transcript(*[turn(f"q{i}") for i in range(5)])
        reason = self.stop()
        self.assertIn("summarizing 5", reason)
        self.assertEqual(len(self.spawned), 1)

    def test_bookmark_moves_after_firing(self):
        self.write_transcript(*[turn(f"q{i}") for i in range(5)])
        self.stop()
        self.assertEqual(self.watermark(), 5)

    def test_does_not_fire_again_on_the_next_turn(self):
        # The bug we are guarding against: firing every turn once past five.
        self.write_transcript(*[turn(f"q{i}") for i in range(5)])
        self.stop()
        self.write_transcript(*[turn(f"q{i}") for i in range(6)])
        reason = self.stop()
        self.assertIn("only 1", reason)
        self.assertEqual(len(self.spawned), 1)

    def test_fires_again_five_turns_later(self):
        for total, expected_fires in [(5, 1), (6, 1), (9, 1), (10, 2), (14, 2), (15, 3)]:
            self.write_transcript(*[turn(f"q{i}") for i in range(total)])
            self.stop()
            self.assertEqual(len(self.spawned), expected_fires,
                             f"after {total} turns")

    def test_tool_results_do_not_count_as_turns(self):
        # One question plus a lot of tool traffic must not trigger anything.
        entries = [turn("fix the bug")]
        for _ in range(20):
            entries += [reply(), tool_result()]
        self.write_transcript(*entries)
        self.assertIn("only 1", self.stop())
        self.assertEqual(self.spawned, [])

    def test_threshold_is_configurable(self):
        original = hook_stop.TURNS_PER_SUMMARY
        hook_stop.TURNS_PER_SUMMARY = 2
        try:
            self.write_transcript(turn(), turn())
            self.assertIn("summarizing 2", self.stop())
        finally:
            hook_stop.TURNS_PER_SUMMARY = original


class StopHookSpawnTests(HookTestCase):
    def test_spawn_gets_the_old_bookmark_not_the_new_one(self):
        # The job must summarize turns 6-10, not 1-10.
        self.write_transcript(*[turn(f"q{i}") for i in range(5)])
        self.stop()
        self.write_transcript(*[turn(f"q{i}") for i in range(10)])
        self.stop()

        args = self.spawned[-1]
        self.assertEqual(args[args.index("--after") + 1], "5")

    def test_spawn_carries_project_and_session(self):
        self.write_transcript(*[turn(f"q{i}") for i in range(5)])
        self.stop()
        args = self.spawned[0]
        self.assertEqual(args[args.index("--project") + 1], "/myapp")
        self.assertEqual(args[args.index("--session") + 1], "s1")
        self.assertTrue(args[args.index("--transcript") + 1].endswith("t.jsonl"))
        self.assertTrue(args[1].endswith("summarize.py"))

    def test_two_sessions_keep_separate_bookmarks(self):
        self.write_transcript(*[turn(f"q{i}") for i in range(5)])
        self.stop()
        other = self.stop(self.payload(session_id="s2"))
        # s2 has never been summarized, so the same file is still five new turns.
        self.assertIn("summarizing 5", other)


class StopHookSafetyTests(HookTestCase):
    def test_kill_switch_stops_everything(self):
        self.home.mkdir(parents=True, exist_ok=True)
        db.off_switch().touch()
        self.write_transcript(*[turn(f"q{i}") for i in range(20)])
        self.assertEqual(self.stop(), "off")
        self.assertEqual(self.spawned, [])

    def test_missing_transcript_file_is_harmless(self):
        self.assertEqual(self.stop(), "empty transcript")

    def test_empty_payload_is_harmless(self):
        self.assertEqual(hook_stop.run({}, spawn=self.fake_spawn),
                         "incomplete payload")

    def test_partial_payload_is_harmless(self):
        self.assertEqual(
            hook_stop.run({"session_id": "s1"}, spawn=self.fake_spawn),
            "incomplete payload",
        )

    def test_corrupt_transcript_lines_do_not_crash(self):
        self.transcript.write_text(
            "\n".join([json.dumps(turn()), "{broken", json.dumps(turn())]),
            encoding="utf-8",
        )
        self.assertIn("only 2", self.stop())


class StartHookTests(HookTestCase):
    def add_note(self, kind, text, project="/myapp", when="2026-08-29T10:00:00+00:00"):
        conn = db.connect()
        conn.execute(
            "INSERT INTO notes (project, session_id, kind, text, created_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (project, "s1", kind, text, when),
        )
        conn.commit()
        conn.close()

    def start(self, cwd="/myapp"):
        return hook_start.run({"cwd": cwd, "hook_event_name": "SessionStart"})

    def test_empty_database_injects_nothing(self):
        self.assertEqual(self.start(), "")

    def test_notes_are_rendered_with_kind_and_date(self):
        self.add_note("learned", "the timeout was hardcoded")
        out = self.start()
        self.assertIn(hook_start.HEADER, out)
        self.assertIn("[2026-08-29] learned: the timeout was hardcoded", out)

    def test_only_this_project(self):
        self.add_note("changed", "mine", project="/myapp")
        self.add_note("changed", "someone else", project="/other")
        out = self.start()
        self.assertIn("mine", out)
        self.assertNotIn("someone else", out)

    def test_a_project_with_no_notes_injects_nothing(self):
        self.add_note("changed", "mine", project="/myapp")
        self.assertEqual(self.start(cwd="/elsewhere"), "")

    def test_oldest_first_so_it_reads_as_a_story(self):
        self.add_note("changed", "first", when="2026-08-01T10:00:00+00:00")
        self.add_note("changed", "second", when="2026-08-02T10:00:00+00:00")
        out = self.start()
        self.assertLess(out.index("first"), out.index("second"))

    def test_limit_keeps_the_newest(self):
        original = hook_start.NOTE_LIMIT
        hook_start.NOTE_LIMIT = 3
        try:
            for i in range(10):
                self.add_note("changed", f"note {i}",
                              when=f"2026-08-{i + 1:02d}T10:00:00+00:00")
            out = self.start()
            self.assertIn("note 9", out)
            self.assertNotIn("note 0", out)
            self.assertEqual(len(out.splitlines()), 4)  # header + 3
        finally:
            hook_start.NOTE_LIMIT = original

    def test_kill_switch_injects_nothing(self):
        self.add_note("changed", "mine")
        self.home.mkdir(parents=True, exist_ok=True)
        db.off_switch().touch()
        self.assertEqual(self.start(), "")

    def test_missing_cwd_injects_nothing(self):
        self.add_note("changed", "mine")
        self.assertEqual(hook_start.run({}), "")


class WriteOutTests(unittest.TestCase):
    """
    Notes contain whatever the model wrote. Printing must never raise, or
    main() swallows it and the session silently gets no memory at all.
    """

    def test_plain_text(self):
        out = io.StringIO()
        hook_start.write_out("hello", out)
        self.assertEqual(out.getvalue(), "hello\n")

    def test_unicode_on_a_stream_that_cannot_encode_it(self):
        raw = io.BytesIO()
        stream = io.TextIOWrapper(raw, encoding="cp1252", errors="strict")
        hook_start.write_out("timeout — moved → config ✓", stream)
        stream.flush()
        self.assertIn(b"timeout", raw.getvalue())

    def test_ascii_only_stream_still_writes_something(self):
        raw = io.BytesIO()
        stream = io.TextIOWrapper(raw, encoding="ascii", errors="strict")
        hook_start.write_out("café — naïve ✓", stream)
        stream.flush()
        self.assertIn(b"na", raw.getvalue())

    def test_stream_without_reconfigure_is_fine(self):
        class Bare:
            encoding = "utf-8"
            def __init__(self):
                self.text = ""
            def write(self, s):
                self.text += s

        bare = Bare()
        hook_start.write_out("arrows → here", bare)
        self.assertIn("arrows", bare.text)


if __name__ == "__main__":
    unittest.main()
