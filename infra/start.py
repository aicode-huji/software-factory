"""The first steps: `setup` makes your board, `invite` lets your partner in, and `join` is what the partner runs.

A factory knows its board from product.json, which setup commits to the factory's repo. To let the partner find
both repos by the owner's name alone, invite writes the board's name into the factory repo's description.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import time
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

from infra.account import Account
from infra.hub import HubError
from infra.setup import NotConnected, read_settings

BOARD, FACTORY = "aicode-huji/pixel-board", "aicode-huji/software-factory"  # the templates
ABOUT = "Software factory of "  # ...OWNER/board: the description of a factory that has been shared
RUN = "python3 factory.py"


def say(text: str) -> None:
    print(text, flush=True)


def origin(folder: Path) -> str:
    """OWNER/NAME of the repo that a folder is a clone of. Empty if it isn't one."""
    if not (folder / ".git").exists():
        return ""
    url = subprocess.run(
        ["git", "remote", "get-url", "origin"], cwd=folder, capture_output=True, text=True
    ).stdout
    found = re.search(r"([^/:]+/[^/:]+?)(?:\.git)?/?$", url.strip())
    return found[1] if found else ""


def same(a: str, b: str) -> bool:
    return a.lower() == b.lower()


def known_board(home: Path) -> str:
    file = home / "product.json"
    return str(json.loads(file.read_text(encoding="utf-8"))["board"]) if file.exists() else ""


def clone(account: Account, repo: str, folder: Path) -> None:
    """Clone it, or use the clone that's there. Never touch another folder with that name."""
    if same(origin(folder), repo):
        return say(f"ok       {folder} is already there")
    check_free(repo, folder)
    account.clone(repo, folder)
    say(f"ok       cloned {repo} into {folder}")


def check_free(repo: str, folder: Path) -> None:
    if folder.exists() and not same(origin(folder), repo):
        raise NotConnected(
            f"The folder {folder} already exists, and it isn't a clone of {repo}. Nothing was changed. "
            "Rename or move that folder, then run this again."
        )


def my_factory(account: Account, home: Path) -> str:
    """This factory's own repo, if we may write to it."""
    me, repo = account.me(), origin(home)
    say(f"ok       GitHub: you are {me}")
    if not repo or same(repo, FACTORY):
        raise NotConnected(
            "This folder isn't your own copy of the factory. Make one, and run setup there:\n"
            f"gh repo create my-factory --private --template {FACTORY} --clone"
        )
    found = account.repo(repo)
    if not found or not found["permissions"].get("push"):
        raise NotConnected(
            f"You are logged in to GitHub as {me}, who can't write to {repo}. "
            "If you have another account, switch to it with: gh auth switch"
        )
    return str(found["full_name"])


def make_board(account: Account, home: Path, name: str | None, wait: float = 2) -> str:
    """`setup` with no repo: the board of this factory. Makes it if there is none. Safe to run again."""
    factory, known = my_factory(account, home), known_board(home)
    board = known or board_name(factory, name)
    folder = home.parent / board.partition("/")[2]
    check_free(board, folder)
    there = account.repo(board)
    if there and not known and not is_board(there):
        raise NotConnected(
            f"{board} already exists, and it isn't a pixel board. Nothing was changed. Choose another name:\n"
            f"{RUN} setup --name my-pixel-board"
        )
    if known and not there:
        raise NotConnected(
            f"This factory's board is {board}, but you can't open it. Ask its owner to invite you."
        )
    if there:
        say(f"ok       your board is {board}")
    else:
        create_board(account, board)
    wait_for_files(account, board, wait)
    clone(account, board, folder)
    return board


def board_name(factory: str, name: str | None) -> str:
    """The name you chose, or the factory's own: my-factory -> my-board."""
    owner, _, short = factory.partition("/")
    usual = short.replace("factory", "board") if "factory" in short else f"{short}-board"
    return f"{owner}/{name or usual}"


def is_board(repo: dict[str, Any]) -> bool:
    return same((repo.get("template_repository") or {}).get("full_name") or "", BOARD)


def create_board(account: Account, board: str) -> None:
    try:
        account.create(BOARD, board)
    except HubError as e:
        if e.status == 404:
            raise NotConnected(f"You can't open {BOARD}. Ask the lab instructor for access.") from None
        raise
    say(f"ok       made the private repo {board}")


def wait_for_files(account: Account, board: str, wait: float) -> None:
    """GitHub copies the template's files a little after it makes the repo."""
    for _ in range(60):
        if account.has_files(board):
            return
        time.sleep(wait)
    raise NotConnected(f"GitHub hasn't copied the files into {board} yet. Run setup again in a minute.")


def remember_board(home: Path, board: str, env: dict[str, str]) -> None:
    """Commit product.json to the factory's repo, so that whoever clones it knows the board."""
    if known_board(home) != board:
        (home / "product.json").write_text(json.dumps({"board": board}, indent=2) + "\n", encoding="utf-8")

    def git(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["git", *args], cwd=home, capture_output=True, text=True, env=env)

    if git("status", "--porcelain", "--", "product.json").stdout.strip():
        git("add", "product.json")
        who = (
            []
            if git("config", "user.email").stdout
            else ["-c", "user.name=factory setup", "-c", "user.email=factory@users.noreply.github.com"]
        )
        git(*who, "commit", "-q", "-m", "This factory's board", "--", "product.json")
    waiting = git("log", "HEAD", "--not", "--remotes=origin", "--format=%H", "--", "product.json").stdout
    if waiting.strip() and git("push", "-q", "origin", "HEAD").returncode:
        say("PROBLEM  product.json was committed, but not pushed. Run: git pull --rebase, and then: git push")


