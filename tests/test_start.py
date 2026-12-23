"""The first steps, with a pretend GitHub: setup makes a board, invite shares it, join gets it."""

from __future__ import annotations

import contextlib
import io
import os
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from infra import start
from infra.factory import Factory
from infra.hub import HubError, Practice
from infra.setup import NotConnected
from infra.web import Server

ME = ["-c", "user.name=t", "-c", "user.email=t@t"]


def git(folder: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *ME, *args], cwd=folder, check=True, capture_output=True, text=True
    ).stdout.strip()


class World:
    """GitHub, as folders. A repo's place on disk ends with OWNER/NAME, so the clones look like real ones."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.repos: dict[str, dict[str, Any]] = {}
        self.invited: list[tuple[int, str, str]] = []

    def add(self, name: str, template: str = "") -> None:
        place = self.root / f"{name}.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(place)], check=True)
        work = self.root / "work" / name
        subprocess.run(["git", "clone", "-q", str(place), str(work)], check=True, capture_output=True)
        git(work, "commit", "-q", "--allow-empty", "-m", "start")
        git(work, "push", "-q", "origin", "HEAD:main")
        self.repos[name] = {"about": "", "writers": {name.partition("/")[0]}, "template": template}


class Pretend:
    def __init__(self, world: World, login: str) -> None:
        self.world, self.login = world, login
        self.created: list[str] = []

    def me(self) -> str:
        return self.login

    def repo(self, name: str) -> dict[str, Any] | None:
        repo = self.world.repos.get(name)
        if not repo or self.login not in repo["writers"]:
            return None
        return {
            "full_name": name,
            "permissions": {"push": True, "admin": name.startswith(self.login + "/")},
            "template_repository": {"full_name": repo["template"]} if repo["template"] else None,
        }

    def create(self, template: str, name: str) -> None:
        self.created.append(name)
        self.world.add(name, template)

    def has_files(self, name: str) -> bool:
        return True

    def describe(self, name: str, text: str) -> None:
        self.world.repos[name]["about"] = text

    def user(self, login: str) -> dict[str, Any] | None:
        return {"login": login, "name": "Dana Levi"} if login in ("dana", "olga") else None

    def invite(self, name: str, login: str) -> bool:
        if login in self.world.repos[name]["writers"]:
            return False
        self.world.invited.append((len(self.world.invited), name, login))
        return True

    def invitations(self) -> list[dict[str, Any]]:
        return [
            {"id": i, "repo": name, "about": self.world.repos[name]["about"]}
            for i, name, who in self.world.invited
            if who == self.login and who not in self.world.repos[name]["writers"]
        ]

    def accept(self, invitation: int) -> None:
        _, name, who = self.world.invited[invitation]
        self.world.repos[name]["writers"].add(who)

    def shared(self) -> list[dict[str, Any]]:
        return [
            {"repo": n, "about": r["about"]}
            for n, r in self.world.repos.items()
            if self.login in r["writers"] and not n.startswith(self.login + "/")
        ]

    def clone(self, name: str, folder: Path) -> None:
        if not self.repo(name):
            raise HubError(0, f"Can't clone {name}")
        folder.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "clone", "-q", str(self.world.root / f"{name}.git"), str(folder)], check=True)


class StartTest(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.world = World(self.root / "github")
        self.homes: dict[str, Path] = {}
        self.accounts = {who: Pretend(self.world, who) for who in ("olga", "dana")}
        for who, account in self.accounts.items():
            self.world.add(f"{who}/my-factory", start.FACTORY)
            self.homes[who] = self.root / who / "my-factory"
            account.clone(f"{who}/my-factory", self.homes[who])
        self.out = io.StringIO()
        quiet = contextlib.redirect_stdout(self.out)
        quiet.__enter__()
        self.addCleanup(quiet.__exit__, None, None, None)

    def make(self, who: str, name: str | None = None) -> str:
        board = start.make_board(self.accounts[who], self.homes[who], name, 0)
        start.remember_board(self.homes[who], board, dict(os.environ))
        return board

    def join(self, owner: str = "olga", tries: int = 3, who: str = "dana") -> list[tuple[Path, str]]:
        connected: list[tuple[Path, str]] = []

        def connect(folder: Path, board: str) -> bool:
            connected.append((folder, board))
            return True

        start.join(self.accounts[who], self.homes[who], owner, connect, 0.02, tries)
        return connected

    def invite(self, answer: str = "yes", partner: str = "dana") -> None:
        start.invite(self.accounts["olga"], self.homes["olga"], partner, lambda _: answer)

    def refused(self, words: str) -> Any:
        return self.assertRaisesRegex(NotConnected, words)

    def test_setup_makes_the_board_next_to_the_factory_once(self) -> None:
        self.assertEqual(self.make("olga"), "olga/my-board")
        self.assertEqual(self.make("olga"), "olga/my-board")
        self.assertEqual(self.accounts["olga"].created, ["olga/my-board"])
        self.assertTrue((self.root / "olga" / "my-board" / ".git").exists())
        fresh = self.root / "fresh"
        self.accounts["olga"].clone("olga/my-factory", fresh)
        self.assertEqual(
            start.known_board(fresh), "olga/my-board", "whoever clones the factory knows its board"
        )
        self.assertEqual(git(fresh, "rev-list", "--count", "HEAD"), "2")

    def test_the_boards_name_is_pushed_from_any_clone(self) -> None:
        git(self.homes["olga"], "remote", "set-head", "origin", "--delete")
        self.make("olga")
        fresh = self.root / "fresh"
        self.accounts["olga"].clone("olga/my-factory", fresh)
        self.assertEqual(start.known_board(fresh), "olga/my-board")

    def test_setup_goes_on_after_a_stop_between_making_and_cloning(self) -> None:
        with patch.object(self.accounts["olga"], "clone", side_effect=HubError(0, "no network")):
            with self.assertRaises(HubError):
                self.make("olga")
        self.make("olga")
        self.assertEqual(self.accounts["olga"].created, ["olga/my-board"])

    def test_setup_touches_nothing_that_is_there(self) -> None:
        folder = self.root / "olga" / "my-board"
        folder.mkdir()
        (folder / "essay.txt").write_text("mine")
        with self.refused("already exists, and it isn't a clone of olga/my-board"):
            self.make("olga")
        self.assertEqual(self.accounts["olga"].created, [])
        self.assertEqual((folder / "essay.txt").read_text(), "mine")
        self.world.add("olga/other")
        with self.refused("isn't a pixel board.*\n.*--name"):
            self.make("olga", "other")

    def test_setup_needs_your_own_factory_and_the_right_account(self) -> None:
        with self.refused("logged in to GitHub as dana, who can't write to olga/my-factory.*gh auth switch"):
            start.make_board(self.accounts["dana"], self.homes["olga"], None, 0)
        self.world.add(start.FACTORY)
        self.accounts["olga"].world.repos[start.FACTORY]["writers"].add("olga")
        self.accounts["olga"].clone(start.FACTORY, self.root / "template")
        with self.refused("isn't your own copy"):
            start.make_board(self.accounts["olga"], self.root / "template", None, 0)

    def test_invite_and_join(self) -> None:
        self.make("olga")
        self.make("dana")
        self.world.add("olga/diary")
        self.accounts["olga"].invite("olga/diary", "dana")
        self.invite()
        self.assertIn("dana (Dana Levi)", self.out.getvalue())
        self.assertIn("python3 factory.py join olga", self.out.getvalue())
        there = self.root / "dana" / "olga"
        self.assertEqual(self.join(), [(there / "my-factory", "olga/my-board")])
        self.assertTrue((there / "my-board" / ".git").exists())
        self.assertIn(f"cd {there / 'my-factory'}", self.out.getvalue())
        self.assertEqual(
            [i["repo"] for i in self.accounts["dana"].invitations()], ["olga/diary"], "only those two"
        )
        self.assertEqual(start.known_board(self.homes["dana"]), "dana/my-board", "their own is as it was")
        self.assertEqual(len(self.join()), 1, "running it again is fine")
        self.invite()
        self.assertIn("dana already has access to olga/my-board", self.out.getvalue())

    def test_invite_asks_first_and_checks_the_name(self) -> None:
        with self.refused("no board yet"):
            self.invite()
        self.make("olga")
        self.invite("no")
        with self.refused("no user called dnaa"):
            self.invite(partner="dnaa")
        with self.refused("That's you"):
            self.invite(partner="olga")
        self.assertEqual(self.world.invited, [])

    def test_join_waits_for_the_invitation(self) -> None:
        self.make("olga")
        later = threading.Timer(0.3, self.invite)
        later.start()
        self.assertEqual(len(self.join(tries=300)), 1)
        later.join()
        self.assertIn("python3 factory.py invite dana", self.out.getvalue())
        with self.refused("still no invitation from nobody"):
            self.join("nobody")

    def test_join_does_not_overwrite_a_folder(self) -> None:
        self.make("olga")
        self.invite()
        taken = self.root / "dana" / "olga" / "my-board"
        taken.mkdir(parents=True)
        with self.refused("already exists"):
            self.join()
        self.assertFalse((self.root / "dana" / "olga" / "my-factory").exists(), "nothing half done")

    def test_join_refuses_a_factory_whose_board_is_someone_elses(self) -> None:
        self.make("olga")
        self.invite()
        self.world.repos["olga/my-factory"]["about"] = start.ABOUT + "dana/my-board"
        with self.refused("still no invitation"):
            self.join()
        self.assertEqual(len(self.accounts["dana"].invitations()), 2)

    def test_join_asks_to_close_your_own_factory(self) -> None:
        with patch.object(start, "open_factory", return_value=8700):
            with self.refused("still open, at http://localhost:8700"):
                self.join()
        with self.refused("That's you"):
            self.join("dana")

    def test_join_needs_to_know_which_of_two_factories(self) -> None:
        self.make("olga")
        self.invite()
        self.world.add("olga/second")
        self.world.repos["olga/second"]["about"] = start.ABOUT + "olga/my-board"
        self.accounts["olga"].invite("olga/second", "dana")
        with self.refused("shares several factories with you. Say which:\npython3 factory.py join olga/"):
            self.join()
        self.assertEqual(len(self.join("olga/my-factory")), 1)

    def test_a_board_that_you_cannot_open(self) -> None:
        (self.homes["olga"] / "product.json").write_text('{"board": "zed/board"}')
        with self.refused("This factory's board is zed/board, but you can't open it"):
            self.make("olga")

    def test_a_template_that_you_cannot_open(self) -> None:
        for status, error in ((404, NotConnected), (500, HubError)):
            with patch.object(self.accounts["olga"], "create", side_effect=HubError(status, "x")):
                with self.assertRaises(error):
                    self.make("olga")

    def test_github_is_slow_to_copy_the_files(self) -> None:
        with patch.object(self.accounts["olga"], "has_files", side_effect=[False, False, True]):
            self.make("olga")
        with patch.object(self.accounts["dana"], "has_files", return_value=False):
            with self.refused("Run setup again in a minute"):
                self.make("dana")

    def test_a_factory_that_is_open_is_found(self) -> None:
        home = self.homes["olga"]
        self.assertEqual(start.open_factory(home), 0, "it was never open")
        (home / "settings.json").write_text('{"repo": "practice/product"}')
        (home / "runs").mkdir()
        product = self.root / "github" / "work" / "olga" / "my-factory"
        made = Factory(Practice(product, self.root), {"agent": "practice"}, self.root / "runs")
        server = Server(made, 0)
        made.hub.repo = "practice/product"
        port = int(server.server_address[1])
        (home / "runs" / "port").write_text(str(port))
        threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
        self.assertEqual(start.open_factory(home), port)
        made.hub.repo = "another/product"
        self.assertEqual(start.open_factory(home), 0, "another factory uses that port now")
        server.shutdown()
        server.server_close()
        self.assertEqual(start.open_factory(home), 0, "it was closed")

    def test_where_a_folder_was_cloned_from(self) -> None:
        folder = self.homes["olga"]
        for url in ("git@github.com:a/b.c.git", "https://github.com/a/b.c", "https://github.com/a/b.c.git"):
            git(folder, "remote", "set-url", "origin", url)
            self.assertEqual(start.origin(folder), "a/b.c")
        self.assertEqual(start.origin(self.root), "")


if __name__ == "__main__":
    unittest.main()
