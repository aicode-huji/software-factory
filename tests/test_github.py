"""The factory's GitHub code, against a pretend GitHub: a real web server and real git repositories."""

from __future__ import annotations

import json
import time
import unittest
from unittest.mock import patch

from infra.account import GitHubAccount
from infra.hub import GitHub, HubError
from tests.fake_github import GitHubBase

BACKLOG = '[{"title": "One", "body": "", "votes": 1, "kind": "bug"}]'


class HubTest(GitHubBase):
    def setUp(self) -> None:
        super().setUp()
        self.github.add("olga/board", {"check": "#!/bin/sh\n", "backlog.json": BACKLOG})
        self.hub = GitHub("olga/board", "token-olga")

    def count(self, method: str, path: str) -> int:
        return sum((m, p.partition("?")[0]) == (method, path) for m, p, _ in self.github.calls)

    def test_an_issue_from_its_first_day_to_its_last(self) -> None:
        self.assertEqual(self.hub.items(), {})
        n = self.hub.create("Too slow", "", ["bug", "theme: Speed"])
        item = self.hub.items()[n]
        self.assertEqual(
            (item.title, item.body, item.theme, item.open), ("Too slow", "", "Speed", True), "no body: null"
        )
        self.hub.edit(n, "Slow", "Very.")
        self.hub.label(n, "needs you", True)
        self.assertEqual(self.hub.items()[n].labels, ["bug", "theme: Speed", "needs you"])
        self.hub.label(n, "needs you", False)
        self.hub.label(n, "never there", False)
        self.hub.comment(n, "Me too." + "!" * 70_000)
        (said,) = self.hub.comments(n)
        self.assertEqual((said.who, said.text[:7], len(said.text)), ("olga", "Me too.", 60_000))
        self.assertLess(abs(said.at - time.time()), 5)
        self.hub.close(n, rejected=True)
        self.assertEqual((self.hub.items()[n].open, self.hub.items()[n].rejected), (False, True))
        self.hub.reopen(n)
        self.hub.close(n)
        item = self.hub.items()[n]
        self.assertEqual((item.title, item.body, item.open, item.rejected), ("Slow", "Very.", False, False))

    def test_a_label_with_a_slash_is_removed(self) -> None:
        n = self.hub.create("One", "", ["bug", "theme: Save/load"])
        self.hub.label(n, "theme: Save/load", False)
        self.assertEqual(self.hub.items()[n].labels, ["bug"])
        self.assertIsNone(GitHubAccount("token-olga").user("dana levi"))

    def test_a_list_that_is_a_moment_behind(self) -> None:
        n = self.hub.create("One", "", ["bug"])
        issue = self.github.repos["olga/board"]["issues"][n]
        issue["updated_at"] = "2026-01-01T00:00:00Z"
        self.hub.items()
        before = json.dumps([issue])
        self.hub.close(n)
        self.github.next = [(200, {}, before)]
        self.assertFalse(self.hub.items()[n].open)

    def test_a_long_list_is_read_page_by_page_and_then_only_what_changed(self) -> None:
        for k in range(130):
            self.github.in_issues(
                self.github.repos["olga/board"], "olga", "POST /issues", {},
                {"title": f"T{k}", "body": "", "labels": []},
            )  # fmt: skip
        self.assertEqual(len(self.hub.items()), 130)
        self.assertEqual(self.count("GET", "/repos/olga/board/issues"), 2)
        self.hub.items()
        self.assertIn("since=", self.github.calls[-1][1])

    def test_shared_notes(self) -> None:
        first = self.hub.put_note("plan", {"n": 1}, None)
        self.assertIsNotNone(first)
        other = GitHub("olga/board", "token-olga")
        self.assertEqual((other.notes()["plan"].data["n"], other.notes()["plan"].version), (1, first))
        self.assertIsNone(other.put_note("plan", {"n": 2}, None), "someone wrote it before")
        self.assertIsNotNone(other.put_note("plan", {"n": 2}, first))
        self.assertEqual(self.hub.notes()["plan"].data["n"], 2)
        self.hub.drop_note("plan")
        self.hub.drop_note("plan")
        self.assertEqual(self.hub.notes(), {})

    def test_the_date_of_a_note_is_githubs(self) -> None:
        self.github.ahead = 1000
        self.hub.notes()
        self.hub.put_note("plan", {"n": 1}, None)
        self.assertAlmostEqual(self.hub.now() - self.hub.notes()["plan"].at, 0, delta=5)

    def test_a_note_that_was_read_is_not_read_again(self) -> None:
        self.hub.put_note("plan", {"n": 1}, None)
        self.hub.notes()
        before = len(self.github.calls)
        self.hub.notes()
        self.assertEqual(len(self.github.calls), before + 1, "only the list")

    def test_a_note_that_cannot_be_written_is_an_error(self) -> None:
        with self.assertRaisesRegex(HubError, "Can't write to GitHub"):
            GitHub("olga/nothing", "token-olga").put_note("plan", {"n": 1}, None)

    def test_the_backlog_file(self) -> None:
        wanted, version = self.hub.backlog()
        self.assertEqual(wanted[0]["title"], "One")
        self.hub.remove_backlog(version)
        self.assertEqual(self.hub.backlog(), ([], ""))

    def test_a_release_and_its_milestone(self) -> None:
        n = self.hub.create("One", "", ["bug"])
        main = self.github.git("olga/board", "rev-parse", "main")
        self.hub.tag("v0.1-rc1", main)
        self.assertEqual(self.github.git("olga/board", "rev-parse", "v0.1-rc1"), main)
        with self.assertRaises(HubError) as twice:
            self.hub.tag("v0.1-rc1", main)
        self.assertEqual(twice.exception.status, 422)
        self.hub.publish("v0.1", main, "What is new")
        with self.assertRaisesRegex(HubError, "already_exists"):
            self.hub.publish("v0.1", main, "What is new")
        self.hub.milestone("Sprint 1", [n])
        self.hub.milestone("Sprint 1", [], close=True)
        repo = self.github.repos["olga/board"]
        self.assertEqual([(m["title"], m["state"]) for m in repo["milestones"]], [("Sprint 1", "closed")])
        self.assertEqual(repo["issues"][n]["milestone"], 1)

    def test_the_clock_is_githubs(self) -> None:
        self.github.ahead = 500
        self.hub.items()
        self.assertAlmostEqual(self.hub.now() - time.time(), 500, delta=3)

    def test_when_github_has_a_bad_moment(self) -> None:
        waited: list[float] = []
        slow = (403, {"Retry-After": "7"}, '{"message": "secondary rate limit"}')
        with patch.object(time, "sleep", waited.append):
            self.github.next = [(502, {}, "oops"), slow, (429, {}, "rate limit")]
            self.assertEqual(self.hub.items(), {})
            self.assertEqual(waited, [2, 7, 20])
            self.github.next = [(502, {}, "oops")] * 4
            with self.assertRaisesRegex(HubError, "GitHub: oops"):
                self.hub.items()
            self.github.next = [(403, {}, '{"message": "No access"}')]
            with self.assertRaisesRegex(HubError, "GitHub: No access") as refused:
                self.hub.items()
        self.assertEqual(refused.exception.status, 403)

    def test_without_a_network_a_change_is_not_sent_twice(self) -> None:
        waited: list[float] = []
        self.github.close()
        with patch.object(time, "sleep", waited.append):
            with self.assertRaisesRegex(HubError, "Can't reach GitHub"):
                self.hub.comment(1, "x")
            self.assertEqual(waited, [])
            with self.assertRaisesRegex(HubError, "Can't reach GitHub"):
                self.hub.items()
        self.assertEqual(waited, [2, 2, 2])


