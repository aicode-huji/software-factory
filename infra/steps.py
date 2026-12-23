"""What an agent is doing now, read from the events that Claude Code and Codex print while they work.

A step is {"at": time, "kind": "says" or "does", "text": one short line}. Events we don't know are ignored.
"""

from __future__ import annotations

import json
import re
import shlex
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

Step = dict[str, Any]
Tell = Callable[[Step], None]


def step(kind: str, text: str) -> Step:
    return {"at": time.time(), "kind": kind, "text": text}


def short(text: str, size: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= size else text[: size - 1].rstrip() + "…"


def remark(text: str) -> str:
    """The first sentence, without markdown."""
    first = text.strip().splitlines()[0] if text.strip() else ""
    first = re.sub(r"[`*]|^#+ ", "", first)
    return short(re.split(r"(?<=[.!?:])\s", first)[0].rstrip(":"), 100)


def file_name(path: str, folder: Path) -> str:
    for root in (folder, folder.resolve()):
        if Path(path).is_relative_to(root):
            return str(Path(path).relative_to(root))
    return Path(path).name


def command_words(command: str, folder: Path) -> str:
    """A command in plain words. Codex wraps each one in a shell: /bin/zsh -lc '...'."""
    try:
        parts = shlex.split(command)
        if len(parts) == 3 and parts[1] in ("-lc", "-c"):
            command = parts[2]
            parts = shlex.split(command)
    except ValueError:
        parts = []
    for root in {str(folder), str(folder.resolve())}:
        command = re.sub(rf"^cd {re.escape(root)}/? *(&&|;) *", "", command).replace(f"{root}/", "")
    simple = len(parts) > 1 and not re.search(r"[|;&<>\n]", command)
    if simple and parts[0] in ("cat", "head", "tail", "nl", "sed") and "-i" not in parts:
        return f"reading {file_name(parts[-1], folder)}"
    if script := re.match(r"(\S+)[^|;&]*<<", command):
        return f"running a {script[1]} script"
    return "running " + short(command.strip().splitlines()[0] if command.strip() else "a command", 60)


def claude_steps(event: dict[str, Any], folder: Path) -> list[Step]:
    found = []
    for part in event["message"]["content"] if event.get("type") == "assistant" else []:
        if part["type"] == "text" and remark(part["text"]):
            found.append(step("says", remark(part["text"])))
        if part["type"] != "tool_use":
            continue
        name, given = part["name"], part["input"]
        if name == "Bash":
            found.append(step("does", command_words(given["command"], folder)))
        elif name in ("Read", "Edit", "Write"):
            verb = {"Read": "reading", "Edit": "editing", "Write": "writing"}[name]
            found.append(step("does", f"{verb} {file_name(given['file_path'], folder)}"))
        elif name in ("Grep", "Glob"):
            found.append(step("does", "searching for " + short(given["pattern"], 60)))
    return found


def codex_steps(event: dict[str, Any], folder: Path) -> list[Step]:
    item = event.get("item") or {}
    what = (event.get("type"), item.get("type"))
    if what == ("item.completed", "agent_message") and item.get("phase") != "final_answer":
        return [step("says", remark(item["text"]))] if remark(item["text"]) else []
    if what == ("item.started", "command_execution"):
        return [step("does", command_words(item["command"], folder))]
    if what == ("item.started", "file_change"):
        names = [file_name(change["path"], folder) for change in item["changes"]]
        return [step("does", "editing " + short(", ".join(names), 60))]
    return []


def reader(agent: str, folder: Path, tell: Tell) -> Callable[[str], None]:
    """Takes the agent's output line by line, and tells the steps in it. A bad line never stops an agent."""
    read = claude_steps if agent == "claude" else codex_steps

    def line(text: str) -> None:
        try:
            found = read(json.loads(text), folder)
        except (ValueError, KeyError, TypeError, AttributeError):
            return
        for one in found:
            tell(one)

    return line
