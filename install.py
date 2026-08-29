"""
Wiring tiny-mem into Claude Code, and unwiring it again.

Claude Code reads ~/.claude/settings.json when a session starts. We add two
entries to the "hooks" section: one on SessionStart (read notes) and one on
Stop (maybe write notes).

Your settings file probably has other things in it. Everything here merges
rather than overwrites, keeps a timestamped backup, and can be undone:

    python install.py            # wire it up
    python install.py --status   # is it wired up?
    python install.py --uninstall

Note that the hooks are read at session start, so a change here takes effect
in your NEXT session. The kill switch is the thing that works immediately:

    touch ~/.tinymem/OFF
"""

import argparse
import json
import shutil
import sys
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
SETTINGS = Path.home() / ".claude" / "settings.json"

# Both hooks live in these two files. We find our own entries by looking for
# these names in the command, so we never remove somebody else's hook.
SCRIPTS = {"SessionStart": "hook_start.py", "Stop": "hook_stop.py"}


def command_for(event: str, python: str = None, here: Path = None) -> str:
    """The shell command Claude Code will run for one event."""
    python = python or sys.executable
    here = here or HERE
    script = Path(here) / SCRIPTS[event]
    # Forward slashes keep the JSON readable and work fine on Windows.
    return f'"{Path(python).as_posix()}" "{script.as_posix()}"'


def is_ours(entry: dict) -> bool:
    command = str(entry.get("command", ""))
    return any(name in command for name in SCRIPTS.values())


def install(settings: dict, python: str = None, here: Path = None) -> dict:
    """
    Return a copy of `settings` with our two hooks present exactly once.
    Running this twice must not create duplicates.
    """
    settings = json.loads(json.dumps(settings))  # deep copy
    if not isinstance(settings.get("hooks"), dict):
        settings["hooks"] = {}
    hooks = settings["hooks"]

    for event in SCRIPTS:
        if not isinstance(hooks.get(event), list):
            hooks[event] = []
        groups = hooks[event]
        # Drop any previous tiny-mem entry first, so re-running updates paths.
        for group in groups:
            if not isinstance(group, dict):
                continue
            group["hooks"] = [
                h for h in group.get("hooks", [])
                if isinstance(h, dict) and not is_ours(h)
            ]
        groups[:] = [g for g in groups if isinstance(g, dict) and g.get("hooks")]

        groups.append({
            "hooks": [{
                "type": "command",
                "command": command_for(event, python, here),
                "timeout": 15,
            }]
        })

    return settings


def uninstall(settings: dict) -> dict:
    """Return a copy of `settings` with every tiny-mem hook removed."""
    settings = json.loads(json.dumps(settings))
    hooks = settings.get("hooks")
    if not isinstance(hooks, dict):
        # A hand-edited settings file can be any shape. Leave it untouched.
        return settings

    for event in list(hooks):
        groups = hooks.get(event) or []
        if not isinstance(groups, list):
            continue
        for group in groups:
            if isinstance(group, dict) and isinstance(group.get("hooks"), list):
                group["hooks"] = [h for h in group["hooks"] if not is_ours(h)]
        hooks[event] = [
            g for g in groups
            if not (isinstance(g, dict) and g.get("hooks") == [])
        ]
        if not hooks[event]:
            del hooks[event]

    if not hooks:
        settings.pop("hooks", None)
    return settings


def installed_events(settings: dict) -> list[str]:
    """Which of our hooks are currently wired up."""
    found = []
    for event, groups in (settings.get("hooks") or {}).items():
        if not isinstance(groups, list):
            continue
        for group in groups:
            if not isinstance(group, dict):
                continue
            if any(is_ours(h) for h in group.get("hooks", []) if isinstance(h, dict)):
                found.append(event)
                break
    return sorted(found)


# --- file handling -------------------------------------------------------


def load_settings(path: Path = SETTINGS) -> dict:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        raise SystemExit(f"{path} is not valid JSON. Fix it before installing.")
    return data if isinstance(data, dict) else {}


def save_settings(settings: dict, path: Path = SETTINGS) -> Path | None:
    """Write settings, keeping a timestamped backup of the old file."""
    backup = None
    if path.is_file():
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        backup = path.with_suffix(f".json.tinymem-{stamp}.bak")
        shutil.copy2(path, backup)

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")
    return backup


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Wire tiny-mem into Claude Code.")
    parser.add_argument("--uninstall", action="store_true")
    parser.add_argument("--status", action="store_true")
    parser.add_argument("--settings", default=str(SETTINGS))
    args = parser.parse_args(argv)

    path = Path(args.settings)
    settings = load_settings(path)

    if args.status:
        events = installed_events(settings)
        print(f"settings: {path}")
        print(f"installed: {', '.join(events) if events else 'no'}")
        return 0

    if args.uninstall:
        updated = uninstall(settings)
        backup = save_settings(updated, path)
        print("tiny-mem hooks removed.")
    else:
        import db  # imported here so --status works without touching the db

        db.connect().close()
        updated = install(settings)
        backup = save_settings(updated, path)
        print("tiny-mem hooks installed:")
        for event in sorted(SCRIPTS):
            print(f"  {event:13} {command_for(event)}")
        print(f"database: {db.db_path()}")

    if backup:
        print(f"backup:   {backup}")
    print("Takes effect in your next Claude Code session.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
