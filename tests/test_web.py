"""The page's web server, over HTTP, as the browser uses it."""

from __future__ import annotations

import http.client
import json
import threading
import unittest
from typing import Any

from infra.web import Server
from tests.helpers import FactoryBase, git

JSON = "application/json"


class WebTest(FactoryBase):
    def setUp(self) -> None:
        super().setUp()
        server = Server(self.a, 0)
        self.port = int(server.server_address[1])
        threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

    def ask(self, method: str, path: str, body: Any = None, **headers: str) -> tuple[int, str, str]:
        """The status, the type and the text of an answer."""
        browser = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        data = None if body is None else json.dumps(body)
        browser.request(method, path, data, {k.replace("_", "-"): v for k, v in headers.items()})
        reply = browser.getresponse()
        text = reply.read().decode()
        browser.close()
        return reply.status, reply.headers["Content-Type"], text

    def get(self, path: str) -> Any:
        status, _, text = self.ask("GET", path)
        self.assertEqual(status, 200, text)
        return json.loads(text)

    def do(self, action: str, **more: Any) -> tuple[int, Any]:
        status, _, text = self.ask("POST", "/api/do", {"action": action, **more}, Content_Type=JSON)
        return status, json.loads(text)

    def test_the_page_and_its_files(self) -> None:
        for path, kind, words in (
            ("/", "text/html", "LGTM Industries"),
            ("/app.js", "text/javascript", "/api/state"),
            ("/style.css", "text/css", ".item"),
        ):
            status, given, text = self.ask("GET", path)
            self.assertEqual((status, given), (200, f"{kind}; charset=utf-8"))
            self.assertIn(words, text)
        for path in ("/factory.py", "/../web.py", "/api/nothing"):
            self.assertEqual(self.ask("GET", path)[0], 404)

    def test_an_action_answers_with_the_new_state(self) -> None:
        self.assertEqual(self.do("create", title="Too slow", kind="bug", to=0)[0], 200)
        status, state = self.do("priority", issue=1, level=4)
        self.assertEqual((status, state["plan"]["lists"][0]), (200, [1]))
        self.assertEqual(state["issues"][0]["priority"]["level"], 4)
        self.assertEqual(self.get("/api/state")["issues"], state["issues"])

    def test_a_refused_action_says_why(self) -> None:
        self.assertEqual(self.do("create", title="", kind="bug")[0], 400)
        self.assertEqual(self.do("launch"), (400, {"error": "unknown action: launch"}))
        self.assertEqual(self.do("run"), (400, {"error": "Choose something to build first."}))

    def test_other_websites_cannot_reach_it(self) -> None:
        self.assertEqual(self.ask("GET", "/api/state", Host="evil.example")[0], 403)
        self.assertEqual(self.ask("GET", "/api/state", Host="localhost:8700")[0], 200)
        stop = {"action": "stop"}
        self.assertEqual(self.ask("POST", "/api/do", stop, Host="evil.example", Content_Type=JSON)[0], 403)
        self.assertEqual(self.ask("POST", "/api/do", stop, Content_Type="text/plain")[0], 403)
        self.assertEqual(self.a.events, [], "nothing happened")

    def test_what_the_state_says(self) -> None:
        one, two = self.issues("bug", "feature")
        self.a.do("run", {"anyway": True})
        self.a.claim(f"issue-{one}", {"issue": one, "station": "general-agent", "says": "Hi.", "does": ""})
        state = self.get("/api/state")
        self.assertEqual(
            sorted(state),
            ["chat", "doing", "events", "finishing", "issues", "laptop", "live", "loads", "mode", "plan", "repo",
             "review", "settings", "thinking", "tracks", "trouble", "usage"],
        )  # fmt: skip
        self.assertEqual(
            sorted(state["plan"]), ["candidate", "lists", "n", "phase", "rc", "releases", "size"]
        )
        busy, waiting = state["issues"]
        self.assertEqual(
            busy,
            {"n": one, "title": "a bug number 0", "kind": "bug", "theme": "", "votes": 7, "state": "working",
             "place": {"issue": one, "station": "general-agent", "laptop": "A"}, "track": "all issues",
             "priority": None, "complexity": None, "found": None, "bugs": [], "question": None},
        )  # fmt: skip
        self.assertEqual((waiting["n"], waiting["state"], waiting["place"]), (two, "waiting", None))
        self.assertEqual(state["live"], {str(one): {"says": "Hi.", "does": ""}})
        self.assertEqual(state["tracks"], {"all issues": ["general-agent"]})
        self.assertEqual((state["loads"], state["laptop"], state["mode"]), ([4, 0], "A", "running"))
        self.assertEqual(state["events"][0]["text"], "factory running", "the newest first")

    def test_a_title_with_an_unusual_line_break(self) -> None:
        self.hub.create("Two\u2028lines", "", ["bug"])
        self.a.refresh()
        self.a.do("plan", {"issue": 1, "to": 0})
        self.a.do("run", {"anyway": True})
        self.go(self.a)
        self.assertEqual(self.get("/api/tree")["commits"][0]["subject"], "Two\u2028lines (#1)")

    def test_what_a_window_asks_for(self) -> None:
        self.issues("bug")
        self.a.do("run", {"anyway": True})
        self.go(self.a)
        issue = self.get("/api/issue?1")
        (newest, first) = self.get("/api/tree")["commits"]
        self.assertEqual((issue["title"], issue["commit"]), ("a bug number 0", newest["sha"]))
        self.assertEqual((first["subject"], newest["parents"]), ("start", [first["sha"]]))
        self.assertIn("+hello", self.get(f"/api/commit?{newest['sha']}")["text"])
        event = self.get("/api/event?0")
        self.assertEqual((event["id"], event["text"]), (0, "sprint 1 started"))
        self.assertIn("no DESIGN.md", self.get("/api/design")["text"])
        self.assertEqual(self.get("/api/models?claude")["models"][0]["id"], "")
        status, _, text = self.ask("GET", "/api/commit?--output=x")
        self.assertEqual((status, json.loads(text)), (500, {"error": "That is not a commit."}))
        self.assertEqual(self.ask("GET", "/api/issue?99")[0], 500)
        self.assertEqual(git(self.hub.clone_url, "rev-parse", "main"), newest["sha"])


if __name__ == "__main__":
    unittest.main()
