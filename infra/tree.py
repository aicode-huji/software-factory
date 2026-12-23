"""The git tree on the screen: every branch and tag of the product, read from a copy of its git data."""

from __future__ import annotations

import os
import re
import subprocess
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from infra.hub import Hub

EVERY = 6  # seconds between two fetches, while the tree is open on the screen
MOST = 80  # commits


class Tree:
    def __init__(self, hub: Hub, folder: Path) -> None:
        self.hub, self.folder = hub, folder
        self.lock = threading.Lock()
        self.fetched = 0.0

    def git(self, *args: str) -> str:
        env = {**os.environ, **self.hub.git_env(), "GIT_TERMINAL_PROMPT": "0"}
        done = subprocess.run(
            ["git", *args], cwd=self.folder, env=env, capture_output=True, encoding="utf-8", errors="replace"
        )
        if done.returncode:
            raise RuntimeError(f"git {args[0]}: {done.stderr.strip()[-300:]}")
        return done.stdout

    def fetch(self, now: bool = False) -> None:
        with self.lock:
            if not now and time.time() - self.fetched < EVERY:
                return
            if not (self.folder / "HEAD").exists():
                self.folder.mkdir(parents=True, exist_ok=True)
                self.git("init", "-q", "--bare", ".")
            everything = ("+refs/heads/*:refs/heads/*", "+refs/tags/*:refs/tags/*")
            self.git("fetch", "-q", "--prune", "--no-write-fetch-head", self.hub.clone_url, *everything)
            self.fetched = time.time()

    def commits(self) -> list[dict[str, Any]]:
        """The newest commits, children before their parents."""
        self.fetch()
        form = "%x1f".join(["%H", "%P", "%s", "%an", "%ct", "%D"])
        log = self.git(
            "log", "--branches", "--tags", "--topo-order", "--decorate=full", f"-{MOST}", f"--format={form}"
        )
        found = []
        for line in log.strip("\n").split("\n"):  # splitlines() also breaks at some characters in a title
            sha, parents, subject, who, at, refs = line.split("\x1f")
            names = [r.split(" -> ")[-1].removeprefix("tag: ") for r in refs.split(", ") if r]
            found.append({
                "sha": sha,
                "parents": parents.split(),
                "subject": subject,
                "who": who,
                "at": int(at),
                "branches": [n.removeprefix("refs/heads/") for n in names if n.startswith("refs/heads/")],
                "tags": [n.removeprefix("refs/tags/") for n in names if n.startswith("refs/tags/")],
            })  # fmt: skip
        return found

    def read(self, file: str) -> str:
        """A file as it is on the newest main. Empty if there is none."""
        self.fetch(now=True)
        found = self.git("ls-tree", "--name-only", "main", file)
        return self.git("show", f"main:{file}") if found.strip() else ""

    def show(self, sha: str) -> str:
        """What one commit changed."""
        if not re.fullmatch(r"[0-9a-f]{40}", sha):
            raise ValueError("That is not a commit.")
        self.fetch(now=not self.git("rev-list", "-1", "--all", "--ignore-missing", sha).strip())
        text = self.git("show", "--stat", "--patch", "--no-ext-diff", "--no-textconv", "--format=", sha)
        return text if len(text) < 60_000 else text[:60_000] + "\n(cut here: it is very long)"
