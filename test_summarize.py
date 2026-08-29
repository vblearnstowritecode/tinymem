"""
Tests for the synthesis step.

No real `claude -p` calls here -- we pass a fake `ask` function, so the suite
is fast, free and offline. There is one opt-in live test at the bottom.

    python -m unittest test_summarize -v
"""

import os
import tempfile
import unittest
from pathlib import Path

import db
import summarize as S


class ParseBulletsTests(unittest.TestCase):
    def test_plain_output(self):
        out = "changed: bumped auth timeout to 120s\nlearned: it was hardcoded"
        self.assertEqual(
            S.parse_bullets(out),
            [("changed", "bumped auth timeout to 120s"),
             ("learned", "it was hardcoded")],
        )

    def test_markdown_bullets_are_tolerated(self):
        out = "- changed: a\n* learned: b\n• next: c"
        self.assertEqual(
            S.parse_bullets(out),
            [("changed", "a"), ("learned", "b"), ("next", "c")],
        )

    def test_bold_is_stripped(self):
        self.assertEqual(S.parse_bullets("**changed:** a"), [("changed", "a")])

    def test_capitals_are_fine(self):
        self.assertEqual(S.parse_bullets("Changed: a\nLEARNED: b"),
                         [("changed", "a"), ("learned", "b")])

    def test_unknown_labels_are_dropped(self):
        # A junk note costs context in every future session, so drop it.
        self.assertEqual(S.parse_bullets("summary: blah\nchanged: a"),
                         [("changed", "a")])

    def test_prose_without_a_label_is_dropped(self):
        self.assertEqual(S.parse_bullets("Here is what happened today."), [])

    def test_colons_inside_the_text_survive(self):
        self.assertEqual(
            S.parse_bullets("learned: the rule is: never trust the count"),
            [("learned", "the rule is: never trust the count")],
        )

    def test_empty_text_after_label_is_dropped(self):
        self.assertEqual(S.parse_bullets("changed:\nlearned:   "), [])

    def test_nothing_sentinel_yields_no_bullets(self):
        self.assertEqual(S.parse_bullets("NOTHING"), [])

    def test_empty_and_none(self):
        self.assertEqual(S.parse_bullets(""), [])
        self.assertEqual(S.parse_bullets(None), [])

    def test_preamble_and_trailing_chatter_are_ignored(self):
        out = (
            "Sure! Here are the notes:\n\n"
            "changed: moved timeout into config.json\n"
            "next: delete the old env var\n\n"
            "Let me know if you want more detail."
        )
        self.assertEqual(
            S.parse_bullets(out),
            [("changed", "moved timeout into config.json"),
             ("next", "delete the old env var")],
        )


class BuildPromptTests(unittest.TestCase):
    def test_prompt_carries_project_and_digest(self):
        prompt = S.build_prompt("/myapp", "USER: fix the login bug")
        self.assertIn("/myapp", prompt)
        self.assertIn("USER: fix the login bug", prompt)

    def test_prompt_names_every_kind(self):
        prompt = S.build_prompt("/myapp", "x")
        for kind in S.KINDS:
            self.assertIn(kind + ":", prompt)

    def test_braces_in_the_digest_do_not_break_formatting(self):
        # Transcripts are full of JSON. str.format would choke on a naive impl.
        digest = 'USER: what does {"type": "user"} mean?'
        self.assertIn(digest, S.build_prompt("/myapp", digest))


class SaveTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["TINYMEM_HOME"] = str(Path(self.tmp.name) / "store")

    def tearDown(self):
        os.environ.pop("TINYMEM_HOME", None)
        self.tmp.cleanup()

    def rows(self):
        conn = db.connect()
        try:
            return conn.execute(
                "SELECT project, session_id, kind, text FROM notes ORDER BY id"
            ).fetchall()
        finally:
            conn.close()

    def test_save_writes_one_row_per_bullet(self):
        conn = db.connect()
        n = S.save(conn, "/myapp", "s1",
                   [("changed", "a"), ("learned", "b")])
        conn.close()
        self.assertEqual(n, 2)
        self.assertEqual(len(self.rows()), 2)

    def test_save_stamps_project_and_session(self):
        conn = db.connect()
        S.save(conn, "/myapp", "s1", [("changed", "a")])
        conn.close()
        self.assertEqual(self.rows()[0][:3], ("/myapp", "s1", "changed"))

    def test_save_of_nothing_writes_nothing(self):
        conn = db.connect()
        self.assertEqual(S.save(conn, "/myapp", "s1", []), 0)
        conn.close()
        self.assertEqual(self.rows(), [])

    def test_created_at_is_utc_iso(self):
        conn = db.connect()
        S.save(conn, "/myapp", "s1", [("changed", "a")])
        stamp = conn.execute("SELECT created_at FROM notes").fetchone()[0]
        conn.close()
        self.assertRegex(stamp, r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+00:00$")


class SummarizeAndSaveTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["TINYMEM_HOME"] = str(Path(self.tmp.name) / "store")

    def tearDown(self):
        os.environ.pop("TINYMEM_HOME", None)
        self.tmp.cleanup()

    def count(self):
        conn = db.connect()
        try:
            return conn.execute("SELECT count(*) FROM notes").fetchone()[0]
        finally:
            conn.close()

    def test_happy_path(self):
        fake = lambda prompt: "changed: a\nlearned: b\nnext: c"
        n = S.summarize_and_save("/myapp", "s1", "USER: hi", ask=fake)
        self.assertEqual(n, 3)
        self.assertEqual(self.count(), 3)

    def test_empty_digest_never_calls_the_model(self):
        calls = []
        def spy(prompt):
            calls.append(prompt)
            return "changed: a"
        self.assertEqual(S.summarize_and_save("/myapp", "s1", "   ", ask=spy), 0)
        self.assertEqual(calls, [])

    def test_model_failure_writes_nothing(self):
        self.assertEqual(
            S.summarize_and_save("/myapp", "s1", "USER: hi", ask=lambda p: ""), 0
        )
        self.assertEqual(self.count(), 0)

    def test_nothing_worth_saving_writes_nothing(self):
        self.assertEqual(
            S.summarize_and_save("/myapp", "s1", "USER: hi",
                                 ask=lambda p: "NOTHING"), 0
        )
        self.assertEqual(self.count(), 0)

    def test_digest_reaches_the_model(self):
        seen = {}
        def spy(prompt):
            seen["prompt"] = prompt
            return "changed: a"
        S.summarize_and_save("/myapp", "s1", "USER: fix the login bug", ask=spy)
        self.assertIn("fix the login bug", seen["prompt"])


class RunClaudeTests(unittest.TestCase):
    def test_missing_cli_returns_empty_string(self):
        import shutil
        original = shutil.which
        shutil.which = lambda name: None
        try:
            self.assertEqual(S.run_claude("hi"), "")
        finally:
            shutil.which = original


@unittest.skipUnless(os.environ.get("TINYMEM_LIVE"), "set TINYMEM_LIVE=1 to run")
class LiveClaudeTests(unittest.TestCase):
    """A real `claude -p` call. Slow and costs tokens, so it is opt-in."""

    def test_real_model_returns_parseable_bullets(self):
        digest = (
            "USER: the login times out after 30 seconds, fix it\n"
            "  TOOL: Grep timeout\n"
            "  TOOL: Read auth.js\n"
            "CLAUDE: the 30s limit is hardcoded in auth.js line 12\n"
            "  TOOL: Edit auth.js\n"
            "CLAUDE: bumped it to 120s\n"
            "USER: the tests fail now\n"
            "  TOOL: Bash npm test\n"
            "CLAUDE: auth.test.js still expects 30s, I updated it. All green.\n"
            "USER: shouldn't this live in config?\n"
            "CLAUDE: agreed, that is the real fix. Not done yet.\n"
        )
        out = S.run_claude(S.build_prompt("/myapp", digest))
        bullets = S.parse_bullets(out)
        print("\n--- live model output ---\n" + out.strip())
        print("--- parsed ---")
        for kind, text in bullets:
            print(f"  {kind:8} {text}")
        self.assertTrue(bullets, "model returned nothing parseable")
        self.assertTrue(all(k in S.KINDS for k, _ in bullets))


if __name__ == "__main__":
    unittest.main()
