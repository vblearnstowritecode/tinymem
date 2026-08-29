"""
Turning a chunk of transcript into a few notes worth keeping.

This is the part that makes tiny-mem a memory rather than a log. We hand the
last few turns to Claude and ask for three kinds of one-line note:

    changed:  what is different in the code now
    learned:  something true about this project that was not obvious
    next:     the loose end

Five turns together tell a story that one turn cannot. "bumped the timeout",
"tests failed", "reverted", "read the config loader", "moved it to config"
is five useless notes -- or one good one.

The `claude -p` call is slow (seconds). Nothing blocks on it: the Stop hook
launches this detached and exits. See hook_stop.py.
"""

import argparse
import shutil
import subprocess
import sys
from datetime import datetime, timezone

import db
import transcript

KINDS = ("changed", "learned", "next")

PROMPT = """You are keeping a short engineering diary for a developer.

Below is a slice of a Claude Code session in the project {project}.

Write at most 6 lines. Each line must start with one of these labels:

  changed:  a concrete edit to the codebase (file, behaviour)
  learned:  a non-obvious fact about this project worth remembering later
  next:     an unfinished thread or an agreed next step

Rules:
- One sentence per line. No sub-bullets, no headings, no preamble.
- Write facts, not narration. "auth timeout lives in config.json, not env"
  is useful. "we discussed the timeout" is not.
- Skip a label entirely if there is nothing real to say about it.
- If the slice contains nothing worth remembering, output exactly: NOTHING

--- session slice ---
{digest}
--- end ---
"""


def parse_bullets(output: str) -> list[tuple[str, str]]:
    """
    Pull `kind: text` lines out of whatever the model returned.

    Deliberately forgiving -- models like to add markdown bullets, bold, or a
    stray sentence. Anything we do not recognise is dropped rather than
    stored, because a junk note costs context in every future session.
    """
    if not output:
        return []

    bullets: list[tuple[str, str]] = []
    for raw in output.splitlines():
        line = raw.strip().lstrip("-*• ").strip()
        line = line.replace("**", "")
        if not line:
            continue

        head, sep, rest = line.partition(":")
        if not sep:
            continue
        kind = head.strip().lower()
        text = rest.strip()
        if kind in KINDS and text:
            bullets.append((kind, text))

    return bullets


def build_prompt(project: str, digest: str) -> str:
    return PROMPT.format(project=project, digest=digest)


def run_claude(prompt: str, timeout: int = 180) -> str:
    """
    Ask Claude, headlessly. Returns "" if the CLI is missing, times out or
    fails -- a lost note is annoying, a crashed hook is worse.
    """
    exe = shutil.which("claude")
    if not exe:
        return ""
    try:
        done = subprocess.run(
            [exe, "-p"],
            input=prompt,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except (subprocess.TimeoutExpired, OSError):
        return ""
    if done.returncode != 0:
        return ""
    return done.stdout or ""


def save(conn, project: str, session_id: str, bullets: list[tuple[str, str]]) -> int:
    """Write the notes. Returns how many rows landed."""
    if not bullets:
        return 0
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    conn.executemany(
        "INSERT INTO notes (project, session_id, kind, text, created_at)"
        " VALUES (?, ?, ?, ?, ?)",
        [(project, session_id, kind, text, now) for kind, text in bullets],
    )
    conn.commit()
    return len(bullets)


def summarize_and_save(project: str, session_id: str, digest: str, ask=run_claude) -> int:
    """
    The whole job: prompt -> Claude -> notes -> database.

    `ask` is swappable so the tests never spend money or wait on the network.
    """
    if not digest.strip():
        return 0

    bullets = parse_bullets(ask(build_prompt(project, digest)))
    if not bullets:
        return 0

    conn = db.connect()
    try:
        return save(conn, project, session_id, bullets)
    finally:
        conn.close()


def summarize_slice(transcript_path, project: str, session_id: str, after: int) -> int:
    """Read the new part of a transcript, summarize it, store the notes."""
    entries = transcript.load(transcript_path)
    digest = transcript.digest(entries, after_line=after)
    return summarize_and_save(project, session_id, digest)


def main(argv=None) -> int:
    """
    Run by the detached background job launched from the Stop hook.
    Nothing waits for this, so it is free to take its eight seconds.
    """
    parser = argparse.ArgumentParser(description="Summarize part of a session.")
    parser.add_argument("--transcript", required=True)
    parser.add_argument("--project", required=True)
    parser.add_argument("--session", required=True)
    parser.add_argument("--after", type=int, default=0)
    args = parser.parse_args(argv)

    written = summarize_slice(
        args.transcript, args.project, args.session, args.after
    )
    print(f"wrote {written} notes")
    return 0


if __name__ == "__main__":
    sys.exit(main())
