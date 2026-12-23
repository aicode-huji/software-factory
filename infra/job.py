"""One issue on its way through the factory (Job), and one release candidate (Candidate)."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn

from infra import tools
from infra.agents import Answer, run_agent, run_command

if TYPE_CHECKING:
    from infra.factory import Factory

HERE = Path(__file__).resolve().parent.parent
NOTHING = "Nothing was changed."
SAY = "Before each main step, say in one short line what you are doing and why."


class AskPeople(Exception):
    """The job can't go on until a person decides."""


class StartOver(Exception):
    """Main moved, and this change no longer fits. The job starts again from the newest main."""


def role(name: str) -> str:
    return (HERE / "prompts" / f"{name}.md").read_text(encoding="utf-8").strip()


@dataclass
class Issue:
    number: int
    title: str
    body: str
    kind: str


class Copy:
    """A fresh copy of the product, on its own branch.

    The factory keeps its git data outside the folder. An agent can do what it likes in the folder, even to
    its .git: the factory never runs git with it.
    """

    def __init__(self, factory: Factory, branch: str, at: str = "origin/main") -> None:
        self.factory = factory
        root = Path(tempfile.mkdtemp(prefix=f"{branch}-", dir=factory.runs))
        self.folder, self.data = root / "product", root / "factory-git"
        self.run_git(["clone", "-q", "--no-checkout", factory.hub.clone_url, str(self.folder)], root, {})
        self.run_git(["checkout", "-q", "-B", branch, at], self.folder, {})
        shutil.copytree(self.folder / ".git", self.data)  # from here on, only this one counts
        self.git("config", "user.name", f"factory, laptop {factory.laptop}")
        self.git("config", "user.email", "factory@users.noreply.github.com")
        self.base = self.git("rev-parse", "HEAD")

    def run_git(self, args: list[str], cwd: Path, extra: dict[str, str]) -> subprocess.CompletedProcess[str]:
        env = {**os.environ, **self.factory.hub.git_env(), "GIT_TERMINAL_PROMPT": "0", **extra}
        result = subprocess.run(
            ["git", *args], cwd=cwd, env=env, capture_output=True, encoding="utf-8", errors="replace"
        )
        if result.returncode:
            raise RuntimeError(f"git {args[0]}: {(result.stderr or result.stdout).strip()[-600:]}")
        return result

    def git(self, *args: str, index: str = "index") -> str:
        where = {"GIT_DIR": str(self.data), "GIT_WORK_TREE": str(self.folder)}
        where["GIT_INDEX_FILE"] = str(self.data / index)
        return self.run_git(list(args), self.folder, where).stdout.strip()

    def remember(self) -> None:
        """Keep all the files as they are now, also those that git ignores, for put_back()."""
        self.git("add", "-A", "-f", index="before")

    def put_back(self) -> list[str]:
        """Undo every change since remember(). Returns what had changed, without the files that git ignores."""
        changed = self.git("ls-files", "-z", "-m", "-d", "-o", "--exclude-standard", index="before")
        self.git("checkout-index", "-q", "-f", "-a", index="before")
        self.git("clean", "-q", "-ffdx", index="before")
        ignored = self.git("ls-files", "-z", "-c", "-i", "--exclude-standard", index="before")
        return sorted({*changed.split("\0")} - {*ignored.split("\0"), ""})

    def push(self) -> bool:
        """Push this commit to main. False: main has moved meanwhile."""
        try:
            self.git("push", "-q", "origin", "HEAD:main")
        except RuntimeError as e:
            if "rejected" in str(e) or "fetch first" in str(e):
                return False
            raise
        return True


