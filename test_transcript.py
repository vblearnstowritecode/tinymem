"""
Tests for transcript parsing.

The important one is counting turns. Claude Code reuses `"type": "user"` for
tool results, slash commands and injected caveats. If we count those, the
summarizer fires every few seconds instead of every five turns.

    python -m unittest test_transcript -v
"""

import json
import tempfile
import unittest
from pathlib import Path

import transcript as T


def entry(**data) -> T.Entry:
    return T.Entry(line_no=data.pop("line_no", 1), data=data)


def user_turn(text="hello", **extra) -> T.Entry:
    return entry(type="user", message={"role": "user", "content": text}, **extra)


def tool_result(**extra) -> T.Entry:
    return entry(
        type="user",
        message={
            "role": "user",
            "content": [
                {"type": "tool_result", "tool_use_id": "t1", "content": "some output"}
            ],
        },
        **extra,
    )


def assistant(text="", tools=(), **extra) -> T.Entry:
    blocks = []
    for name, args in tools:
        blocks.append({"type": "tool_use", "name": name, "input": args})
    if text:
        blocks.append({"type": "text", "text": text})
    return entry(type="assistant", message={"role": "assistant", "content": blocks}, **extra)


class IsRealUserTurnTests(unittest.TestCase):
    def test_plain_message_is_a_turn(self):
        self.assertTrue(T.is_real_user_turn(user_turn("fix the login bug")))

    def test_text_block_list_is_a_turn(self):
        e = entry(
            type="user",
            message={"role": "user", "content": [{"type": "text", "text": "hi"}]},
        )
        self.assertTrue(T.is_real_user_turn(e))

    def test_tool_result_is_not_a_turn(self):
        self.assertFalse(T.is_real_user_turn(tool_result()))

    def test_meta_message_is_not_a_turn(self):
        self.assertFalse(T.is_real_user_turn(user_turn("caveat", isMeta=True)))

    def test_sidechain_message_is_not_a_turn(self):
        self.assertFalse(T.is_real_user_turn(user_turn("hi", isSidechain=True)))

    def test_assistant_message_is_not_a_turn(self):
        self.assertFalse(T.is_real_user_turn(assistant("sure")))

    def test_other_line_types_are_not_turns(self):
        for kind in ("mode", "system", "attachment", "ai-title", "file-history-delta"):
            self.assertFalse(T.is_real_user_turn(entry(type=kind)), kind)

    def test_empty_message_is_not_a_turn(self):
        self.assertFalse(T.is_real_user_turn(user_turn("")))
        self.assertFalse(T.is_real_user_turn(user_turn("   \n  ")))

    def test_slash_commands_are_not_turns(self):
        for marker in T.COMMAND_MARKERS:
            self.assertFalse(T.is_real_user_turn(user_turn(marker + "clear")), marker)

    def test_leading_whitespace_before_a_command_still_skipped(self):
        self.assertFalse(T.is_real_user_turn(user_turn("\n  <command-name>/model")))

    def test_a_message_that_merely_mentions_a_marker_is_still_a_turn(self):
        e = user_turn("what does <command-name> mean in the transcript?")
        self.assertTrue(T.is_real_user_turn(e))


def queued(text="typed while claude was busy", **extra) -> T.Entry:
    """How a mid-turn message is recorded: an attachment, not a user line."""
    return entry(
        type="attachment",
        attachment={"type": "queued_command", "prompt": text},
        **extra,
    )


class QueuedMessageTests(unittest.TestCase):
    def test_queued_message_counts_as_a_turn(self):
        self.assertTrue(T.is_real_user_turn(queued()))

    def test_queued_text_is_readable(self):
        self.assertEqual(T._text_of(queued("add a readme")), "add a readme")

    def test_queue_operation_bookkeeping_is_not_a_turn(self):
        # These sit either side of the attachment. Counting them would
        # record the same message three times.
        for op in ("enqueue", "remove"):
            e = entry(type="queue-operation", operation=op, content="add a readme")
            self.assertFalse(T.is_real_user_turn(e), op)

    def test_other_attachments_are_not_turns(self):
        e = entry(type="attachment", attachment={"type": "file", "path": "a.txt"})
        self.assertFalse(T.is_real_user_turn(e))

    def test_sidechain_queued_message_is_not_a_turn(self):
        self.assertFalse(T.is_real_user_turn(queued(isSidechain=True)))

    def test_malformed_attachment_does_not_crash(self):
        for bad in (None, "string", [], {}, {"type": "queued_command"}):
            e = entry(type="attachment", attachment=bad)
            self.assertFalse(T.is_real_user_turn(e), repr(bad))

    def test_queued_message_appears_in_the_digest(self):
        out = T.digest([queued("add a readme", line_no=1)])
        self.assertIn("USER: add a readme", out)

    def test_a_queued_message_is_counted_exactly_once(self):
        # The real shape: enqueue, the attachment, then remove.
        entries = [
            entry(line_no=1, type="queue-operation", operation="enqueue",
                  content="add a readme"),
            queued("add a readme", line_no=2),
            entry(line_no=3, type="queue-operation", operation="remove",
                  content="add a readme", reason="absorbed_mid_turn"),
        ]
        self.assertEqual(T.count_turns(entries), 1)