class AccountTest(GitHubBase):
    def setUp(self) -> None:
        super().setUp()
        self.github.add("aicode-huji/pixel-board", {"check": "#!/bin/sh\n"})
        self.olga, self.dana = GitHubAccount("token-olga"), GitHubAccount("token-dana")

    def test_a_board_from_the_template_shared_with_a_partner(self) -> None:
        self.assertEqual(self.olga.me(), "olga")
        self.assertIsNone(self.olga.repo("olga/my-board"))
        self.olga.create("aicode-huji/pixel-board", "olga/my-board")
        found = self.olga.repo("olga/my-board")
        assert found
        self.assertEqual(found["template_repository"]["full_name"], "aicode-huji/pixel-board")
        self.assertTrue(self.olga.has_files("olga/my-board"))
        self.olga.describe("olga/my-board", "Software factory of x")
        self.assertIsNone(self.dana.repo("olga/my-board"))

        self.assertIsNone(self.olga.user("dnaa"))
        self.assertEqual((self.olga.user("dana") or {})["login"], "dana")
        self.assertTrue(self.olga.invite("olga/my-board", "dana"))
        (one,) = self.dana.invitations()
        self.assertEqual((one["repo"], one["about"]), ("olga/my-board", "Software factory of x"))
        self.dana.accept(one["id"])
        self.assertFalse(self.olga.invite("olga/my-board", "dana"), "has access already")
        self.assertEqual(self.dana.shared(), [{"repo": "olga/my-board", "about": "Software factory of x"}])
        self.dana.clone("olga/my-board", self.root / "here")
        self.assertTrue((self.root / "here" / "check").exists())
        with self.assertRaisesRegex(HubError, "Can't clone olga/nothing"):
            self.dana.clone("olga/nothing", self.root / "there")

    def test_expired_invitations_do_not_count(self) -> None:
        self.github.invitations.append(
            {"id": 1, "repo": "aicode-huji/pixel-board", "login": "dana", "expired": True}
        )
        self.assertEqual(self.dana.invitations(), [])

    def test_a_wrong_token_is_an_error(self) -> None:
        with self.assertRaisesRegex(HubError, "Bad credentials"):
            GitHubAccount("nobody").repo("olga/my-board")


if __name__ == "__main__":
    unittest.main()
