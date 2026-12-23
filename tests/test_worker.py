"""What can go wrong while an issue is built, or a release candidate is tested."""

from __future__ import annotations

import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Callable
from unittest.mock import patch

from infra import factory as engine
from infra import job
from infra.agents import Answer, Stopped
from infra.hub import NEEDS_YOU, HubError, Note
from infra.job import Candidate, Job, StartOver
from infra.view import details, view
from tests.helpers import FactoryBase, add_file, git, real_load


class WorkerTest(FactoryBase):
    def play(self) -> None:
        self.a.do("run", {"anyway": True})

    def use_release(self, tests: Callable[[Candidate], None]) -> None:
        real = self.a.load
        release = SimpleNamespace(test_candidate=tests)
        patcher = patch.object(self.a, "load", lambda n: release if n == "release" else real(n))
        patcher.start()
        self.addCleanup(patcher.stop)

    def results(self) -> list[tuple[str, bool]]:
        return [(r["name"], r["ok"]) for r in self.a.plan["candidate"]["results"]]

    def question(self, number: int) -> str:
        return str(self.a.questions[number]["text"])

    def test_pause_waits_before_the_next_step(self) -> None:
        self.issues("bug")

        def paused_meanwhile(folder: Path, prompt: str) -> Answer:
            self.a.do("pause", {})
            return add_file(folder, prompt)

        self.agent = paused_meanwhile
        self.play()
        working = threading.Thread(target=self.a.step)
        working.start()
        while not self.a.held:
            time.sleep(0.01)
        self.assertIsNone(view(self.a)["finishing"], "it holds now")
        self.assertEqual((self.a.state(1), view(self.a)["live"]["1"]["says"]), ("working", ""))
        self.a.do("run", {})
        working.join(10)
        self.assertEqual((self.a.state(1), self.a.held), ("merged", False))

    def test_an_agent_that_fails_needs_people(self) -> None:
        (one,) = self.issues("bug")
        self.agent = lambda folder, prompt: Answer(False, "no more usage", 1)
        self.play()
        self.a.step()
        self.assertEqual(self.question(one), "The agent `general-agent` failed: no more usage")

    def test_a_track_that_never_merges_needs_people(self) -> None:
        (one,) = self.issues("bug")
        self.use_track(self.a, lambda job: None, [])
        self.play()
        self.a.step()
        self.assertIn("The track ended without a merge", self.question(one))

    def test_what_an_agent_that_may_not_edit_changes_is_undone(self) -> None:
        self.issues("feature")
        seen: list[dict[str, str]] = []

        def files(folder: Path) -> dict[str, str]:
            found = [f for f in folder.rglob("*") if f.is_file() and ".git" not in f.parts]
            return {str(f.relative_to(folder)): f.read_text() for f in found}

        def agent(folder: Path, prompt: str) -> Answer:
            if "Look at it" in prompt:
                (folder / "shared.txt").write_text("mine\n")
                (folder / "check").unlink()
                (folder / "new.txt").unlink()
                (folder / "new.txt").mkdir()
                (folder / "new.txt" / "deep.txt").write_text("a folder now\n")
                (folder / ".gitignore").write_text("*\n")
                (folder / "notes").mkdir()
                (folder / "notes" / "review.txt").write_text("hidden by .gitignore\n")
                (folder / "saved.log").write_text("changed\n")
            elif "Only read" not in prompt:
                (folder / "shared.txt").write_text("built\n")
                (folder / "new.txt").write_text("built\n")
                (folder / ".gitignore").write_text("*.log\n")
                (folder / "saved.log").write_text("ignored\n")
            return Answer(True, "done", 1)

        def track(job: Job) -> None:
            job.agent("general-agent")
            for task in ("Look at it", "Only read"):
                seen.append(files(job.folder))
                job.agent("general-agent", task, can_edit=False)
            seen.append(files(job.folder))
            self.assertTrue((job.folder / ".git").exists(), "agents look at the change with git")
            job.merge()

        self.agent = agent
        self.use_track(self.a, track, ["general-agent"])
        self.play()
        self.a.step()
        self.assertEqual((seen[1], seen[2]), (seen[0], seen[0]))
        self.assertEqual(self.main_files(), [".gitignore", "check", "new.txt", "shared.txt"])
        undone = [e["answer"] for e in self.a.events if "was undone" in e["text"]]
        self.assertEqual(len(undone), 1, "only the agent that changed something")
        for name in (".gitignore", "check", "new.txt", "shared.txt"):
            self.assertIn(name, undone[0].splitlines())

    def test_a_merged_issue_is_not_built_again_if_github_did_not_close_it(self) -> None:
        (one,) = self.issues("bug")
        self.play()
        with (
            patch.object(self.hub, "close", side_effect=HubError(502, "bad gateway")),
            patch.object(engine, "AGAIN", 0),
        ):
            self.a.step()
            self.a.step()
        self.assertEqual((self.a.state(one), len(self.prompts)), ("waiting", 1))
        self.assertEqual([c.text for c in self.hub.comments(one) if NEEDS_YOU in c.text], [])
        self.a.step()
        self.assertEqual((self.a.state(one), len(self.prompts)), ("merged", 1))
        commit = git(self.hub.clone_url, "rev-parse", "main")
        self.assertEqual(details(self.a, one)["commit"], commit)
        self.hub.reopen(one)  # a person wants it done again
        self.a.refresh()
        self.a.step()
        self.assertEqual((self.a.state(one), len(self.prompts)), ("merged", 2))

    def test_a_merged_issue_whose_comment_failed_needs_nobody(self) -> None:
        (one,) = self.issues("bug")
        real = self.hub.comment

        def broken(number: int, text: str) -> None:
            if "Merged in" in text:
                raise HubError(502, "bad gateway")
            real(number, text)

        self.play()
        with patch.object(self.hub, "comment", broken):
            self.a.step()
        self.assertEqual((self.a.state(one), self.hub.items()[one].labels), ("merged", ["bug"]))
        self.assertIn("merged, but its comment could not be written", [e["text"] for e in self.a.events])

    def test_a_claim_that_cannot_be_given_up_ends_by_itself(self) -> None:
        (one,) = self.issues("bug")
        self.play()
        with patch.object(self.hub, "drop_note", side_effect=HubError(0, "no network")):
            with self.assertRaises(HubError):
                self.a.step()
        before = self.a.notes[f"issue-{one}"].version
        self.a.sign_of_life()
        self.assertEqual(self.a.notes[f"issue-{one}"].version, before)

    def test_after_three_new_starts_it_needs_people(self) -> None:
        (one,) = self.issues("bug")

        def never_fits(job: Job) -> None:
            job.agent("general-agent")
            raise StartOver("They changed the same line.")

        self.use_track(self.a, never_fits, ["general-agent"])
        self.play()
        self.a.step()
        self.assertEqual(len(self.prompts), 3)
        self.assertIn("# This is another try, from the newest version\nThey changed", self.prompts[1])
        self.assertIn("It started over 3 times", self.question(one))

    def test_an_issue_that_the_other_laptop_just_finished_is_left_alone(self) -> None:
        (one,) = self.issues("bug")
        self.play()
        self.hub.close(one)
        self.a.items = {one: job.Issue(one, "", "", "bug")}  # type: ignore[dict-item]
        with patch.object(self.a, "state", lambda n: "waiting"):
            self.assertTrue(self.a.step())
        self.assertEqual((self.prompts, self.a.notes.keys() & {f"issue-{one}"}), ([], set()))

    def test_a_laptop_that_slept_lets_go_of_its_issue(self) -> None:
        (one,) = self.issues("bug")

        def sleeps(folder: Path, prompt: str) -> Answer:
            self.hub.shared["issue-1"] = Note({"issue": one, "laptop": "B"}, "b", time.time())
            self.a.refresh()
            self.a.sign_of_life()
            return add_file(folder, prompt)

        self.agent = sleeps
        self.play()
        self.a.step()
        self.assertTrue(self.hub.items()[one].open)
        self.assertEqual(self.hub.notes()["issue-1"].data["laptop"], "B")
        self.assertIn("the other laptop has taken over", [e["text"] for e in self.a.events])

    def test_a_task_for_the_agent_and_a_station_for_the_merge(self) -> None:
        (one,) = self.issues("feature")

        def track(job: Job) -> None:
            job.agent("general-agent", "Keep it small.")
            job.merge()

        self.use_track(self.a, track, ["general-agent", "merge"])
        self.play()
        self.a.step()
        self.assertTrue(self.prompts[0].endswith("# What to do now\nKeep it small."))
        self.assertIn(f"# The issue\n#{one}: a feature number 0 (feature)\n\nWanted by 7", self.prompts[0])
        self.assertEqual(self.stations(self.a), ["general-agent", "merge"])

    def test_an_agent_that_tries_a_candidate(self) -> None:
        self.issues("bug")
        answers: list[str] = []

        def tests(candidate: Candidate) -> None:
            answers.append(candidate.agent("product-manager", "Try to paint."))
            candidate.record("user stories", True, answers[0])

        self.use_release(tests)
        self.play()
        self.a.step()
        self.agent = lambda folder, prompt: (add_file(folder, prompt), Answer(True, "It works.", 3))[1]
        self.a.step()
        self.assertEqual((answers, self.results()), (["It works."], [("user stories", True)]))
        self.assertIn("release candidate v0.1-rc1. Don't change it.", self.prompts[-1])
        self.assertIn("# What changed in it\n- #1 a bug number 0 (bug)\n\nTry to paint.", self.prompts[-1])

    def test_what_an_agent_leaves_in_a_candidate_does_not_count(self) -> None:
        self.issues("bug")

        def tests(candidate: Candidate) -> None:
            candidate.agent("product-manager")
            candidate.run("the product's own tests", "./check")

        def breaks(folder: Path, prompt: str) -> Answer:
            (folder / "broken").write_text("x")
            (folder / "shared.txt").write_text("changed")
            return Answer(True, "I tried it.", 1)

        self.use_release(tests)
        self.play()
        self.a.step()
        self.agent = breaks
        self.a.step()
        self.assertEqual(self.results(), [("the product's own tests", True)])

    def test_the_results_have_no_token(self) -> None:
        self.issues("bug")
        self.hub.token = "secret-123"
        self.use_release(lambda candidate: self.assertTrue(candidate.run("leaks", "echo secret-123")))
        self.play()
        self.go(self.a)
        self.assertEqual(self.a.plan["candidate"]["results"][0]["details"], "(secret removed)")

    def test_a_release_file_that_breaks_fails_the_candidate(self) -> None:
        self.issues("bug")

        def tests(candidate: Candidate) -> None:
            candidate.agent("product-manager")

        self.use_release(tests)
        self.play()
        self.a.step()
        self.agent = lambda folder, prompt: Answer(False, "no more usage", 1)
        self.a.step()
        self.assertEqual(self.results(), [("release.py", False)])
        self.assertIn("no more usage", self.a.plan["candidate"]["results"][0]["details"])

    def test_a_release_file_that_tests_nothing_says_so(self) -> None:
        self.issues("bug")
        self.use_release(lambda candidate: None)
        self.play()
        self.go(self.a)
        self.assertEqual(self.results(), [("release.py tests nothing", True)])

    def test_stop_while_a_candidate_is_tested(self) -> None:
        self.issues("bug")

        def tests(candidate: Candidate) -> None:
            raise Stopped

        self.use_release(tests)
        self.play()
        self.a.step()
        self.a.step()
        self.assertEqual((self.a.plan["phase"], self.a.plan["candidate"]), ("build", None))

    def test_a_name_that_a_broken_run_used_is_skipped(self) -> None:
        self.issues("bug")
        real, tried = self.hub.tag, []

        def tag(name: str, commit: str) -> None:
            tried.append(name)
            if len(tried) == 1:
                raise HubError(422, "GitHub: Reference already exists")
            real(name, commit)

        self.play()
        with patch.object(self.hub, "tag", tag):
            self.go(self.a)
        self.assertEqual(tried, ["v0.1-rc1", "v0.1-rc2"])
        self.assertEqual((self.a.plan["candidate"]["name"], self.a.plan["rc"]), ("v0.1-rc2", 2))

    def test_a_file_in_another_encoding(self) -> None:
        (one,) = self.issues("bug")
        self.hub.token = "secret-123"

        def writes(folder: Path, prompt: str) -> Answer:
            (folder / "old.txt").write_bytes("café\n".encode("latin-1"))
            return Answer(True, "done", 1)

        self.agent = writes
        self.play()
        self.a.step()
        self.assertEqual(self.a.state(one), "merged")

    def test_a_tag_that_github_refuses(self) -> None:
        self.issues("bug")
        tried: list[str] = []

        def tag(name: str, commit: str) -> None:
            tried.append(name)
            raise HubError(422 if len(tried) < 9 else 0, "GitHub: Object does not exist")

        self.play()
        with patch.object(self.hub, "tag", tag), self.assertRaises(HubError):
            self.go(self.a)
        self.assertEqual(len(tried), 1)

    def test_a_main_that_never_stands_still(self) -> None:
        (one,) = self.issues("bug")
        real = job.Copy.git
        pushed: list[int] = []

        def git(copy: job.Copy, *args: str) -> str:
            if args[0] == "push":
                pushed.append(1)
                raise RuntimeError("git push: ! [rejected] HEAD -> main (fetch first)")
            return real(copy, *args)

        self.play()
        with patch.object(job.Copy, "git", git):
            self.a.step()
        self.assertEqual(len(pushed), 18, "6 times for each of the 3 starts")
        self.assertIn("Main kept moving.", self.question(one))

    def test_a_push_that_fails_for_another_reason_needs_people(self) -> None:
        (one,) = self.issues("bug")
        real = job.Copy.git

        def git(copy: job.Copy, *args: str) -> str:
            if args[0] == "push":
                raise RuntimeError("git push: no space left")
            return real(copy, *args)

        self.play()
        with patch.object(job.Copy, "git", git):
            self.a.step()
        self.assertIn("The factory itself failed: RuntimeError: git push: no space left", self.question(one))

    def test_your_own_files_may_have_a_dataclass(self) -> None:
        (self.root / "release.py").write_text(
            "from __future__ import annotations\nfrom dataclasses import dataclass\n\n"
            "@dataclass\nclass Story:\n    text: str\n"
        )
        with patch("infra.factory.HERE", self.root):
            self.assertEqual(real_load(self.a, "release").Story("Paint.").text, "Paint.")

    def test_your_own_files_are_read_again_each_time(self) -> None:
        with patch("infra.factory.HERE", self.root):
            for k in (1, 2):
                (self.root / "pipeline.py").write_text(f"NUMBER = {k}\n")
                self.assertEqual(real_load(self.a, "pipeline").NUMBER, k)


if __name__ == "__main__":
    unittest.main()
