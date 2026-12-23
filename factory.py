"""LGTM Industries, a software factory. We merge. You worry.

python3 factory.py setup              make your board, and check that everything works
python3 factory.py invite PARTNER     let your partner change your board and your factory
python3 factory.py join OWNER         use your partner's board and factory on this laptop too
python3 factory.py                    open the factory
python3 factory.py doctor             check that everything it needs is here, and works
python3 factory.py practice PRODUCT   try the factory with no GitHub and no model
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import platform
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from infra import tools
from infra.account import GitHubAccount
from infra.agents import run_agent, run_command
from infra.factory import Factory
from infra.hub import GitHub, HubError, Practice
from infra.setup import NotConnected, computer_id, connect, fill, read_settings, take_seat
from infra.start import FACTORY, connect_there, invite, join, make_board, origin, remember_board, same
from infra.web import Server

HERE = Path(__file__).resolve().parent
SETTINGS = HERE / "settings.json"
HELP = """
         On Ubuntu 24.04 and newer, the system may block it even when it's installed. What to do:
         https://code.claude.com/docs/en/sandbox-troubleshooting#add-an-apparmor-profile-for-bubblewrap"""


def token() -> str:
    try:
        found = subprocess.run(["gh", "auth", "token"], capture_output=True, text=True)
    except FileNotFoundError:
        sys.exit("The GitHub command line tool, gh, isn't installed. See https://cli.github.com")
    if found.returncode:
        sys.exit("You aren't logged in to GitHub on this computer. Run: gh auth login")
    return found.stdout.strip()


def old_backlog(product: Path) -> list[dict[str, Any]]:
    """backlog.json, also after setup removed it: then it's in the history."""

    def git(*args: str) -> str:
        return subprocess.run(["git", *args], cwd=product, check=False, capture_output=True, text=True).stdout

    file = product / "backlog.json"
    removed = git("log", "-1", "--format=%H", "--diff-filter=D", "--", "backlog.json").strip()
    text = file.read_text(encoding="utf-8") if file.exists() else git("show", f"{removed}^:backlog.json")
    return list(json.loads(text or "[]"))


def report(what: str, ok: bool, help: str = "") -> bool:
    print(("ok       " if ok else "PROBLEM  ") + what + ("" if ok else f"\n         {help}"), flush=True)
    return ok


def logged_in(agent: str) -> bool:
    command = {"claude": ["claude", "auth", "status"], "codex": ["codex", "login", "status"]}[agent]
    try:
        return subprocess.run(command, capture_output=True, timeout=30).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def choose_agent(wanted: str | None) -> str:
    """The one you asked for, or the first that is installed and logged in."""
    installed = [a for a in ([wanted] if wanted else ["claude", "codex"]) if shutil.which(a)]
    return next((a for a in installed if logged_in(a)), (installed or [wanted or "claude"])[0])


def check_tools(agent: str) -> bool:
    """What must work before setup creates anything. No model is called."""
    good = report("git", bool(shutil.which("git")), "Install git.")
    if report(f"{agent} is installed", bool(shutil.which(agent)), "Install Claude Code or Codex."):
        login = {"claude": "claude auth login", "codex": "codex login"}[agent]
        good &= report(f"{agent} is logged in", logged_in(agent), f"Run: {login}")
    else:
        good = False
    if platform.system() == "Linux":
        there = all(shutil.which(x) for x in ("bwrap", "socat"))
        if not report("sandbox tools", there, "Run: sudo apt install bubblewrap socat"):
            return False
    good &= check_lint_tools()
    try:
        return check_sandbox() and good
    except OSError as e:
        return report("the sandbox", False, str(e))


def check_sandbox() -> bool:
    outside = HERE / "escaped"
    outside.unlink(missing_ok=True)
    with tempfile.TemporaryDirectory(prefix="check-", dir=runs()) as temp:
        folder, never = Path(temp), threading.Event()
        inside = run_command("echo hi > made.txt && cat made.txt", folder, never)
        works = report("the sandbox runs commands", inside.ok, inside.text + HELP)
        run_command(f"touch {shlex.quote(str(outside))}", folder, never)
    escaped = outside.exists()  # in /tmp, the sandbox has its own copy, and touch succeeds
    outside.unlink(missing_ok=True)
    why = "A command could write outside its folder."
    return report("the sandbox stops writing outside", not escaped, why) and works


