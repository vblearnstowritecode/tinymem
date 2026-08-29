"""
Tests for the database layer.

Every test points TINYMEM_HOME at a fresh temporary folder, so running the
suite never touches your real notes in ~/.tinymem.

    python -m unittest test_db -v
"""

import importlib
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path

import db


class DbTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["TINYMEM_HOME"] = self.tmp.name
        # Point at a subfolder that does NOT exist yet, so we also prove
        # connect() creates missing directories.
        self.home = Path(self.tmp.name) / "store"
        os.environ["TINYMEM_HOME"] = str(self.home)

    def tearDown(self):
        os.environ.pop("TINYMEM_HOME", None)
        self.tmp.cleanup()

    # --- paths -----------------------------------------------------------

    def test_home_follows_the_env_var(self):
        self.assertEqual(db.home(), self.home)
        self.assertEqual(db.db_path(), self.home / "tinymem.db")
        self.assertEqual(db.off_switch(), self.home / "OFF")

    def test_home_defaults_to_dot_tinymem(self):
        os.environ.pop("TINYMEM_HOME", None)
        self.assertEqual(db.home(), Path.home() / ".tinymem")

    # --- creating the database -------------------------------------------

    def test_connect_creates_folder_and_file(self):
        self.assertFalse(self.home.exists())
        conn = db.connect()
        conn.close()
        self.assertTrue(self.home.is_dir())
        self.assertTrue(db.db_path().is_file())

    def test_both_tables_exist(self):
        conn = db.connect()
        names = {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        conn.close()
        self.assertIn("notes", names)
        self.assertIn("state", names)

    def test_notes_has_the_columns_we_expect(self):
        conn = db.connect()
        columns = [row[1] for row in conn.execute("PRAGMA table_info(notes)")]
        conn.close()
        self.assertEqual(
            columns,
            ["id", "project", "session_id", "kind", "text", "created_at"],
        )

    def test_state_has_the_columns_we_expect(self):
        conn = db.connect()
        columns = [row[1] for row in conn.execute("PRAGMA table_info(state)")]
        conn.close()
        self.assertEqual(columns, ["session_id", "last_line"])

    def test_project_index_exists(self):
        conn = db.connect()
        names = {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='index'")
        }
        conn.close()
        self.assertIn("notes_by_project", names)

    def test_wal_mode_is_on(self):
        # WAL lets the detached summarize job write while a hook reads.
        conn = db.connect()
        mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
        conn.close()
        self.assertEqual(mode.lower(), "wal")

    # --- safety -----------------------------------------------------------

    def test_connect_is_safe_to_run_twice(self):
        db.connect().close()
        db.connect().close()  # must not raise
        conn = db.connect()
        count = conn.execute("SELECT count(*) FROM notes").fetchone()[0]
        conn.close()
        self.assertEqual(count, 0)

    def test_existing_rows_survive_a_reconnect(self):
        conn = db.connect()
        conn.execute(
            "INSERT INTO notes (project, session_id, kind, text, created_at)"
            " VALUES (?, ?, ?, ?, ?)",
            ("/myapp", "s1", "learned", "timeout was hardcoded", "2026-08-29T10:00:00Z"),
        )
        conn.commit()
        conn.close()

        conn = db.connect()  # re-runs the schema script
        rows = conn.execute("SELECT project, kind, text FROM notes").fetchall()
        conn.close()
        self.assertEqual(rows, [("/myapp", "learned", "timeout was hardcoded")])

    def test_notes_reject_missing_fields(self):
        conn = db.connect()
        with self.assertRaises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO notes (project, session_id, kind, text, created_at)"
                " VALUES (?, ?, ?, ?, ?)",
                (None, "s1", "learned", "x", "2026-08-29T10:00:00Z"),
            )
        conn.close()

    def test_state_holds_one_row_per_session(self):
        conn = db.connect()
        conn.execute("INSERT INTO state (session_id, last_line) VALUES ('s1', 5)")
        with self.assertRaises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO state (session_id, last_line) VALUES ('s1', 9)")
        conn.close()

    # --- kill switch ------------------------------------------------------

    def test_is_off_is_false_by_default(self):
        self.home.mkdir(parents=True, exist_ok=True)
        self.assertFalse(db.is_off())

    def test_is_off_is_true_when_the_file_exists(self):
        self.home.mkdir(parents=True, exist_ok=True)
        db.off_switch().touch()
        self.assertTrue(db.is_off())

    def test_is_off_survives_a_missing_folder(self):
        # The folder may not exist yet on a first run. That is not "off".
        self.assertFalse(self.home.exists())
        self.assertFalse(db.is_off())


if __name__ == "__main__":
    unittest.main()
