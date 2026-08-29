"""
The whole loop, for real.

Unit tests fake the model and fake the process launch. This one does not:
it runs hook_stop.py as an actual subprocess, lets it detach an actual
summarize job, waits for a real `claude -p` call to land notes in a real
database, then runs hook_start.py and checks the notes come back.

It costs a few tokens and takes ~15 seconds, so it is opt-in:

    TINYMEM_LIVE=1 python -m unittest test_end_to_end -v
"""

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

import db

HERE = Path(__file__).resolve().parent


def turn(text):
    return {"type": "user", "message": {"role": "user", "content": text}}


def reply(text, tools=()):
    blocks = [{"type": "tool_use", "name": n, "input": a} for n, a in tools]
    blocks.append({"type": "text", "text": text})
    return {"type": "assistant", "message": {"role": "assistant", "content": blocks}}


def tool_result(text="output"):
    return {"type": "user", "message": {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": "t", "content": text}]}}


CONVERSATION = [
    turn("the login times out after 30 seconds, fix it"),
    reply("looking", tools=[("Grep", {"pattern": "timeout"})]),
    tool_result("auth.js:12"),
    reply("it is hardcoded in auth.js line 12", tools=[("Read", {"file_path": "auth.js"})]),
    tool_result("const TIMEOUT = 30000"),
    turn("bump it to two minutes"),
    reply("done", tools=[("Edit", {"file_path": "auth.js"})]),
    turn("the tests fail now"),
    reply("auth.test.js expected 30s, updated it",
          tools=[("Bash", {"command": "npm test"})]),
    tool_result("2 failed"),
    turn("shouldn't this live in config.json?"),
    reply("agreed, that is the real fix, but I have not done it yet"),
    turn("leave it for tomorrow"),
    reply("ok"),
]


@unittest.skipUnless(os.environ.get("TINYMEM_LIVE"), "set TINYMEM_LIVE=1 to run")
class EndToEndTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name) / "store"
        self.project = str(Path(self.tmp.name) / "myapp")
        self.transcript = Path(self.tmp.name) / "session.jsonl"
        self.transcript.write_text(
            "\n".join(json.dumps(o) for o in CONVERSATION), encoding="utf-8"
        )
        # The detached child inherits this, so it writes to the same place.
        self.env = dict(os.environ, TINYMEM_HOME=str(self.home))

    def tearDown(self):
        self.tmp.cleanup()

    def run_hook(self, script, payload):
        """Run a hook the way Claude Code does: JSON on stdin."""
        started = time.time()
        done = subprocess.run(
            [sys.executable, str(HERE / script)],
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            env=self.env,
            timeout=60,
        )
        return done, time.time() - started

    def notes(self):
        os.environ["TINYMEM_HOME"] = str(self.home)
        try:
            conn = db.connect()
            try:
                return conn.execute(
                    "SELECT kind, text FROM notes ORDER BY id"
                ).fetchall()
            finally:
                conn.close()
        finally:
            os.environ.pop("TINYMEM_HOME", None)

    def wait_for_notes(self, timeout=90):
        deadline = time.time() + timeout
        while time.time() < deadline:
            rows = self.notes()
            if rows:
                return rows
            time.sleep(1)
        return []

    def test_full_loop(self):
        payload = {
            "session_id": "live-session",
            "transcript_path": str(self.transcript),
            "cwd": self.project,
            "hook_event_name": "Stop",
        }

        # --- the Stop hook must return almost instantly ------------------
        done, elapsed = self.run_hook("hook_stop.py", payload)
        self.assertEqual(done.returncode, 0, done.stderr)
        print(f"\n  Stop hook returned in {elapsed:.2f}s")
        self.assertLess(elapsed, 3.0, "the hook blocked; detach is broken")

        # --- the detached job does the slow work in the background -------
        self.assertEqual(self.notes(), [], "notes existed before the job could run")
        rows = self.wait_for_notes()
        self.assertTrue(rows, "the detached summarize job never wrote anything")

        print("  notes written by the background job:")
        for kind, text in rows:
            print(f"    {kind:8} {text}")

        kinds = {k for k, _ in rows}
        self.assertTrue(kinds <= {"changed", "learned", "next"})

        # --- the SessionStart hook reads them back -----------------------
        done, elapsed = self.run_hook(
            "hook_start.py",
            {"cwd": self.project, "hook_event_name": "SessionStart",
             "session_id": "next-session"},
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        print(f"\n  SessionStart hook returned in {elapsed:.2f}s")
        print("  injected context:")
        print("    " + done.stdout.strip().replace("\n", "\n    "))

        self.assertIn("tiny-mem", done.stdout)
        for _, text in rows:
            self.assertIn(text, done.stdout)

        # --- a different project sees none of it -------------------------
        done, _ = self.run_hook(
            "hook_start.py",
            {"cwd": "/somewhere/else", "hook_event_name": "SessionStart"},
        )
        self.assertEqual(done.stdout.strip(), "")

    def test_second_stop_does_not_fire_again(self):
        payload = {
            "session_id": "live-session-2",
            "transcript_path": str(self.transcript),
            "cwd": self.project,
            "hook_event_name": "Stop",
        }
        self.run_hook("hook_stop.py", payload)
        self.wait_for_notes()
        first = len(self.notes())

        # Same transcript, no new turns. Nothing should happen.
        self.run_hook("hook_stop.py", payload)
        time.sleep(12)
        self.assertEqual(len(self.notes()), first, "summarized the same slice twice")


if __name__ == "__main__":
    unittest.main()