@dataclass
class Job:
    factory: Factory
    issue: Issue
    said: list[str]  # what people wrote on the issue
    copy: Copy
    track: str
    stations: list[str]  # the ones that pipeline.py wants drawn
    note: str = ""  # why it started over, if it did
    checked: bool = False
    merged: bool = False  # its change is on main
    builder: str = ""  # the last agent that could change the code
    linted: str = "not checked"  # style and types, for the comment on the issue
    answers: list[tuple[str, str]] = field(default_factory=list)

    @property
    def folder(self) -> Path:
        return self.copy.folder

    def agent(self, name: str, task: str = "", can_edit: bool = True) -> str:
        """Run prompts/<name>.md on this issue. can_edit=False: whatever it changes is undone."""
        self.factory.move(self, name)
        prompt = self.prompt(name, task)
        start = self.factory.new_steps(name)
        if not can_edit:  # it has no tools for editing files, but it can run commands
            self.copy.remember()
        answer = run_agent(
            self.factory.settings, prompt, self.folder, self.factory.stop, can_edit, self.factory.tell
        )
        done = "finished" if answer.ok else "FAILED"
        self.factory.log(f"{name} {done}", self.issue.number, answer, prompt, self.factory.steps[start:])
        if not can_edit and (undone := self.copy.put_back()):
            text = f"{name} may not change files: what it changed was undone"
            self.factory.log(text, self.issue.number, Answer(True, "\n".join(undone)))
        self.factory.say(self.issue.number, f"**{name}** ({answer.seconds:.0f} s)\n\n{answer.text}")
        if not answer.ok:
            self.ask_people(f"The agent `{name}` failed: {answer.text[-600:]}")
        self.answers.append((name, answer.text))
        if can_edit:
            self.builder = name
        return answer.text

    def prompt(self, name: str, task: str) -> str:
        issue = self.issue
        parts = [
            role(name),
            "You are in a copy of the product, on your own branch. Work only in this folder. Don't commit or push: "
            "the factory does that. Nobody can answer questions while you work. "
            + SAY
            + " End with a short summary.",
            f"# The issue\n#{issue.number}: {issue.title} ({issue.kind})\n\n{issue.body}",
        ]
        if self.said:
            parts.append("# What the owners wrote on it\n" + "\n\n".join(self.said))
        if self.answers:
            parts.append(
                "# What was done before you\n" + "\n\n".join(f"## {n}\n{t}" for n, t in self.answers)
            )
        if self.note:
            parts.append("# This is another try, from the newest version\n" + self.note)
        if task:
            parts.append("# What to do now\n" + task)
        return "\n\n".join(parts)

    def checks(self) -> Answer:
        """The product's own ./check."""
        self.factory.move(self, "checks")
        self.checked = True
        answer = run_command("./check", self.folder, self.factory.stop)
        self.factory.log(f"checks {'passed' if answer.ok else 'FAILED'}", self.issue.number, answer)
        return answer

    def lint(self) -> Answer | None:
        """The product's ./lint: style and types, not whether it works. None if the product has none."""
        self.factory.gate()
        if not (self.folder / "lint").exists():
            self.linted = "not checked, because the product has no ./lint"
            self.factory.log("style and types: skipped, the product has no ./lint", self.issue.number)
            return None
        answer = run_command("./lint", self.folder, self.factory.stop)
        if not answer.ok and (why := tools.missing()):
            self.ask_people(f"The style and types couldn't be checked. {tools.AGAIN}\n\n{why}")
        self.linted = "passed" if answer.ok else "FAILED"
        self.factory.log(f"style and types {self.linted}", self.issue.number, answer)
        return answer

    def commit(self, *how: str) -> None:
        """Put everything the agents changed in this job's one commit."""
        copy = self.copy
        copy.git("add", "-A")
        if not copy.git("diff", "--cached", "--name-only", copy.base):
            self.ask_people(f"{NOTHING} Is this really needed?")
        if self.factory.hub.token and self.factory.hub.token in copy.git("diff", "--cached", copy.base):
            self.ask_people("The change contains your GitHub token, so it was not merged.")
        if copy.git("status", "--porcelain"):
            copy.git("commit", "-q", *how)

    def merge(self) -> None:
        """Squash the change into one commit, rebase it onto the newest main, check it with ./lint, and push it.

        If ./lint fails, the agent that made the change gets one more try. If main has moved, and the track ran
        the checks before, they run again on the combined result. Without job.checks(), no test runs here.
        """
        self.show_merge()
        self.commit("-m", f"{self.issue.title} (#{self.issue.number})")
        linted, sent_back, changed = "", False, False  # linted: the commit that passed ./lint
        for _ in range(6):
            if self.rebase() or changed:
                self.check_again()
            changed = False
            if linted != self.copy.git("rev-parse", "HEAD"):
                lint = self.lint()
                if lint and not lint.ok:
                    self.send_back(lint, last=sent_back)
                    sent_back = changed = True
                    continue
                linted = self.copy.git("rev-parse", "HEAD")
            if self.copy.push():
                return self.factory.merged(self, linted)
        raise StartOver("Main kept moving.")

    def rebase(self) -> bool:
        """Put the change on top of the newest main. False: main hasn't moved."""
        copy = self.copy
        copy.git("fetch", "-q", "origin", "main")
        newest = copy.git("rev-parse", "origin/main")
        if newest == copy.base:
            return False
        try:
            copy.git("rebase", "-q", "origin/main")
        except RuntimeError as e:
            raise StartOver(
                f"Someone else changed the same lines, and git could not combine them: {e}"
            ) from e
        copy.base = newest
        return True

    def check_again(self) -> None:
        """The code isn't what the track has checked any more. If it did check, do it again."""
        if not self.checked:
            return
        again = self.checks()
        self.show_merge()
        if not again.ok:
            raise StartOver(
                f"It worked alone, but not in its final version, with the newest main:\n{again.text}"
            )

    def send_back(self, lint: Answer, last: bool) -> None:
        """./lint failed: the agent that made the change fixes it, unless that was its last try."""
        self.factory.say(self.issue.number, f"**The style and types check failed.**\n\n```\n{lint.text}\n```")
        if last or not self.builder:
            self.ask_people(f"The style and types check (./lint) still fails:\n\n{lint.text}")
        self.agent(self.builder, f"SENT BACK: ./lint failed. Fix only this:\n{lint.text}")
        self.commit("--amend", "--no-edit")
        self.show_merge()

    def show_merge(self) -> None:
        """Merging has a place on the floor only if pipeline.py gives it one."""
        if "merge" in self.stations:
            self.factory.move(self, "merge")
        else:
            self.factory.gate()

    def ask_people(self, question: str) -> NoReturn:
        raise AskPeople(question)


