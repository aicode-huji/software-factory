"""Runs Claude Code or Codex with nobody at the keyboard, inside its sandbox.

An agent can read this computer's files, but can write only in its own copy of the product, and its commands
have no network. Nothing here skips permissions: what isn't allowed is refused.
"""

from __future__ import annotations

import contextlib
import json
import os
import platform
import re
import signal
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from infra import tools
from infra.steps import Tell, reader, step

ONLY_READ = "Don't edit files: only read them, and run commands. Whatever you change is undone when you end."
SECRETS = ["~/.ssh", "~/.config/gh", "~/.aws", "~/.netrc"]


@dataclass
class Answer:
    ok: bool
    text: str
    seconds: float = 0

    @property
    def output(self) -> str:
        return self.text


class Stopped(Exception):
    """Someone pressed Stop."""


def clean_env() -> dict[str, str]:
    drop = ("GITHUB_TOKEN", "GH_TOKEN", "CLAUDECODE")
    kept = {k: v for k, v in os.environ.items() if k not in drop and not k.startswith("CLAUDE_CODE_")}
    return {**kept, "PATH": tools.path()}


def execute(
    command: list[str],
    folder: Path,
    stdin: str,
    limit: float,
    stop: threading.Event,
    line: Callable[[str], None] = lambda text: None,
) -> tuple[int, str, str]:
    """Run a program to its end, a time limit, or Stop. Everything it started ends with it.

    `line` gets each line of its output as soon as it's written. Returns its exit code, output and errors.
    """
    form: dict[str, Any] = {"mode": "w+", "encoding": "utf-8", "errors": "replace"}
    with tempfile.TemporaryFile(**form) as out, tempfile.TemporaryFile(**form) as err:
        process = subprocess.Popen(
            command, cwd=folder, env=clean_env(), stdin=subprocess.PIPE, stdout=out, stderr=err,
            text=True, encoding="utf-8", start_new_session=True,
        )  # fmt: skip
        assert process.stdin
        with contextlib.suppress(BrokenPipeError), process.stdin:
            process.stdin.write(stdin)
        read_new = follow(out.fileno(), line)
        end, late = time.time() + limit, False
        while process.poll() is None and not stop.is_set() and not late:
            with contextlib.suppress(subprocess.TimeoutExpired):
                process.wait(0.1)
            read_new()
            late = time.time() > end
        end_group(process)
        code = process.wait()
        read_new()
        if stop.is_set():
            raise Stopped
        out.seek(0)
        err.seek(0)
        text, errors = out.read(), err.read()
    return (124, text, errors + f"\nStopped after {limit:.0f} seconds.") if late else (code, text, errors)


def follow(file: int, line: Callable[[str], None]) -> Callable[[], None]:
    """For a file that a program writes: each call gives the new whole lines to `line`."""
    seen, rest = 0, b""

    def read_new() -> None:
        nonlocal seen, rest
        while more := os.pread(file, 1 << 20, seen):  # pread: the program keeps its own place in the file
            seen += len(more)
            *whole, rest = (rest + more).split(b"\n")
            for one in whole:
                line(one.decode("utf-8", "replace"))

    return read_new


def end_group(process: subprocess.Popen[str]) -> None:
    """End a program, and everything that it started."""
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(process.pid, signal.SIGKILL)


def in_sandbox(command: str, folder: Path) -> list[str]:
    """The product's own commands run code that an agent wrote, so they get a sandbox too."""
    where = str(folder.resolve())
    if platform.system() == "Darwin":
        profile = (
            '(version 1)(allow default)(deny network*)(allow network* (local ip "localhost:*"))'
            '(allow network-outbound (remote ip "localhost:*"))(deny file-write*)'
            f'(allow file-write* (subpath "{where}") (subpath "/private/tmp") (subpath "/private/var/folders")'
            ' (subpath "/dev"))'
        )
        return ["sandbox-exec", "-p", profile, "sh", "-c", command]
    return [
        "bwrap", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc", "--tmpfs", "/tmp",
        "--ro-bind-try", str(tools.TOOLS), str(tools.TOOLS),  # hidden otherwise, if the factory is in /tmp
        "--bind", where, where, "--unshare-net", "--die-with-parent", "--chdir", where, "sh", "-c", command,
    ]  # fmt: skip


