"""Pretend `claude`, `codex` and `gh` programs, put first on the PATH. No model is called."""

from __future__ import annotations

import json
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from infra import tools

RECORDED = Path(__file__).parent / "recorded"

CLAUDE = """
if args[0] == "auth":
    sys.exit(0 if os.environ.get("LOGGED_IN", "claude codex").count("claude") else 1)
if "/usage" in args:
    print("Current session: 40% used · resets 6pm (Asia/Jerusalem)")
    sys.exit()
if os.environ.get("SLOW"):
    seen(str(os.getpid()))
    time.sleep(60)
seen(sys.stdin.read())
if os.environ.get("BROKEN"):
    sys.exit("claude: " + os.environ["BROKEN"])
if "--json-schema" in args:
    print(json.dumps({"type": "result", "result": "", "structured_output": {"reply": "hello"}}))
    sys.exit()
open("ready.txt", "w").write("ready")
print(open(RECORDED + "/claude.jsonl", encoding="utf-8").read())
"""
CODEX = """
if args[0] == "login":
    sys.exit(0 if os.environ.get("LOGGED_IN", "claude codex").count("codex") else 1)
if args[0] == "app-server":
    for line in sys.stdin:
        asked = json.loads(line)
        window = {"usedPercent": 25, "windowDurationMins": 300}
        result = {"rateLimits": {"primary": window}} if asked["method"].startswith("account") else {}
        if "id" in asked:
            print(json.dumps({"id": asked["id"], "result": result}), flush=True)
    sys.exit()
seen(sys.stdin.read())
if os.environ.get("BROKEN"):
    print(json.dumps({"type": "error", "message": os.environ["BROKEN"]}))
    sys.exit(1)
open("ready.txt", "w").write("ready")
answer = '{"reply": "hello"}' if "--output-schema" in args else "I did it."
open(args[args.index("-o") + 1], "w").write(answer)
print(open(RECORDED + "/codex.jsonl", encoding="utf-8").read())
"""
GH = """
if args == ["auth", "token"]:
    print(os.environ["GH_LOGIN"]) if os.environ.get("GH_LOGIN") else sys.exit("not logged in")
elif args[:2] == ["repo", "clone"]:
    os.execvp("git", ["git", "clone", "-q", f"https://github.com/{args[2]}.git", args[3]])
"""
START = f"""#!{sys.executable}
import json, os, sys, time
args, RECORDED = sys.argv[1:], {str(RECORDED)!r}
def seen(text):
    open({{seen!r}}, "a").write(json.dumps([args, text]) + "\\n")
"""


class Programs:
    def __init__(self, test: unittest.TestCase, root: Path) -> None:
        self.bin, self.log = root / "bin", root / "seen.jsonl"
        self.bin.mkdir()
        for name, text in (("claude", CLAUDE), ("codex", CODEX), ("gh", GH)):
            self.write(self.bin / name, START.format(seen=str(self.log)) + text)
        for name, version in tools.WANTED.items():
            self.write(root / "tools" / "bin" / name, f"#!/bin/sh\necho {name} {version}\n")
        env = {"PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}"}
        for patcher in (patch.dict(os.environ, env), patch.object(tools, "TOOLS", root / "tools")):
            patcher.start()
            test.addCleanup(patcher.stop)

    def write(self, file: Path, text: str) -> None:
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text, encoding="utf-8")
        file.chmod(0o755)

    def seen(self) -> list[tuple[list[str], str]]:
        """What each agent was started with: its arguments, and what it read."""
        lines = self.log.read_text().splitlines() if self.log.exists() else []
        return [(args, text) for args, text in map(json.loads, lines)]
