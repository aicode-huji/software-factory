"""What several test files share: a factory with a pretend GitHub and pretend agents."""

from __future__ import annotations

import atexit
import functools
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable
from unittest.mock import patch

from infra import job, tools
from infra.agents import Answer
from infra.factory import Factory
from infra.hub import Practice
from infra.job import Candidate, Job

Agent = Callable[[Path, str], Answer]
real_load = Factory.load  # FactoryBase replaces it


def git(folder: str, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=folder, check=True, capture_output=True, text=True
    ).stdout.strip()


def add_file(folder: Path, prompt: str) -> Answer:
    (folder / f"new-{time.time_ns()}.txt").write_text("hello\n")
    return Answer(True, "added a file", 1)


def simple(job: Job) -> None:
    job.agent("general-agent")
    job.merge()


def run_checks(candidate: Candidate) -> None:
    candidate.run("the product's own tests", "./check")


# The tests bring their own pipeline.py and release.py, so they still pass after you change yours.
FILES = {
    "pipeline": SimpleNamespace(
        TRACKS={"all issues": (simple, ["general-agent"])}, choose_track=lambda issue: "all issues"
    ),
    "release": SimpleNamespace(test_candidate=run_checks),
}


@functools.cache  # each test gets a copy of the same one: that is quicker than running git
def new_product() -> Path:
    temp = tempfile.TemporaryDirectory()
    atexit.register(temp.cleanup)
    product = Path(temp.name)
    (product / "check").write_text("#!/bin/sh\n! test -e broken\n")
    (product / "check").chmod(0o755)
    (product / "shared.txt").write_text("one\n")
    git(str(product), "init", "-q", "-b", "main", "--template=")
    git(str(product), "add", "-A")
    git(str(product), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "start")
    return product


class FactoryBase(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.threads = set(threading.enumerate())
        product = self.root / "product"
        shutil.copytree(new_product(), product)
        for target, name, new in ((Factory, "load", lambda f, n: FILES[n]), (tools, "missing", lambda: "")):
            patcher = patch.object(target, name, new)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.hub = Practice(product, self.root)
        self.a = self.laptop("A")
        self.agent: Agent = add_file
        self.prompts: list[str] = []

        def fake(
            settings: Any, prompt: str, folder: Path, stop: Any, can_edit: bool = True, tell: Any = None
        ) -> Answer:
            self.prompts.append(prompt)
            return self.agent(folder, prompt)

        faked = patch.object(job, "run_agent", fake)
        faked.start()
        self.addCleanup(faked.stop)

    def laptop(self, name: str) -> Factory:
        factory = Factory(self.hub, {"agent": "practice", "laptop": name}, self.root / f"runs-{name}")
        factory.refresh()
        return factory

    def issues(self, *kinds: str) -> list[int]:
        made = [
            self.hub.create(f"a {kind} number {k}", "Wanted by 7 players.", [kind])
            for k, kind in enumerate(kinds)
        ]
        self.a.refresh()
        for n in made:
            self.a.do("plan", {"issue": n, "to": 0})
        return made

    def use_track(self, factory: Factory, track: Callable[[Job], None], stations: list[str]) -> None:
        real, mine = (
            factory.load,
            SimpleNamespace(TRACKS={"t": (track, stations)}, choose_track=lambda i: "t"),
        )
        patcher = patch.object(factory, "load", lambda n: mine if n == "pipeline" else real(n))
        patcher.start()
        self.addCleanup(patcher.stop)

    def stations(self, factory: Factory) -> list[str]:
        """Where the issues went, in order."""
        return [e["text"][3:] for e in factory.events if e["text"].startswith("at ")]

    def settle(self) -> None:
        """Wait until what the factory does in the background has ended."""
        end = time.time() + 10
        while set(threading.enumerate()) - self.threads:
            self.assertLess(time.time(), end, "it never ended")
            time.sleep(0.005)

    def go(self, factory: Factory, steps: int = 20) -> None:
        for _ in range(steps):
            if not factory.step():
                return
        self.fail("it never finished")

    def main_files(self) -> list[str]:
        return git(self.hub.clone_url, "ls-tree", "--name-only", "main").splitlines()
