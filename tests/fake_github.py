"""A small GitHub on this computer: a real web server with the parts of the REST API that the factory uses, and
real git repositories behind it. So the tests go through the same code as with the real one."""

from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import tempfile
import threading
import time
import unittest
from email.utils import formatdate
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest.mock import patch
from urllib.parse import parse_qsl, unquote

from infra.hub import GitHub
from tests.programs import Programs

ME = ["-c", "user.name=t", "-c", "user.email=t@t"]
Found = tuple[int, Any]


class FakeGitHub:
    """`tokens` says who is who. A repo is a folder OWNER/NAME.git, and a dict of what is not in git."""

    def __init__(self, root: Path, tokens: dict[str, str]) -> None:
        self.root, self.tokens = root, tokens
        self.repos: dict[str, dict[str, Any]] = {}
        self.invitations: list[dict[str, Any]] = []
        self.calls: list[tuple[str, str, Any]] = []  # every request: method, path with its query, body
        self.next: list[tuple[int, dict[str, str], str]] = []  # answers to give first, whatever is asked
        self.ahead = 0.0  # seconds that its clock is ahead of this computer's
        self.lock = threading.RLock()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), self.handler())
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, args=(0.01,), daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def git(self, repo: str, *args: str) -> str:
        return subprocess.run(
            ["git", *args], cwd=self.root / f"{repo}.git", check=True, capture_output=True, text=True
        ).stdout.strip()

    def add(self, repo: str, files: dict[str, str]) -> None:
        """A repo with one commit."""
        work = self.root / "work" / repo
        for name, text in files.items():
            (work / name).parent.mkdir(parents=True, exist_ok=True)
            (work / name).write_text(text)
            (work / name).chmod(0o755)
        for args in (["init", "-q", "-b", "main"], ["add", "-A"], [*ME, "commit", "-qm", "start"]):
            subprocess.run(["git", *args], cwd=work, check=True)
        self.keep(repo, work)

    def keep(self, repo: str, source: Path, template: str = "") -> None:
        place = self.root / f"{repo}.git"
        subprocess.run(["git", "clone", "-q", "--bare", str(source), str(place)], check=True)
        self.repos[repo] = {
            "writers": {repo.partition("/")[0]}, "about": "", "template": template, "has_issues": True,
            "issues": {}, "comments": {}, "milestones": [], "releases": [],
        }  # fmt: skip

    def handler(self) -> type[BaseHTTPRequestHandler]:
        world = self

        class Handler(BaseHTTPRequestHandler):
            def answer(self) -> None:
                size = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(size)) if size else None
                with world.lock:
                    world.calls.append((self.command, self.path, body))
                    if world.next:
                        status, headers, text = world.next.pop(0)
                    else:
                        token = (self.headers.get("Authorization") or "").removeprefix("Bearer ")
                        status, found = world.route(
                            world.tokens.get(token, ""), self.command, self.path, body
                        )
                        headers, text = {}, "" if found is None else json.dumps(found)
                self.send_response_only(status)
                self.send_header("Date", formatdate(time.time() + world.ahead, usegmt=True))
                for name, value in headers.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(text.encode())))
                self.end_headers()
                self.wfile.write(text.encode())

            do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = answer

            def log_message(self, format: str, *args: Any) -> None:
                pass

        return Handler

    # --- the API ---

    def route(self, me: str, method: str, path: str, body: Any) -> Found:
        path, _, query = path.partition("?")
        asked = dict(parse_qsl(query))
        if not me:
            return 401, {"message": "Bad credentials"}
        if m := re.fullmatch(r"/repos/([^/]+/[^/]+)(/.*)?", path):
            repo = self.repos.get(m[1])
            if repo is None or not (me in repo["writers"] or m[2] == "/generate"):
                return 404, {"message": "Not Found"}
            return self.in_repo(m[1], repo, me, f"{method} {m[2] or ''}", asked, body)
        return self.of_person(me, f"{method} {path}")

    def of_person(self, me: str, what: str) -> Found:
        if what == "GET /user":
            return 200, {"login": me}
        if what == "GET /user/repos":
            mine = [r for r, d in self.repos.items() if me in d["writers"] and not r.startswith(f"{me}/")]
            return 200, [self.repo(r, me) for r in mine]
        if what == "GET /user/repository_invitations":
            return 200, [
                {"id": i["id"], "repository": self.repo(i["repo"], me), "expired": i["expired"]}
                for i in self.invitations
                if i["login"] == me
            ]
        if m := re.fullmatch(r"PATCH /user/repository_invitations/(\d+)", what):
            taken = next(i for i in self.invitations if i["id"] == int(m[1]))
            self.repos[taken["repo"]]["writers"].add(me)
            self.invitations.remove(taken)
            return 204, None
        if m := re.fullmatch(r"GET /users/(.+)", what):
            login = unquote(m[1])
            return (200, {"login": login, "name": None}) if login in self.tokens.values() else (404, {})
        return 404, {"message": f"no such thing: {what}"}

    def repo(self, name: str, me: str) -> dict[str, Any]:
        repo = self.repos[name]
        return {
            "full_name": name, "description": repo["about"] or None, "has_issues": repo["has_issues"],
            "permissions": {"push": me in repo["writers"], "admin": name.startswith(f"{me}/")},
            "template_repository": {"full_name": repo["template"]} if repo["template"] else None,
        }  # fmt: skip

    def in_repo(self, name: str, repo: dict[str, Any], me: str, what: str, asked: Any, body: Any) -> Found:
        if what == "GET ":
            return 200, self.repo(name, me)
        if what == "PATCH ":
            repo.update({{"description": "about"}.get(k, k): v for k, v in body.items()})
            return 200, self.repo(name, me)
        if what == "POST /generate":
            made = f"{body['owner']}/{body['name']}"
            self.keep(made, self.root / f"{name}.git", template=name)
            return 201, self.repo(made, me)
        if m := re.fullmatch(r"PUT /collaborators/(.+)", what):
            if m[1] in repo["writers"]:
                return 204, None
            invitation = {"id": len(self.invitations) + 1, "repo": name, "login": m[1], "expired": False}
            self.invitations.append(invitation)
            return 201, {"id": invitation["id"]}
        if what.partition(" ")[2].startswith(("/git/", "/contents/")):
            return self.in_git(name, what, body)
        return self.in_issues(repo, me, what, asked, body)

    def in_git(self, name: str, what: str, body: Any) -> Found:
        if what == "GET /git/ref/heads/main":
            return 200, {"object": {"sha": self.git(name, "rev-parse", "main")}}
        if what == "GET /git/matching-refs/factory/":
            lines = self.git(name, "for-each-ref", "--format=%(refname) %(objectname)", "refs/factory/")
            pairs = [line.split() for line in lines.splitlines()]
            return 200, [{"ref": ref, "object": {"sha": sha}} for ref, sha in pairs]
        if m := re.fullmatch(r"GET /git/commits/(\w+)", what):
            at, _, message = self.git(name, "show", "-s", "--format=%ct%n%B", m[1]).partition("\n")
            when = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(int(at)))
            return 200, {"message": message, "committer": {"date": when}}
        if m := re.fullmatch(r"DELETE /git/refs/(.+)", what):
            if not self.git(name, "for-each-ref", f"refs/{m[1]}"):
                return 422, {"message": "Reference does not exist"}
            self.git(name, "update-ref", "-d", f"refs/{m[1]}")
            return 204, None
        if what == "POST /git/refs":
            if self.git(name, "for-each-ref", body["ref"]):
                return 422, {"message": "Reference already exists"}
            self.git(name, "update-ref", body["ref"], body["sha"])
            return 201, {}
        if what == "GET /contents/backlog.json":
            if not self.git(name, "ls-tree", "main", "backlog.json"):
                return 404, {"message": "Not Found"}
            text = self.git(name, "show", "main:backlog.json")
            sha = self.git(name, "rev-parse", "main:backlog.json")
            return 200, {"content": base64.encodebytes(text.encode()).decode(), "sha": sha}
        if what == "DELETE /contents/backlog.json":
            self.push(name, body["message"], ["git", "rm", "-q", "backlog.json"])
            return 200, {}
        return 404, {"message": f"no such thing: {what}"}

    def push(self, name: str, message: str, *commands: list[str]) -> None:
        """Someone changes main."""
        work = self.root / "work" / f"{name}-{time.time_ns()}"
        subprocess.run(["git", "clone", "-q", str(self.root / f"{name}.git"), str(work)], check=True)
        last = [["git", *ME, "commit", "-qam", message], ["git", "push", "-q", "origin", "HEAD:main"]]
        for command in [*commands, *last]:
            subprocess.run(command, cwd=work, check=True)

    def in_issues(self, repo: dict[str, Any], me: str, what: str, asked: Any, body: Any) -> Found:
        issues, now = repo["issues"], time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        if what == "GET /issues":
            size, page = int(asked["per_page"]), int(asked["page"])
            changed = [i for i in issues.values() if i["updated_at"] >= asked.get("since", "")]
            return 200, changed[::-1][size * (page - 1) : size * page]
        if what == "POST /issues":
            number = len(issues) + 1
            issues[number] = {
                "number": number, "title": body["title"], "body": body["body"] or None, "state": "open",
                "labels": [{"name": x} for x in body["labels"]], "state_reason": None,
                "html_url": f"https://github.com/x/issues/{number}", "updated_at": now, "milestone": None,
            }  # fmt: skip
            return 201, issues[number]
        if m := re.fullmatch(r"(\w+) /issues/(\d+)(/comments|/labels|/labels/([^/]+))?", what):
            issue, sub = issues.get(int(m[2])), m[3] or ""
            if issue is None:
                return 404, {"message": "Not Found"}
            if m[1] != "GET":
                issue["updated_at"] = now
            if sub == "/comments":
                talk = repo["comments"].setdefault(issue["number"], [])
                if m[1] == "POST":
                    talk.append({"body": body["body"], "user": {"login": me}, "created_at": now})
                return 200, talk
            if sub == "/labels":
                old = [x["name"] for x in issue["labels"]]
                issue["labels"] = [{"name": x} for x in dict.fromkeys([*old, *body["labels"]])]
                return 200, issue["labels"]
            if sub:
                left = [x for x in issue["labels"] if x["name"] != unquote(m[4])]
                if len(left) == len(issue["labels"]):
                    return 404, {"message": "Label does not exist"}
                issue["labels"] = left
                return 200, left
            if m[1] == "PATCH":
                issue.update(body)
            return 200, issue
        if what == "GET /milestones":
            return 200, repo["milestones"]
        if what == "POST /milestones":
            repo["milestones"].append({"number": len(repo["milestones"]) + 1, "state": "open", **body})
            return 201, repo["milestones"][-1]
        if m := re.fullmatch(r"PATCH /milestones/(\d+)", what):
            repo["milestones"][int(m[1]) - 1].update(body)
            return 200, repo["milestones"][int(m[1]) - 1]
        if what == "POST /releases":
            if any(r["tag_name"] == body["tag_name"] for r in repo["releases"]):
                return 422, {"message": "Validation Failed", "errors": [{"code": "already_exists"}]}
            repo["releases"].append(body)
            return 201, body
        return 404, {"message": f"no such thing: {what}"}


class GitHubBase(unittest.TestCase):
    """Two people on a pretend GitHub, with the factory's own GitHub code and `git` talking to it."""

    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.github = FakeGitHub(self.root / "github", {"token-olga": "olga", "token-dana": "dana"})
        self.addCleanup(self.github.close)
        self.programs = Programs(self, self.root)
        config = self.root / "gitconfig"
        config.write_text(f'[url "{self.root / "github"}/"]\n\tinsteadOf = https://github.com/\n')
        for patcher in (
            patch.object(GitHub, "API", self.github.url),
            patch.dict(os.environ, GIT_CONFIG_GLOBAL=str(config), GH_LOGIN="token-olga"),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
