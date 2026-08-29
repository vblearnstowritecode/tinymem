"""
The SessionStart hook. Runs once, before you type anything.

It prints your recent notes for this project to stdout, and Claude Code puts
whatever a SessionStart hook prints into the context. That is the whole
"remembering" step.

There is no model call here, and there is no clever filter. It is one indexed
SQL query: newest notes, this folder. The intelligence already happened when
the notes were written; spending it again at startup would only make your
session slow to begin.

Claude Code sends the hook a JSON object on stdin:
    {"session_id", "transcript_path", "cwd", "hook_event_name", "source"}
"""

import os
import sys

import db
from hook_stop import read_hook_input

# How many notes to inject. Each is one short line, so 20 costs a few
# hundred tokens -- small enough not to crowd out the actual work.
NOTE_LIMIT = int(os.environ.get("TINYMEM_NOTES", "20"))

HEADER = "Notes from earlier sessions in this project (tiny-mem):"


def format_notes(rows) -> str:
    """
    Render the notes as a compact block. Returns "" when there is nothing,
    because printing an empty header would waste context and confuse Claude.
    """
    if not rows:
        return ""

    lines = [HEADER]
    for kind, text, created_at in rows:
        day = created_at[:10]  # just the date; the time is noise here
        lines.append(f"  [{day}] {kind}: {text}")
    return "\n".join(lines)


def run(payload: dict) -> str:
    """Returns the text to inject, or "" to inject nothing."""
    if db.is_off():
        return ""

    project = payload.get("cwd") or ""
    if not project:
        return ""

    conn = db.connect()
    try:
        rows = db.recent_notes(conn, project, limit=NOTE_LIMIT)
    finally:
        conn.close()

    return format_notes(rows)


def main() -> int:
    text = run(read_hook_input())
    if text:
        print(text)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        # Never break a session just because memory was unavailable.
        sys.exit(0)