def check_lint_tools() -> bool:
    """Ruff and mypy, which the factory installs for itself."""
    failed, good = tools.install(), True
    for name, version in tools.WANTED.items():
        why = tools.wrong(name)
        good &= report(f"{name} {version}", not why, f"{why} {failed or tools.AGAIN}")
    return good


def check_lint(hub: GitHub) -> bool:
    """Run the board's ./lint once, on its newest version, in the sandbox: as before every merge."""
    with tempfile.TemporaryDirectory(prefix="lint-", dir=runs()) as temp:
        folder, env = Path(temp) / "board", {**os.environ, **hub.git_env(), "GIT_TERMINAL_PROMPT": "0"}
        command = ["git", "clone", "-q", "--depth", "1", hub.clone_url, str(folder)]
        cloned = subprocess.run(command, env=env, capture_output=True, text=True)
        if cloned.returncode:
            return report("the board can be cloned", False, cloned.stderr.strip()[-300:])
        if not (folder / "lint").exists():
            return report("the board has no ./lint, so nothing is checked before a merge", True)
        answer = run_command("./lint", folder, threading.Event())
        what = f"the board's ./lint passes, in the sandbox ({answer.seconds:.1f} s)"
        return report(what, answer.ok, answer.text)


def check_agent(settings: dict[str, Any]) -> bool:
    """Let the agent do something small. This is the only check that uses a model."""
    print("         asking an agent to write a file, up to a minute...", flush=True)
    task = "Use a shell command to write the word ready into ready.txt."
    with tempfile.TemporaryDirectory(prefix="doctor-", dir=runs()) as temp:
        try:
            answer = run_agent(settings, task, Path(temp), threading.Event())
        except OSError as e:
            return report("an agent works on its own", False, str(e))
        made = answer.ok and (Path(temp) / "ready.txt").exists()
    what = f"an agent works on its own, in its sandbox ({answer.seconds:.0f} s)"
    return report(what, made, answer.text)


def setup(args: argparse.Namespace) -> bool:
    agent = choose_agent(args.agent)
    if not check_tools(agent):
        print("\nNothing was created. Fix the problems above, then run this again.")
        return False
    account = GitHubAccount(token())
    if args.repo:
        report(f"GitHub: you are {account.me()}", True)
    board = args.repo or make_board(account, HERE, args.name)
    found = account.repo(board)
    if not found or not found["permissions"].get("push"):
        raise NotConnected(
            f"{account.me()} can't write to {board}. Ask its owner to invite you, or switch to your other account: "
            "gh auth switch"
        )
    board = str(found["full_name"])
    hub = GitHub(board, account.token)
    if not found["has_issues"]:
        hub.call("PATCH", "", {"has_issues": True})
    connect(hub, board, SETTINGS, agent, args.laptop, args.replace)
    if not same(origin(HERE) or FACTORY, FACTORY):  # not in the template itself
        remember_board(HERE, board, {**os.environ, "GIT_TERMINAL_PROMPT": "0"})
    return check_connection(read_settings(SETTINGS))


def doctor(settings: dict[str, Any]) -> bool:
    return check_connection(settings, check_tools(settings["agent"]))


def check_connection(settings: dict[str, Any], good: bool = True) -> bool:
    """GitHub, the board's ./lint, and the agent. `good`: what was checked before is fine."""
    hub = GitHub(settings["repo"], token())
    try:
        count, left = len(hub.items()), hub.backlog()[1]
    except HubError as e:
        return report("GitHub", False, str(e))
    what = f"GitHub: {count} issues in {hub.repo}"
    good &= report(what, not left, "Some are still missing. Run setup again.")
    good &= check_lint(hub)
    good &= check_agent(settings)
    ready = f"Ready. This is laptop {settings['laptop']} of {settings['repo']}. Open the factory: python3 factory.py"
    print(f"\n{ready}" if good else "\nFix the problems above, then run this again.")
    return good


def runs() -> Path:
    folder = HERE / "runs"
    folder.mkdir(exist_ok=True)
    return folder


