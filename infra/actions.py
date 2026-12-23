"""What the screen can ask for: one function for each action, do_<name>(factory, what the page sent).

An action that can't be done raises ValueError, and the page shows its text. `manager.py` uses them too, for the
suggestions that you accept.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

from infra import manager
from infra.agents import Answer
from infra.hub import STUCK, THEME, HubError
from infra.plan import LEVELS, POINTS, Plan, build_again, level_name
from infra.setup import write_settings

if TYPE_CHECKING:
    from infra.factory import Factory

HERE = Path(__file__).resolve().parent.parent
Asked = dict[str, Any]


def text_of(a: Asked, name: str) -> str:
    return str(a.get(name) or "").strip()


# --- Play, Pause, Stop ---------------------------------------------------------------------------------------


def do_run(factory: Factory, a: Asked) -> None:
    """Play. A new sprint is first checked by the product manager; `anyway` doesn't wait for that."""
    if factory.plan["phase"] == "plan" and not a.get("anyway"):
        sprint_numbers(factory)
        if factory.review is None:
            manager.review(factory)
        return
    if factory.replaced:
        raise ValueError(factory.replaced)
    factory.review = None
    factory.stop.clear()
    before, factory.mode = factory.mode, "running"  # first, or the screen says "stopped" for a moment
    try:
        if factory.plan["phase"] == "plan":
            start_sprint(factory)
    except Exception:
        factory.mode = before
        raise
    factory.log("factory running")


def do_unrun(factory: Factory, a: Asked) -> None:
    """Back to the plan."""
    if factory.review:
        factory.review = None
        factory.quiet.set()


def do_pause(factory: Factory, a: Asked) -> None:
    factory.mode = "paused"
    factory.log("paused: the current step will finish first")


def do_stop(factory: Factory, a: Asked) -> None:
    """Ends the agent and the product manager's thinking, now."""
    factory.mode, factory.review = "stopped", None
    factory.stop.set()
    factory.quiet.set()
    factory.log("STOP")


def sprint_numbers(factory: Factory) -> list[int]:
    """The issues to build in this sprint."""
    numbers = [n for n in factory.plan["lists"][0] if factory.state(n) != "rejected"]
    if not numbers:
        raise ValueError("Choose something to build first.")
    return numbers


def start_sprint(factory: Factory) -> None:
    plan, numbers = factory.plan, sprint_numbers(factory)
    factory.change(lambda p: p.update(phase="build"))
    factory.log(f"sprint {plan['n']} started")

    def mark() -> None:
        factory.hub.milestone(f"Sprint {plan['n']}", numbers)
        for n in numbers:
            for name, marks in (("priority", "priorities"), ("complexity", "complexity")):
                if level := plan[marks].get(str(n), {}).get("level"):
                    relabel(factory, n, f"{name}: ", level_name(level))

    later(factory, mark)


def relabel(factory: Factory, number: int, start: str, name: str) -> None:
    """Give an issue the label start + name, in place of the others that start like it. No name: only remove."""
    label = start + name if name else ""
    for old in [x for x in factory.items[number].labels if x.startswith(start) and x != label]:
        factory.hub.label(number, old, False)
    if label:
        factory.hub.label(number, label, True)


def later(factory: Factory, what: Callable[[], None]) -> None:
    """Something nice to have on GitHub, that nobody should wait for."""

    def run() -> None:
        try:
            what()
        except Exception as e:
            factory.log("GitHub was not fully updated", None, Answer(False, str(e)))

    threading.Thread(target=run, daemon=True).start()


# --- the plan ------------------------------------------------------------------------------------------------


def do_plan(factory: Factory, a: Asked) -> None:
    """Put an issue in a sprint (0 is the current one), at a position; or take it out (to = null)."""
    n, to, position = int(a["issue"]), a.get("to"), a.get("position")
    if to is not None and not 0 <= int(to) < 20:
        raise ValueError("That sprint is over, or too far ahead.")

    def edit(plan: Plan) -> None:
        lists, state = plan["lists"], factory.state(n)
        if n in lists[0] and to != 0 and plan["phase"] != "plan" and state in ("working", "merged"):
            raise ValueError(f"#{n} is already being built.")
        for one in lists:
            if n in one:
                one.remove(n)
        if to is None:
            return
        if state in ("rejected", "gone"):
            raise ValueError(f"#{n} was rejected.")
        while len(lists) <= to:
            lists.append([])
        lists[to].insert(len(lists[to]) if position is None else int(position), n)
        if to == 0 and state != "merged":
            build_again(plan)

    factory.change(edit)