def run_command(command: str, folder: Path, stop: threading.Event, limit: float = 180) -> Answer:
    start = time.time()
    code, out, err = execute(in_sandbox(command, folder), folder, "", limit, stop)
    return Answer(code == 0, (out + err).strip()[-6000:], time.time() - start)


def models(agent: str) -> list[dict[str, str]]:
    """The models to choose from. Codex can list its own; Claude Code can't, but these names always mean the newest."""
    if agent == "claude":
        return [
            {"id": "", "name": "Sonnet (the factory's default)"},
            {"id": "haiku", "name": "Haiku: fastest"},
            {"id": "opus", "name": "Opus: stronger, uses more of your plan"},
            {"id": "fable", "name": "Fable: strongest, uses the most"},
        ]
    found = [{"id": "", "name": "Your Codex default"}]
    try:
        done = subprocess.run(["codex", "debug", "models"], capture_output=True, text=True, timeout=15)
        listed = [m for m in json.loads(done.stdout)["models"] if m.get("visibility") == "list"]
        return found + [
            {"id": str(m["slug"]), "name": str(m.get("display_name") or m["slug"])} for m in listed
        ]
    except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired):
        return found  # not installed, or a version that lists them differently


def claude(settings: dict[str, Any], *form: str) -> list[str]:
    model = settings.get("model") or "sonnet"
    return [
        "claude", "-p", "--safe-mode", "--strict-mcp-config", "--no-session-persistence",
        "--output-format", *(form or ("json",)), "--model", model, "--effort", settings.get("effort") or "low",
    ]  # fmt: skip


def codex(settings: dict[str, Any], answer: Path, sandbox: str) -> list[str]:
    command = [
        "codex", "exec", "--sandbox", sandbox, "--skip-git-repo-check", "--ephemeral", "-o", str(answer),
    ]  # fmt: skip
    if settings.get("model"):
        command += ["--model", settings["model"]]
    return [*command, "-c", f'model_reasoning_effort="{settings.get("effort") or "low"}"']


def claude_answer(code: int, out: str, err: str) -> tuple[bool, dict[str, Any]]:
    """The last event is the answer. An agent that ended early has none."""
    for event in reversed(events(out)):
        if event.get("type") == "result":
            return code == 0 and not event.get("is_error"), event
    return False, {"result": plain(out, err) or f"claude ended with code {code} and no answer"}


def events(out: str) -> list[dict[str, Any]]:
    found = []
    for text in out.splitlines():
        try:
            event = json.loads(text)
        except ValueError:
            continue
        if isinstance(event, dict):
            found.append(event)
    return found


def plain(out: str, err: str) -> str:
    """What went wrong, without the events: error messages, and lines that aren't events."""
    said = [str(e.get("message") or (e.get("error") or {}).get("message") or "")
            for e in events(out) if e.get("type") in ("error", "turn.failed")]  # fmt: skip
    said += [text for text in out.splitlines() if not text.startswith("{")]
    return "\n".join([*dict.fromkeys(said), err]).strip()[-3000:]