class CountTurnsTests(unittest.TestCase):
    def setUp(self):
        # A realistic mix: one real question, then tool traffic, then another.
        self.entries = [
            entry(line_no=1, type="mode"),
            user_turn("caveat", line_no=2, isMeta=True),
            user_turn("fix the login bug", line_no=3),
            assistant(tools=[("Grep", {"pattern": "timeout"})], line_no=4),
            tool_result(line_no=5),
            assistant(tools=[("Edit", {"file_path": "auth.js"})], line_no=6),
            tool_result(line_no=7),
            assistant("done", line_no=8),
            user_turn("now the tests", line_no=9),
            assistant("ok", line_no=10),
        ]

    def test_counts_only_real_turns(self):
        self.assertEqual(T.count_turns(self.entries), 2)

    def test_watermark_excludes_earlier_lines(self):
        self.assertEqual(T.count_turns(self.entries, after_line=3), 1)
        self.assertEqual(T.count_turns(self.entries, after_line=9), 0)

    def test_watermark_is_exclusive(self):
        # after_line=2 must still include the turn on line 3.
        self.assertEqual(T.count_turns(self.entries, after_line=2), 2)

    def test_empty_transcript(self):
        self.assertEqual(T.count_turns([]), 0)

    def test_last_line_no(self):
        self.assertEqual(T.last_line_no(self.entries), 10)
        self.assertEqual(T.last_line_no([]), 0)


class LoadTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "t.jsonl"

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, *raw_lines):
        self.path.write_text("\n".join(raw_lines), encoding="utf-8")

    def test_missing_file_gives_empty_list(self):
        self.assertEqual(T.load(self.path), [])

    def test_line_numbers_are_one_based(self):
        self.write(json.dumps({"type": "mode"}), json.dumps({"type": "user"}))
        entries = T.load(self.path)
        self.assertEqual([e.line_no for e in entries], [1, 2])

    def test_blank_lines_are_skipped_but_still_counted(self):
        self.write(json.dumps({"type": "mode"}), "", json.dumps({"type": "user"}))
        entries = T.load(self.path)
        self.assertEqual([e.line_no for e in entries], [1, 3])

    def test_half_written_last_line_is_ignored(self):
        # Claude Code may be mid-write while our hook reads.
        self.write(json.dumps({"type": "mode"}), '{"type": "user", "mess')
        entries = T.load(self.path)
        self.assertEqual(len(entries), 1)

    def test_non_dict_json_is_ignored(self):
        self.write(json.dumps([1, 2, 3]), json.dumps({"type": "user"}))
        self.assertEqual(len(T.load(self.path)), 1)

    def test_reads_a_realistic_file_end_to_end(self):
        self.write(
            json.dumps({"type": "mode", "mode": "normal"}),
            json.dumps({"type": "user", "isMeta": True,
                        "message": {"role": "user", "content": "<local-command-caveat>x"}}),
            json.dumps({"type": "user",
                        "message": {"role": "user", "content": "fix the login bug"}}),
            json.dumps({"type": "assistant",
                        "message": {"role": "assistant", "content": [
                            {"type": "tool_use", "name": "Edit",
                             "input": {"file_path": "auth.js"}}]}}),
            json.dumps({"type": "user",
                        "message": {"role": "user", "content": [
                            {"type": "tool_result", "tool_use_id": "t", "content": "ok"}]}}),
        )
        entries = T.load(self.path)
        self.assertEqual(len(entries), 5)
        self.assertEqual(T.count_turns(entries), 1)


class DigestTests(unittest.TestCase):
    def setUp(self):
        self.entries = [
            user_turn("fix the login bug", line_no=1),
            assistant(tools=[("Grep", {"pattern": "timeout"})], line_no=2),
            tool_result(line_no=3),
            assistant("bumped it to 120s", tools=[("Edit", {"file_path": "auth.js"})],
                      line_no=4),
            user_turn("now the tests", line_no=5),
        ]

    def test_includes_user_tools_and_replies(self):
        out = T.digest(self.entries)
        self.assertIn("USER: fix the login bug", out)
        self.assertIn("TOOL: Grep timeout", out)
        self.assertIn("TOOL: Edit auth.js", out)
        self.assertIn("CLAUDE: bumped it to 120s", out)

    def test_leaves_out_raw_tool_results(self):
        # Raw output is the noise we are trying to avoid paying for.
        self.assertNotIn("some output", T.digest(self.entries))

    def test_respects_the_watermark(self):
        out = T.digest(self.entries, after_line=4)
        self.assertNotIn("fix the login bug", out)
        self.assertIn("now the tests", out)

    def test_skips_sidechains(self):
        entries = self.entries + [user_turn("subagent chatter", line_no=6,
                                            isSidechain=True)]
        self.assertNotIn("subagent chatter", T.digest(entries))

    def test_long_messages_are_clipped(self):
        entries = [user_turn("x" * 5000, line_no=1)]
        out = T.digest(entries, per_message=100)
        self.assertLess(len(out), 300)
        self.assertIn("...", out)

    def test_whole_digest_is_capped_and_keeps_the_end(self):
        entries = [user_turn(f"turn number {i}", line_no=i) for i in range(1, 400)]
        out = T.digest(entries, max_chars=500)
        self.assertLessEqual(len(out), 500 + len("... (earlier turns trimmed)\n"))
        self.assertIn("turn number 399", out)
        self.assertNotIn("turn number 1 ", out)

    def test_empty_input_gives_empty_string(self):
        self.assertEqual(T.digest([]), "")


if __name__ == "__main__":
    unittest.main()
