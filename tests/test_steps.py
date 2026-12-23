"""The live line: read from recorded output of both tools."""

from __future__ import annotations

import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from infra import agents
from infra.steps import Step, command_words, reader, remark

RECORDED = Path(__file__).parent / "recorded"
HOME = Path("/product")


def read(agent: str, lines: list[str]) -> list[str]:
    found: list[Step] = []
    line = reader(agent, HOME, found.append)
    for text in lines:
        line(text)
    return [f"{s['kind']}: {s['text']}" for s in found]


class StepsTest(unittest.TestCase):
    def test_claude(self) -> None:
        found = read("claude", (RECORDED / "claude.jsonl").read_text(encoding="utf-8").splitlines())
        self.assertEqual(found[:2], ["says: Reading game.py first.", "does: reading game.py"])
        self.assertIn("does: running ./check", found)
        self.assertIn("does: editing README.md", found)

    def test_codex(self) -> None:
        found = read("codex", (RECORDED / "codex.jsonl").read_text(encoding="utf-8").splitlines())
        self.assertEqual(
            found[:3], ["says: I’ll read game.py.", "does: reading game.py", "says: I’ll run ./check."]
        )
        self.assertEqual(found[-1], "does: editing README.md", "the final answer isn't a step")

    def test_broken_and_unknown_lines_are_ignored(self) -> None:
        bad = ["", "not json", "[]", "3", "null", "{", '{"type": "assistant"}', '{"type": "new"}', '{"item": 3}',
               '{"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Read", "input": {}}]}}']  # fmt: skip
        self.assertEqual(read("claude", bad) + read("codex", bad), [])

    def test_short_words(self) -> None:
        self.assertEqual(remark("## I'll **fix** `game.py`. Then more.\nAnd more."), "I'll fix game.py.")
        self.assertLessEqual(len(remark("word " * 100)), 100)
        self.assertEqual(command_words("cd /product && ./check", HOME), "running ./check")
        self.assertEqual(command_words("sed -n 1,20p /product/ui/page.js", HOME), "reading ui/page.js")
        self.assertEqual(command_words("cat 'broken", HOME), "running cat 'broken")


class OutputTest(unittest.TestCase):
    def test_lines_arrive_while_the_program_runs_and_nothing_is_lost(self) -> None:
        code = "import time\nfor k in range(3): print('line', k, 'é' * 9, flush=True); time.sleep(0.3)\nprint('end', end='')"
        heard: list[tuple[float, str]] = []
        with tempfile.TemporaryDirectory() as temp:
            done = agents.execute([sys.executable, "-c", code], Path(temp), "", 20, threading.Event(),
                                  line=lambda text: heard.append((time.time(), text)))  # fmt: skip
        self.assertEqual([text for _, text in heard], [f"line {k} {'é' * 9}" for k in range(3)])
        self.assertGreater(heard[2][0] - heard[0][0], 0.3)
        self.assertEqual(done[1], "\n".join([*(text for _, text in heard), "end"]))

    def run_fake(self, agent: str, script: str) -> agents.Answer:
        with tempfile.TemporaryDirectory() as temp:
            command = [sys.executable, "-c", script]
            with patch.object(agents, agent, lambda *a: command):
                return agents.run_agent({"agent": agent}, "", Path(temp), threading.Event())

    def test_the_final_answer_of_claude(self) -> None:
        text = (RECORDED / "claude.jsonl").read_text(encoding="utf-8")
        answer = self.run_fake("claude", f"print({text!r})")
        self.assertTrue(answer.ok)
        self.assertNotIn('"type"', answer.text)

    def test_an_agent_that_ends_early_has_failed(self) -> None:
        for agent in ("claude", "codex"):
            text = "\n".join((RECORDED / f"{agent}.jsonl").read_text(encoding="utf-8").splitlines()[:4])
            answer = self.run_fake(
                agent, f"import sys; print({text!r}); print('no connection', file=sys.stderr)"
            )
            self.assertEqual((answer.ok, answer.text), (False, "no connection"))
        error = '{"type": "error", "message": "limit reached"}'
        answer = self.run_fake("codex", f"print({error!r}); raise SystemExit(1)")
        self.assertEqual((answer.ok, answer.text), (False, "limit reached"))


if __name__ == "__main__":
    unittest.main()