@dataclass
class Candidate:
    factory: Factory
    name: str
    issues: list[Issue]
    copy: Copy
    results: list[dict[str, Any]] = field(default_factory=list)

    @property
    def folder(self) -> Path:
        return self.copy.folder

    def record(self, name: str, ok: bool, details: str = "") -> bool:
        details = self.factory.clean(details)
        self.results.append({"name": name, "ok": ok, "details": details[-3000:]})
        self.factory.log(f"{self.name}: {name} {'passed' if ok else 'FAILED'}", None, Answer(ok, details))
        return ok

    def run(self, name: str, command: str) -> bool:
        self.factory.gate()
        answer = run_command(command, self.folder, self.factory.stop)
        return self.record(name, answer.ok, answer.text)

    def agent(self, name: str, task: str = "") -> str:
        """Run prompts/<name>.md on the whole candidate. You decide what its answer means: see record."""
        self.factory.gate()
        changes = "\n".join(f"- #{i.number} {i.title} ({i.kind})" for i in self.issues)
        prompt = (
            f"{role(name)}\n\nYou are in a copy of the product: release candidate {self.name}. Don't change it. "
            f"Nobody can answer questions while you work. {SAY}\n\n# What changed in it\n{changes}\n\n{task}"
        )
        start = self.factory.new_steps(name)
        answer = run_agent(
            self.factory.settings, prompt, self.folder, self.factory.stop, tell=self.factory.tell
        )
        self.factory.log(f"{self.name}: {name} finished", None, answer, prompt, self.factory.steps[start:])
        self.copy.git("checkout", "-q", "-f", "HEAD")  # whatever it changed doesn't count
        self.copy.git("clean", "-q", "-f", "-d")
        if not answer.ok:
            raise RuntimeError(
                f"The agent `{name}` failed after {answer.seconds:.0f} s: {answer.text[-600:]}"
            )
        return answer.text
