"""What the page can ask for, and what the product manager's answers can do."""

from __future__ import annotations

import json
import sys
import threading
import time
import unittest
from typing import Any
from unittest.mock import patch

from infra import manager
from infra.hub import HubError
from tests.helpers import FactoryBase, git


class ActionsTest(FactoryBase):
    def merged(self, *kinds: str) -> list[int]:
        """Issues that are merged, with a candidate that waits for a decision."""
        numbers = self.issues(*kinds)
        self.a.do("run", {"anyway": True})
        self.go(self.a)
        return numbers

    def refused(self, words: str, action: str, **more: Any) -> None:
        with self.assertRaisesRegex(ValueError, words):
            self.a.do(action, more)

    def test_edit(self) -> None:
        (one,) = self.issues("bug")
        self.a.do("edit", {"issue": one, "title": " New ", "body": "More."})
        self.assertEqual((self.a.items[one].title, self.a.items[one].body), ("New", "More."))
        self.refused("needs a title", "edit", issue=one, title=" ")
        self.a.claim(f"issue-{one}", {"issue": one})
        self.refused("too late", "edit", issue=one, title="x")

    def test_what_is_being_built_stays_in_its_sprint(self) -> None:
        one, two = self.issues("bug", "bug")
        self.a.do("run", {"anyway": True})
        self.a.claim(f"issue-{one}", {"issue": one})
        self.refused("already being built", "plan", issue=one, to=1)
        self.refused("already being built", "reject", issue=one, why="x")
        self.a.do("plan", {"issue": two, "to": 0, "position": 0})
        self.assertEqual(self.a.plan["lists"][0], [two, one])
        self.a.do("reject", {"issue": two, "why": "No."})
        self.refused("was rejected", "plan", issue=two, to=0)

    def test_a_rejected_issue_leaves_the_sprint_first(self) -> None:
        (one,) = self.issues("bug")
        self.hub.label(one, "needs you", True)
        self.a.refresh()
        real, planned = self.hub.label, []

        def label(number: int, name: str, on: bool) -> None:
            planned.append(self.hub.shared["plan"].data["lists"][0])
            real(number, name, on)

        with patch.object(self.hub, "label", label):
            self.a.do("reject", {"issue": one, "why": "No."})
        self.assertEqual((planned, self.hub.items()[one].labels), ([[]], ["bug"]))

    def test_an_issue_added_to_a_finished_sprint_opens_it_again(self) -> None:
        self.merged("bug")
        new = self.hub.create("one more", "", ["bug"])
        self.a.refresh()
        self.a.do("plan", {"issue": new, "to": 0})
        self.assertEqual((self.a.plan["phase"], self.a.plan["candidate"]), ("build", None))

    def test_things_that_happen_at_once_have_their_own_numbers(self) -> None:
        together = threading.Barrier(8)

        def many() -> None:
            together.wait()
            for _ in range(50):
                self.a.log("x")

        switch = sys.getswitchinterval()
        sys.setswitchinterval(1e-6)
        self.addCleanup(sys.setswitchinterval, switch)
        threads = [threading.Thread(target=many) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual([e["id"] for e in self.a.events], list(range(400)))

    def test_an_answer_opens_a_finished_sprint_again(self) -> None:
        (one,) = self.merged("bug")
        self.refused("Write an answer", "answer", issue=one, text=" ")
        self.a.do("answer", {"issue": one, "text": "More red."})
        self.assertEqual(self.a.plan["phase"], "build")

    def test_both_laptops_press_release(self) -> None:
        self.merged("bug")
        b = self.laptop("B")
        self.a.do("release", {})
        with patch.object(self.hub, "publish", side_effect=HubError(422, "GitHub: already_exists")):
            b.do("release", {})
        self.a.refresh()
        self.assertEqual((self.a.plan["n"], len(self.a.plan["releases"])), (2, 1))

    def test_test_again_just_after_the_other_laptop_released(self) -> None:
        self.merged("bug")
        b = self.laptop("B")
        self.a.do("release", {})
        b.do("retest", {})
        self.assertEqual((b.plan["n"], b.plan["phase"]), (2, "plan"))

    def test_a_problem_in_a_release(self) -> None:
        self.refused("Say what happened", "problem", text="")
        self.refused("no version to report", "problem", text="It broke")
        (one,) = self.merged("feature")
        self.a.do("release", {})
        self.a.do("problem", {"text": "It broke.\nTwice.", "features": [one]})
        bug = self.a.items[2]
        self.assertEqual((bug.title, bug.labels), ("It broke.", ["bug"]))
        self.assertIn(f"Twice.\n\nFound in v0.1.\nIt involves #{one} a feature number 0.", bug.body)
        self.assertEqual(self.a.plan["found_in"]["2"], {"version": "v0.1", "features": [one]})
        self.assertEqual(self.a.plan["lists"][0], [2], "it goes into the sprint you plan now")

    def test_settings(self) -> None:
        file = self.root / "settings.json"
        with patch("infra.actions.HERE", self.root):
            self.a.settings.update(agent="claude")
            self.a.do("settings", {"agent": "codex", "effort": "high", "model": " m ", "size": "99"})
            self.assertFalse(file.exists(), "practice has nothing to save")
            self.a.settings["repo"] = "o/r"
            self.a.do("settings", {"agent": "nonsense", "effort": "nonsense", "model": "m"})
        saved = json.loads(file.read_text())
        self.assertEqual((saved["agent"], saved["effort"], saved["model"]), ("codex", "high", "m"))
        self.assertEqual(self.a.plan["size"], 60, "at most")
        self.assertTrue(self.a.usage_due.is_set())

    def test_the_agent_of_practice_stays(self) -> None:
        self.a.do("settings", {"agent": "claude"})
        self.assertEqual(self.a.settings["agent"], "practice")

    def test_a_label_that_cannot_be_written_does_not_stop_the_sprint(self) -> None:
        self.issues("bug")
        with patch.object(self.hub, "milestone", side_effect=RuntimeError("no network")):
            self.a.do("run", {"anyway": True})
            self.settle()
        self.assertEqual(self.a.plan["phase"], "build")
        self.assertIn("GitHub was not fully updated", [e["text"] for e in self.a.events])


class ManagerTest(FactoryBase):
    ANSWER: dict[str, Any] = {"reply": "Fine.", "changes": [], "ideas": [], "priorities": [], "rules": []}

    def ask(self, text: str) -> None:
        self.a.do("ask", {"text": text})
        while self.a.thinking:
            time.sleep(0.01)

    def answer(self, **more: Any) -> list[dict[str, Any]]:
        """The product manager answers this. Returns its suggestions."""
        with patch.object(manager, "ask_for_json", return_value={**self.ANSWER, **more}):
            self.a.settings["agent"] = "claude"
            self.ask("What now?")
        return list(self.a.chat[-1]["changes"])

    def test_every_kind_of_suggestion(self) -> None:
        one, two, three = self.issues("bug", "bug", "feature")
        self.answer(
            changes=[
                {"action": "sprint", "issue": one, "sprint": 2, "why": "Later."},
                {"action": "backlog", "issue": two, "sprint": 0, "why": "Not now."},
                {"action": "reject", "issue": three, "sprint": 0, "why": "Unfair."},
                {"action": "reject", "issue": 99, "sprint": 0, "why": "Not there."},
            ]
        )
        self.assertEqual(len(self.a.chat[-1]["changes"]), 3)
        self.a.do("accept", {"message": 1})
        self.assertEqual(self.a.plan["lists"], [[], [one]])
        self.assertEqual(self.a.state(three), "rejected")
        self.assertEqual([c["status"] for c in self.a.chat[1]["changes"]], ["done"] * 3)

    def test_skipped_and_impossible_suggestions(self) -> None:
        (one,) = self.issues("bug")
        put = {"action": "sprint", "issue": one, "sprint": 2, "why": ""}
        self.answer(changes=[put, {**put, "sprint": 0}, {**put, "sprint": 90}])
        self.a.do("skip", {"message": 1, "change": 0})
        self.a.do("accept", {"message": 1})
        self.assertEqual(
            [c["status"] for c in self.a.chat[1]["changes"]],
            ["skipped", "not possible: There is no sprint 0 to plan.",
             "not possible: That sprint is over, or too far ahead."],
        )  # fmt: skip

    def test_it_is_told_what_became_of_its_suggestions(self) -> None:
        (one,) = self.issues("bug")
        rule = {"how": "remove", "old": "Old rule.", "new": "", "why": ""}
        idea = {"title": "Sound", "body": "", "why": "", "theme": ""}
        self.answer(
            changes=[{"action": "sprint", "issue": one, "sprint": 2, "why": ""}], ideas=[idea], rules=[rule]
        )
        self.a.do("skip", {"message": 1})
        with patch.object(manager, "ask_for_json", return_value=self.ANSWER) as asked:
            self.ask("And now?")
        question = asked.call_args[0][2]
        for words in (
            f"(you suggested: #{one} to sprint 2. skipped)",
            "(you suggested: new feature 'Sound'. skipped)",
            "(you suggested: remove rule 'Old rule.'. skipped)",
            "Owners: And now?",
        ):
            self.assertIn(words, question)

    def test_an_answer_that_fails_is_said_in_the_chat(self) -> None:
        with patch.object(manager, "ask_for_json", side_effect=RuntimeError("no more usage")):
            self.a.settings["agent"] = "claude"
            self.ask("What now?")
        self.assertEqual(self.a.chat[-1]["text"], "I couldn't answer: no more usage")
        self.ask("")
        self.assertEqual(len(self.a.chat), 2, "nothing was asked")

    def test_one_thing_at_a_time(self) -> None:
        self.issues("bug")
        self.a.thinking = "answer"
        for action in ("ask", "prioritize", "run"):
            with self.assertRaisesRegex(ValueError, "still thinking"):
                self.a.do(action, {"text": "Hi"})

    def test_practice_answers(self) -> None:
        self.issues("bug", "bug")
        self.ask("Suggest a rule")
        self.assertEqual(self.a.chat[-1]["changes"][0]["new"], "Practice rule: be nice.")
        self.ask("What next?")
        self.assertEqual([c["action"] for c in self.a.chat[-1]["changes"]], ["sprint", "create"])
        self.assertEqual(self.a.plan["priorities"]["1"]["level"], 4)

    def test_practice_objects_to_a_big_sprint(self) -> None:
        _, two = self.issues("bug", "bug")
        self.a.do("settings", {"size": 3})
        with patch.dict("os.environ", PRACTICE_SECONDS="0"):
            self.a.do("run", {})
            while not self.a.review or self.a.review.state == "checking":
                time.sleep(0.01)
        self.assertEqual(self.a.chat[-1]["changes"][0]["issue"], two)
        self.a.do("unrun", {})
        self.assertIsNone(self.a.review)

    def test_a_sprint_that_changes_during_the_check_does_not_start(self) -> None:
        one, _ = self.issues("bug", "bug")

        def meanwhile(*a: Any) -> dict[str, Any]:
            self.a.do("plan", {"issue": one, "to": None})
            return self.ANSWER

        with patch.object(manager, "practice_review", meanwhile):
            self.a.do("run", {})
            while self.a.review:
                time.sleep(0.01)
        self.assertEqual((self.a.plan["phase"], self.a.mode), ("plan", "stopped"))
        self.assertIn("press Play again", self.a.events[-1]["text"])

    def test_what_it_is_told_about_the_plan(self) -> None:
        one, two = self.issues("bug", "feature")
        self.a.do("complexity", {"issue": two, "level": "large"})
        text = manager.situation(self.a)
        self.assertTrue(text.startswith("(The product has no DESIGN.md.)\n# Now\nSprint 1, phase: plan."))
        self.assertIn(
            "Released: nothing yet\nSprint 1: #1, #2 (7 points)\nSprint 2: empty (0 points)\n", text
        )
        self.assertIn(
            f"#{two} | feature | waiting | no priority | large (set by the owners) | a feature number 1: Wanted",
            text,
        )
        self.a.claim(f"issue-{one}", {"issue": one})
        self.assertIn(f"#{one} | bug | working LOCKED | no priority", manager.situation(self.a))
        self.assertEqual(git(self.hub.clone_url, "rev-list", "--count", "main"), "1")


if __name__ == "__main__":
    unittest.main()
