"""
The tiny-mem database.

One SQLite file holds everything, for every project you ever work in.
Projects are not separate files -- they are a column. That way the default
is quiet (you only see notes from the folder you are in) but nothing is
walled off (you can still search across all your work when you want to).

Two tables:

  notes  -- the memories themselves, one row per bullet
  state  -- a bookmark per session, so we know which turns we already read

Run this file directly to create the database:

    python db.py
"""

import os
import sqlite3
from pathlib import Path

def home() -> Path:
    """
    Everything lives in one folder. Normally ~/.tinymem, but the tests point
    TINYMEM_HOME at a throwaway directory so they never touch your real notes.
    """
    override = os.environ.get("TINYMEM_HOME")
    if override:
        return Path(override)
    return Path.home() / ".tinymem"


def db_path() -> Path:
    return home() / "tinymem.db"


def off_switch() -> Path:
    """If this file exists, tiny-mem does nothing at all. See README."""
    return home() / "OFF"


SCHEMA = """
CREATE TABLE IF NOT EXISTS notes (
    id         INTEGER PRIMARY KEY,
    project    TEXT NOT NULL,   -- absolute path of the folder you worked in
    session_id TEXT NOT NULL,   -- which Claude Code session produced this
    kind       TEXT NOT NULL,   -- 'changed' | 'learned' | 'next'
    text       TEXT NOT NULL,   -- one sentence
    created_at TEXT NOT NULL    -- ISO 8601, UTC
);

-- The read hook always asks: newest notes for THIS project.
-- This index makes that query fast even with years of notes.
CREATE INDEX IF NOT EXISTS notes_by_project
    ON notes (project, created_at DESC);

CREATE TABLE IF NOT EXISTS state (
    session_id TEXT PRIMARY KEY,
    last_line  INTEGER NOT NULL  -- how far into the transcript we have read
);
"""


def is_off() -> bool:
    """The kill switch. `touch ~/.tinymem/OFF` disables tiny-mem instantly."""
    return off_switch().exists()


def connect() -> sqlite3.Connection:
    """
    Open the database, creating the folder, the file and the tables if they
    are not there yet. Safe to call as many times as you like.
    """
    home().mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path())

    # WAL lets the detached summarize job write while a read hook reads,
    # instead of one of them failing with "database is locked".
    conn.execute("PRAGMA journal_mode=WAL")

    conn.executescript(SCHEMA)
    conn.commit()
    return conn


def get_watermark(conn: sqlite3.Connection, session_id: str) -> int:
    """
    How far into this session's transcript we have already summarized.
    0 means "nothing read yet", and line numbers are 1-based, so that works.
    """
    row = conn.execute(
        "SELECT last_line FROM state WHERE session_id = ?", (session_id,)
    ).fetchone()
    return row[0] if row else 0


def set_watermark(conn: sqlite3.Connection, session_id: str, last_line: int) -> None:
    """
    Move the bookmark forward. Must happen BEFORE the summarize job is
    launched -- otherwise the next turn counts the same turns again and we
    pay for the same summary twice.
    """
    conn.execute(
        "INSERT INTO state (session_id, last_line) VALUES (?, ?)"
        " ON CONFLICT(session_id) DO UPDATE SET last_line = excluded.last_line",
        (session_id, last_line),
    )
    conn.commit()


def recent_notes(conn: sqlite3.Connection, project: str, limit: int = 20) -> list:
    """
    The newest notes for one project, oldest first so they read as a story.

    This is the only query the SessionStart hook runs. It blocks Claude Code,
    so it has to stay a plain indexed lookup -- no model call, no scan.
    """
    rows = conn.execute(
        "SELECT kind, text, created_at FROM notes"
        " WHERE project = ? ORDER BY created_at DESC, id DESC LIMIT ?",
        (project, limit),
    ).fetchall()
    return list(reversed(rows))


if __name__ == "__main__":
    conn = connect()
    tables = [
        row[0]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
        )
    ]
    conn.close()
    print(f"database: {db_path()}")
    print(f"tables:   {', '.join(tables)}")
