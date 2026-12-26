# tiny-mem

## For Humans

A ~600-line, zero-dependency Python diary for Claude Code that remembers what you changed, learned, and left unfinished across sessions.

Claude Code starts every new session blank. `tiny-mem` strips [claude-mem](https://github.com/thedotmack/claude-mem) down to its core mechanism so you can read and understand every line.

```text
Without tiny-mem:  Monday [context] → closed → Tuesday [empty]
With tiny-mem:     Monday [context] → 4 notes saved → Tuesday [4 notes loaded]
```

**How the loop works:**
```text
SessionStart (hook_start.py) → reads last 20 notes for $cwd from SQLite (~0.1s)
Every 5 turns (hook_stop.py) → moves bookmark, detaches summarize.py (~0.16s)
Background (summarize.py)    → calls `claude -p` → saves changed / learned / next notes
```

- **Zero dependencies:** Plain Python 3.9+ stdlib + one SQLite file (`~/.tinymem/tinymem.db`).
- **One DB, all projects:** `project` is just a column—session start filters to `$cwd`, while cross-project history stays one SQL query away.
- **Instant kill switch:** `touch ~/.tinymem/OFF` pauses both hooks immediately (~2ms exit).
- **131 offline unit tests:** Fast, deterministic, and free to run.

## For Agents

Want exact install commands, environment variables, hook wiring, and test instructions?

👉 Read **[AGENT_REPLICATE.md](./AGENT_REPLICATE.md)**
