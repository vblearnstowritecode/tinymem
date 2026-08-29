"""
Reading a Claude Code transcript.

Claude Code writes every session to a JSONL file -- one JSON object per line.
We only care about two questions:

  1. How many real user turns happened after line N?
  2. What is a short, readable digest of those turns?

Question 1 has a trap. Lines with `"type": "user"` are NOT all real turns.
The same type is used for tool results being fed back to Claude, for slash
command echoes, and for caveats the harness injects. If you count those, a
single question from you looks like fifty turns and the summarizer fires
constantly.

A real user turn is a line where all of these hold:

    type        == "user"
    isMeta      is falsy      (not a harness-injected note)
    isSidechain is falsy      (not a subagent's conversation)
    content     is plain text (not a tool_result block)
    the text    does not start with a <command-...> marker

There is one more shape. If you type while Claude is still working, that
message is queued and lands as an `attachment` of type "queued_command",
never as a "user" line. Miss it and mid-turn messages vanish from memory.
The two `queue-operation` lines beside it are bookkeeping -- counting those
too would triple the same message.
"""

import json
from dataclasses import dataclass
from pathlib import Path

# Slash commands and local command output appear as ordinary user lines.
# They are machinery, not something you said.
COMMAND_MARKERS = (
    "<command-name>",
    "<command-message>",
    "<command-args>",
    "<local-command-stdout>",
    "<local-command-caveat>",
)


@dataclass
class Entry:
    """One line of the transcript, with the line number it came from."""

    line_no: int  # 1-based, so "last_line = 0" means "read nothing yet"
    data: dict

    @property
    def type(self) -> str:
        return self.data.get("type", "")


def load(path) -> list[Entry]:
    """
    Read a transcript file into a list of entries.

    Unreadable lines are skipped rather than raising. A half-written last line
    is normal: Claude Code may still be appending while our hook reads.
    A missing file gives an empty list.
    """
    path = Path(path)
    if not path.is_file():
        return []

    entries = []
    with path.open("r", encoding="utf-8", errors="replace") as handle:
        for line_no, line in enumerate(handle, start=1):
            line = line.strip()
            if not line:
                continue
            try:
                data = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(data, dict):
                entries.append(Entry(line_no, data))
    return entries


def _blocks(entry: Entry) -> list:
    """The content of a message, always as a list of blocks."""
    content = entry.data.get("message", {}).get("content")
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    if isinstance(content, list):
        return [b for b in content if isinstance(b, dict)]
    return []


def _queued_prompt(entry: Entry) -> str:
    """
    A message you typed while Claude was busy. It arrives as an attachment,
    not as a "user" line. Returns "" for anything else.
    """
    if entry.type != "attachment" or entry.data.get("isSidechain"):
        return ""
    attachment = entry.data.get("attachment", {})
    if not isinstance(attachment, dict):
        return ""
    if attachment.get("type") != "queued_command":
        return ""
    return str(attachment.get("prompt", "")).strip()


def _text_of(entry: Entry) -> str:
    """Join the plain-text parts of a message. Ignores tool calls and results."""
    queued = _queued_prompt(entry)
    if queued:
        return queued
    parts = [
        b.get("text", "")
        for b in _blocks(entry)
        if b.get("type") == "text" and b.get("text")
    ]
    return "\n".join(parts).strip()


def is_real_user_turn(entry: Entry) -> bool:
    """See the module docstring. This is the rule everything else leans on."""
    if _queued_prompt(entry):
        return True
    if entry.type != "user":
        return False
    if entry.data.get("isMeta") or entry.data.get("isSidechain"):
        return False

    # A tool result is fed back as a "user" message. Not a turn.
    if any(b.get("type") == "tool_result" for b in _blocks(entry)):
        return False

    text = _text_of(entry)
    if not text:
        return False
    if text.lstrip().startswith(COMMAND_MARKERS):
        return False
    return True


def count_turns(entries: list[Entry], after_line: int = 0) -> int:
    """How many real user turns appear after `after_line`."""
    return sum(
        1 for e in entries if e.line_no > after_line and is_real_user_turn(e)
    )


def last_line_no(entries: list[Entry]) -> int:
    """The highest line number we have read. This becomes the new watermark."""
    return entries[-1].line_no if entries else 0


def _tool_summary(entry: Entry) -> list[str]:
    """One short line per tool Claude used, e.g. `Edit auth.js`."""
    lines = []
    for block in _blocks(entry):
        if block.get("type") != "tool_use":
            continue
        name = block.get("name", "tool")
        args = block.get("input", {})
        target = ""
        if isinstance(args, dict):
            for key in ("file_path", "path", "pattern", "command", "url", "query"):
                if args.get(key):
                    target = str(args[key])
                    break
        lines.append(f"{name} {target}".strip())
    return lines


def digest(
    entries: list[Entry],
    after_line: int = 0,
    max_chars: int = 12000,
    per_message: int = 800,
) -> str:
    """
    Turn the new part of the transcript into something small enough to hand
    to an LLM. Roughly: what you asked, what Claude did, what Claude said.

    Long messages are trimmed to `per_message` characters, and the whole
    digest is capped at `max_chars` -- keeping the END, because the most
    recent turns matter most.
    """

    def clip(text: str) -> str:
        text = " ".join(text.split())
        if len(text) <= per_message:
            return text
        return text[:per_message] + " ..."

    lines: list[str] = []
    for entry in entries:
        if entry.line_no <= after_line or entry.data.get("isSidechain"):
            continue

        if is_real_user_turn(entry):
            lines.append(f"USER: {clip(_text_of(entry))}")
        elif entry.type == "assistant":
            for tool in _tool_summary(entry):
                lines.append(f"  TOOL: {clip(tool)}")
            said = _text_of(entry)
            if said:
                lines.append(f"CLAUDE: {clip(said)}")

    text = "\n".join(lines)
    if len(text) > max_chars:
        text = "... (earlier turns trimmed)\n" + text[-max_chars:]
    return text
