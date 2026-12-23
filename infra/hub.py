"""What the factory needs from the place where the issues and the code live.

`GitHub` is the real one. `Practice` is a pretend one on this computer, for trying things without GitHub.
"""

from __future__ import annotations

import base64
import calendar
import json
import os
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Protocol

MARK = "<!-- factory -->"  # starts every comment that the factory wrote, so people's comments stand out
NEEDS_YOU = "**Needs you.**"  # after that, if it asks people something


class HubError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


STUCK = "needs you"  # the label of an issue that waits for people
THEME = "theme: "  # the start of the label
PUSH_SECONDS = 60  # a push to GitHub that takes longer has failed


@dataclass
class Item:
    """One issue, as the hub has it."""

    number: int
    title: str
    body: str
    labels: list[str] = field(default_factory=list)
    open: bool = True
    rejected: bool = False
    url: str = ""
    updated: str = ""  # when, in GitHub's words

    @property
    def kind(self) -> str:
        return "bug" if "bug" in self.labels else "feature"

    @property
    def theme(self) -> str:
        """What it is about, from the label `theme: ...`. Empty if it has none."""
        return next((x.removeprefix(THEME) for x in self.labels if x.startswith(THEME)), "")


@dataclass
class Note:
    """Something small that both laptops share: who works on what, and the plan."""

    data: dict[str, Any]
    version: str
    at: float


@dataclass
class Comment:
    text: str
    who: str
    at: float


def name_of(number: int) -> str:
    """The name of an issue's shared note, and of its branch."""
    return f"issue-{number}"


def unix(moment: str) -> float:
    return datetime.fromisoformat(moment.replace("Z", "+00:00")).timestamp()


class Hub(Protocol):
    repo: str
    clone_url: str
    token: str  # must never appear in a comment or in the code

    def now(self) -> float: ...
    def git_env(self) -> dict[str, str]: ...
    def items(self) -> dict[int, Item]: ...
    def create(self, title: str, body: str, labels: list[str]) -> int: ...
    def edit(self, number: int, title: str, body: str) -> None: ...
    def comments(self, number: int) -> list[Comment]: ...
    def comment(self, number: int, text: str) -> None: ...
    def label(self, number: int, name: str, on: bool) -> None: ...
    def close(self, number: int, rejected: bool = False) -> None: ...
    def reopen(self, number: int) -> None: ...
    def backlog(self) -> tuple[list[dict[str, Any]], str]: ...
    def remove_backlog(self, version: str) -> None: ...
    def notes(self) -> dict[str, Note]: ...
    def put_note(self, name: str, data: dict[str, Any], old: str | None) -> str | None: ...
    def drop_note(self, name: str) -> None: ...
    def tag(self, name: str, commit: str) -> None: ...
    def publish(self, tag: str, commit: str, text: str) -> None: ...
    def milestone(self, title: str, numbers: list[int], close: bool = False) -> None: ...


def push_note(url: str, env: dict[str, str], name: str, data: dict[str, Any], old: str | None) -> str | None:
    """Write a note, but only if it's still the version we know (None: only if there is none yet).

    Returns its new version, or None if the other laptop was first. The server compares and writes in one step,
    so only one laptop can win. This has to be a git push: GitHub's REST API accepts an update of these refs
    even when it is based on an old version.
    """
    who = {"GIT_AUTHOR_NAME": "factory", "GIT_AUTHOR_EMAIL": "factory@users.noreply.github.com"}
    who |= {k.replace("AUTHOR", "COMMITTER"): v for k, v in who.items()}
    full = {**os.environ, **env, **who, "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"}

    def git(*args: str, stdin: str = "") -> subprocess.CompletedProcess[str]:
        try:
            return subprocess.run(
                ["git", *args], cwd=desk, env=full, input=stdin, capture_output=True, text=True, timeout=PUSH_SECONDS
            )  # fmt: skip
        except subprocess.TimeoutExpired as e:
            raise HubError(0, f"Can't write to GitHub: {e}") from None

    with tempfile.TemporaryDirectory(prefix="factory-note-") as desk:
        git("init", "-q", "--bare", ".")
        tree = git("mktree").stdout.strip()
        # The time makes two equal notes different, so that writing the same thing again is still a new version.
        made = git("commit-tree", tree, stdin=json.dumps({**data, "_": time.time_ns()}))
        commit, ref = made.stdout.strip(), f"refs/factory/{name}"
        if made.returncode or not commit:  # pushing nothing would delete the note
            raise HubError(0, f"Can't write a note: {made.stderr.strip()[-300:]}")
        done = git("push", "--porcelain", f"--force-with-lease={ref}:{old or ''}", url, f"{commit}:{ref}")
    said = done.stdout + done.stderr
    if done.returncode == 0:
        return commit
    if any(words in said for words in ("stale info", "[remote rejected]", "cannot lock")):
        return None
    raise HubError(0, f"Can't write to GitHub: {(done.stderr or done.stdout).strip()[-300:]}")


