"""The factory: the plan that both laptops share, and the worker that builds one issue after another.

Each laptop runs one of these, and works on one issue at a time. The laptops never talk to each other: both
read and write the hub (GitHub). The plan is one shared note there, and so is each issue someone is working on.
What the screen shows is in view.py, and what it can ask for in actions.py.
"""

from __future__ import annotations

import importlib.util
import json
import sys
import threading
import time
import traceback
from pathlib import Path
from typing import Any, Callable

from infra import actions, manager
from infra.agents import Answer, Stopped
from infra.hub import MARK, NEEDS_YOU, STUCK, Hub, HubError, Item, Note, name_of
from infra.job import AskPeople, Candidate, Copy, Issue, Job, StartOver
from infra.plan import Plan, new_plan
from infra.steps import Step, step
from infra.tree import Tree
from infra.usage import read_usage
from infra.view import read_question

HERE = Path(__file__).resolve().parent.parent
SILENT = 300  # seconds without a sign of life before another laptop may take over
AGAIN = 5.0  # seconds until the next try to close a merged issue


class Factory:
    def __init__(self, hub: Hub, settings: dict[str, Any], runs: Path) -> None:
        self.hub, self.settings, self.runs = hub, settings, runs.resolve()
        self.runs.mkdir(parents=True, exist_ok=True)
        self.laptop = str(settings.get("laptop") or "A")
        self.lock = threading.RLock()
        self.tree = Tree(hub, self.runs / "tree.git")
        # what GitHub says
        self.items: dict[int, Item] = {}
        self.notes: dict[str, Note] = {}
        self.writes = 0  # how many notes we have written
        self.questions: dict[int, dict[str, Any]] = {}  # what each stuck issue asks
        # what this laptop is doing
        self.mode = "stopped"  # stopped, running, paused
        self.stop = threading.Event()
        self.held = False  # paused, and the step that was running has finished
        self.job: Job | None = None
        self.place: dict[str, Any] = {}  # where the job is: the shared note of its issue
        self.steps: list[Step] = []  # what the agents did in the job that is running
        self.events: list[dict[str, Any]] = []
        self.trouble = ""
        self.replaced = ""  # another computer took this laptop's letter
        self.doing = ""  # the step of a release, for the screen
        self.releasing = threading.Lock()
        self.usage: list[dict[str, Any]] | None = None  # None: not read yet
        self.usage_due = threading.Event()
        # the product manager
        self.chat: list[dict[str, Any]] = []
        self.thinking = ""
        self.quiet = threading.Event()  # set: the product manager stops thinking
        self.review: manager.Review | None = None  # its check, before a sprint starts

    def do(self, action: str, asked: dict[str, Any]) -> None:
        """What the screen asks for: see actions.py."""
        handler = getattr(actions, f"do_{action}", None)
        if handler is None:
            raise ValueError(f"unknown action: {action}")
        handler(self, asked)

    # --- what happened ---------------------------------------------------------------------------------------

    def log(
        self,
        text: str,
        issue: int | None = None,
        answer: Answer | None = None,
        prompt: str = "",
        steps: list[Step] | None = None,
    ) -> None:
        event = {
            "at": time.time(),
            "issue": issue,
            "text": text + (f" in {answer.seconds:.0f} s" if answer and answer.seconds >= 1 else ""),
            "ok": answer.ok if answer else True,
            "answer": answer.text if answer else "",
            "prompt": prompt,
            "steps": steps or [],
        }
        with self.lock:
            event["id"] = len(self.events)
            self.events.append(event)
        with (self.runs / "events.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps(event) + "\n")

    def clean(self, text: str) -> str:
        return text.replace(self.hub.token, "(secret removed)") if self.hub.token else text

    def say(self, number: int, text: str) -> None:
        self.hub.comment(number, f"{MARK}\n_Factory, laptop {self.laptop}_\n\n{self.clean(text)}")

    def new_steps(self, agent: str) -> int:
        """An agent starts. Returns where its steps begin in the list."""
        self.steps.append(step("agent", agent))
        return len(self.steps) - 1

    def tell(self, one: Step) -> None:
        """An agent said or did something. The other laptop sees the latest at the next sign of life."""
        one = {**one, "text": self.clean(one["text"])}
        self.steps = [*self.steps, one]
        if self.place:
            self.place = {**self.place, one["kind"]: one["text"]}

    # --- the students' files, read again whenever they change ------------------------------------------------

    def load(self, name: str) -> Any:
        """pipeline.py or release.py as it is now."""
        path = HERE / f"{name}.py"
        spec = importlib.util.spec_from_file_location(f"students_{name}", path)
        assert spec and spec.loader
        module = sys.modules[spec.name] = importlib.util.module_from_spec(spec)
        exec(compile(path.read_text(encoding="utf-8"), str(path), "exec"), module.__dict__)
        return module

    def tracks(self) -> tuple[dict[str, list[str]], dict[int, str], str]:
        """The tracks to draw, the track of each issue in this sprint, and what is wrong with pipeline.py."""
        try:
            pipeline = self.load("pipeline")
            tracks = {name: list(stations) for name, (_, stations) in pipeline.TRACKS.items()}
            used = {
                n: str(pipeline.choose_track(self.issue(n))) for n in self.plan["lists"][0] if n in self.items
            }
            unknown = set(used.values()) - set(tracks)
            return tracks, used, f"pipeline.py: there is no track called {unknown.pop()}" if unknown else ""
        except Exception as e:
            return {}, {}, f"pipeline.py: {type(e).__name__}: {e}"

    # --- what both laptops share: the plan and other notes, and the issues -----------------------------------

    @property
    def plan(self) -> Plan:
        note = self.notes.get("plan")
        return note.data if note else new_plan()

    def change(self, edit: Callable[[Plan], None]) -> Plan:
        """Change the shared plan. If the other laptop changed it first, do the edit again on theirs."""
        for _ in range(6):
            with self.lock:
                plan: Plan = json.loads(json.dumps(self.plan))
                edit(plan)
                if self.write("plan", plan):
                    return plan
                self.notes = self.hub.notes()
        raise RuntimeError("The plan keeps changing on the other laptop. Try again.")

    def write(self, name: str, data: dict[str, Any]) -> bool:
        """Write a shared note. False: the other laptop changed it first."""
        with self.lock:
            old = self.notes.get(name)
            version = self.hub.put_note(name, data, old.version if old else None)
            if version:
                self.writes += 1
                self.notes = {**self.notes, name: Note(data, version, self.hub.now())}
            return version is not None

    def refresh(self) -> None:
        """Read what changed on GitHub."""
        before = self.writes
        notes = self.hub.notes()  # before the items: an issue whose claim is gone is then already marked
        items = self.hub.items()
        with self.lock:
            self.items = items
            if self.writes == before:  # otherwise what we just read is already old
                self.notes = notes
        self.read_questions()
        manager.expire(self)
        self.check_seat()

    def read_questions(self) -> None:
        stuck = [n for n, item in self.items.items() if item.open and STUCK in item.labels]
        for n in stuck:
            if n not in self.questions:
                self.questions[n] = read_question(self.hub.comments(n))
        for n in set(self.questions) - set(stuck):
            self.questions.pop(n, None)

    def check_seat(self) -> None:
        """Stop if another computer is this laptop now."""
        seat, me = self.notes.get(f"laptop-{self.laptop}"), self.settings.get("computer")
        if me and seat and seat.data.get("computer") != me and not self.replaced:
            self.replaced = (
                f"Another computer is laptop {self.laptop} now, so this one stopped. Close this factory."
            )
            self.do("stop", {})

    def here(self) -> None:
        """Tell the others that this computer is still this laptop."""
        if self.settings.get("computer") and not self.replaced:
            self.write(f"laptop-{self.laptop}", {"computer": self.settings["computer"]})

    def issue(self, number: int) -> Issue:
        item = self.items[number]
        return Issue(number, item.title, item.body, item.kind)

    def state(self, number: int) -> str:
        item = self.items.get(number)
        if item is None:
            return "gone"
        if not item.open:
            return "rejected" if item.rejected else "merged"
        if name_of(number) in self.notes:
            return "working"
        return "stuck" if STUCK in item.labels else "waiting"

    def in_state(self, *states: str) -> list[int]:
        """The issues of this sprint in one of these states."""
        return [n for n in self.plan["lists"][0] if self.state(n) in states]

    def themes(self) -> list[str]:
        """The themes in use, in the order of their first issue."""
        return list(dict.fromkeys(i.theme for _, i in sorted(self.items.items()) if i.theme))

    # --- claims: only one laptop works on something ----------------------------------------------------------

    def claim(self, name: str, data: dict[str, Any]) -> bool:
        with self.lock:
            old = self.notes.get(name)
            if old and self.hub.now() - old.at < SILENT:
                return False
            if old:
                self.log(f"laptop {old.data.get('laptop')} went silent: taking over {name}")
            won = self.write(name, {**data, "laptop": self.laptop})
            if not won:
                self.notes = self.hub.notes()
            return won

    def release_claim(self, name: str) -> None:
        with self.lock:
            self.hub.drop_note(name)
            self.writes += 1
            self.notes = {k: v for k, v in self.notes.items() if k != name}

    def sign_of_life(self) -> None:
        with self.lock:
            if self.place and not self.taken():
                self.write(name_of(self.place["issue"]), dict(self.place))

    def taken(self) -> bool:
        """Did the other laptop take our issue over? It may, if this one was silent for long: asleep, perhaps."""
        note = self.notes.get(name_of(self.place["issue"])) if self.place else None
        return note is not None and note.data.get("laptop") != self.laptop

    # --- the worker: one issue at a time ---------------------------------------------------------------------

    def step(self) -> bool:
        """Do one thing, if there is one: work on an issue, or prepare a candidate. False: nothing to do."""
        phase = self.plan["phase"]
        if self.mode != "running" or phase not in ("build", "check"):
            return False
        if phase == "build":
            number = self.next_issue()
            if number is not None:
                self.take(number)
                return True
            if self.unsettled():
                return False  # the other laptop is still at it, or people have to answer first
            if not self.in_state("merged"):
                self.nothing_to_release()
                return True
        if self.claim("candidate", {"station": "check"}):
            try:
                self.prepare()
            finally:
                self.steps = []
                self.release_claim("candidate")
        return True

    def next_issue(self) -> int | None:
        for n in self.plan["lists"][0]:
            note = self.notes.get(name_of(n))
            silent = note is not None and self.hub.now() - note.at > SILENT
            if self.state(n) == "waiting" or (self.state(n) == "working" and silent):
                return int(n)
        return None

    def unsettled(self) -> list[int]:
        """Still being built, or waiting for an answer from people."""
        return self.in_state("waiting", "working", "stuck")

    def nothing_to_release(self) -> None:
        def edit(p: Plan) -> None:
            if p["phase"] == "build":
                p.update(phase="plan")

        self.change(edit)
        self.mode = "stopped"
        self.log("nothing in this sprint was merged, so there is nothing to release: back to planning")

    def take(self, number: int) -> None:
        """Claim an issue, and work on it."""
        if self.claim(name_of(number), {"issue": number, "station": "starting"}):
            self.items = self.hub.items()
            if self.items[number].open and STUCK not in self.items[number].labels:
                self.work(number)
            else:  # the other laptop finished with it a moment ago
                self.release_claim(name_of(number))

    def work(self, number: int) -> None:
        """Build one issue that we have claimed. However it ends, the claim is given up."""
        try:
            self.build(number)
        except AskPeople as e:
            self.need_people(number, str(e))
        except Stopped:
            why = "the other laptop has taken over" if self.taken() else "stopped, and back in the queue"
            self.log(why, number, steps=self.steps)
        except Exception as e:
            self.log("something broke", number, Answer(False, traceback.format_exc()))
            if not (self.job and self.job.merged):
                self.need_people(number, f"The factory itself failed: {type(e).__name__}: {e}")
        finally:
            with self.lock:
                ours = not self.taken()
                self.job, self.place, self.steps = None, {}, []  # first: from now on, no sign of life
                if ours:
                    self.release_claim(name_of(number))
            self.refresh()

    def build(self, number: int) -> None:
        """Run the issue's track. If its change no longer fits the newest main, start over: 3 tries in all."""
        note = ""
        for _ in range(3):
            try:
                return self.run_track(number, note)
            except StartOver as e:
                note = str(e)
                self.log("starting over from the newest main", number, Answer(False, note))
                self.say(number, f"Starting over from the newest main.\n\n{note}")
        raise AskPeople(f"It started over 3 times. The last reason:\n{note}")

    def run_track(self, number: int, note: str) -> None:
        self.steps = []
        pipeline, issue = self.load("pipeline"), self.issue(number)
        track = pipeline.choose_track(issue)
        comments, copy = [c.text for c in self.hub.comments(number)], Copy(self, name_of(number))
        if commit := self.pushed_before(number, copy, comments):
            return self.close(number, f"Merged in {commit}.")
        said = [text for text in comments if not text.startswith(MARK)]
        steps, stations = pipeline.TRACKS[track]
        self.job = Job(self, issue, said, copy, track, list(stations), note)
        self.log(f"started on the track '{track}'", number)
        steps(self.job)
        if self.job.merged:
            return
        self.refresh()
        if self.items[number].open:
            raise AskPeople("The track ended without a merge. See what the agents answered.")

    def gate(self) -> None:
        """Between two steps: wait while paused, end if stopped."""
        while self.mode == "paused" and not self.stop.is_set():
            self.held = True
            time.sleep(0.2)
        self.held = False
        if self.stop.is_set() or self.taken():
            raise Stopped

    def move(self, job: Job, station: str) -> None:
        self.gate()
        self.place = {
            "issue": job.issue.number,
            "track": job.track,
            "station": station,
            "laptop": self.laptop,
            "base": job.copy.base,
        }
        self.sign_of_life()
        self.log(f"at {station}", job.issue.number)

    def need_people(self, number: int, question: str) -> None:
        self.say(number, f"{NEEDS_YOU}\n\n{question}")
        self.questions[number] = read_question(self.hub.comments(number))
        self.hub.label(number, STUCK, True)
        self.items = self.hub.items()
        self.log("needs you", number, Answer(False, question))

    def merged(self, job: Job, commit: str) -> None:
        """The change is on main now, so the issue is done, whatever GitHub answers next."""
        job.merged = True
        self.log("merged", job.issue.number)
        self.close(job.issue.number, f"Merged in {commit}. Style and types: {job.linted}.")

    def close(self, number: int, text: str) -> None:
        """Close a merged issue. If GitHub fails, it stays in the queue, and the next try only closes it."""
        try:
            self.hub.close(number)
        except HubError as e:
            self.log(
                "merged, but GitHub did not close the issue: trying again", number, Answer(False, str(e))
            )
            self.stop.wait(AGAIN)
            return
        try:
            self.say(number, text)
        except HubError as e:
            self.log("merged, but its comment could not be written", number, Answer(False, str(e)))

    def pushed_before(self, number: int, copy: Copy, comments: list[str]) -> str:
        """The factory's commit for this open issue on main, if no comment tells of it: closing it had failed."""
        ours = copy.git("log", "--author=factory@users.noreply.github.com", "--format=%H %s")
        for line in ours.split("\n"):
            commit, _, title = line.partition(" ")
            if title.endswith(f"(#{number})") and not any(commit in text for text in comments):
                return commit
        return ""

    # --- the release candidate -------------------------------------------------------------------------------

    def prepare(self) -> None:
        """Everything in the sprint is merged: test the result, then ask a person."""
        self.refresh()
        issues = [self.issue(n) for n in self.in_state("merged")]
        if self.plan["phase"] not in ("build", "check") or self.unsettled() or not issues:
            return  # something changed meanwhile
        self.change(lambda p: p.update(phase="check"))
        sprint, rc = self.plan["n"], self.plan["rc"] + 1
        name = f"v0.{sprint}-rc{rc}"
        self.log(f"preparing {name}")
        candidate = Candidate(self, name, issues, Copy(self, name))
        try:
            self.test(candidate)
        except Stopped:
            self.change(lambda p: p.update(phase="build"))
            return
        ok, commit = all(r["ok"] for r in candidate.results), candidate.copy.base
        while ok and not self.tag(name, commit):
            rc += 1  # the name was used by a run that broke in the middle
            name = f"v0.{sprint}-rc{rc}"
        made = {"name": name, "commit": commit, "ok": ok, "results": candidate.results}
        made["issues"] = [i.number for i in issues]
        self.change(lambda p: p.update(phase="decide", rc=rc if ok else p["rc"], candidate=made))
        self.log(
            f"{name} {'is waiting for your decision' if ok else 'failed its tests'}", None, Answer(ok, "")
        )

    def test(self, candidate: Candidate) -> None:
        """Run release.py. If it breaks, that is a result too."""
        try:
            self.load("release").test_candidate(candidate)
            if not candidate.results:
                candidate.record("release.py tests nothing", True)
        except Stopped:
            raise
        except Exception as e:
            self.log("release.py failed", None, Answer(False, traceback.format_exc()))
            candidate.record("release.py", False, f"{type(e).__name__}: {e}")

    def tag(self, name: str, commit: str) -> bool:
        """False: that name is taken."""
        try:
            self.hub.tag(name, commit)
        except HubError as e:
            if "already exists" not in str(e):
                raise
            return False
        return True

    # --- running ---------------------------------------------------------------------------------------------

    def start(self, every: float = 5) -> None:
        self.refresh()
        for name, note in list(self.notes.items()):  # left from a crash of this same laptop
            if name != "plan" and note.data.get("laptop") == self.laptop:
                self.release_claim(name)
        for what, pause in (
            (self.refresh, every),
            (self.step, 1.0),
            (self.sign_of_life, 60.0),
            (self.here, 600.0),
        ):
            threading.Thread(target=self.forever, args=(what, pause), daemon=True).start()
        if self.settings["agent"] != "practice":
            threading.Thread(target=self.watch_usage, daemon=True).start()

    def forever(self, what: Callable[[], object], pause: float) -> None:
        while True:
            try:
                busy = what()
                if what == self.refresh:
                    self.trouble = ""
            except Exception as e:
                busy = False
                self.trouble = f"{type(e).__name__}: {e}"
                self.log("trouble", None, Answer(False, traceback.format_exc()))
            time.sleep(0.2 if busy else pause)

    def watch_usage(self) -> None:
        """Every 5 minutes, and sooner after a release or a change of agent. It never holds up a job."""
        while True:
            self.usage_due.clear()
            agent, model = self.settings["agent"], self.settings.get("model")
            usage = read_usage(agent, str(model or ""))
            if (agent, model) == (self.settings["agent"], self.settings.get("model")):
                self.usage = usage
            self.usage_due.wait(300)
