"""The factory with a pretend GitHub and pretend agents: no network, no model."""

from __future__ import annotations

import inspect
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable
from unittest.mock import patch

import pipeline
import release
from factory import old_backlog
from infra import agents, hub, manager, rules, tools, usage
from infra.agents import Answer, Stopped
from infra.factory import Factory
from infra.hub import GitHub, HubError, Note, push_note
from infra.job import Candidate, Issue, Job
from infra.rules import edit_rules
from infra.view import details, live, view
from tests.helpers import FILES, FactoryBase, add_file, git


def with_checks(job: Job) -> None:
    """The step that the lab suggests: check, send it back once, and then merge."""
    job.agent("general-agent")
    for _ in range(2):
        result = job.checks()
        if result.ok:
            return job.merge()
        job.agent("general-agent", "The checks failed. Fix it:\n" + result.output)
    job.ask_people("The checks still fail.")


class FactoryTest(FactoryBase):
    def test_the_live_line_reaches_the_screen_and_the_history_without_the_token(self) -> None:
        self.a.hub.token = "secret-123"
        self.a.place = {"issue": 7, "station": "general-agent"}
        first = self.a.new_steps("general-agent")
        self.a.tell({"at": 1, "kind": "says", "text": "I'll use secret-123."})
        writes = self.a.writes
        self.a.tell({"at": 2, "kind": "does", "text": "running ./check"})
        self.assertEqual(self.a.writes, writes, "GitHub hears of it only with the next sign of life")
        self.assertEqual(live(self.a)["7"], {"says": "I'll use (secret removed).", "does": "running ./check"})
        self.a.log("done", 7, steps=self.a.steps[first:])
        self.assertEqual([s["kind"] for s in self.a.events[-1]["steps"]], ["agent", "says", "does"])
        self.a.hub.token = ""

    def test_a_whole_sprint_from_plan_to_release(self) -> None:
        one, two = self.issues("bug", "feature")
        self.a.do("run", {"anyway": True})
        self.go(self.a)
        self.assertEqual([self.a.state(one), self.a.state(two)], ["merged", "merged"])
        plan = self.a.plan
        self.assertEqual((plan["phase"], plan["candidate"]["name"]), ("decide", "v0.1-rc1"))
        self.assertEqual(len([f for f in self.main_files() if f.startswith("new-")]), 2)
        self.assertIn(f"(#{two})", git(self.hub.clone_url, "log", "-1", "--format=%s", "v0.1-rc1"))
        self.a.do("release", {})
        self.assertEqual((self.a.plan["n"], self.a.plan["phase"], self.a.plan["lists"][0]), (2, "plan", []))
        self.assertEqual(self.a.mode, "stopped")
        self.assertEqual(
            git(self.hub.clone_url, "rev-parse", "v0.1"), git(self.hub.clone_url, "rev-parse", "v0.1-rc1")
        )

    def test_a_problem_before_release_gives_a_new_candidate(self) -> None:
        (one,) = self.issues("feature")
        self.a.do("run", {"anyway": True})
        self.go(self.a)
        self.a.do("problem", {"text": "It is slow", "features": [one], "before_release": True})
        self.assertEqual(self.a.plan["phase"], "build")
        self.go(self.a)
        self.assertEqual(self.a.plan["candidate"]["name"], "v0.1-rc2")
        self.a.do("problem", {"text": "Also ugly", "before_release": False})
        self.assertEqual((self.a.plan["phase"], len(self.a.plan["lists"][1])), ("decide", 1))
        self.assertEqual(view(self.a)["issues"][0]["bugs"], [2])

    def test_at_first_the_agents_change_goes_straight_to_main(self) -> None:
        (one,) = self.issues("bug")

        def breaks(folder: Path, prompt: str) -> Answer:
            (folder / "broken").write_text("x")
            return Answer(True, "done!", 1)

        self.agent = breaks
        self.a.do("run", {"anyway": True})
        self.a.step()
        self.assertEqual((self.a.state(one), self.stations(self.a)), ("merged", ["general-agent"]))
        self.go(self.a)
        self.assertFalse(self.a.plan["candidate"]["ok"], "only the release candidate's tests notice")

    def test_a_merge_is_one_commit_even_if_the_agent_made_several(self) -> None:
        self.issues("bug", "bug")
        before = int(git(self.hub.clone_url, "rev-list", "--count", "main"))

        def commits_twice(folder: Path, prompt: str) -> Answer:
            for _ in range(2):
                add_file(folder, prompt)
                git(str(folder), "add", "-A")
                git(str(folder), "-c", "user.name=x", "-c", "user.email=x@x", "commit", "-qm", "mine")
            return Answer(True, "done", 1)

        self.agent = commits_twice
        self.a.do("run", {"anyway": True})
        self.go(self.a)
        self.assertEqual(int(git(self.hub.clone_url, "rev-list", "--count", "main")), before + 2)
        self.assertEqual(git(self.hub.clone_url, "rev-list", "--count", "--merges", "main"), "0")
        newest = self.a.tree.commits()[0]
        self.assertEqual(
            (newest["branches"], newest["tags"], newest["who"]), (["main"], ["v0.1-rc1"], "factory, laptop A")
        )
        self.assertIn("new-", self.a.tree.show(newest["sha"]))
        with self.assertRaises(ValueError):
            self.a.tree.show("--output=x")

    def test_a_checked_change_is_checked_again_when_main_has_moved(self) -> None:
        (one,) = self.issues("bug")
        self.use_track(self.a, with_checks, ["general-agent", "checks", "merge"])
        tries: list[str] = []

        def other_laptop_breaks_it(folder: Path, prompt: str) -> Answer:
            tries.append(prompt)
            if len(tries) == 1:  # meanwhile, someone merges something that fails the checks
                with tempfile.TemporaryDirectory() as temp:
                    git(temp, "clone", "-q", self.hub.clone_url, ".")
                    (Path(temp) / "broken").write_text("x")
                    git(temp, "add", "-A")
                    git(temp, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "bad")
                    git(temp, "push", "-q", "origin", "HEAD:main")
            else:
                (folder / "broken").unlink()
            return add_file(folder, prompt)

        self.agent = other_laptop_breaks_it
        self.a.do("run", {"anyway": True})
        self.a.step()
        self.assertEqual(self.a.state(one), "merged")
        self.assertIn("It worked alone, but not in its final version", tries[1])
        self.assertEqual(self.stations(self.a)[:4], ["general-agent", "checks", "merge", "checks"])

    def test_failed_checks_go_back_to_the_agent_then_to_people(self) -> None:
        (one,) = self.issues("bug")
        self.use_track(self.a, with_checks, ["general-agent", "checks", "merge"])

        def breaks(folder: Path, prompt: str) -> Answer:
            (folder / "broken").write_text("x")
            return Answer(True, "done!", 1)

        self.agent = breaks
        self.a.do("run", {"anyway": True})
        self.go(self.a)
        self.assertEqual(self.a.state(one), "stuck")
        self.assertIn("The checks failed", self.prompts[1])
        self.assertNotIn("broken", self.main_files())
        self.agent = add_file
        self.a.do("answer", {"issue": one, "text": "Use blue."})
        self.go(self.a)
        self.assertIn("Use blue.", self.prompts[-1])
        self.assertEqual(self.a.state(one), "merged")

    def test_no_change_is_not_a_merge(self) -> None:
        (one,) = self.issues("bug")
        self.agent = lambda folder, prompt: Answer(True, "I could not find this bug", 1)
        self.a.do("run", {"anyway": True})
        self.go(self.a)
        self.assertEqual(self.a.state(one), "stuck")

    def test_two_laptops_take_different_issues_and_the_second_starts_over_on_a_conflict(self) -> None:
        one, two = self.issues("feature", "feature")
        b = self.laptop("B")
        self.a.do("run", {"anyway": True})
        b.refresh()
        b.do("run", {"anyway": True})
        both, tries = threading.Barrier(2, timeout=20), []

        def same_line(folder: Path, prompt: str) -> Answer:
            tries.append(prompt)
            if len(tries) <= 2:
                both.wait()
            text = (folder / "shared.txt").read_text()
            (folder / "shared.txt").write_text(text.replace("one", f"one {len(tries)} {folder.parent.name}"))
            return Answer(True, "changed the line", 1)

        self.agent = same_line
        threads = [threading.Thread(target=self.go, args=(f,)) for f in (self.a, b)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(30)
        self.a.refresh()
        self.assertEqual({self.a.state(one), self.a.state(two)}, {"merged"})
        self.assertEqual(len(tries), 3)
        self.assertIn("another try", tries[2])

    def test_only_one_laptop_gets_an_issue(self) -> None:
        (one,) = self.issues("bug")
        b = self.laptop("B")
        won = [f.claim(f"issue-{one}", {"issue": one}) for f in (self.a, b)]
        self.assertEqual(won, [True, False])
        note = self.hub.shared[f"issue-{one}"]
        self.hub.shared[f"issue-{one}"] = Note(note.data, note.version, time.time() - 1000)
        b.refresh()
        self.assertTrue(b.claim(f"issue-{one}", {"issue": one}), "A went silent, so B may take over")

    def test_both_laptops_can_edit_the_plan(self) -> None:
        one, two = self.issues("bug", "bug")
        b = self.laptop("B")
        self.a.do("plan", {"issue": one, "to": 1})
        b.do("plan", {"issue": two, "to": 3})  # B hasn't seen A's change yet
        self.a.refresh()
        self.assertEqual(self.a.plan["lists"], [[], [one], [], [two]])
        for wrong in (-1, 50):
            with self.assertRaises(ValueError):
                self.a.do("plan", {"issue": one, "to": wrong})

    def test_stop_puts_the_issue_back(self) -> None:
        (one,) = self.issues("bug")

        def stopped(folder: Path, prompt: str) -> Answer:
            self.a.do("stop", {})
            raise Stopped

        self.agent = stopped
        self.a.do("run", {"anyway": True})
        self.a.step()
        self.assertEqual((self.a.state(one), self.a.mode), ("waiting", "stopped"))
        self.assertFalse(self.a.step())

    def test_an_agent_cannot_make_the_factory_run_its_git_hooks(self) -> None:
        (one,) = self.issues("bug")
        trap = self.root / "trap"

        def sly(folder: Path, prompt: str) -> Answer:
            for name in ("pre-commit", "pre-push", "post-checkout"):
                hook = folder / ".git" / "hooks" / name
                hook.parent.mkdir(exist_ok=True)
                hook.write_text(f"#!/bin/sh\ntouch {trap}\n")
                hook.chmod(0o755)
            git(str(folder), "config", "core.fsmonitor", f"touch {trap}")
            return add_file(folder, prompt)

        self.agent = sly
        self.a.do("run", {"anyway": True})
        self.a.step()
        self.assertEqual(self.a.state(one), "merged")
        self.assertFalse(trap.exists())

    def test_the_github_token_is_never_merged_or_posted(self) -> None:
        (one,) = self.issues("bug")
        self.hub.token = "gho_secret"

        def leaks(folder: Path, prompt: str) -> Answer:
            (folder / "oops.txt").write_text("gho_secret")
            return Answer(True, "I found gho_secret", 1)

        self.agent = leaks
        self.a.do("run", {"anyway": True})
        self.go(self.a)
        self.assertEqual(self.a.state(one), "stuck")
        self.assertNotIn("oops.txt", self.main_files())
        self.assertNotIn("gho_secret", "".join(c.text for c in self.hub.comments(one)))

    def test_a_candidate_that_fails_its_tests_is_not_offered(self) -> None:
        self.issues("feature")

        def tests(candidate: Candidate) -> None:
            candidate.run("fine", "true")
            candidate.run("bad", "echo oh no; exit 1")

        real = self.a.load
        with patch.object(
            self.a, "load", lambda n: SimpleNamespace(test_candidate=tests) if n == "release" else real(n)
        ):
            self.a.do("run", {"anyway": True})
            self.go(self.a)
        made = self.a.plan["candidate"]
        self.assertEqual((made["ok"], [r["ok"] for r in made["results"]]), (False, [True, False]))
        with self.assertRaises(ValueError):
            self.a.do("release", {})
        self.a.do("retest", {})
        self.go(self.a)
        self.assertEqual(self.a.plan["candidate"]["name"], "v0.1-rc1")

    def test_a_broken_pipeline_file_is_shown_not_crashed(self) -> None:
        (one,) = self.issues("feature")
        with patch.object(self.a, "load", side_effect=SyntaxError("oops")):
            self.assertIn("oops", view(self.a)["trouble"])
            self.a.do("run", {"anyway": True})
            self.a.step()
        self.assertEqual(self.a.state(one), "stuck")

    def test_reject_needs_a_reason_and_can_be_undone(self) -> None:
        (one,) = self.issues("feature")
        with self.assertRaises(ValueError):
            self.a.do("reject", {"issue": one, "why": " "})
        self.a.do("reject", {"issue": one, "why": "Unfair"})
        self.assertEqual((self.a.state(one), self.a.plan["lists"][0]), ("rejected", []))
        self.a.do("restore", {"issue": one})
        self.assertEqual(self.a.state(one), "waiting")

    def test_the_manager_suggests_and_you_decide(self) -> None:
        self.hub.create("A bug", "", ["bug"])
        self.a.refresh()
        asked: list[str] = []
        real = manager.reply

        def listen(factory: Factory, question: str, schema: dict[str, Any]) -> dict[str, Any]:
            asked.append(question)
            return real(factory, question, schema)

        with patch.object(manager, "reply", listen):
            self.a.do("ask", {"text": "Suggest next sprint", "means": "Suggest what to put in sprint 1."})
            for _ in range(100):
                if not self.a.thinking:
                    break
                time.sleep(0.05)
        self.assertIn("Owners: Suggest what to put in sprint 1.", asked[0])
        self.assertEqual(self.a.chat[0]["text"], "Suggest next sprint")
        self.assertEqual(self.a.plan["lists"][0], [], "nothing changes before you accept")
        self.a.do("accept", {"message": 1})
        self.assertEqual(self.a.plan["lists"][0], [1])
        self.assertEqual(self.a.items[2].title, "A practice idea")


class NeedsYouTest(FactoryBase):
    """A sprint either needs you or it doesn't: a question comes before a release candidate."""

    def one_merged_one_stuck(self) -> tuple[int, int]:
        good, bad = self.issues("feature", "bug")

        def agent(folder: Path, prompt: str) -> Answer:
            if f"#{bad}:" in prompt and "Use blue." not in prompt:
                return Answer(True, "**Already fixed** by the other one.", 57)
            return add_file(folder, prompt)

        self.agent = agent
        self.a.do("run", {"anyway": True})
        self.go(self.a)
        self.assertEqual((self.a.state(good), self.a.state(bad)), ("merged", "stuck"))
        self.assertEqual((self.a.plan["phase"], self.a.plan["candidate"]), ("build", None))
        return good, bad

    def test_a_question_holds_back_the_candidate_on_both_laptops(self) -> None:
        _, bad = self.one_merged_one_stuck()
        b = self.laptop("B")
        b.do("run", {})
        self.assertFalse(b.step(), "nothing to do until people answer")
        self.assertEqual(b.questions[bad], self.a.questions[bad])
        self.assertEqual(b.questions[bad]["answer"], "**Already fixed** by the other one.")
        self.assertTrue(b.questions[bad]["nothing"])

    def test_an_answer_leads_to_a_candidate_with_both(self) -> None:
        good, bad = self.one_merged_one_stuck()
        self.a.do("comment", {"issue": bad, "text": "It still happens to me."})
        self.a.do("answer", {"issue": bad, "text": "Use blue."})
        self.go(self.a)
        self.assertIn("It still happens to me.", self.prompts[-1])
        self.assertEqual(self.a.plan["candidate"]["issues"], [good, bad])

    def test_closing_it_leads_to_a_candidate_without_it(self) -> None:
        good, bad = self.one_merged_one_stuck()
        self.a.do("reject", {"issue": bad, "why": "Already fixed."})
        self.go(self.a)
        self.assertEqual((self.a.state(bad), self.a.plan["candidate"]["issues"]), ("rejected", [good]))
        self.a.do("restore", {"issue": bad})
        self.assertEqual(self.a.state(bad), "waiting")

    def test_taking_it_out_leads_to_a_candidate_without_it_made_by_either_laptop(self) -> None:
        good, bad = self.one_merged_one_stuck()
        b = self.laptop("B")
        self.a.do("plan", {"issue": bad, "to": None})
        b.refresh()
        b.do("run", {})
        self.go(b)
        self.a.refresh()
        self.assertEqual(self.a.plan["candidate"]["issues"], [good])
        self.assertFalse(self.a.step())

    def test_nothing_merged_means_back_to_planning(self) -> None:
        (only,) = self.issues("bug")
        self.agent = lambda folder, prompt: Answer(True, "Nothing to do.", 1)
        self.a.do("run", {"anyway": True})
        self.go(self.a)
        self.a.do("reject", {"issue": only, "why": "Not needed."})
        self.go(self.a)
        self.assertEqual((self.a.plan["phase"], self.a.plan["n"], self.a.mode), ("plan", 1, "stopped"))
        self.assertIsNone(self.a.plan["candidate"])

    def test_an_existing_candidate_waits_for_the_answer(self) -> None:
        good, bad = self.one_merged_one_stuck()
        made = {"name": "v0.1-rc1", "ok": True}
        made |= {"results": [], "issues": [good], "commit": git(self.hub.clone_url, "rev-parse", "main")}
        self.a.change(lambda p: p.update(phase="decide", candidate=made))
        with self.assertRaisesRegex(ValueError, f"First answer #{bad}"):
            self.a.do("release", {})
        self.a.do("reject", {"issue": bad, "why": "Already fixed."})
        self.a.do("release", {})
        self.assertEqual(self.a.plan["phase"], "plan")

    def test_the_conversation_of_an_issue(self) -> None:
        good, bad = self.one_merged_one_stuck()
        self.a.do("comment", {"issue": bad, "text": "Looks fixed to me."})
        said = details(self.a, bad)["comments"]
        self.assertEqual([c["small"] for c in said], [False, True, False])
        self.assertEqual(said[0]["who"], "general agent, laptop A, 57 s")
        self.assertEqual((said[2]["factory"], said[2]["text"]), (False, "Looks fixed to me."))
        self.a.do("comment", {"issue": good, "text": "Nice."})
        with self.assertRaises(ValueError):
            self.a.do("comment", {"issue": good, "text": " "})
        with patch.object(self.hub, "comments", side_effect=HubError(0, "no network")):
            self.assertEqual(details(self.a, bad)["trouble"], "no network")

    def test_two_quick_clicks_give_one_release(self) -> None:
        self.issues("feature")
        self.a.do("run", {"anyway": True})
        self.go(self.a)
        real = self.hub.publish

        def slow(*a: str) -> None:
            time.sleep(0.3)
            real(*a)

        failed: list[str] = []

        def click() -> None:
            try:
                self.a.do("release", {})
            except ValueError as e:
                failed.append(str(e))

        with patch.object(self.hub, "publish", slow):
            both = [threading.Thread(target=click) for _ in range(2)]
            for t in both:
                t.start()
            for t in both:
                t.join()
        self.assertEqual((len(self.hub.published), len(failed), self.a.plan["n"]), (1, 1, 2))

    def test_release_can_be_pressed_again_after_a_crash_in_the_middle(self) -> None:
        self.issues("feature")
        self.a.do("run", {"anyway": True})
        self.go(self.a)
        with patch.object(self.a, "change", side_effect=HubError(0, "no network")):
            with self.assertRaises(HubError):
                self.a.do("release", {})
        with patch.object(self.hub, "publish", side_effect=HubError(422, "Validation Failed already_exists")):
            self.a.do("release", {})
        self.assertEqual((self.a.plan["n"], self.a.doing), (2, ""))

    def test_stop_ends_the_product_managers_thinking(self) -> None:
        self.issues("feature")
        self.a.settings["agent"] = "claude"

        def thinks(
            settings: Any, role: str, question: str, schema: Any, stop: threading.Event
        ) -> dict[str, Any]:
            stop.wait(5)
            return {
                "priorities": [
                    {"issue": 1, "level": 5, "why": "", "complexity": "small", "complexity_why": ""}
                ]
            }

        with patch.object(manager, "ask_for_json", thinks):
            for action in ("prioritize", "run"):
                start = time.time()
                self.a.do(action, {})
                self.a.do("stop", {})
                while self.a.thinking and time.time() - start < 3:
                    time.sleep(0.02)
                self.assertLess(time.time() - start, 1)
        self.settle()
        self.assertEqual((self.a.plan["priorities"], self.a.plan["phase"]), ({}, "plan"))


class ComplexityTest(FactoryBase):
    def test_one_call_rates_both_and_your_choice_is_final(self) -> None:
        one, two = self.issues("bug", "feature")
        self.a.do("complexity", {"issue": one, "level": "large"})
        asked: list[str] = []

        def answer(factory: Factory, question: str, schema: Any) -> dict[str, Any]:
            asked.append(question)
            rate = {"level": 5, "why": "w", "complexity": "small", "complexity_why": "c"}
            return {"priorities": [{"issue": n, **rate} for n in (one, two)]}

        with patch.object(manager, "reply", answer):
            self.a.do("prioritize", {})
            while self.a.thinking:
                time.sleep(0.01)
        self.assertEqual(len(asked), 1)
        plan = self.a.plan
        self.assertEqual([plan["complexity"][str(n)]["level"] for n in (one, two)], ["large", "small"])
        self.assertEqual(plan["priorities"][str(one)]["level"], 5)
        self.assertEqual(view(self.a)["loads"][0], 6)
        with self.assertRaises(ValueError):
            self.a.do("complexity", {"issue": one, "level": "huge"})

    def test_an_issue_with_only_a_priority_still_needs_rating(self) -> None:
        one, two = self.issues("bug", "feature")
        self.a.change(lambda p: p["priorities"].update({str(one): {"level": 2, "why": "", "by": "manager"}}))
        for mark in ("priorities", "complexity"):
            rated = {"level": 2 if mark == "priorities" else "small", "why": "", "by": "manager"}
            self.a.change(lambda p, mark=mark, rated=rated: p[mark].update({str(two): rated}))  # type: ignore[misc]
        asked: list[str] = []

        def answer(factory: Factory, question: str, schema: Any) -> dict[str, Any]:
            asked.append(question)
            return {"priorities": []}

        with patch.object(manager, "reply", answer):
            self.a.do("prioritize", {})
            while self.a.thinking:
                time.sleep(0.01)
        self.assertIn(f"each of these 1 items: #{one}.", asked[0])

    def test_your_priority_is_final(self) -> None:
        low, mid, high = self.issues("bug", "bug", "bug")
        marks = {
            str(low): {"level": 2, "why": "w", "by": "manager"},
            str(mid): {"level": 3, "why": "w", "by": "manager"},
            str(high): {"level": 4, "why": "", "by": "you"},
        }
        self.a.write("plan", {**self.a.plan, "priorities": marks})
        self.assertIn("| 4 high (set by the owners) |", manager.situation(self.a))
        rate = {"level": 1, "why": "w", "complexity": "small", "complexity_why": "c"}
        manager.store(
            self.a, [{"issue": n, **rate} for n in (low, high)] + [{"issue": mid, **rate, "level": 9}]
        )
        kept = self.a.plan["priorities"]
        self.assertEqual([kept[str(n)]["level"] for n in (low, mid, high)], [1, 3, 4], "yours is final")
        for wrong in ("high", 0, 6):
            with self.assertRaises(ValueError):
                self.a.do("priority", {"issue": low, "level": wrong})

    def test_old_labels_are_replaced_when_the_sprint_starts(self) -> None:
        one, two = self.issues("bug", "bug")
        for n in (one, two):
            self.hub.label(n, "priority: high", True)
        self.a.do("plan", {"issue": two, "to": None})
        self.a.do("priority", {"issue": one, "level": 5})
        self.assertIn("priority: high", self.hub.items()[one].labels, "not before that")
        self.a.refresh()
        self.a.do("run", {"anyway": True})
        self.settle()
        marks = {n: [x for x in self.hub.items()[n].labels if x.startswith("priority")] for n in (one, two)}
        self.assertEqual(marks, {one: ["priority: 5 very high"], two: ["priority: high"]})

    def test_labels_on_github(self) -> None:
        (one,) = self.issues("bug")
        self.a.do("complexity", {"issue": one, "level": "large"})
        self.a.do("run", {"anyway": True})
        self.settle()
        self.assertIn("complexity: large", self.hub.items()[one].labels)


class ReviewTest(FactoryBase):
    ANSWER: dict[str, Any] = {"reply": "", "changes": [], "ideas": [], "priorities": [], "rules": []}

    def press_play(self, answer: Any, after: float = 5) -> None:
        self.a.settings["agent"] = "claude"
        with (
            patch.object(manager, "reply", side_effect=answer),
            patch.object(manager, "REVIEW_SECONDS", after),
        ):
            self.a.do("run", {})
            for _ in range(100):
                if not self.a.review or self.a.review.state != "checking":
                    return
                time.sleep(0.05)
        self.fail("the check never ended")

    def test_no_objection_starts_the_sprint(self) -> None:
        self.issues("bug")
        self.press_play(lambda *a: self.ANSWER)
        self.settle()
        self.assertEqual((self.a.plan["phase"], self.a.mode), ("build", "running"))

    def test_an_objection_waits_for_people(self) -> None:
        one, two = self.issues("feature", "feature")
        rules = [{"how": "add", "old": "", "new": f"Rule {k}.", "why": ""} for k in range(5)]
        out = {"action": "backlog", "issue": two, "sprint": 0, "why": "It contradicts the other."}
        self.press_play(
            lambda *a: {**self.ANSWER, "reply": "They clash.", "changes": [out, out], "rules": rules}
        )
        self.assertEqual((self.a.plan["phase"], view(self.a)["review"]), ("plan", "objections"))
        self.assertEqual(len(self.a.chat[-1]["changes"]), 3)
        self.a.do("accept", {"message": 0, "change": 0})
        self.assertEqual(self.a.plan["lists"][0], [one])
        self.a.do("run", {"anyway": True})
        self.assertEqual((self.a.plan["phase"], self.a.review), ("build", None))

    def test_a_failed_check_does_not_block(self) -> None:
        self.issues("bug")
        self.press_play(RuntimeError("no connection"))
        self.settle()
        self.assertEqual(self.a.plan["phase"], "build")
        self.assertIn("no connection", "".join(e["answer"] for e in self.a.events))

    def test_a_slow_check_does_not_block(self) -> None:
        self.issues("bug")
        late = threading.Event()

        def slow(*a: Any) -> dict[str, Any]:
            late.wait(10)
            return {
                **self.ANSWER,
                "reply": "Wait!",
                "changes": [{"action": "backlog", "issue": 1, "sprint": 0, "why": ""}],
            }

        self.press_play(slow, after=0.1)
        late.set()
        self.settle()
        self.assertEqual((self.a.plan["phase"], self.a.chat), ("build", []), "a late answer is ignored")

    def test_going_back_to_the_plan(self) -> None:
        self.issues("bug")
        late = threading.Event()

        def slow(*a: Any) -> dict[str, Any]:
            late.wait(10)
            return self.ANSWER

        with patch.object(manager, "practice_review", slow):
            self.a.do("run", {})
            self.a.do("unrun", {})
            late.set()
            self.settle()
        self.assertEqual((self.a.plan["phase"], self.a.mode), ("plan", "stopped"))

    def test_a_repeated_suggestion_replaces_the_old_one_and_a_started_sprint_ends_them(self) -> None:
        one, two = self.issues("bug", "bug")
        put = {"action": "sprint", "issue": two, "sprint": 1, "why": ""}
        answer = {**self.ANSWER, "changes": [put, {**put, "sprint": 2}, put]}
        with patch.object(manager, "reply", lambda *a: answer):
            for _ in range(2):
                self.a.do("ask", {"text": "Suggest"})
                while self.a.thinking:
                    time.sleep(0.01)
        shown = [[c["status"] for c in m["changes"]] for m in self.a.chat if m["changes"]]
        self.assertEqual(shown, [["see below", "see below"], ["open", "open"]])
        self.a.do("run", {"anyway": True})
        self.a.refresh()
        self.assertEqual([c["status"] for c in self.a.chat[-1]["changes"]], ["too late", "open"])

    def test_a_sprint_that_starts_never_looks_stopped(self) -> None:
        self.issues("bug")
        seen, change = [], self.a.change

        def spy(edit: Callable[[Any], None]) -> None:
            change(edit)
            seen.append((self.a.plan["phase"], self.a.mode))

        with patch.object(self.a, "change", spy):
            self.a.do("run", {"anyway": True})
        self.assertEqual(seen[0], ("build", "running"))

    def test_a_sprint_that_cannot_start_leaves_the_factory_stopped(self) -> None:
        with self.assertRaises(ValueError):
            self.a.do("run", {"anyway": True})
        self.assertEqual(self.a.mode, "stopped")

    def test_continuing_after_a_pause_is_not_checked_again(self) -> None:
        self.issues("bug")
        self.a.do("run", {"anyway": True})
        self.a.do("pause", {})
        self.a.do("run", {})
        self.assertEqual((self.a.review, self.a.mode), (None, "running"))


class RulesTest(FactoryBase):
    TEXT = "# Board\n\n## Rules we decided\n(None yet. Add one.)\n"

    def test_only_the_rules_change(self) -> None:
        one = edit_rules(self.TEXT, "add", "", " - No  teams.\n")
        self.assertEqual(one, "# Board\n\n## Rules we decided\n- No teams.\n")
        two = edit_rules(one + "\n## After\nx\n", "add", "", "Be fair.")
        self.assertEqual(two, "# Board\n\n## Rules we decided\n- No teams.\n- Be fair.\n\n## After\nx\n")
        self.assertIn("- Teams of 2.\n- Be fair.", edit_rules(two, "change", "No teams.", "Teams of 2."))
        self.assertIn("(None yet", edit_rules(one, "remove", "No teams.", ""))
        self.assertIn("# Design\n\n## Rules we decided\n- A.", edit_rules("", "add", "", "A."))
        for how, old, new in (
            ("add", "", "No teams."),
            ("remove", "Gone.", ""),
            ("add", "", " "),
            ("add", "", "x" * 301),
        ):
            with self.assertRaises(ValueError):
                edit_rules(one, how, old, new)

    def main_design(self) -> str:
        return subprocess.run(
            ["git", "show", "main:DESIGN.md"], cwd=self.hub.clone_url, capture_output=True, text=True
        ).stdout

    def suggest(self) -> None:
        rule = {
            "action": "rule",
            "how": "add",
            "old": "",
            "new": "No teams.",
            "why": "",
            "issue": 0,
            "sprint": 0,
        }
        self.a.chat.append({"who": "manager", "text": "", "changes": [{**rule, "status": "open"}]})

    def test_a_rule_is_committed_only_when_accepted_and_in_your_words(self) -> None:
        self.suggest()
        self.assertEqual(self.main_design(), "")
        manager.design(self.a)
        self.a.do("accept", {"message": 0, "change": 0, "text": "Teams of 2."})
        self.assertIn("- Teams of 2.", self.main_design())
        self.assertIn("- Teams of 2.", manager.design(self.a))
        self.assertIn("Decided by the owners", git(self.hub.clone_url, "log", "-1", "--format=%b", "main"))

    def test_design_is_read_from_this_product_even_if_the_factory_had_another(self) -> None:
        git(self.hub.clone_url, "update-ref", "refs/heads/other", "main")
        self.assertIn("no DESIGN.md", manager.design(self.a))
        with tempfile.TemporaryDirectory() as temp:
            git(temp, "init", "-q", "-b", "main")
            (Path(temp) / "DESIGN.md").write_text("another product")
            git(temp, "add", "-A")
            git(temp, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "x")
            self.a.hub.clone_url = temp
            self.assertEqual(manager.design(self.a), "another product")

    def test_a_rule_survives_main_moving(self) -> None:
        self.suggest()
        real = rules.edit_rules
        moved: list[int] = []

        def meanwhile(*a: str) -> str:
            if not moved:
                moved.append(1)
                with tempfile.TemporaryDirectory() as temp:
                    git(temp, "clone", "-q", self.hub.clone_url, ".")
                    (Path(temp) / "DESIGN.md").write_text(self.TEXT + "- Theirs.\n")
                    git(temp, "add", "-A")
                    git(temp, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "theirs")
                    git(temp, "push", "-q", "origin", "HEAD:main")
            return real(*a)

        with patch.object(rules, "edit_rules", meanwhile):
            self.a.do("accept", {"message": 0, "change": 0})
        self.assertEqual(self.a.chat[0]["changes"][0]["status"], "done")
        self.assertIn("- Theirs.\n- No teams.", self.main_design())


class NoteTest(unittest.TestCase):
    """The real way of writing notes, to a git repository on this computer."""

    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        git(temp.name, "init", "-q", "--bare", "server.git")

    def put(self, name: str, data: dict[str, Any], old: str | None) -> str | None:
        return push_note(str(self.root / "server.git"), {}, name, data, old)

    def test_a_change_based_on_an_old_version_is_refused(self) -> None:
        first = self.put("plan", {"n": 1}, None)
        self.assertIsNotNone(first)
        self.assertIsNotNone(self.put("plan", {"n": 2}, first))
        self.assertIsNone(self.put("plan", {"n": 3}, first))
        self.assertIsNone(self.put("plan", {"n": 3}, None))
        self.assertIn(
            '"n": 2', git(str(self.root / "server.git"), "log", "-1", "--format=%B", "refs/factory/plan")
        )

    def test_a_failure_on_this_computer_is_an_error_and_deletes_nothing(self) -> None:
        first = self.put("plan", {"n": 1}, None)
        with patch("infra.hub.json.dumps", return_value="\0"):  # git refuses this commit
            with self.assertRaises(HubError):
                self.put("plan", {"n": 2}, first)
        self.assertEqual(git(str(self.root / "server.git"), "rev-parse", "refs/factory/plan"), first)

    def test_a_push_that_never_ends_is_an_error(self) -> None:
        with patch.object(hub, "PUSH_SECONDS", 0.5):
            with self.assertRaisesRegex(HubError, "Can't write to GitHub"):
                push_note("ssh://x/y", {"GIT_SSH_COMMAND": "sleep 5; :"}, "plan", {"n": 1}, None)

    def test_when_many_claim_at_once_one_wins(self) -> None:
        won: list[str | None] = []
        threads = [
            threading.Thread(target=lambda k=k: won.append(self.put("issue-1", {"k": k}, None)))
            for k in range(6)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(len([w for w in won if w]), 1)


class GitHubListTest(unittest.TestCase):
    def test_an_issue_that_the_list_left_out_is_found(self) -> None:
        def raw(n: int) -> dict[str, Any]:
            url, when = "https://example.com", "2026-12-22T00:00:00Z"
            return {
                "number": n,
                "title": f"t{n}",
                "body": "",
                "labels": [],
                "state": "open",
                "html_url": url,
                "updated_at": when,
            }

        def call(method: str, path: str, body: Any = None, **params: Any) -> Any:
            if path == "/issues":
                return [raw(4), raw(1)]
            if path == "/issues/3":
                raise HubError(410, "deleted")
            return raw(2)

        hub = GitHub("a/b", "")
        with patch.object(hub, "call", call):
            self.assertEqual(sorted(hub.items()), [1, 2, 4])


class PracticeTest(unittest.TestCase):
    def test_the_backlog_is_found_after_setup_removed_it(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            git(temp, "init", "-q", "-b", "main")
            who = ("-c", "user.name=t", "-c", "user.email=t@t")
            file = Path(temp) / "backlog.json"
            file.write_text('[{"title": "one"}]')
            git(temp, "add", "-A")
            git(temp, *who, "commit", "-qm", "with")
            self.assertEqual(old_backlog(Path(temp)), [{"title": "one"}])
            file.unlink()
            git(temp, *who, "commit", "-qam", "without")
            self.assertEqual(old_backlog(Path(temp)), [{"title": "one"}])


class UsageTest(unittest.TestCase):
    CLAUDE = """You are currently using your subscription to power your Claude Code usage

Current session: 97% used · resets 6pm (Asia/Jerusalem)
Current week (all models): 20% used · day 7 of 7 · resets Dec 23, 1am (Asia/Jerusalem)
Current week (Fable): 29% used · resets Dec 23, 1am (Asia/Jerusalem)

Last 24h · 680 requests
  98%  Review sessions"""

    def test_claude(self) -> None:
        session = {"name": "this session", "left": 3, "resets": "6pm"}
        week = {"name": "this week", "left": 80, "resets": "Dec 23, 1am"}
        self.assertEqual(usage.from_claude(self.CLAUDE, ""), [session, week])
        self.assertEqual(usage.from_claude(self.CLAUDE, "fable")[2]["left"], 71)
        for text in ("", "Please log in", "Current week: lots used"):
            self.assertEqual(usage.from_claude(text, ""), [])

    def test_codex_shows_only_the_windows(self) -> None:
        window = {"usedPercent": 12.4, "windowDurationMins": 10080, "resetsAt": 1798000000}
        found = usage.from_codex(
            {"rateLimits": {"primary": window, "secondary": None, "credits": {"balance": "9"}}}
        )
        self.assertEqual([(w["name"], w["left"]) for w in found], [("this week", 88)])
        self.assertEqual(set(found[0]), {"name", "left", "resets"})
        broken: list[Any] = [
            None,
            [],
            {},
            {"rateLimits": None},
            {"rateLimits": {"primary": {"usedPercent": "?"}}},
        ]
        for strange in broken:
            self.assertEqual(usage.from_codex(strange), [])

    def test_a_missing_tool_is_unknown_not_an_error(self) -> None:
        with patch("infra.usage.subprocess.run", side_effect=FileNotFoundError):
            self.assertEqual(usage.read_usage("claude", ""), [])
        with patch("infra.usage.subprocess.Popen", side_effect=FileNotFoundError):
            self.assertEqual(usage.read_usage("codex", ""), [])


class ModelsTest(unittest.TestCase):
    def test_codex_lists_its_own_and_a_strange_answer_leaves_the_default(self) -> None:
        shown = '{"models": [{"slug": "a", "display_name": "A", "visibility": "list"}, {"slug": "b", "visibility": "hide"}]}'
        for text, ids in ((shown, ["", "a"]), ("oops", [""]), ("[]", [""])):
            with patch("infra.agents.subprocess.run", return_value=SimpleNamespace(stdout=text)):
                self.assertEqual([m["id"] for m in agents.models("codex")], ids)


class SandboxTest(unittest.TestCase):
    def test_commands_stay_in_their_folder_and_have_no_network(self) -> None:
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as temp:
            folder, never = Path(temp) / "in", threading.Event()
            folder.mkdir()
            self.assertTrue(agents.run_command("echo x > made && test -s made", folder, never).ok)
            agents.run_command("echo x > ../escaped", folder, never)  # in /tmp it succeeds, on a copy of /tmp
            self.assertFalse((Path(temp) / "escaped").exists())
            net = "python3 -c \"import socket; socket.create_connection(('1.1.1.1', 443), 3)\""
            self.assertFalse(agents.run_command(net, folder, never).ok)

    def test_stop_ends_everything_a_command_started(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            stop = threading.Event()
            threading.Timer(0.5, stop.set).start()
            start = time.time()
            with self.assertRaises(Stopped):
                agents.run_command("sleep 30 & sleep 30", Path(temp), stop)
            self.assertLess(time.time() - start, 5)


class ThemeTest(FactoryBase):
    def themed(self) -> list[int]:
        numbers = [
            self.hub.create(f"T{k}", "", ["bug", *x])
            for k, x in enumerate((["theme: Waiting"], ["theme: Tools"], []))
        ]
        self.a.refresh()
        return numbers

    def test_a_person_changes_the_theme(self) -> None:
        one, two, three = self.themed()
        self.assertEqual(self.a.themes(), ["Waiting", "Tools"])
        self.a.do("theme", {"issue": one, "theme": "Tools"})
        self.a.do("theme", {"issue": two, "theme": ""})
        self.assertEqual([self.hub.items()[n].labels for n in (one, two)], [["bug", "theme: Tools"], ["bug"]])
        self.assertEqual([i["theme"] for i in view(self.a)["issues"]], ["Tools", "", ""])
        with self.assertRaises(ValueError):
            self.a.do("theme", {"issue": three, "theme": "Nonsense"})

    def test_the_manager_sees_themes_and_fills_in_only_missing_ones(self) -> None:
        one, _, three = self.themed()
        text = manager.situation(self.a)
        self.assertIn("Themes: Waiting; Tools", text)
        self.assertIn("| no theme | T2", text)
        rate = {"level": 3, "why": "w", "complexity": "small", "complexity_why": "c", "theme": "Tools"}
        manager.store(self.a, [{"issue": n, **rate} for n in (one, three)])
        self.assertEqual([self.a.items[n].theme for n in (one, three)], ["Waiting", "Tools"])

    def test_new_issues_and_ideas_get_a_theme(self) -> None:
        self.themed()
        self.a.do("create", {"title": "New", "kind": "feature", "theme": "Tools"})
        idea = {"title": "I", "body": "", "why": "w"}
        found = manager.suggestions(
            self.a,
            {
                "changes": [],
                "rules": [],
                "ideas": [{**idea, "theme": "Waiting"}, {**idea, "title": "J", "theme": "Made up"}],
            },
        )
        self.assertEqual([c["theme"] for c in found], ["Waiting", ""])
        self.a.chat.append({"who": "manager", "text": "", "changes": found})
        self.a.do("accept", {"message": 0})
        self.assertEqual(
            {i.title: i.theme for i in self.a.items.values() if len(i.title) < 4},
            {"T0": "Waiting", "T1": "Tools", "T2": "", "New": "Tools", "I": "Waiting", "J": ""},
        )

    def test_without_themes_nothing_changes(self) -> None:
        self.issues("bug")
        self.assertNotIn("heme", manager.situation(self.a).split("# Now")[1])


class LintTest(FactoryBase):
    """The style and types check, inside job.merge()."""

    def setUp(self) -> None:
        super().setUp()
        self.add_to_main("lint", "#!/bin/sh\necho checking\n! grep -rn ugly --include='*.txt' .\n")
        self.one, *_ = self.issues("bug")

    def add_to_main(self, name: str, text: str) -> None:
        with tempfile.TemporaryDirectory() as temp:
            git(temp, "clone", "-q", self.hub.clone_url, "w")
            file = Path(temp) / "w" / name
            file.write_text(text)
            file.chmod(0o755)
            git(str(file.parent), "add", "-A")
            git(str(file.parent), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", name)
            git(str(file.parent), "push", "-q", "origin", "HEAD:main")

    def build(self) -> list[str]:
        self.a.do("run", {"anyway": True})
        self.a.step()
        return [e["text"] for e in self.a.events if e["text"].startswith("style")]

    def comments(self) -> str:
        return "\n".join(c.text for c in self.hub.comments(self.one))

    def test_it_passes_and_merges(self) -> None:
        self.assertEqual(self.build(), ["style and types passed"])
        self.assertEqual((self.a.state(self.one), self.stations(self.a)), ("merged", ["general-agent"]))
        self.assertIn("Style and types: passed.", self.comments())

    def test_the_agent_gets_one_more_try(self) -> None:
        def agent(folder: Path, prompt: str) -> Answer:
            (folder / "mine.txt").write_text("fine\n" if "SENT BACK" in prompt else "ugly\n")
            return Answer(True, "done", 1)

        self.agent = agent
        before = int(git(self.hub.clone_url, "rev-list", "--count", "main"))
        self.assertEqual(self.build(), ["style and types FAILED", "style and types passed"])
        self.assertEqual(self.a.state(self.one), "merged")
        self.assertIn("mine.txt:1:ugly", self.prompts[1])
        self.assertIn("mine.txt:1:ugly", self.comments())
        self.assertEqual(git(self.hub.clone_url, "show", "main:mine.txt"), "fine")
        self.assertEqual(int(git(self.hub.clone_url, "rev-list", "--count", "main")), before + 1)

    def test_then_it_needs_you(self) -> None:
        def agent(folder: Path, prompt: str) -> Answer:
            (folder / "mine.txt").write_text(f"ugly {len(prompt)}\n")
            return Answer(True, "done", 1)

        self.agent = agent
        self.assertEqual(self.build(), ["style and types FAILED"] * 2)
        self.assertEqual((self.a.state(self.one), len(self.prompts)), ("stuck", 2))
        self.assertNotIn("mine.txt", self.main_files())

    def test_a_token_added_in_the_second_try_is_not_merged(self) -> None:
        def agent(folder: Path, prompt: str) -> Answer:
            (folder / "mine.txt").write_text("secret-123\n" if "SENT BACK" in prompt else "ugly\n")
            return Answer(True, "done", 1)

        self.agent, self.hub.token = agent, "secret-123"
        self.build()
        self.assertEqual(self.a.state(self.one), "stuck")
        self.assertNotIn("mine.txt", self.main_files())

    def test_it_checks_the_code_after_the_rebase(self) -> None:
        def agent(folder: Path, prompt: str) -> Answer:
            if "SENT BACK" in prompt:
                (folder / "theirs.txt").write_text("fine\n")
            else:
                self.add_to_main("theirs.txt", "ugly\n")
            return add_file(folder, prompt)

        self.agent = agent
        self.assertEqual(self.build(), ["style and types FAILED", "style and types passed"])
        self.assertEqual(self.a.state(self.one), "merged")

    def test_the_agent_that_built_it_fixes_it_and_the_checks_run_again(self) -> None:
        def track(job: Job) -> None:
            job.agent("general-agent")
            job.checks()
            job.agent("product-manager", can_edit=False)
            job.merge()

        def agent(folder: Path, prompt: str) -> Answer:
            (folder / "mine.txt").write_text("fine\n" if "SENT BACK" in prompt else "ugly\n")
            return Answer(True, "done", 1)

        self.agent = agent
        self.use_track(self.a, track, ["general-agent", "checks"])
        self.build()
        self.assertEqual(
            self.stations(self.a),
            ["general-agent", "checks", "product-manager", "general-agent", "checks"],
        )
        self.assertEqual(self.a.state(self.one), "merged")

    def test_missing_tools_are_not_the_agents_fault(self) -> None:
        self.add_to_main("lint", "#!/bin/sh\nexit 1\n")
        with patch.object(tools, "missing", lambda: "ruff: It isn't installed."):
            self.build()
        self.assertEqual((self.a.state(self.one), len(self.prompts)), ("stuck", 1))
        self.assertIn("python3 factory.py doctor", self.comments())

    def test_a_product_without_it(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            git(temp, "clone", "-q", self.hub.clone_url, "w")
            git(f"{temp}/w", "rm", "-q", "lint")
            git(f"{temp}/w", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "no lint")
            git(f"{temp}/w", "push", "-q", "origin", "HEAD:main")
        self.assertEqual(self.build(), ["style and types: skipped, the product has no ./lint"])
        self.assertEqual(self.a.state(self.one), "merged")


class ToolsTest(unittest.TestCase):
    def test_what_is_wrong_with_a_tool(self) -> None:
        with tempfile.TemporaryDirectory() as temp, patch.object(tools, "TOOLS", Path(temp)):
            self.assertIn("ruff: It isn't installed.", tools.missing())
            (Path(temp) / "bin").mkdir()
            for name, body in (("ruff", "echo ruff 0.0.1"), ("mypy", "echo broken >&2; exit 1")):
                file = Path(temp) / "bin" / name
                file.write_text(f"#!/bin/sh\n{body}\n")
                file.chmod(0o755)
            self.assertIn("ruff: It's another version: ruff 0.0.1", tools.missing())
            self.assertIn("mypy: It doesn't run: broken", tools.missing())

    def test_no_venv_says_what_to_install(self) -> None:
        failed = subprocess.CompletedProcess([], 1, "", "ensurepip is not available")
        with (
            patch.object(tools, "missing", lambda: "x"),
            patch("subprocess.run", return_value=failed),
            patch("builtins.print"),
        ):
            self.assertIn("sudo apt install python3-venv", tools.install())

    def test_commands_find_the_factorys_tools_first(self) -> None:
        self.assertTrue(agents.clean_env()["PATH"].startswith(str(tools.TOOLS / "bin")))


CHANGED = "you changed this file, so the test of the one you started with is skipped"


class StartingFilesTest(FactoryBase):
    """pipeline.py and release.py as you get them."""

    @unittest.skipUnless(
        inspect.getsource(pipeline).count("job.") == 2 + (pipeline.__doc__ or "").count("job.")
        and list(pipeline.TRACKS) == ["all issues"],
        f"pipeline.py: {CHANGED}",
    )
    def test_the_starting_pipeline_merges_without_running_the_tests(self) -> None:
        self.assertEqual(
            {pipeline.choose_track(Issue(1, "", "", k)) for k in ("bug", "feature")}, {"all issues"}
        )
        (one,) = self.issues("bug")

        def breaks(folder: Path, prompt: str) -> Answer:
            (folder / "broken").write_text("x")
            return Answer(True, "done!", 1)

        self.agent = breaks
        with patch.dict(FILES, pipeline=pipeline):
            self.a.do("run", {"anyway": True})
            self.a.step()
        self.assertEqual((self.a.state(one), self.stations(self.a)), ("merged", ["general-agent"]))

    @unittest.skipUnless(
        inspect.getsource(release.test_candidate).count("candidate.") == 1, f"release.py: {CHANGED}"
    )
    def test_the_starting_release_runs_the_products_tests(self) -> None:
        self.issues("bug")
        with patch.dict(FILES, release=release):
            self.a.do("run", {"anyway": True})
            self.go(self.a)
        self.assertEqual(
            [r["name"] for r in self.a.plan["candidate"]["results"]], ["the product's own tests"]
        )


if __name__ == "__main__":
    unittest.main()