def do_priority(factory: Factory, a: Asked) -> None:
    if a["level"] not in LEVELS:
        raise ValueError("Priority is a number from 1 to 5.")
    set_mark(factory, "priorities", a)


def do_complexity(factory: Factory, a: Asked) -> None:
    if a["level"] not in POINTS:
        raise ValueError("Complexity is small, medium or large.")
    set_mark(factory, "complexity", a)


def set_mark(factory: Factory, marks: str, a: Asked) -> None:
    mine = {"level": a["level"], "why": "", "by": "you"}
    factory.change(lambda p: p[marks].update({str(a["issue"]): mine}))


# --- issues --------------------------------------------------------------------------------------------------


def do_create(factory: Factory, a: Asked) -> None:
    title, kind = text_of(a, "title"), a.get("kind")
    if not title or kind not in ("bug", "feature"):
        raise ValueError("An issue needs a title, and must be a bug or a feature.")
    number = create(factory, title, str(a.get("body") or ""), str(kind), a.get("theme"))
    factory.log("added to the backlog", number)
    if a.get("to") is not None:
        do_plan(factory, {"issue": number, "to": a["to"]})


def create(factory: Factory, title: str, body: str, kind: str, theme: str | None) -> int:
    number = factory.hub.create(title, body, [kind, *([THEME + theme] if theme in factory.themes() else [])])
    factory.items = factory.hub.items()
    return number


def do_theme(factory: Factory, a: Asked) -> None:
    """Move an issue to another theme, or to none."""
    theme = a.get("theme") or ""
    if theme and theme not in factory.themes():
        raise ValueError("There is no such theme.")
    relabel(factory, int(a["issue"]), THEME, theme)
    factory.items = factory.hub.items()


def do_edit(factory: Factory, a: Asked) -> None:
    n, title = int(a["issue"]), text_of(a, "title")
    if factory.state(n) in ("working", "merged"):
        raise ValueError("It's too late to change this one.")
    if not title:
        raise ValueError("An issue needs a title.")
    factory.hub.edit(n, title, str(a.get("body") or ""))
    factory.items = factory.hub.items()


def do_reject(factory: Factory, a: Asked) -> None:
    n, why = int(a["issue"]), text_of(a, "why")
    if not why:
        raise ValueError("Say why. The person who asked will read it.")
    if factory.state(n) in ("working", "merged"):
        raise ValueError(f"#{n} is already being built.")
    do_plan(factory, {"issue": n, "to": None})  # first, or a laptop could start on it
    if factory.state(n) == "stuck":
        factory.hub.label(n, STUCK, False)
    factory.hub.comment(n, f"Not planned: {why}")
    factory.hub.close(n, rejected=True)
    factory.items = factory.hub.items()
    factory.log("rejected: " + why, n)


def do_restore(factory: Factory, a: Asked) -> None:
    factory.hub.reopen(int(a["issue"]))
    factory.items = factory.hub.items()


def do_answer(factory: Factory, a: Asked) -> None:
    n, text = int(a["issue"]), text_of(a, "text")
    if not text:
        raise ValueError("Write an answer for the agent.")
    factory.hub.comment(n, text)
    factory.hub.label(n, STUCK, False)
    factory.questions.pop(n, None)
    factory.items = factory.hub.items()
    factory.log("answered, and back in the queue", n)
    if factory.plan["phase"] == "decide" and n in factory.plan["lists"][0]:
        factory.change(build_again)


def do_comment(factory: Factory, a: Asked) -> None:
    """An ordinary comment. An agent that works on the issue later reads it."""
    n, text = int(a["issue"]), text_of(a, "text")
    if not text:
        raise ValueError("Write something first.")
    factory.hub.comment(n, text)
    factory.log("comment added", n)


# --- a candidate, and its release ----------------------------------------------------------------------------


