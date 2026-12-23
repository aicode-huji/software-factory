"""The commands of factory.py: setup, invite, join, doctor, and opening the factory."""

from __future__ import annotations

import contextlib
import io
import json
import os
import socket
import subprocess
import sys
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

import factory
from infra import setup, start, tools
from infra.factory import Factory
from infra.hub import GitHub
from infra.setup import read_settings
from tests.fake_github import GitHubBase

ROOT = Path(factory.__file__).parent
BACKLOG = [
    {"title": "Too slow", "body": "It takes long.", "votes": 9, "kind": "bug", "theme": "Speed"},
    {"title": "More colors", "body": "", "votes": 3, "kind": "feature"},
]
STUB = "# another folder runs this\n"


class CommandsTest(GitHubBase):
    def setUp(self) -> None:
        super().setUp()
        board = {"lint": "#!/bin/sh\necho clean\n", "backlog.json": json.dumps(BACKLOG)}
        self.github.add(start.BOARD, board)
        self.github.add(start.FACTORY, {"factory.py": STUB})
        self.homes = {who: self.new_factory(who) for who in ("olga", "dana")}
        quick = patch.object(setup.create_issues, "__defaults__", (0.02, 0.0))  # no pause between issues
        quick.start()
        self.addCleanup(quick.stop)

    def new_factory(self, who: str) -> Path:
        self.github.keep(f"{who}/my-factory", self.root / "github" / f"{start.FACTORY}.git", start.FACTORY)
        home = self.root / who / "my-factory"
        subprocess.run(["git", "clone", "-q", f"https://github.com/{who}/my-factory", str(home)], check=True)
        return home

    def run_factory(self, who: str, *args: str, typed: str = "yes") -> tuple[Any, str]:
        """Run a command in someone's folder. Returns what it exited with, and what it printed."""
        home, out, code = self.homes[who], io.StringIO(), None
        with (
            patch.object(factory, "HERE", home),
            patch.object(factory, "SETTINGS", home / "settings.json"),
            patch.object(sys, "argv", ["factory.py", *args]),
            patch.object(sys, "stdin", io.StringIO(f"{typed}\n")),
            patch.dict(os.environ, GH_LOGIN=f"token-{who}"),
            contextlib.redirect_stdout(out),
        ):
            try:
                factory.main()
            except SystemExit as e:
                code = e.code
        return code, out.getvalue()

    def test_setup_makes_a_board_with_issues_and_can_run_again(self) -> None:
        code, said = self.run_factory("olga", "setup")
        self.assertEqual(code, 0, said)
        for words in (
            "ok       claude is logged in",
            "ok       the sandbox stops writing outside",
            "ok       made the private repo olga/my-board",
            "ok       this is laptop A of olga/my-board",
            "creating 2 issues, about 1 minute. GitHub limits how fast.",
            "ok       GitHub: 2 issues in olga/my-board",
            "ok       the board's ./lint passes, in the sandbox",
            "ok       an agent works on its own, in its sandbox",
            "Ready. This is laptop A of olga/my-board. Open the factory: python3 factory.py",
        ):
            self.assertIn(words, said)
        issue = self.github.repos["olga/my-board"]["issues"][1]
        self.assertEqual(issue["body"], "It takes long.\n\nWanted by 9 players.")
        self.assertEqual([x["name"] for x in issue["labels"]], ["bug", "theme: Speed"])
        self.assertIn("my-board", self.github.git("olga/my-factory", "show", "main:product.json"))
        settings = read_settings(self.homes["olga"] / "settings.json")
        self.assertEqual((settings["agent"], settings["laptop"], settings["model"]), ("claude", "A", ""))

        code, said = self.run_factory("olga", "setup")
        self.assertEqual((code, len(self.github.repos["olga/my-board"]["issues"])), (0, 2))
        self.assertIn("ok       your board is olga/my-board", said)
        code, said = self.run_factory("olga", "doctor")
        self.assertEqual(code, 0, said)

    def test_a_sandbox_that_works_again(self) -> None:
        (self.homes["olga"] / "escaped").write_text("")
        code, said = self.run_factory("olga", "setup")
        self.assertEqual(code, 0, said)

    def test_setup_creates_nothing_if_a_tool_is_missing(self) -> None:
        with patch.dict(os.environ, LOGGED_IN="codex"):
            code, said = self.run_factory("olga", "setup", "--agent", "claude")
            self.assertEqual(code, 1)
            self.assertIn("PROBLEM  claude is logged in\n         Run: claude auth login", said)
            self.assertIn("Nothing was created.", said)
            self.assertNotIn("olga/my-board", self.github.repos)
            self.assertEqual(self.run_factory("olga", "setup")[0], 0)
        self.assertEqual(read_settings(self.homes["olga"] / "settings.json")["agent"], "codex")

    def test_setup_needs_a_board_you_can_write_to(self) -> None:
        self.github.add("dana/board", {"a": "b"})
        code, _ = self.run_factory("olga", "setup", "dana/board")
        self.assertIn("olga can't write to dana/board", code)

    def test_a_board_that_does_not_pass_or_has_no_lint(self) -> None:
        self.run_factory("olga", "setup")
        self.github.push(
            "olga/my-board", "ugly", ["sh", "-c", "printf '#!/bin/sh\necho ugly; exit 1\n' > lint"]
        )
        code, said = self.run_factory("olga", "doctor")
        self.assertEqual(code, 1)
        self.assertRegex(said, r"PROBLEM  the board's \./lint passes, in the sandbox .*\n +ugly")
        self.assertIn("Fix the problems above, then run this again.", said)
        self.github.push("olga/my-board", "none", ["git", "rm", "-q", "lint"])
        code, said = self.run_factory("olga", "doctor")
        self.assertEqual(code, 0)
        self.assertIn("ok       the board has no ./lint, so nothing is checked before a merge", said)

    def test_an_agent_that_does_not_work(self) -> None:
        self.run_factory("olga", "setup")
        with patch.dict(os.environ, BROKEN="no more usage"):
            code, said = self.run_factory("olga", "doctor")
        self.assertEqual(code, 1)
        self.assertIn("no more usage", said)

    def test_invite_and_join(self) -> None:
        self.run_factory("olga", "setup")
        code, said = self.run_factory("olga", "invite", "dana")
        self.assertIsNone(code)
        self.assertIn("ok       dana is invited to olga/my-factory", said)
        code, said = self.run_factory("dana", "join", "olga")
        self.assertIsNone(code, said)
        self.assertIn("ok       accepted the invitation to olga/my-board", said)
        self.assertIn(f"  cd {self.root / 'dana' / 'olga' / 'my-factory'}\n  python3 factory.py\n", said)
        code, _ = self.run_factory("olga", "invite", "nobody")
        self.assertIn("GitHub has no user called nobody", code)

    def test_opening_it(self) -> None:
        opened: list[Any] = []
        with patch.object(factory, "serve", lambda *a: opened.append(a)):
            code, _ = self.run_factory("olga")
            self.assertEqual((code, opened), ("Set it up first: python3 factory.py setup", []))
            self.run_factory("olga", "setup")
            self.run_factory("olga", "--port", "8705")
            ((made, port, every),) = opened
            self.assertEqual((made.hub.repo, made.laptop, port, every), ("olga/my-board", "A", 8705, 5))
            with patch.object(tools, "missing", lambda: "ruff: It isn't installed."):
                code, _ = self.run_factory("olga")
            self.assertEqual(code, "ruff: It isn't installed.\nRun: python3 factory.py doctor")
            GitHub("olga/my-board", "token-olga").drop_note("laptop-A")
            GitHub("olga/my-board", "token-olga").put_note("laptop-A", {"computer": "another"}, None)
            code, _ = self.run_factory("olga")
            self.assertIn("Laptop A is already in use by another computer", code)
        self.assertEqual(len(opened), 1)

    def test_github_needs_a_login(self) -> None:
        with patch.dict(os.environ, {"GH_LOGIN": ""}), self.assertRaises(SystemExit) as e:
            factory.token()
        self.assertIn("Run: gh auth login", str(e.exception))
        with patch.dict(os.environ, PATH=""), self.assertRaises(SystemExit) as e:
            factory.token()
        self.assertIn("isn't installed", str(e.exception))

    def test_a_second_factory_that_finds_the_port_taken_changes_nothing(self) -> None:
        self.github.add("olga/board", {"a": "b"})
        hub = GitHub("olga/board", "token-olga")
        hub.put_note("issue-1", {"issue": 1, "laptop": "A"}, None)
        second = Factory(hub, {"agent": "practice", "laptop": "A"}, self.root / "runs")
        with socket.socket() as taken:
            taken.bind(("127.0.0.1", 0))
            taken.listen()
            with self.assertRaisesRegex(SystemExit, "is taken. Is the factory already open?"):
                factory.serve(second, taken.getsockname()[1], 60)
        self.assertIn("issue-1", hub.notes())


if __name__ == "__main__":
    unittest.main()
