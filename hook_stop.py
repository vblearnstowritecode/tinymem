"""
The Stop hook. Runs every time Claude finishes a turn.

Claude Code WAITS for this script to exit before giving you the prompt back,
so it must be fast. Four turns out of five it does almost nothing: read the
bookmark, count, exit. On the fifth it launches the slow summarize job in a
detached process and exits immediately anyway.

    turn  new turns  action                bookmark
    ----------------------------------------------
      1       1      exit                     0
      2       2      exit                     0
      3       3      exit                     0
      4       4      exit                     0
      5       5      FIRE, then reset  ->    [5]
      6       1      exit                    [5]
      ...

Moving the bookmark is what makes it "every five turns" instead of "every
turn once you pass five". It is moved BEFORE the job launches, so a fast
sixth turn cannot summarize the same slice twice.

Fewer than five new turns at the end of a session are simply lost. That is
on purpose: a three-turn session has nothing to teach a future session.

Claude Code sends the hook a JSON object on stdin:
    {"session_id", "transcript_path", "cwd", "hook_event_name", ...}
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import db
import transcript

# How many new user turns before we bother summarizing.
TURNS_PER_SUMMARY = int(os.environ.get("TINYMEM_TURNS", "5"))

HERE = Path(__file__).resolve().parent


def read_hook_input(stream=None) -> dict:
    """Parse the JSON Claude Code sends on stdin. Never raises."""
    stream = stream or sys.stdin
    try:
        raw = stream.read()
    except Exception:
        return {}
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return {}
    return data if isinstance(data, dict) else {}


def launch_detached(args: list[str]) -> None:
    """
    Start a process and walk away. This is the whole trick: the hook stays
    blocking (Claude Code always waits for it) but has nothing left to wait
    for itself.

    A background server would also solve this, but a server exists to avoid
    process startup cost across hundreds of calls. We fire about ten times a
    session, so we do not need one.
    """
    kwargs = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "cwd": str(HERE),
    }
    if os.name == "nt":
        # Detach from the console so closing the terminal cannot kill the job.
        DETACHED_PROCESS = 0x00000008
        CREATE_NO_WINDOW = 0x08000000
        kwargs["creationflags"] = DETACHED_PROCESS | CREATE_NO_WINDOW
    else:
        kwargs["start_new_session"] = True

    subprocess.Popen(args, **kwargs)


def run(payload: dict, spawn=launch_detached) -> str:
    """
    Decide what to do with one Stop event. Returns a short reason, which the
    tests assert on and `--debug` prints.

    `spawn` is swappable so tests can watch the decision without starting a
    real process.
    """
    if db.is_off():
        return "off"

    session_id = payload.get("session_id") or ""
    transcript_path = payload.get("transcript_path") or ""
    project = payload.get("cwd") or ""
    if not (session_id and transcript_path and project):
        return "incomplete payload"

    entries = transcript.load(transcript_path)
    if not entries:
        return "empty transcript"

    conn = db.connect()
    try:
        after = db.get_watermark(conn, session_id)
        new_turns = transcript.count_turns(entries, after_line=after)
        if new_turns < TURNS_PER_SUMMARY:
            return f"only {new_turns} new turns, need {TURNS_PER_SUMMARY}"

        # Move the bookmark FIRST, then launch. Order matters.
        db.set_watermark(conn, session_id, transcript.last_line_no(entries))
    finally:
        conn.close()

    spawn([
        sys.executable,
        str(HERE / "summarize.py"),
        "--transcript", transcript_path,
        "--project", project,
        "--session", session_id,
        "--after", str(after),
    ])
    return f"summarizing {new_turns} turns"


def main() -> int:
    reason = run(read_hook_input())
    if os.environ.get("TINYMEM_DEBUG"):
        print(f"tiny-mem: {reason}", file=sys.stderr)
    return 0  # never block Claude Code, whatever happened


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        # A memory tool must never break the session it is remembering.
        sys.exit(0)