def do_problem(factory: Factory, a: Asked) -> None:
    """A person tried a version and something is wrong. It becomes an ordinary bug."""
    text, candidate, releases = text_of(a, "text"), factory.plan["candidate"], factory.plan["releases"]
    if not text:
        raise ValueError("Say what happened.")
    if not candidate and not releases:
        raise ValueError("There is no version to report a problem in.")
    version = (candidate or releases[0])["name"]
    features = {int(n): factory.items[int(n)] for n in a.get("features") or []}
    body = f"{text}\n\nFound in {version}."
    if features:
        body += f"\nIt involves {', '.join(f'#{n} {item.title}' for n, item in features.items())}."
    theme = next((item.theme for item in features.values() if item.theme), "")
    number = create(factory, text.splitlines()[0][:90], body, "bug", theme)
    found = {"version": version, "features": list(features)}
    factory.change(lambda p: p["found_in"].update({str(number): found}))
    now = not candidate or a.get("before_release")
    do_plan(factory, {"issue": number, "to": 0 if now else 1})
    factory.log(f"problem found in {version}", number)


def do_retest(factory: Factory, a: Asked) -> None:
    factory.change(build_again)


def do_release(factory: Factory, a: Asked) -> None:
    with factory.releasing:  # a second click waits here, and then finds nothing to release
        try:
            release(factory)
        finally:
            factory.doing = ""


def release(factory: Factory) -> None:
    """First the release on GitHub, then the plan. After a crash between them, Release can be pressed again."""
    plan, made = factory.plan, factory.plan["candidate"]
    if plan["phase"] != "decide" or not made or not made["ok"]:
        raise ValueError("There is no candidate that can be released.")
    if stuck := factory.in_state("stuck"):
        raise ValueError(f"First answer {', '.join(f'#{n}' for n in stuck)}.")
    name, issues = f"v0.{plan['n']}", made["issues"]
    lines = [f"- {factory.items[n].title} (#{n})" for n in issues]
    factory.doing = "tagging it and writing its page on GitHub"
    try:
        factory.hub.publish(name, made["commit"], f"From {made['name']}.\n\n" + "\n".join(lines))
    except HubError as e:
        if "already_exists" not in str(e):
            raise
    factory.doing = "starting the next plan"
    done = {"name": name, "candidate": made["name"], "issues": issues, "at": time.time()}

    def next_sprint(p: Plan) -> None:
        if p["n"] != plan["n"]:
            return  # the other laptop has just released it
        left = [n for n in p["lists"][0] if n not in issues]
        p["lists"] = [left + p["lists"][1], *p["lists"][2:], []]
        p.update(n=p["n"] + 1, phase="plan", rc=0, candidate=None, releases=[done, *p["releases"]])

    factory.change(next_sprint)
    factory.mode = "stopped"
    factory.log(f"released {name}")
    factory.usage_due.set()
    later(factory, lambda: factory.hub.milestone(f"Sprint {plan['n']}", [], close=True))


# --- the settings, and the product manager -------------------------------------------------------------------


def do_settings(factory: Factory, a: Asked) -> None:
    settings = factory.settings
    before = (settings["agent"], settings.get("model"))
    if a.get("agent") in ("claude", "codex") and settings["agent"] != "practice":
        settings["agent"] = a["agent"]
    if a.get("effort") in ("low", "medium", "high"):
        settings["effort"] = a["effort"]
    settings["model"] = text_of(a, "model")
    if before != (settings["agent"], settings["model"]):
        factory.usage = None
        factory.usage_due.set()
    size = max(1, min(60, int(a.get("size") or factory.plan["size"])))
    if size != factory.plan["size"]:
        factory.change(lambda p: p.update(size=size))
    if "repo" in settings:  # not in practice, which may run next to your real factory
        write_settings(HERE / "settings.json", settings)


def do_ask(factory: Factory, a: Asked) -> None:
    manager.ask(factory, text_of(a, "text"), str(a.get("means") or ""))


def do_prioritize(factory: Factory, a: Asked) -> None:
    manager.prioritize(factory)


def do_accept(factory: Factory, a: Asked) -> None:
    manager.decide(factory, int(a["message"]), a.get("change"), True, str(a.get("text") or ""))


def do_skip(factory: Factory, a: Asked) -> None:
    manager.decide(factory, int(a["message"]), a.get("change"), False)
