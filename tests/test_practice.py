"""`factory.py practice` as a program of its own: open it, use it through its page's API, and close it."""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
import unittest
import urllib.request
from pathlib import Path
from typing import Any
from unittest.mock import patch

from tests.fake_github import GitHubBase
from tests.test_commands import BACKLOG, ROOT


def signals_of_a_terminal(ignored: signal.Signals | None) -> None:
    """A test that runs in the background (`&`, nohup) ignores some signals, and its children would too."""
    for one in (signal.SIGINT, signal.SIGHUP, signal.SIGTERM):
        signal.signal(one, signal.SIG_IGN if one == ignored else signal.SIG_DFL)


class PracticeCommandTest(GitHubBase):
    """The whole program in its own process: practice mode needs no GitHub."""

    def setUp(self) -> None:
        super().setUp()
        self.home = self.root / "factory"
        self.home.mkdir()
        for name in ("factory.py", "tools.txt", "infra"):
            source, target = ROOT / name, self.home / Path(name).name
            if source.is_dir():
                shutil.copytree(source, target, ignore=shutil.ignore_patterns("__pycache__"))
            elif source.exists():
                shutil.copy(source, target)
        shutil.copytree(self.root / "tools", self.home / ".tools")
        (self.home / "prompts").mkdir()
        (self.home / "prompts" / "general-agent.md").write_text("Do it.")
        (self.home / "pipeline.py").write_text(
            "def everything(job):\n    job.agent('general-agent')\n    job.merge()\n\n"
            "TRACKS = {'all': (everything, ['general-agent'])}\n\ndef choose_track(issue):\n    return 'all'\n"
        )
        (self.home / "release.py").write_text(
            "def test_candidate(candidate):\n    candidate.run('tests', './check')\n"
        )
        board = {"check": "#!/bin/sh\n", "lint": "#!/bin/sh\n", "backlog.json": json.dumps(BACKLOG)}
        self.github.add("olga/board", board)
        self.board = self.root / "github" / "work" / "olga" / "board"
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            self.port = int(free.getsockname()[1])

    def open(self, *more: str, ignored: signal.Signals | None = None) -> subprocess.Popen[str]:
        command = [sys.executable, "factory.py", "--port", str(self.port), "practice"]
        process = subprocess.Popen(
            [*command, str(self.board), *more],
            cwd=self.home, env={**os.environ, "PRACTICE_SECONDS": "0"},
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            preexec_fn=lambda: signals_of_a_terminal(ignored),
        )  # fmt: skip
        self.addCleanup(self.end, process)
        self.wait_for(lambda: process.poll() is not None or self.state()["issues"])
        self.assertIsNone(process.poll(), process.poll() is not None and process.communicate()[0])
        return process

    def end(self, process: subprocess.Popen[str]) -> None:
        if process.poll() is None:
            process.kill()
        process.communicate()

    def state(self) -> Any:
        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/api/state", timeout=10) as reply:
            return json.loads(reply.read())

    def do(self, action: str, **more: Any) -> None:
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/api/do",
            json.dumps({"action": action, **more}).encode(),
            {"Content-Type": "application/json"},
        )
        urllib.request.urlopen(request, timeout=10).close()

    def wait_for(self, what: Any) -> Any:
        end = time.time() + 20
        while time.time() < end:
            with contextlib.suppress(OSError):
                if found := what():
                    return found
            time.sleep(0.02)
        self.fail("it never happened")

    def test_from_the_backlog_to_a_release(self) -> None:
        process = self.open()
        self.assertEqual([i["title"] for i in self.state()["issues"]], ["Too slow", "More colors"])
        self.do("plan", issue=1, to=0)
        self.do("run", anyway=True)
        self.wait_for(lambda: self.state()["plan"]["phase"] == "decide")
        self.do("release")
        self.assertEqual(self.state()["plan"]["releases"][0]["name"], "v0.1")
        process.send_signal(signal.SIGINT)
        said, _ = process.communicate(timeout=20)
        self.assertEqual(process.returncode, 0, said)
        self.assertIn(f"LGTM Industries is open at http://localhost:{self.port}  (Ctrl+C closes it)", said)
        self.assertIn("Closing.", said)

    def test_practice_does_not_touch_the_real_factory(self) -> None:
        (self.home / "runs").mkdir()
        mine = {"settings.json": '{"repo": "olga/board"}', "runs/port": "8700"}
        for name, text in mine.items():
            (self.home / name).write_text(text)
        self.open()
        self.do("settings", effort="high")
        self.wait_for(lambda: self.state()["settings"]["effort"] == "high")
        self.assertEqual({name: (self.home / name).read_text() for name in mine}, mine)
        self.assertFalse((self.home / "runs" / "events.jsonl").exists())

    def test_closing_the_window_ends_the_agent(self) -> None:
        for one in (signal.SIGHUP, signal.SIGTERM):
            with self.subTest(one), patch.dict(os.environ, SLOW="1"):
                self.programs.log.unlink(missing_ok=True)
                process = self.open("--agent", "claude")
                self.do("plan", issue=1, to=0)
                self.do("run", anyway=True)
                ((_, agent),) = self.wait_for(self.programs.seen)
                process.send_signal(one)
                process.communicate(timeout=20)
                with self.assertRaises(ProcessLookupError):
                    os.kill(int(agent), 0)

    def test_nohup_keeps_it_open(self) -> None:
        process = self.open(ignored=signal.SIGHUP)
        process.send_signal(signal.SIGHUP)
        time.sleep(0.3)
        self.assertEqual(len(self.state()["issues"]), 2)
        process.send_signal(signal.SIGTERM)
        self.assertIn("Closing.", process.communicate(timeout=20)[0])

    def test_a_folder_that_is_not_a_board(self) -> None:
        empty = self.root / "empty"
        empty.mkdir()
        inside = self.board / "inside"
        inside.mkdir()
        for wrong in (self.root / "nothing", empty, inside, self.board / "lint"):
            command = [sys.executable, "factory.py", "--port", str(self.port), "practice", str(wrong)]
            done = subprocess.run(command, cwd=self.home, capture_output=True, text=True, timeout=20)
            self.assertEqual(done.returncode, 1)
            self.assertEqual(
                done.stderr,
                f"{wrong} is not the folder of a board. Give the folder that setup cloned, for example: "
                "python3 factory.py practice ../my-board\n",
            )

    def test_a_port_that_is_taken(self) -> None:
        self.open()
        command = [sys.executable, "factory.py", "--port", str(self.port), "practice"]
        second = subprocess.run([*command, str(self.board)], cwd=self.home, capture_output=True, text=True)
        self.assertEqual(second.returncode, 1)
        self.assertIn(f"Another port: --port {self.port + 1}", second.stderr)


if __name__ == "__main__":
    unittest.main()
