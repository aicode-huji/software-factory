"""Connecting a computer to a product: which laptop it is, and turning backlog.json into issues exactly once.

Each computer has a random id in its settings.json. Shared notes on GitHub say which computer is laptop A and
which is laptop B, and which one is creating the issues now.
"""

from __future__ import annotations

import json
import secrets
import threading
import time
from pathlib import Path
from typing import Any

from infra.hub import THEME, Hub, HubError, Note

LETTERS = ("A", "B")
BEAT = 45.0  # while creating issues, say so this often
SILENT = 180.0  # after this much silence, another computer may take over


class NotConnected(Exception):
    """Why this computer can't be connected, and what to do."""


def read_settings(path: Path) -> dict[str, Any]:
    return dict(json.loads(path.read_text(encoding="utf-8"))) if path.exists() else {}


def write_settings(path: Path, settings: dict[str, Any]) -> None:
    path.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")


def computer_id(path: Path) -> str:
    """This computer's random id. It's saved at once, so that setup still knows it after a crash."""
    settings = read_settings(path)
    if "computer" not in settings:
        settings["computer"] = secrets.token_hex(8)
        write_settings(path, settings)
    return str(settings["computer"])


def ago(seconds: float) -> str:
    for size, name in ((86400, "day"), (3600, "hour"), (60, "minute")):
        if seconds >= size:
            count = int(seconds // size)
            return f"{count} {name}{'s' if count > 1 else ''} ago"
    return "just now"


def take_seat(hub: Hub, repo: str, me: str, letter: str | None = None, replace: bool = False) -> str:
    """Be laptop A or B. Without a letter: the one this computer already is, or else the first free one."""
    for _ in range(5):
        notes = hub.notes()
        seats = {x: notes[f"laptop-{x}"] for x in LETTERS if f"laptop-{x}" in notes}
        mine = [x for x in LETTERS if whose(seats.get(x)) == me]
        possible = mine + [x for x in LETTERS if x not in seats]
        if not letter and not possible:
            raise NotConnected(both_taken(repo, {x: ago(hub.now() - n.at) for x, n in seats.items()}))
        choice = letter or possible[0]
        seat = seats.get(choice)
        if seat and choice not in mine and not replace:
            other = possible[0] if possible else "B" if choice == "A" else "A"
            raise NotConnected(in_use(repo, choice, ago(hub.now() - seat.at), other))
        if hub.put_note(f"laptop-{choice}", {"computer": me}, seat.version if seat else None):
            for x in mine:
                if x != choice:
                    hub.drop_note(f"laptop-{x}")
            return choice
    raise NotConnected("Another computer is connecting at the same moment. Run setup again.")


def both_taken(repo: str, seen: dict[str, str]) -> str:
    laptops = " and ".join(f"{x} ({when})" for x, when in seen.items())
    return (
        f"Two computers are already connected to {repo}: laptops {laptops}. If this computer is one of them, in "
        f"a new folder, or takes its place, say which:\n"
        f"python3 factory.py setup {repo} --laptop A --replace"
    )


def in_use(repo: str, letter: str, seen: str, other: str) -> str:
    return (
        f"Laptop {letter} is already in use by another computer (last seen {seen}). "
        f"Run setup again with --laptop {other}:\npython3 factory.py setup {repo} --laptop {other}\n"
        f"If this is the same person's laptop, with a new copy of the factory:\n"
        f"python3 factory.py setup {repo} --laptop {letter} --replace"
    )


def whose(seat: Note | None) -> str:
    return str(seat.data.get("computer")) if seat else ""


class Claim:
    """The right to create the issues. It's refreshed on its own thread, also while GitHub makes us wait."""

    def __init__(self, hub: Hub, me: str, letter: str, version: str) -> None:
        self.hub, self.data, self.version = hub, {"computer": me, "laptop": letter}, version
        self.done, self.of = 0, 0
        self.lost = False
        self.last = time.time()
        self.lock = threading.Lock()
        self.over = threading.Event()
        threading.Thread(target=self.keep, daemon=True).start()

    def keep(self) -> None:
        while not self.over.wait(BEAT):
            try:
                self.beat()
            except (HubError, OSError):
                pass  # still() tries again, and doesn't go on without it

    def beat(self) -> None:
        with self.lock:
            if self.lost or self.over.is_set():
                return
            data = {**self.data, "done": self.done, "of": self.of}
            version = self.hub.put_note("setup", data, self.version)
            if version is None:
                self.lost = True
            else:
                self.version, self.last = version, time.time()

    def still(self) -> bool:
        """Is it ours? After a long silence, for example if the laptop slept, ask GitHub before going on."""
        if time.time() - self.last > SILENT / 2:
            self.beat()
        return not self.lost

    def end(self) -> None:
        self.over.set()
        with self.lock:
            if not self.lost:
                self.hub.drop_note("setup")


def fill(hub: Hub, wanted: list[dict[str, Any]], pause: float = 0, claim: Claim | None = None) -> bool:
    """Turn the backlog into issues. Safe to run again: it skips those that are there. False: the claim was lost."""
    there = {item.title for item in hub.items().values()}
    todo = [w for w in wanted if w["title"] not in there]
    if claim:
        claim.of, claim.done = len(wanted), len(wanted) - len(todo)
    if claim and todo:
        minutes = max(1, round(len(todo) * (pause + 1.4) / 60))
        about = f"{minutes} minute{'s' if minutes > 1 else ''}"
        print(f"         creating {len(todo)} issues, about {about}. GitHub limits how fast.", flush=True)
    for w in todo:
        if claim and not claim.still():
            return False
        create_issue(hub, w)
        if claim:
            claim.done += 1
            print(f"\r         {claim.done} of {claim.of}", end="", flush=True)
            time.sleep(pause)
    if claim and todo:
        print()
    return True


def create_issue(hub: Hub, w: dict[str, Any]) -> None:
    body = (w["body"] + "\n\n" if w["body"] else "") + f"Wanted by {w['votes']} players."
    hub.create(w["title"], body, [w["kind"], *([THEME + w["theme"]] if w.get("theme") else [])])


def create_issues(hub: Hub, me: str, letter: str, look_again: float = 5, pause: float = 0.1) -> bool:
    """Make sure that backlog.json has become issues: by us, or by the other computer while we wait.

    Afterwards the file is removed from the repo: agents would waste time reading it. False: it was gone already.
    """
    did, said = False, ""
    while True:
        wanted, version = hub.backlog()
        if not version:
            return did
        did = True
        note = hub.notes().get("setup")
        if note and whose(note) != me and hub.now() - note.at < SILENT:
            done, of = note.data.get("done", 0), note.data.get("of") or len(wanted)
            words = f"Laptop {note.data.get('laptop')} is creating the issues: {done} of {of}"
            if words != said:
                print(words + ". This finishes by itself.", flush=True)
                said = words
            time.sleep(look_again)
            continue
        data = {"computer": me, "laptop": letter, "done": 0, "of": len(wanted)}
        mine = hub.put_note("setup", data, note.version if note else None)
        if mine is None:
            continue  # the other one was faster
        claim = Claim(hub, me, letter, mine)
        try:
            if fill(hub, wanted, pause, claim) and claim.still():
                hub.remove_backlog(version)
        finally:
            claim.end()


def connect(
    hub: Hub, repo: str, path: Path, agent: str, letter: str | None = None, replace: bool = False
) -> str:
    """The whole of setup, after we know that the repo can be opened. The settings are written only at the end."""
    me = computer_id(path)
    letter = take_seat(hub, repo, me, letter, replace)
    print(f"ok       this is laptop {letter} of {repo}")
    if create_issues(hub, me, letter):
        report_duplicates(hub)
    settings = {"repo": repo, "laptop": letter, "agent": agent, "model": "", "effort": "low", "computer": me}
    old = read_settings(path)
    if old.get("agent") == agent:  # what you chose before is still right
        settings |= {k: old[k] for k in ("model", "effort") if k in old}
    write_settings(path, settings)
    return letter


def report_duplicates(hub: Hub) -> None:
    numbers: dict[str, list[str]] = {}
    for n, item in sorted(hub.items().items()):
        numbers.setdefault(item.title, []).append(f"#{n}")
    twice = {title: found for title, found in numbers.items() if len(found) > 1}
    for title, found in twice.items():
        print(f"Created twice: {', '.join(found)} {title}")
    if twice:
        print("Nothing was deleted. Reject the extra ones in the factory.")
