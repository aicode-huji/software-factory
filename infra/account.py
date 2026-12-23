"""What setup, invite and join need from GitHub beyond one repo: your account, new repos, and invitations."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import quote

from infra.hub import GitHub, HubError


class Account(Protocol):
    def me(self) -> str: ...
    def repo(self, name: str) -> dict[str, Any] | None: ...
    def create(self, template: str, name: str) -> None: ...
    def has_files(self, name: str) -> bool: ...
    def describe(self, name: str, text: str) -> None: ...
    def user(self, login: str) -> dict[str, Any] | None: ...
    def invite(self, name: str, login: str) -> bool: ...
    def invitations(self) -> list[dict[str, Any]]: ...
    def accept(self, invitation: int) -> None: ...
    def shared(self) -> list[dict[str, Any]]: ...
    def clone(self, name: str, folder: Path) -> None: ...


class GitHubAccount:
    def __init__(self, token: str) -> None:
        self.token = token
        self.any = GitHub("-/-", token)

    def at(self, name: str) -> GitHub:
        return GitHub(name, self.token)

    def missing(self, method: str, name: str, path: str) -> Any:
        """The answer, or None if there's no such thing, or we may not see it: GitHub doesn't say which."""
        try:
            return self.at(name).call(method, path)
        except HubError as e:
            if e.status in (404, 409):  # 409: a repo with nothing in it yet
                return None
            raise

    def me(self) -> str:
        return str(self.any.call("GET", "/user")["login"])

    def repo(self, name: str) -> dict[str, Any] | None:
        found: dict[str, Any] | None = self.missing("GET", name, "")
        return found

    def create(self, template: str, name: str) -> None:
        owner, _, short = name.partition("/")
        self.at(template).call("POST", "/generate", {"owner": owner, "name": short, "private": True})

    def has_files(self, name: str) -> bool:
        return self.missing("GET", name, "/git/ref/heads/main") is not None

    def describe(self, name: str, text: str) -> None:
        self.at(name).call("PATCH", "", {"description": text})

    def user(self, login: str) -> dict[str, Any] | None:
        found: dict[str, Any] | None = self.missing("GET", "-/-", f"/users/{quote(login, safe='')}")
        return found

    def invite(self, name: str, login: str) -> bool:
        """True: an invitation was sent. False: they have access already."""
        return bool(self.at(name).call("PUT", f"/collaborators/{login}", {"permission": "push"}))

    def invitations(self) -> list[dict[str, Any]]:
        return [
            {
                "id": i["id"],
                "repo": i["repository"]["full_name"],
                "about": i["repository"].get("description") or "",
            }
            for i in self.any.call("GET", "/user/repository_invitations", per_page=100)
            if not i.get("expired")
        ]

    def accept(self, invitation: int) -> None:
        self.any.call("PATCH", f"/user/repository_invitations/{invitation}")

    def shared(self) -> list[dict[str, Any]]:
        """The repos of others that we can already open, the newest first."""
        found = self.any.call("GET", "/user/repos", affiliation="collaborator", sort="created", per_page=100)
        return [{"repo": r["full_name"], "about": r["description"] or ""} for r in found]

    def clone(self, name: str, folder: Path) -> None:
        done = subprocess.run(
            ["gh", "repo", "clone", name, str(folder), "--", "-q"], capture_output=True, text=True
        )
        if done.returncode:
            raise HubError(0, f"Can't clone {name}: {done.stderr.strip()[-300:]}")