def run_agent(
    settings: dict[str, Any],
    prompt: str,
    folder: Path,
    stop: threading.Event,
    can_edit: bool = True,
    tell: Tell = lambda step: None,
) -> Answer:
    """Run an agent to its end. `tell` hears what it says and does meanwhile."""
    if settings["agent"] == "practice":
        return practice_agent(folder, stop, can_edit, tell)
    start = time.time()
    limit = float(settings.get("minutes_per_agent") or 10) * 60
    line = reader(settings["agent"], folder, tell)
    if settings["agent"] == "claude":
        command = [*claude(settings, "stream-json", "--verbose"), *claude_limits(can_edit)]
        ok, reply = claude_answer(*execute(command, folder, prompt, limit, stop, line))
        return Answer(ok, str(reply.get("result") or ""), time.time() - start)
    with tempfile.TemporaryDirectory() as temp:
        file = Path(temp) / "answer.md"
        # not "read-only" if it can't edit: no check runs there, since Ruff, mypy and tests write files.
        # Whatever it changes is undone when it ends: see Job.agent
        command = [*codex(settings, file, "workspace-write"), "--json", "-"]
        told = prompt if can_edit else f"{prompt}\n\n{ONLY_READ}"
        code, out, err = execute(command, folder, told, limit, stop, line)
        text = no_local_links(file.read_text(encoding="utf-8")) if file.exists() else ""
    ok = code == 0 and bool(text)
    text = text or plain(out, err) or f"codex ended with code {code} and no answer"
    return Answer(ok, text, time.time() - start)


def no_local_links(text: str) -> str:
    """Codex links files as [game.py](/home/you/.../game.py:12). On GitHub that is a dead link with your folders."""
    return re.sub(r"\[([^\]]+)\]\(/[^)]*?(:\d+)?\)", r"\1\2", text)


def claude_limits(can_edit: bool) -> list[str]:
    """It may run every command, but only inside the sandbox: no network, and it writes only in its folder."""
    sandbox = {
        "enabled": True,
        "failIfUnavailable": True,
        "autoAllowBashIfSandboxed": True,
        "allowUnsandboxedCommands": False,
        "network": {"strictAllowlist": True, "allowedDomains": [], "allowLocalBinding": True},
        "credentials": {"files": [{"path": p, "mode": "deny"} for p in SECRETS]},
    }
    permissions = {"deny": [f"Read({p}/**)" for p in SECRETS]}
    editing = ["--permission-mode", "acceptEdits"] if can_edit else ["--tools", "Read,Grep,Glob,Bash"]
    given = json.dumps({"sandbox": sandbox, "permissions": permissions})
    return ["--settings", given, "--allowedTools", "Bash", *editing]


def ask_for_json(
    settings: dict[str, Any], role: str, question: str, schema: dict[str, Any], stop: threading.Event
) -> dict[str, Any]:
    """One question to a model with no tools, answered in a fixed shape. The product manager uses this."""
    with tempfile.TemporaryDirectory() as temp:
        folder, shape = Path(temp), json.dumps(schema)
        if settings["agent"] == "claude":
            command = [*claude(settings), "--tools", "", "--system-prompt", role, "--json-schema", shape]
            ok, reply = claude_answer(*execute(command, folder, question, 600, stop))
            if not ok or not isinstance(reply.get("structured_output"), dict):
                raise RuntimeError(str(reply.get("result") or "no answer")[:500])
            return dict(reply["structured_output"])
        (folder / "schema.json").write_text(shape)
        command = codex(settings, folder / "answer.json", "read-only")
        command += ["--output-schema", str(folder / "schema.json"), "-"]
        code, out, err = execute(command, folder, role + "\n\n" + question, 600, stop)
        if code or not (folder / "answer.json").exists():
            raise RuntimeError((err or out).strip()[-500:] or "no answer")
        return dict(json.loads((folder / "answer.json").read_text(encoding="utf-8")))


def practice_agent(folder: Path, stop: threading.Event, can_edit: bool, tell: Tell) -> Answer:
    """No model at all: waits a little, and adds a line to a file."""
    seconds = float(os.environ.get("PRACTICE_SECONDS", "4"))
    for kind, text in (
        ("says", "I'll read the rules first, to see where this belongs."),
        ("does", "reading game.py"),
        ("says", "The change is small, so I'll write it now."),
        ("does", "running ./check"),
    ):
        tell(step(kind, text))
        if stop.wait(seconds / 4):
            raise Stopped
    if can_edit:
        notes = folder / f"practice-{time.time_ns()}.txt"
        notes.write_text("A practice agent was here.\n")
    return Answer(True, "This is practice: I only added a file.", seconds)
