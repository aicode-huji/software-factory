"""How much of this laptop's Claude or Codex plan is left. It asks the tool itself, not a model.

Shown on this screen only: never written to GitHub. If it can't be read, the answer is an empty list, not a guess.
"""

from __future__ import annotations

import json
import re
import subprocess
import tempfile
import threading
import time
from typing import Any

from infra.agents import clean_env, end_group

LINE = re.compile(r"Current ([^:]+): (\d+)% used")
RESETS = re.compile(r"resets ([^(]+)")


def from_claude(text: str, model: str) -> list[dict[str, Any]]:
    """Lines like: Current week (all models): 20% used · day 7 of 7 · resets Dec 23, 1am (Asia/Jerusalem)"""
    found = []
    for line in text.splitlines():
        m = LINE.match(line.strip())
        if not m:
            continue
        name, _, only = m[1].partition(" (")
        only = only.rstrip(")").lower()
        if only and only != "all models" and (model or "sonnet").lower() not in only:
            continue  # a limit on a model that this laptop doesn't use
        resets = RESETS.search(line)
        when = resets[1].strip() if resets else ""
        found.append({"name": f"this {name}", "left": max(0, 100 - int(m[2])), "resets": when})
    return found


def from_codex(result: Any) -> list[dict[str, Any]]:
    """Only the two windows. The rest of the answer (account, credits) stays here."""
    found = []
    limits = result.get("rateLimits") if isinstance(result, dict) else None
    for which in ("primary", "secondary"):
        window = limits.get(which) if isinstance(limits, dict) else None
        if not isinstance(window, dict) or not isinstance(window.get("usedPercent"), (int, float)):
            continue
        minutes, at = window.get("windowDurationMins"), window.get("resetsAt")
        hours = round(minutes / 60) if isinstance(minutes, (int, float)) else 0
        name = "this week" if hours == 168 else f"these {hours} hours" if hours else "now"
        when = time.strftime("%a %H:%M", time.localtime(at)) if isinstance(at, (int, float)) else ""
        found.append({"name": name, "left": max(0, round(100 - window["usedPercent"])), "resets": when})
    return found


def ask_claude() -> str:
    command = ["claude", "-p", "--safe-mode", "--strict-mcp-config", "--no-session-persistence", "/usage"]
    with tempfile.TemporaryDirectory() as folder:
        done = subprocess.run(
            command, cwd=folder, env=clean_env(), stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60
        )  # fmt: skip
    return done.stdout


def ask_codex() -> Any:
    """Codex answers on a small server of its own: say hello, then ask for the limits."""
    server = subprocess.Popen(
        ["codex", "app-server"], env=clean_env(), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, text=True, bufsize=1, start_new_session=True,
    )  # fmt: skip
    timer = threading.Timer(20, end_group, [server])
    timer.start()
    with server:
        try:
            return talk(server)
        finally:
            timer.cancel()
            end_group(server)


def talk(server: subprocess.Popen[str]) -> Any:
    assert server.stdin and server.stdout
    hello = {"id": 1, "method": "initialize", "params": {"clientInfo": {"name": "factory", "version": "1"}}}
    print(json.dumps(hello), file=server.stdin)
    for line in server.stdout:
        answer = json.loads(line)
        if answer.get("id") == 1:
            print(json.dumps({"method": "initialized"}), file=server.stdin)
            print(json.dumps({"id": 2, "method": "account/rateLimits/read"}), file=server.stdin)
        elif answer.get("id") == 2:
            return answer.get("result")
    return None


def read_usage(agent: str, model: str) -> list[dict[str, Any]]:
    try:
        return from_claude(ask_claude(), model) if agent == "claude" else from_codex(ask_codex())
    except (OSError, ValueError, AttributeError, subprocess.SubprocessError):
        return []