def invite(account: Account, home: Path, partner: str, ask: Callable[[str], str] = input) -> None:
    factory, board = my_factory(account, home), known_board(home)
    if not board:
        raise NotConnected(f"This factory has no board yet. Run: {RUN} setup")
    for repo in (factory, board):
        found = account.repo(repo)
        if not found or not found["permissions"].get("admin"):
            raise NotConnected(f"Only the owner of {repo} can invite someone to it.")
    person = account.user(partner)
    if not person:
        raise NotConnected(
            f"GitHub has no user called {partner}. Ask your partner to run: gh api user --jq .login"
        )
    login = str(person["login"])
    if same(login, account.me()):
        raise NotConnected("That's you. Give your partner's username.")
    name = f" ({person['name']})" if person.get("name") else ""
    say(f"\nThis lets {login}{name} change {board} and {factory}.\nTheir page: https://github.com/{login}")
    if ask("Is this your partner? Type yes: ").strip().lower() not in ("y", "yes"):
        return say("Nobody was invited.")
    account.describe(factory, ABOUT + board)
    for repo in (board, factory):  # the factory last: join starts when it sees that one
        sent = account.invite(repo, login)
        say(f"ok       {login} {'is invited to' if sent else 'already has access to'} {repo}")
    say(
        f"\nNow {login} runs this, in the folder of their own factory:\n\n  {RUN} join {factory.partition('/')[0]}\n"
    )


def join(
    account: Account,
    home: Path,
    owner: str,
    connect: Callable[[Path, str], bool],
    wait: float = 5,
    tries: int = 120,
) -> None:
    """Get the owner's board and factory, next to your own. `connect` runs setup in the new factory."""
    me = account.me()
    say(f"ok       GitHub: you are {me}")
    owner, _, chosen = owner.partition("/")
    if same(owner, me):
        raise NotConnected("That's you. Give the username of the partner whose board you both use.")
    if port := open_factory(home):
        raise NotConnected(
            f"Your own factory is still open, at http://localhost:{port}. Close it with Ctrl+C in its terminal, "
            "then run this again."
        )
    factory, board = find(account, owner, chosen, me, wait, tries)
    base = home.parent / owner
    folders = [(factory, base / factory.partition("/")[2]), (board, base / board.partition("/")[2])]
    for repo, folder in folders:
        check_free(repo, folder)
    for repo, folder in folders:
        clone(account, repo, folder)
    there = folders[0][1]
    if not same(known_board(there), board):
        raise NotConnected(
            f"{factory} doesn't say that its board is {board}. Its owner should run setup again."
        )
    ready = connect(there, board)
    say(
        f"\nYour own board and factory stay where they were. {'Next' if ready else 'After fixing the problems above'}:\n"
    )
    say(f"  cd {there}\n  {RUN}\n")


def find(account: Account, owner: str, chosen: str, me: str, wait: float, tries: int) -> tuple[str, str]:
    """The owner's factory and board, once we are invited to both. Accepts only those two invitations."""
    for attempt in range(tries):
        invited = {str(i["repo"]).lower(): i for i in account.invitations()}
        ours = {
            **{str(r["repo"]).lower(): r for r in account.shared()},
            **invited,
        }  # invited, or open already
        factory, board = shared_factory(list(ours.values()), owner, chosen)
        if factory and same(board.partition("/")[0], owner) and board.lower() in ours:
            for repo in (factory, board):
                if repo.lower() in invited:
                    account.accept(int(invited[repo.lower()]["id"]))
                    say(f"ok       accepted the invitation to {repo}")
            return factory, board
        if attempt == 0:
            say(f"         no invitation from {owner} yet. In {owner}'s factory folder: {RUN} invite {me}")
            say("         waiting for it...")
        time.sleep(wait)
    raise NotConnected(f"There is still no invitation from {owner}. Check the name, and run this again.")


def shared_factory(repos: list[dict[str, Any]], owner: str, chosen: str) -> tuple[str, str]:
    """The factory among the repos that the owner shares, and its board. Empty if it isn't there yet."""
    found = []
    for repo in repos:
        who, _, name = str(repo["repo"]).partition("/")
        if same(who, owner) and repo["about"].startswith(ABOUT) and (not chosen or same(name, chosen)):
            found.append((str(repo["repo"]), str(repo["about"]).removeprefix(ABOUT)))
    if len(found) > 1:
        lines = "\n".join(f"{RUN} join {factory}" for factory, _ in found)
        raise NotConnected(f"{owner} shares several factories with you. Say which:\n{lines}")
    return found[0] if found else ("", "")


def open_factory(home: Path) -> int:
    """The port of this folder's own factory, if it's open. Otherwise 0."""
    file = home / "runs" / "port"
    if not file.exists():
        return 0
    port, mine = int(file.read_text() or 0), read_settings(home / "settings.json").get("repo")
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/state", timeout=5) as reply:
            return port if json.loads(reply.read()).get("repo") == mine else 0
    except (OSError, ValueError):
        return 0


def connect_there(folder: Path, board: str) -> bool:
    return subprocess.run([sys.executable, "factory.py", "setup", board], cwd=folder).returncode == 0
