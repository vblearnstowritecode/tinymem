"""
Tests for the installer.

The thing that must never happen: eating somebody's existing settings.
Most of these tests are about merging politely and undoing cleanly.

    python -m unittest test_install -v
"""

import json
import tempfile
import unittest
from pathlib import Path

import install as I


def other_hook(command="prettier --write"):
    return {"hooks": [{"type": "command", "command": command}]}


class InstallTests(unittest.TestCase):
    def test_adds_both_events_to_empty_settings(self):
        out = I.install({})
        self.assertEqual(I.installed_events(out), ["SessionStart", "Stop"])

    def test_commands_point_at_the_right_scripts(self):
        out = I.install({})
        start = out["hooks"]["SessionStart"][0]["hooks"][0]["command"]
        stop = out["hooks"]["Stop"][0]["hooks"][0]["command"]
        self.assertIn("hook_start.py", start)
        self.assertIn("hook_stop.py", stop)

    def test_does_not_mutate_the_input(self):
        original = {"model": "opus"}
        I.install(original)
        self.assertEqual(original, {"model": "opus"})

    def test_keeps_unrelated_settings(self):
        out = I.install({"model": "opus", "env": {"FOO": "1"}})
        self.assertEqual(out["model"], "opus")
        self.assertEqual(out["env"], {"FOO": "1"})

    def test_keeps_other_peoples_hooks(self):
        out = I.install({"hooks": {"Stop": [other_hook()],
                                   "PostToolUse": [other_hook("black .")]}})
        stop_commands = [
            h["command"] for g in out["hooks"]["Stop"] for h in g["hooks"]
        ]
        self.assertIn("prettier --write", stop_commands)
        self.assertEqual(len(out["hooks"]["PostToolUse"]), 1)

    def test_running_twice_does_not_duplicate(self):
        once = I.install({})
        twice = I.install(once)
        self.assertEqual(len(twice["hooks"]["Stop"]), 1)
        self.assertEqual(len(twice["hooks"]["SessionStart"]), 1)

    def test_reinstall_updates_a_moved_path(self):
        old = I.install({}, python="/old/python", here=Path("/old/tinymem"))
        new = I.install(old, python="/new/python", here=Path("/new/tinymem"))
        commands = [h["command"] for g in new["hooks"]["Stop"] for h in g["hooks"]]
        self.assertEqual(len(commands), 1)
        self.assertIn("/new/tinymem", commands[0])
        self.assertNotIn("/old/tinymem", commands[0])

    def test_paths_with_spaces_are_quoted(self):
        cmd = I.command_for("Stop", python="C:/Program Files/python.exe",
                            here=Path("C:/My Code/tinymem"))
        self.assertTrue(cmd.startswith('"'))
        self.assertEqual(cmd.count('"'), 4)

    def test_a_timeout_is_set(self):
        out = I.install({})
        self.assertEqual(out["hooks"]["Stop"][0]["hooks"][0]["timeout"], 15)


class UninstallTests(unittest.TestCase):
    def test_removes_our_hooks(self):
        out = I.uninstall(I.install({}))
        self.assertEqual(I.installed_events(out), [])

    def test_install_then_uninstall_is_a_round_trip(self):
        original = {"model": "opus", "hooks": {"Stop": [other_hook()]}}
        out = I.uninstall(I.install(original))
        self.assertEqual(out, original)

    def test_leaves_other_hooks_alone(self):
        out = I.uninstall(I.install({"hooks": {"Stop": [other_hook()]}}))
        self.assertEqual(
            [h["command"] for g in out["hooks"]["Stop"] for h in g["hooks"]],
            ["prettier --write"],
        )

    def test_removes_the_empty_hooks_key(self):
        self.assertNotIn("hooks", I.uninstall(I.install({})))

    def test_uninstalling_when_not_installed_is_harmless(self):
        settings = {"model": "opus"}
        self.assertEqual(I.uninstall(settings), settings)

    def test_survives_a_malformed_hooks_section(self):
        # Settings files get hand-edited. Neither path may crash.
        for junk in ({"hooks": "nonsense"}, {"hooks": {"Stop": "nonsense"}},
                     {"hooks": {"Stop": [None, 5, {}]}}, {"hooks": None}):
            I.uninstall(junk)
            I.install(junk)

    def test_install_over_a_malformed_hooks_section_still_works(self):
        out = I.install({"hooks": {"Stop": "nonsense"}})
        self.assertEqual(I.installed_events(out), ["SessionStart", "Stop"])


class FileTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / ".claude" / "settings.json"

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, data):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(data), encoding="utf-8")

    def read(self):
        return json.loads(self.path.read_text(encoding="utf-8"))

    def test_missing_file_loads_as_empty(self):
        self.assertEqual(I.load_settings(self.path), {})

    def test_invalid_json_refuses_to_proceed(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text("{ broken", encoding="utf-8")
        with self.assertRaises(SystemExit):
            I.load_settings(self.path)

    def test_save_creates_a_backup(self):
        self.write({"model": "opus"})
        backup = I.save_settings({"model": "sonnet"}, self.path)
        self.assertIsNotNone(backup)
        self.assertEqual(json.loads(backup.read_text())["model"], "opus")
        self.assertEqual(self.read()["model"], "sonnet")

    def test_no_backup_when_there_was_no_file(self):
        self.assertIsNone(I.save_settings({"a": 1}, self.path))
        self.assertTrue(self.path.is_file())

    def test_cli_install_status_uninstall(self):
        self.write({"model": "opus", "hooks": {"Stop": [other_hook()]}})

        I.main(["--settings", str(self.path)])
        self.assertEqual(I.installed_events(self.read()), ["SessionStart", "Stop"])

        I.main(["--settings", str(self.path), "--status"])  # must not raise

        I.main(["--settings", str(self.path), "--uninstall"])
        after = self.read()
        self.assertEqual(I.installed_events(after), [])
        self.assertEqual(after["model"], "opus")
        self.assertEqual(
            [h["command"] for g in after["hooks"]["Stop"] for h in g["hooks"]],
            ["prettier --write"],
        )


if __name__ == "__main__":
    unittest.main()