def serve(factory: Factory, port: int, every: float) -> None:
    try:
        server = Server(factory, port)  # first: if it's already open, nothing may change
    except OSError:
        sys.exit(f"Port {port} is taken. Is the factory already open? Another port: --port {port + 1}")
    factory.start(every)
    (factory.runs / "port").write_text(str(port))
    print(
        f"LGTM Industries is open at http://localhost:{port}  (Ctrl+C closes it)\nWe merge. You worry.",
        flush=True,
    )
    for closed in (signal.SIGHUP, signal.SIGTERM):  # the terminal's window, or `kill`: the same as Ctrl+C
        if signal.getsignal(closed) != signal.SIG_IGN:  # nohup ignores one on purpose
            signal.signal(closed, signal.default_int_handler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        with contextlib.suppress(OSError):  # the terminal may be gone
            print("\nClosing.", flush=True)
        factory.do("stop", {})
        end = time.time() + 15
        while factory.job and time.time() < end:
            time.sleep(0.2)


def practice(product: Path, agent: str, port: int) -> None:
    main = ["git", f"--git-dir={product / '.git'}", "rev-parse", "-q", "--verify", "refs/heads/main"]
    if subprocess.run(main, capture_output=True).returncode:
        sys.exit(
            f"{product} is not the folder of a board. Give the folder that setup cloned, for example: "
            "python3 factory.py practice ../my-board"
        )
    if not check_lint_tools():
        sys.exit(1)
    folder = Path(tempfile.mkdtemp(prefix="practice-", dir=runs()))  # apart from your real factory's
    hub = Practice(product, folder)
    fill(hub, old_backlog(product))
    serve(Factory(hub, {"agent": agent, "laptop": "A"}, folder), port, 1)


def open_factory(settings: dict[str, Any], port: int) -> None:
    if why := tools.missing():
        sys.exit(f"{why}\n{tools.AGAIN}")
    hub, computer = GitHub(settings["repo"], token()), computer_id(SETTINGS)
    take_seat(hub, settings["repo"], computer, settings["laptop"])
    serve(Factory(hub, {**settings, "computer": computer}, runs()), port, 5)


def arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--port", type=int, default=8700)
    commands = parser.add_subparsers(dest="command")
    one = commands.add_parser("setup")
    one.add_argument(
        "repo", nargs="?", help="OWNER/REPO of a board that exists. Without it, setup makes yours"
    )
    one.add_argument("--name", help="another name for your new board")
    one.add_argument("--laptop", choices=["A", "B"], help="only to change what setup chooses by itself")
    one.add_argument(
        "--replace", action="store_true", help="take the place of a computer that had this letter"
    )
    one.add_argument("--agent", choices=["claude", "codex"])
    commands.add_parser("invite").add_argument("partner", help="your partner's GitHub username")
    commands.add_parser("join").add_argument(
        "owner", help="the GitHub username of the partner who invited you"
    )
    commands.add_parser("doctor")
    two = commands.add_parser("practice")
    two.add_argument("product", type=Path, help="the folder of the product")
    two.add_argument("--agent", choices=["practice", "claude", "codex"], default="practice")
    return parser.parse_args()


def main() -> None:
    args = arguments()
    if args.command == "practice":
        return practice(args.product, args.agent, args.port)
    try:
        if args.command == "setup":
            sys.exit(0 if setup(args) else 1)
        if args.command == "invite":
            return invite(GitHubAccount(token()), HERE, args.partner)
        if args.command == "join":
            return join(GitHubAccount(token()), HERE, args.owner, connect_there)
    except (NotConnected, HubError) as e:
        sys.exit(f"\n{e}")
    except KeyboardInterrupt:
        sys.exit("\nStopped. Run the same command again to go on.")
    settings = read_settings(SETTINGS)
    if "repo" not in settings:
        if args.command == "doctor":
            check_tools(choose_agent(None))
        sys.exit("Set it up first: python3 factory.py setup")
    if args.command == "doctor":
        sys.exit(0 if doctor(settings) else 1)
    try:
        open_factory(settings, args.port)
    except (NotConnected, HubError) as e:
        sys.exit(str(e))


if __name__ == "__main__":
    main()
