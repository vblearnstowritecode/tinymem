# AGENT_REPLICATE.md — tiny-mem

Exact instructions to install, configure, inspect, and test `tiny-mem`.

## 1. Prerequisites

- Python 3.9+ (standard library only; zero pip dependencies).
- `claude` CLI installed and available on `PATH` (used by `summarize.py` via `claude -p`).

## 2. Install & Hook Wiring

```bash
git clone https://github.com/vblearnstowritecode/tinymem.git
cd tinymem
python install.py
```

`install.py` merges `SessionStart` (`hook_start.py`) and `Stop` (`hook_stop.py`) hooks into `~/.claude/settings.json` and writes a timestamped backup. Changes take effect in the next Claude Code session.

Management commands:
```bash
python install.py --status      # check hook registration
python install.py --uninstall   # remove hooks
```

Instant kill switch (no session restart needed):
```bash
touch ~/.tinymem/OFF            # disable both hooks (~2ms exit)
rm ~/.tinymem/OFF               # re-enable
```

## 3. Environment Variables (all optional)

| Variable | Default | Purpose |
| --- | --- | --- |
| `TINYMEM_TURNS` | `5` | User turns between background summaries |
| `TINYMEM_NOTES` | `20` | Max notes injected at `SessionStart` |
| `TINYMEM_HOME` | `~/.tinymem` | Directory for `tinymem.db` and `OFF` file |
| `TINYMEM_DEBUG` | unset | Log `Stop` hook decisions |
| `TINYMEM_LIVE` | unset | Set to `1` to enable live `claude -p` tests |

## 4. Inspect Notes & Run Tests

Read recent notes from SQLite:
```bash
python -c "import db; [print(r) for r in db.connect().execute('SELECT created_at, project, kind, text FROM notes ORDER BY id DESC LIMIT 20')]"
```

Run tests:
```bash
python -m unittest discover                  # 131 offline unit tests (~2s, free)
TINYMEM_LIVE=1 python -m unittest discover   # includes live `claude -p` calls
```

Note: `test_end_to_end.py` runs hooks as real subprocesses and asserts `hook_stop.py` returns in under 3 seconds.

## 5. Key File Map

- `db.py` — SQLite schema (`notes`, `state`), kill-switch check, bookmark updates, and read queries.
- `transcript.py` — Parses Claude Code JSONL transcripts and counts real user turns (handles `queued_command` attachments and ignores tool-result/caveat `user` lines).
- `summarize.py` — Detached worker: slices transcript, runs `claude -p` for `changed`/`learned`/`next` bullets, inserts into SQLite.
- `hook_stop.py` — `Stop` hook: counts turns since bookmark, advances bookmark before launch, detaches `summarize.py`.
- `hook_start.py` — `SessionStart` hook: prints recent project notes to stdout.
- `install.py` — Safely merges/removes hooks in `~/.claude/settings.json`.
- `test_*.py` — Unit and end-to-end tests (`test_db.py`, `test_transcript.py`, `test_summarize.py`, `test_hooks.py`, `test_install.py`, `test_end_to_end.py`).
