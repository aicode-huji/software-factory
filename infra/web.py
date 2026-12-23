"""The screen: a small web server for this computer only."""

from __future__ import annotations

import json
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable

from infra import manager
from infra.agents import models
from infra.factory import Factory
from infra.view import details, view

UI = Path(__file__).parent / "ui"
FILES = {
    "/": ("index.html", "text/html"),
    "/app.js": ("app.js", "text/javascript"),
    "/style.css": ("style.css", "text/css"),
}


ANSWERS: dict[str, Callable[[Factory, str], Any]] = {  # what comes after the ? in the address is the string
    "/api/state": lambda factory, _: view(factory),
    "/api/issue": lambda factory, number: details(factory, int(number)),
    "/api/event": lambda factory, number: factory.events[int(number)],
    "/api/tree": lambda factory, _: {"commits": factory.tree.commits()},
    "/api/commit": lambda factory, sha: {"text": factory.tree.show(sha)},
    "/api/models": lambda _, agent: {"models": models(agent)},
    "/api/design": lambda factory, _: {"text": manager.design(factory)},
}


class Server(ThreadingHTTPServer):
    def __init__(self, factory: Factory, port: int) -> None:
        self.factory = factory
        super().__init__(("127.0.0.1", port), Handler)


class Handler(BaseHTTPRequestHandler):
    server: Server

    def send(self, status: int, body: bytes, kind: str = "application/json") -> None:
        self.send_response(status)
        self.send_header("Content-Type", f"{kind}; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def json(self, data: Any, status: int = 200) -> None:
        self.send(status, json.dumps(data).encode())

    def from_here(self) -> bool:  # other websites in the same browser must not reach the factory
        return bool(re.fullmatch(r"(localhost|127\.0\.0\.1)(:\d+)?", self.headers.get("Host") or ""))

    def do_GET(self) -> None:
        if not self.from_here():
            return self.json({"error": "no"}, 403)
        path, _, query = self.path.partition("?")
        try:
            if path in FILES:
                name, kind = FILES[path]
                return self.send(200, (UI / name).read_bytes(), kind)
            if path in ANSWERS:
                return self.json(ANSWERS[path](self.server.factory, query))
        except Exception as e:
            return self.json({"error": str(e)}, 500)
        return self.json({"error": "not found"}, 404)

    def do_POST(self) -> None:
        if not self.from_here() or self.headers.get("Content-Type") != "application/json":
            return self.json({"error": "no"}, 403)
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
            self.server.factory.do(str(body.pop("action")), body)
        except Exception as e:
            return self.json({"error": str(e)}, 400)
        return self.json(view(self.server.factory))

    def log_message(self, format: str, *args: Any) -> None:
        pass
