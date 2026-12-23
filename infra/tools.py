"""Ruff and mypy, for the product's ./lint: in .tools/, inside the factory's folder, in the versions of tools.txt.

Only installing them needs the network. The factory puts .tools/bin first on the PATH of agents and commands.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
TOOLS = HERE / ".tools"
WANTED = dict(re.findall(r"^(\w+)==(\S+)$", (HERE / "tools.txt").read_text(encoding="utf-8"), re.MULTILINE))
AGAIN = "Run: python3 factory.py doctor"  # it installs what is missing, also before setup


def path() -> str:
    return f"{TOOLS / 'bin'}{os.pathsep}{os.environ.get('PATH', os.defpath)}"


def wrong(name: str) -> str:
    """Why this tool can't be used. Empty if it runs, and is the right version."""
    try:
        done = subprocess.run(
            [str(TOOLS / "bin" / name), "--version"], capture_output=True, text=True, timeout=60
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        return "It isn't installed." if isinstance(e, FileNotFoundError) else f"It doesn't run: {e}"
    if done.returncode:
        return f"It doesn't run: {(done.stderr or done.stdout).strip()[-300:]}"
    return "" if WANTED[name] in done.stdout.split() else f"It's another version: {done.stdout.strip()}"


def missing() -> str:
    return "\n".join(f"{name}: {why}" for name in WANTED if (why := wrong(name)))


def install() -> str:
    """Make .tools/, unless it's fine as it is. Returns what to do if it failed."""
    if not missing():
        return ""
    print("         installing Ruff and mypy, less than a minute...", flush=True)
    env = {**os.environ, "PIP_USER": "0", "PIP_DISABLE_PIP_VERSION_CHECK": "1"}

    def run(*command: str) -> str:
        try:
            done = subprocess.run(command, capture_output=True, text=True, env=env, timeout=300)
        except (OSError, subprocess.TimeoutExpired) as e:
            return str(e)
        return (done.stdout + done.stderr).strip()[-600:] or "it failed" if done.returncode else ""

    if error := run(sys.executable, "-m", "venv", "--clear", str(TOOLS)):
        if "ensurepip" in error or "No module named" in error:
            return "Python can't make a virtual environment here. Run: sudo apt install python3-venv"
        return f"Python can't make a virtual environment: {error}\n         {AGAIN}"
    python = str(TOOLS / "bin" / "python")
    if error := run(python, "-m", "pip", "install", "-q", "-r", str(HERE / "tools.txt")):
        return f"They couldn't be downloaded. Is there a network? {AGAIN}\n         {error}"
    return ""