def busy(e: urllib.error.HTTPError, text: str) -> float:
    """How many seconds to wait before trying again. 0: that won't help."""
    asked = min(60, int(e.headers.get("Retry-After") or 0))
    if e.code in (403, 429) and ("rate limit" in text or e.headers.get("Retry-After")):
        return asked or 20
    return asked or 2 if e.code in (500, 502, 503, 504) else 0


def reason(text: str) -> str:
    """GitHub's message, and the codes of what was wrong. The whole text, if it isn't JSON."""
    try:
        said = json.loads(text)
    except ValueError:
        return text
    codes = [x["code"] for x in said.get("errors") or [] if isinstance(x, dict) and "code" in x]
    return " ".join([said.get("message", text), *codes])


class GitHub:
    """GitHub's REST API, with the standard library only.

    A note is a git ref, refs/factory/<name>, that points to a commit whose message is JSON.
    """

    API = "https://api.github.com"

    def __init__(self, repo: str, token: str) -> None:
        self.repo, self.token = repo, token
        self.clone_url = f"https://github.com/{repo}.git"
        self.lock = threading.RLock()
        self.skew = 0.0  # GitHub's clock minus this computer's
        self.cache: dict[int, Item] = {}
        self.since = ""
        self.note_cache: dict[str, Note] = {}

    def call(self, method: str, path: str, body: Any = None, **params: Any) -> Any:
        """One request, tried up to 4 times if GitHub is busy or can't be reached."""
        url = self.API + (path if path.startswith("/user") else f"/repos/{self.repo}{path}")
        if params:
            url += "?" + urllib.parse.urlencode(params)
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "software-factory",
        }
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(url, data, headers, method=method)
        for last in (False, False, False, True):
            try:
                with urllib.request.urlopen(request, timeout=30) as reply:
                    self.skew = parsedate_to_datetime(reply.headers["Date"]).timestamp() - time.time()
                    raw = reply.read()
                    return json.loads(raw) if raw else None
            except urllib.error.HTTPError as e:
                text = e.read().decode(errors="replace")
                wait = busy(e, text)
                if last or not wait:
                    raise HubError(e.code, f"GitHub: {reason(text)}") from None
                time.sleep(wait)
            except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
                if last or method == "POST":  # it may have arrived: don't do it twice
                    raise HubError(0, f"Can't reach GitHub: {e}") from None
                time.sleep(2)

    def pages(self, path: str, **params: Any) -> list[Any]:
        out: list[Any] = []
        for page in range(1, 100):
            batch = self.call("GET", path, per_page=100, page=page, **params)
            out += batch
            if len(batch) < 100:
                break
        return out

    def now(self) -> float:
        return time.time() + self.skew

    def git_env(self) -> dict[str, str]:
        # The token goes to one git command at a time. It is never written into a folder an agent can see.
        basic = base64.b64encode(f"x-access-token:{self.token}".encode()).decode()
        return {
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": "http.https://github.com/.extraheader",
            "GIT_CONFIG_VALUE_0": f"AUTHORIZATION: basic {basic}",
        }

    def keep(self, raw: dict[str, Any]) -> Item:
        item = Item(
            number=raw["number"],
            title=raw["title"],
            body=raw["body"] or "",
            labels=[x["name"] for x in raw["labels"]],
            open=raw["state"] == "open",
            rejected=raw["state"] == "closed" and raw.get("state_reason") == "not_planned",
            url=raw["html_url"],
            updated=raw["updated_at"],
        )
        known = self.cache.get(item.number)
        if known and known.updated > item.updated:
            return known  # GitHub's list can be a moment behind
        self.cache[item.number] = item
        return item

    def items(self) -> dict[int, Item]:
        with self.lock:  # after the first time, ask only for what changed
            first = not self.since
            changed = self.pages("/issues", state="all", **({"since": self.since} if self.since else {}))
            if first:
                changed += self.left_out({raw["number"] for raw in changed})
            for raw in changed:
                if "pull_request" not in raw:
                    self.keep(raw)
                self.since = max(self.since, raw["updated_at"])
            return dict(self.cache)

    def left_out(self, listed: set[int]) -> list[dict[str, Any]]:
        """GitHub's list sometimes leaves out an issue that exists. Ask for the missing numbers one by one."""
        newest = max(listed, default=0)
        found = [self.one(n) for n in sorted(set(range(1, newest)) - listed)[:30]]
        misses = 0
        for number in range(newest + 1, newest + 100):  # it can also leave out the newest ones: look further
            found.append(self.one(number))
            misses = 0 if found[-1] else misses + 1
            if misses == 3:
                break
        return [raw for raw in found if raw]

    def one(self, number: int) -> dict[str, Any] | None:
        """An issue, or None if it doesn't exist or was deleted."""
        try:
            raw: dict[str, Any] = self.call("GET", f"/issues/{number}")
            return raw
        except HubError as e:
            if e.status not in (404, 410):
                raise
            return None

    def create(self, title: str, body: str, labels: list[str]) -> int:
        raw = self.call("POST", "/issues", {"title": title, "body": body, "labels": labels})
        with self.lock:
            return self.keep(raw).number

    def patch(self, number: int, **change: Any) -> None:
        raw = self.call("PATCH", f"/issues/{number}", change)
        with self.lock:
            self.keep(raw)

    def edit(self, number: int, title: str, body: str) -> None:
        self.patch(number, title=title, body=body)

    def comments(self, number: int) -> list[Comment]:
        return [
            Comment(c["body"] or "", (c["user"] or {}).get("login") or "someone", unix(c["created_at"]))
            for c in self.pages(f"/issues/{number}/comments")
        ]

    def comment(self, number: int, text: str) -> None:
        self.call("POST", f"/issues/{number}/comments", {"body": text[:60000]})

    def label(self, number: int, name: str, on: bool) -> None:
        if on:
            labels = self.call("POST", f"/issues/{number}/labels", {"labels": [name]})
        else:
            try:
                labels = self.call("DELETE", f"/issues/{number}/labels/{urllib.parse.quote(name, safe='')}")
            except HubError as e:
                if e.status != 404:
                    raise
                return
        with self.lock:
            if number in self.cache:
                self.cache[number].labels = [x["name"] for x in labels]

    def close(self, number: int, rejected: bool = False) -> None:
        self.patch(number, state="closed", state_reason="not_planned" if rejected else "completed")

    def reopen(self, number: int) -> None:
        self.patch(number, state="open")

    def backlog(self) -> tuple[list[dict[str, Any]], str]:
        """backlog.json and its version. The version is empty once the file is gone."""
        try:
            raw = self.call("GET", "/contents/backlog.json")
        except HubError as e:
            if e.status == 404:
                return [], ""
            raise
        return list(json.loads(base64.b64decode(raw["content"]))), str(raw["sha"])

    def remove_backlog(self, version: str) -> None:
        change = {"message": "The backlog is in the issues now", "sha": version}
        self.call("DELETE", "/contents/backlog.json", change)

    def notes(self) -> dict[str, Note]:
        refs = self.call("GET", "/git/matching-refs/factory/")
        versions = {r["ref"].removeprefix("refs/factory/"): str(r["object"]["sha"]) for r in refs}
        old = self.note_cache

        def read(name: str, sha: str) -> Note:
            if name in old and old[name].version == sha:
                return old[name]
            commit = self.call("GET", f"/git/commits/{sha}")
            at = calendar.timegm(time.strptime(commit["committer"]["date"], "%Y-%m-%dT%H:%M:%SZ"))
            return Note(json.loads(commit["message"]), sha, at)

        with ThreadPoolExecutor(6) as pool:
            found = dict(pool.map(lambda one: (one[0], read(*one)), versions.items()))
        self.note_cache = found
        return dict(found)

    def put_note(self, name: str, data: dict[str, Any], old: str | None) -> str | None:
        at = f"@{self.now():.0f} +0000"  # GitHub's clock: the other laptop compares it with that
        env = {**self.git_env(), "GIT_AUTHOR_DATE": at, "GIT_COMMITTER_DATE": at}
        return push_note(self.clone_url, env, name, data, old)

    def drop_note(self, name: str) -> None:
        try:
            self.call("DELETE", f"/git/refs/factory/{name}")
        except HubError as e:
            if e.status not in (404, 422):
                raise

    def tag(self, name: str, commit: str) -> None:
        self.call("POST", "/git/refs", {"ref": f"refs/tags/{name}", "sha": commit})

    def publish(self, tag: str, commit: str, text: str) -> None:
        self.call(
            "POST", "/releases", {"tag_name": tag, "target_commitish": commit, "name": tag, "body": text}
        )

    def milestone(self, title: str, numbers: list[int], close: bool = False) -> None:
        found = [m for m in self.pages("/milestones", state="all") if m["title"] == title]
        number = (found[0] if found else self.call("POST", "/milestones", {"title": title}))["number"]
        for n in numbers:
            self.patch(n, milestone=number)
        if close:
            self.call("PATCH", f"/milestones/{number}", {"state": "closed"})


