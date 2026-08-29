# tiny-mem

Claude Code forgets everything when you close a session. tiny-mem gives it a
short diary: every five turns it writes down what changed, what you learned,
and what is unfinished — and hands those notes back when you start again.

It is about 600 lines of plain Python with **no dependencies**. It is meant to
be read, not just used. If you want a full-featured tool, use
[claude-mem](https://github.com/thedotmack/claude-mem); tiny-mem is the same
idea with everything optional stripped away, so the mechanism is visible.

```
Monday    → [ context ] → closed → gone
Tuesday   → [ empty ]   → you re-explain everything

with tiny-mem
Monday    → [ context ] → closed → 4 notes saved
Tuesday   → [ 4 notes ] → "ok, do the next step"
```

## How it works

```
   ~/.tinymem/OFF          ← kill switch. exists = do nothing.
        │
        │ checked first by both hooks
        ▼
┌───────────────────────────────────────────────────────────┐
│                      CLAUDE CODE                          │
│                                                           │
│   ┌─ SessionStart ────────────────────────────────┐       │
│   │  hook_start.py                                │       │
│   │    SELECT ... WHERE project = $cwd            │       │
│   │    ORDER BY created_at DESC LIMIT 20          │       │
│   │    → print to stdout → lands in context       │       │
│   │  no model call. ~0.1s.                        │       │
│   └───────────────────────────────────────────────┘       │
│                                                           │
│   you ⇄ claude   turn 1                                   │
│   you ⇄ claude   turn 2                                   │
│   you ⇄ claude   turn 3     ┌─ Stop fires after EACH turn │
│   you ⇄ claude   turn 4     │                             │
│   you ⇄ claude   turn 5 ────┘                             │
│                                                           │
│   ┌─ Stop ────────────────────────────────────────┐       │
│   │  hook_stop.py                                 │       │
│   │    new turns since the bookmark?              │       │
│   │      < 5  →  exit          (~0.02s, free)     │       │
│   │      ≥ 5  →  move bookmark, launch job ↓      │       │
│   └───────────────────────────────────────────────┘       │
└───────────────────────────────────────────────────────────┘
                             │
                  detached process   ← hook returns in ~0.16s
                             │
                             ▼
              ┌──────────────────────────────┐
              │      summarize.py            │
              │      (~8s, nobody waits)     │
              │                              │
              │  1. slice the transcript     │
              │  2. claude -p → 3-6 bullets  │
              │  3. INSERT the notes         │
              └──────────────────────────────┘
                             │
                             ▼
        ┌────────────────────────────────────────┐
        │        ~/.tinymem/tinymem.db           │
        │                                        │
        │  notes   id, project, session_id,      │
        │          kind, text, created_at        │
        │  state   session_id, last_line         │
        └────────────────────────────────────────┘
                             │
                             └──→ read back next session ──┐
                                                           │
                             ┌─────────────────────────────┘
                             ▼
                        (loop closes)
```

### What actually gets stored

Not the transcript. A summary of it, in three kinds:

```
changed:  auth.js login timeout raised from 30s to 2 minutes.
learned:  the login timeout is hardcoded at auth.js line 12, not read from config.
next:     move the login timeout out of auth.js into config.json, agreed for tomorrow.
```

Five turns are summarized together on purpose. One turn alone has no plot.
`bumped the timeout` / `tests failed` / `reverted` / `read the config loader` /
`moved it to config` is five useless notes — or one good one.

### One database, projects as a column

Everything lives in one file, and `project` is a column rather than a separate
database per folder.

```
┌────┬──────────────┬─────────────────────────┬────────────┐
│ id │ project      │ text                    │ created_at │
├────┼──────────────┼─────────────────────────┼────────────┤
│ 91 │ /myapp       │ timeout moved to config │ 2026-08-28 │
│ 93 │ /sideproject │ stripe webhook retries  │ 2026-08-27 │
│ 94 │ /work-api    │ rate limiter is per-IP  │ 2026-08-20 │
└────┴──────────────┴─────────────────────────┴────────────┘
```

The default is quiet: session start adds `WHERE project = $cwd`, so you only
see this folder. But nothing is walled off — the notes from every project you
have ever worked in are one `sqlite3` query away. Knowledge is not actually
organised by folder.

## Install

Requires Python 3.9+ and the `claude` CLI on your PATH. Nothing else.

```bash
git clone https://github.com/vblearnstowritecode/tinymem.git
cd tinymem
python install.py
```

That merges two hooks into `~/.claude/settings.json`, keeping a timestamped
backup of whatever was there. It takes effect in your **next** session.

```bash
python install.py --status      # is it wired up?
python install.py --uninstall   # take it back out
```

## Turning it off

Hooks are read when a session starts, so editing settings needs a restart.
The kill switch does not:

```bash
touch ~/.tinymem/OFF     # off, from the very next turn
rm ~/.tinymem/OFF        # on again
```

Both hooks check for that file first and exit in about 2ms.

## Reading your own notes

It is a plain SQLite file. Nothing is locked up.

```bash
python -c "import db; [print(r) for r in db.connect().execute(
  'SELECT created_at, project, kind, text FROM notes ORDER BY id DESC LIMIT 20')]"
```

Worth backing up `~/.tinymem/` — one file means one place to lose.

## Settings

Environment variables, all optional:

| variable | default | what it does |
|---|---|---|
| `TINYMEM_TURNS` | `5` | turns between summaries |
| `TINYMEM_NOTES` | `20` | notes injected at session start |
| `TINYMEM_HOME` | `~/.tinymem` | where the database lives |
| `TINYMEM_DEBUG` | unset | print what the Stop hook decided |

## Tests

```bash
python -m unittest discover        # 127 tests, ~2s, offline and free
TINYMEM_LIVE=1 python -m unittest discover   # adds real `claude -p` calls
```

The live tests spend real tokens, so they are opt-in. `test_end_to_end.py`
runs the hooks as real subprocesses and asserts the Stop hook returns in
under three seconds — that is the guard on the detach.

## Design notes

**Why a detached process and not a background server.** claude-mem runs a
worker on a port because it summarizes after *every tool call* — hundreds a
session — and paying process startup that often hurts. tiny-mem fires about
ten times a session, so a plain detached process is enough. Detaching is what
fixes blocking; a server fixes *startup cost*. Different problems.

**Why the bookmark moves before the job launches.** Otherwise a fast sixth
turn counts the same five turns again and you pay for the same summary twice.

**Why sessions under five turns are thrown away.** A three-turn session has
nothing to teach a future session, and a note that says nothing still costs
context every time it is loaded.

**The trap in counting turns.** Claude Code writes `"type": "user"` for tool
results, slash-command echoes and injected caveats as well as for things you
said. Count those and the summarizer fires every few seconds. And a message
you type while Claude is still working never appears as a `user` line at all —
it arrives as an `attachment` of type `queued_command`. `transcript.py` has
the full rule.

**What tiny-mem gives up.** Summarizing per turn instead of per tool call
misses detail that never reached Claude's final message. There is no semantic
search — just recency and project. There is no compaction, so the table grows
forever. All three are deliberate; all three are where you would start if you
wanted to build the real thing.

## Files

```
db.py            schema, the kill switch, the bookmark, the read query
transcript.py    parsing a session, and the rule for what counts as a turn
summarize.py     prompt → claude -p → notes → database
hook_stop.py     the Stop hook: count, decide, detach
hook_start.py    the SessionStart hook: read and print
install.py       merge into ~/.claude/settings.json, and undo
```

## License

MIT.
