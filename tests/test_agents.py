"""How Claude Code and Codex are started and read, with pretend programs in their place."""

from __future__ import annotations

import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from infra import agents, usage
from infra.steps import Step
from tests.programs import Programs

SETTINGS = {"agent": "claude", "model": "opus", "effort": "high"}


class AgentsTest(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.folder = self.root / "product"
        self.folder.mkdir()
        self.programs = Programs(self, self.root)
        self.never = threading.Event()

    def run_agent(self, agent: str, can_edit: bool = True) -> tuple[agents.Answer, list[Step]]:
        told: list[Step] = []
        settings = {**SETTINGS, "agent": agent}
        answer = agents.run_agent(settings, "Do it.", self.folder, self.never, can_edit, told.append)
        return answer, told

    def test_claude_answers_with_its_last_event_and_tells_its_steps(self) -> None:
        answer, told = self.run_agent("claude")
        self.assertTrue(answer.ok)
        self.assertTrue(answer.output.startswith("I added `<!-- Pixel board"))
        self.assertEqual((told[0]["kind"], told[0]["text"]), ("says", "Reading game.py first."))
        ((args, text),) = self.programs.seen()
        self.assertEqual(text, "Do it.")
        self.assertEqual(args[args.index("--model") + 1], "opus")
        self.assertEqual(args[args.index("--effort") + 1], "high")

    def test_claude_is_kept_in_its_sandbox(self) -> None:
        self.run_agent("claude")
        self.run_agent("claude", can_edit=False)
        (edits, _), (reads, _) = self.programs.seen()
        given = json.loads(edits[edits.index("--settings") + 1])
        self.assertTrue(given["sandbox"]["enabled"] and given["sandbox"]["failIfUnavailable"])
        self.assertFalse(given["sandbox"]["allowUnsandboxedCommands"])
        self.assertEqual(given["sandbox"]["network"]["allowedDomains"], [])
        self.assertIn("Read(~/.ssh/**)", given["permissions"]["deny"])
        self.assertEqual(edits[-2:], ["--permission-mode", "acceptEdits"])
        self.assertEqual(reads[-2:], ["--tools", "Read,Grep,Glob,Bash"])

    def test_codex_answers_in_a_file(self) -> None:
        answer, told = self.run_agent("codex")
        self.assertEqual((answer.ok, answer.text), (True, "I did it."))
        self.assertEqual(told[1]["text"], "reading game.py")

    def test_a_codex_that_may_not_edit_can_still_run_the_checks(self) -> None:
        """Ruff, mypy and tests write caches and temporary files. The job undoes what it changes."""
        self.run_agent("codex")
        self.run_agent("codex", can_edit=False)
        seen = self.programs.seen()
        sandboxes = [args[args.index("--sandbox") + 1] for args, _ in seen]
        self.assertEqual(sandboxes, ["workspace-write", "workspace-write"])
        self.assertEqual([agents.ONLY_READ in text for _, text in seen], [False, True])

    def test_an_answer_has_no_links_to_files_on_this_computer(self) -> None:
        self.assertEqual(
            agents.no_local_links(
                "In [a.py](/home/me/a.py), [web/b.js](/x/web/b.js:93) and [it](https://x.org/a)"
            ),
            "In a.py, web/b.js:93 and [it](https://x.org/a)",
        )

    def test_an_agent_that_ends_early_says_why(self) -> None:
        with patch.dict(os.environ, BROKEN="no more usage"):
            for agent, words in (("claude", "claude: no more usage"), ("codex", "no more usage")):
                answer, _ = self.run_agent(agent)
                self.assertEqual((answer.ok, answer.text), (False, words))

    def test_a_program_that_takes_too_long_is_ended(self) -> None:
        answer = agents.run_command("echo begun; sleep 30", self.folder, self.never, limit=0.5)
        self.assertEqual((answer.ok, answer.text), (False, "begun\n\nStopped after 0 seconds."))

    def test_the_product_manager_gets_an_answer_in_a_shape(self) -> None:
        for agent in ("claude", "codex"):
            settings = {**SETTINGS, "agent": agent}
            found = agents.ask_for_json(settings, "You plan.", "What now?", {"type": "object"}, self.never)
            self.assertEqual(found, {"reply": "hello"})
            with patch.dict(os.environ, BROKEN="no more usage"):
                with self.assertRaisesRegex(RuntimeError, "no more usage"):
                    agents.ask_for_json(settings, "You plan.", "What now?", {}, self.never)

    def test_the_agents_do_not_see_the_factorys_token(self) -> None:
        with patch.dict(os.environ, GH_TOKEN="x", GITHUB_TOKEN="x", CLAUDE_CODE_ENTRYPOINT="x", KEPT="x"):
            env = agents.clean_env()
        self.assertEqual(env["KEPT"], "x")
        self.assertFalse({"GH_TOKEN", "GITHUB_TOKEN", "CLAUDE_CODE_ENTRYPOINT"} & set(env))

    def test_the_models_to_choose_from(self) -> None:
        self.assertEqual([m["id"] for m in agents.models("claude")], ["", "haiku", "opus", "fable"])

    def test_practice_needs_no_program(self) -> None:
        with patch.dict(os.environ, PRACTICE_SECONDS="0"):
            answer, told = self.run_agent("practice")
            self.assertEqual((answer.ok, len(told)), (True, 4))
            self.assertEqual(len(list(self.folder.glob("practice-*.txt"))), 1)
            self.run_agent("practice", can_edit=False)
            self.assertEqual(len(list(self.folder.glob("practice-*.txt"))), 1)

    def test_how_much_of_the_plan_is_left(self) -> None:
        self.assertEqual(
            usage.read_usage("claude", ""), [{"name": "this session", "left": 60, "resets": "6pm"}]
        )
        self.assertEqual(usage.read_usage("codex", ""), [{"name": "these 5 hours", "left": 75, "resets": ""}])


if __name__ == "__main__":
    unittest.main()
