"""Connecting computers, and turning the backlog into issues exactly once."""

from __future__ import annotations

import contextlib
import io
import subprocess
import tempfile
import threading
import time
import unittest
from collections import Counter
from pathlib import Path
from typing import Any
from unittest.mock import patch

from infra import setup
from infra.factory import Factory
from infra.hub import GitHub, HubError, Note, Practice
from infra.setup import NotConnected, connect, read_settings, take_seat
from infra.view import view


class SetupTest(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        product = self.root / "product"
        subprocess.run(["git", "init", "-q", "-b", "main", str(product)], check=True)
        who = ["-c", "user.name=t", "-c", "user.email=t@t"]
        subprocess.run(["git", *who, "commit", "-q", "--allow-empty", "-m", "start"], cwd=product, check=True)
        self.hub = Practice(product, self.root)
        self.hub.file = [{"title": f"Issue {k}", "body": "", "votes": k, "kind": "bug"} for k in range(100)]
        self.out = io.StringIO()
        real = setup.create_issues
        quick = patch.object(
            setup, "create_issues", lambda h, m, x: real(h, m, x, look_again=0.02, pause=0.002)
        )
        quick.start()
        self.addCleanup(quick.stop)

    def connect(self, who: str, letter: str | None = None, replace: bool = False) -> str:
        return connect(self.hub, "o/r", self.root / f"{who}.json", "claude", letter, replace)

    def together(self, *who: tuple[str, str | None]) -> dict[str, str]:
        result: dict[str, str] = {}

        def run(name: str, letter: str | None) -> None:
            try:
                result[name] = self.connect(name, letter)
            except NotConnected as e:
                result[name] = str(e)

        threads = [threading.Thread(target=run, args=w) for w in who]
        with contextlib.redirect_stdout(self.out):
            for t in threads:
                t.start()
            for t in threads:
                t.join(20)
        return result

    def each_once(self) -> None:
        titles = Counter(i.title for i in self.hub.items().values())
        self.assertEqual((len(titles), set(titles.values())), (100, {1}))
        self.assertEqual(self.hub.backlog(), ([], ""))
        self.assertNotIn("setup", self.hub.notes())

    def test_two_at_once_get_two_letters_and_one_set_of_issues(self) -> None:
        got = self.together(("one", None), ("two", None))
        self.assertEqual(sorted(got.values()), ["A", "B"])
        self.each_once()
        self.assertIn("is creating the issues:", self.out.getvalue())

    def test_two_at_once_with_the_same_letter(self) -> None:
        got = self.together(("one", "A"), ("two", "A"))
        self.assertEqual(sum(v == "A" for v in got.values()), 1)
        refused = next(v for v in got.values() if v != "A")
        self.assertIn("Laptop A is already in use by another computer", refused)
        self.assertIn("--laptop B", refused)
        self.each_once()

    def test_joining_a_finished_repo_is_quick_and_reads_no_issues(self) -> None:
        self.together(("one", None))
        with patch.object(self.hub, "items", side_effect=AssertionError("too slow")):
            self.assertEqual(self.together(("two", None)), {"two": "B"})
        self.assertEqual(read_settings(self.root / "two.json")["laptop"], "B")

    def test_a_crash_at_50_and_a_rerun(self) -> None:
        real, made = self.hub.create, [0]

        def breaks(*a: Any) -> int:
            made[0] += 1
            if made[0] == 51:
                raise HubError(0, "no network")
            return real(*a)

        with patch.object(self.hub, "create", breaks), contextlib.redirect_stdout(self.out):
            with self.assertRaises(HubError):
                self.connect("one")
        self.assertNotIn("repo", read_settings(self.root / "one.json"))
        self.assertEqual(len(self.hub.items()), 50)
        self.assertEqual(self.together(("one", None)), {"one": "A"}, "the same computer keeps its letter")
        self.each_once()

    def test_a_silent_computer_is_taken_over_but_a_working_one_is_not(self) -> None:
        self.hub.put_note("setup", {"computer": "gone", "laptop": "A", "done": 3, "of": 100}, None)
        self.hub.put_note("laptop-A", {"computer": "gone"}, None)
        with patch.object(setup, "SILENT", 0.4):
            start = time.time()
            self.assertEqual(self.together(("two", None)), {"two": "B"})
            self.assertGreater(time.time() - start, 0.35)
        self.assertIn("Laptop A is creating the issues: 3 of 100", self.out.getvalue())
        self.each_once()

    def test_a_slow_setup_says_that_it_still_works(self) -> None:
        real = self.hub.create

        def slow(*a: Any) -> int:
            if len(self.hub.all) == 5:
                time.sleep(0.8)  # GitHub makes us wait, for longer than SILENT
            return real(*a)

        with (
            patch.object(setup, "SILENT", 0.4),
            patch.object(setup, "BEAT", 0.05),
            patch.object(self.hub, "create", slow),
        ):
            self.assertEqual(sorted(self.together(("one", None), ("two", None)).values()), ["A", "B"])
        self.each_once()

    def test_a_laptop_that_slept_stops_when_it_was_taken_over(self) -> None:
        version = self.hub.put_note("setup", {"computer": "one"}, None)
        assert version
        claim = setup.Claim(self.hub, "one", "A", version)
        self.hub.put_note("setup", {"computer": "two"}, version)
        claim.last -= 1000
        with contextlib.redirect_stdout(self.out):
            self.assertFalse(setup.fill(self.hub, self.hub.file, 0, claim))
        self.assertEqual(len(self.hub.items()), 0)
        claim.end()
        self.assertEqual(self.hub.notes()["setup"].data["computer"], "two")

    def test_a_third_computer_and_a_new_copy_of_the_factory(self) -> None:
        self.together(("one", None))
        self.together(("two", None))
        self.assertIn("Two computers are already connected", self.together(("three", None))["three"])
        with contextlib.redirect_stdout(self.out):
            self.assertEqual(self.connect("three", "A", replace=True), "A")
        with self.assertRaisesRegex(NotConnected, "already in use"):  # the old one, when it opens again
            me = read_settings(self.root / "one.json")["computer"]
            take_seat(self.hub, "o/r", me, read_settings(self.root / "one.json")["laptop"])

    def test_an_open_factory_stops_when_its_letter_is_taken(self) -> None:
        self.together(("one", None))
        factory = Factory(
            self.hub, {**read_settings(self.root / "one.json"), "agent": "practice"}, self.root / "runs"
        )
        factory.refresh()
        factory.here()
        self.assertEqual(view(factory)["trouble"], "")
        with contextlib.redirect_stdout(self.out):
            self.connect("two", "A", replace=True)
        factory.refresh()
        self.assertIn("Another computer is laptop A now", view(factory)["trouble"])
        with self.assertRaises(ValueError):
            factory.do("run", {"anyway": True})

    def test_a_theme_becomes_a_label(self) -> None:
        self.hub.file = [{**self.hub.file[0], "theme": "Waiting and turns"}, self.hub.file[1]]
        self.together(("one", None))
        self.assertEqual(
            [i.labels for i in self.hub.items().values()], [["bug", "theme: Waiting and turns"], ["bug"]]
        )

    def test_duplicates_are_reported_and_not_deleted(self) -> None:
        self.hub.create("Issue 7", "", ["bug"])
        self.hub.create("Issue 7", "", ["bug"])
        self.together(("one", None))
        self.assertIn("Created twice: #1, #2 Issue 7", self.out.getvalue())
        self.assertEqual(len(self.hub.items()), 101)

    def test_the_newest_issues_are_found_even_if_the_list_leaves_them_out(self) -> None:
        def raw(n: int) -> dict[str, Any]:
            return {"number": n, "title": f"t{n}", "body": "", "labels": [], "state": "open", "updated_at": "x",
                    "html_url": "", "state_reason": None}  # fmt: skip

        def call(method: str, path: str, body: Any = None, **params: Any) -> Any:
            n = int(path.rpartition("/")[2])
            if n in (1, 2, 3, 5, 6):
                return raw(n)
            raise HubError(404, "Not Found")

        hub = GitHub("o/r", "t")
        with patch.object(hub, "call", call), patch.object(hub, "pages", lambda *a, **k: [raw(1), raw(3)]):
            self.assertEqual(sorted(hub.items()), [1, 2, 3, 5, 6])

    def test_words_for_times(self) -> None:
        self.assertEqual([setup.ago(s) for s in (5, 70, 7300, 200000)],
                         ["just now", "1 minute ago", "2 hours ago", "2 days ago"])  # fmt: skip
        self.assertEqual(setup.whose(Note({"computer": "x"}, "1", 0)), "x")


if __name__ == "__main__":
    unittest.main()