class Practice:
    """The same, on this computer: issues in memory, and a copy of the product to merge into."""

    def __init__(self, product: Path, folder: Path) -> None:
        self.repo = "practice/" + product.resolve().name
        self.clone_url = str(folder / "practice.git")
        subprocess.run(["git", "clone", "-q", "--bare", str(product), self.clone_url], check=True)
        self.token = ""
        self.lock = threading.RLock()
        self.all: dict[int, Item] = {}
        self.talk: dict[int, list[Comment]] = {}
        self.shared: dict[str, Note] = {}
        self.count = 0
        self.file: list[dict[str, Any]] = []
        self.published: list[tuple[str, str, str]] = []

    def now(self) -> float:
        return time.time()

    def git_env(self) -> dict[str, str]:
        return {}

    def items(self) -> dict[int, Item]:
        with self.lock:
            return dict(self.all)

    def create(self, title: str, body: str, labels: list[str]) -> int:
        with self.lock:
            number = max(self.all, default=0) + 1
            self.all[number] = Item(number, title, body, list(labels))
            return number

    def edit(self, number: int, title: str, body: str) -> None:
        self.all[number].title, self.all[number].body = title, body

    def comments(self, number: int) -> list[Comment]:
        return list(self.talk.get(number, []))

    def comment(self, number: int, text: str) -> None:
        self.talk.setdefault(number, []).append(Comment(text, "you", time.time()))

    def label(self, number: int, name: str, on: bool) -> None:
        labels = [x for x in self.all[number].labels if x != name]
        self.all[number].labels = labels + ([name] if on else [])

    def close(self, number: int, rejected: bool = False) -> None:
        self.all[number].open, self.all[number].rejected = False, rejected

    def reopen(self, number: int) -> None:
        self.all[number].open, self.all[number].rejected = True, False

    def backlog(self) -> tuple[list[dict[str, Any]], str]:
        return list(self.file), "1" if self.file else ""

    def remove_backlog(self, version: str) -> None:
        self.file = []

    def notes(self) -> dict[str, Note]:
        with self.lock:
            return dict(self.shared)

    def put_note(self, name: str, data: dict[str, Any], old: str | None) -> str | None:
        with self.lock:
            now = self.shared.get(name)
            if (now.version if now else None) != old:
                return None
            self.count += 1
            self.shared[name] = Note(json.loads(json.dumps(data)), str(self.count), time.time())
            return str(self.count)

    def drop_note(self, name: str) -> None:
        with self.lock:
            self.shared.pop(name, None)

    def tag(self, name: str, commit: str) -> None:
        subprocess.run(["git", "tag", name, commit], cwd=self.clone_url, check=True)

    def publish(self, tag: str, commit: str, text: str) -> None:
        self.tag(tag, commit)
        self.published.append((tag, commit, text))

    def milestone(self, title: str, numbers: list[int], close: bool = False) -> None:
        pass
