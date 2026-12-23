"""The product manager: a conversation about the plan. It suggests, and nothing changes until you accept."""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from infra.agents import Answer, Stopped, ask_for_json
from infra.hub import Item
from infra.plan import LEVELS, POINTS, Mark, Plan, level_name, points
from infra.rules import decide_rule

if TYPE_CHECKING:
    from infra.factory import Factory

ROLE = Path(__file__).resolve().parent.parent / "prompts" / "product-manager.md"


@dataclass
class Review:
    """The check of a sprint before it starts."""

    sprint: list[int]
    quiet: threading.Event  # set: stop thinking
    state: str = "checking"  # then "objections", if it has any


def shape(**fields: Any) -> dict[str, Any]:
    return {"type": "object", "additionalProperties": False, "required": list(fields), "properties": fields}


def many(item: dict[str, Any]) -> dict[str, Any]:
    return {"type": "array", "items": item}


TEXT, NUMBER = {"type": "string"}, {"type": "integer"}
PRIORITY = shape(
    issue=NUMBER,
    level={"type": "integer", "enum": list(LEVELS)},
    why=TEXT,
    complexity={"type": "string", "enum": ["small", "medium", "large"]},
    complexity_why=TEXT,
    theme=TEXT,
)
ANSWER = shape(
    reply=TEXT,
    changes=many(shape(action={"type": "string", "enum": ["sprint", "backlog", "reject"]}, issue=NUMBER, sprint=NUMBER, why=TEXT)),
    ideas=many(shape(title=TEXT, body=TEXT, why=TEXT, theme=TEXT)),
    rules=many(shape(how={"type": "string", "enum": ["add", "change", "remove"]}, old=TEXT, new=TEXT, why=TEXT)),
    priorities=many(PRIORITY),
)  # fmt: skip
HOW = (
    "In `changes`: `sprint` puts the issue in the sprint with that number, `backlog` takes it out of its sprint, "
    "`reject` rejects it (for these two, `sprint` is 0). `ideas` are new features, only if you were asked for "
    "ideas, or to split a large item into smaller ones. `priorities` only if you were asked for them. `theme` is one of the listed themes, exactly as written, or empty if none fits. `rules` change one line under 'Rules we decided' in "
    "DESIGN.md: `old` is the exact rule to change or remove, `new` the full new text (empty for the other). "
    "Otherwise leave these lists empty."
)
REVIEW = (
    "The owners pressed Play: sprint {n} is about to be built. Is there a serious reason not to build it as it is? "
    "See 'Before a sprint starts' in your instructions. If there is none, answer with empty lists: the sprint then "
    "starts by itself. Otherwise say it in at most 2 sentences in `reply`, and put one suggestion for each objection in "
    "`changes` or `rules`, at most 3 together, the most serious first. "
)
REVIEW_SECONDS = 60.0


def design(factory: Factory) -> str:
    """The product's DESIGN.md, from the newest main."""
    return factory.tree.read("DESIGN.md") or "(The product has no DESIGN.md.)"


def situation(factory: Factory) -> str:
    """What every question to the product manager starts with: the product, the plan and all the items."""
    plan, themes = factory.plan, factory.themes()
    released = ", ".join(r["name"] for r in plan["releases"])
    lines = [
        design(factory),
        f"# Now\nSprint {plan['n']}, phase: {plan['phase']}. A sprint holds about "
        f"{plan['size']} points: a small item is 1, a medium one 2, a large one 5.",
        f"Released: {released or 'nothing yet'}",
    ]
    for k, numbers in enumerate(plan["lists"], plan["n"]):
        inside = ", ".join(f"#{n}" for n in numbers) or "empty"
        lines.append(f"Sprint {k}: {inside} ({points(plan, numbers)} points)")
    if themes:
        lines.append("Themes: " + "; ".join(themes))
    lines.append(
        f"# All items: number, kind, state, priority, complexity, {'theme, ' if themes else ''}title: details"
    )
    lines += [describe_item(factory, plan, item, bool(themes)) for _, item in sorted(factory.items.items())]
    return "\n".join(lines)


def describe_item(factory: Factory, plan: Plan, item: Item, with_theme: bool) -> str:
    n, state = item.number, factory.state(item.number)
    parts = [
        f"#{n}",
        item.kind,
        state + (" LOCKED" if state in ("working", "merged") else ""),
        level_of(plan["priorities"].get(str(n)), "no priority"),
        level_of(plan["complexity"].get(str(n)), "no complexity"),
        *([item.theme or "no theme"] if with_theme else []),
        f"{item.title}: {' '.join(item.body.split())[:160]}",
    ]
    return " | ".join(parts)


def level_of(mark: dict[str, Any] | None, none: str) -> str:
    return (
        f"{level_name(mark['level'])}{' (set by the owners)' if mark['by'] == 'you' else ''}"
        if mark
        else none
    )


def think(factory: Factory, what: str, work: Any) -> None:
    """Run in the background; the screen shows that it's thinking."""
    with factory.lock:
        if factory.thinking:
            raise ValueError("The product manager is still thinking.")
        factory.thinking = what
        factory.quiet = threading.Event()  # Stop sets it

    def run() -> None:
        try:
            work()
        except Stopped:
            factory.chat.append({"who": "manager", "text": "Stopped.", "changes": []})
        except Exception as e:
            factory.chat.append({"who": "manager", "text": f"I couldn't answer: {e}", "changes": []})
        finally:
            factory.thinking = ""

    threading.Thread(target=run, daemon=True).start()


def ask(factory: Factory, text: str, means: str = "") -> None:
    """`means` is the full request behind a button; the chat shows only the button's short text."""
    if not text:
        return

    def work() -> None:
        factory.chat.append({"who": "you", "text": text, "means": means, "changes": []})
        talk = "\n\n".join(
            ("Owners: " if m["who"] == "you" else "You: ")
            + (m.get("means") or m["text"])
            + "".join(f"\n  (you suggested: {describe(c)}. {c['status']})" for c in m["changes"])
            for m in factory.chat[-12:]
        )
        question = (
            f"{situation(factory)}\n\n# The conversation\n{talk}\n\nAnswer the owners' last message. {HOW}"
        )
        answer = reply(factory, question, ANSWER)
        factory.chat.append(
            {"who": "manager", "text": answer["reply"], "changes": suggestions(factory, answer)}
        )
        store(factory, answer["priorities"])

    think(factory, "answer", work)


def suggestions(factory: Factory, answer: dict[str, Any]) -> list[dict[str, Any]]:
    """What the owners can accept or skip."""
    found = [
        {**c, "status": "open", "about": factory.plan["n"]}
        for c in answer["changes"]
        if c["issue"] in factory.items and factory.state(c["issue"]) in ("waiting", "stuck")
    ]
    other = {"issue": 0, "sprint": 0, "status": "open"}
    themes = factory.themes()
    found += [
        {**idea, "action": "create", "theme": idea["theme"] if idea.get("theme") in themes else "", **other}
        for idea in answer["ideas"]
    ]
    found += [{**rule, "action": "rule", **other} for rule in answer["rules"]]
    fresh = [c for k, c in enumerate(found) if same(c) not in map(same, found[:k])]
    for old in (c for m in factory.chat for c in m["changes"]):
        if old["status"] == "open" and same(old) in map(same, fresh):
            old["status"] = "see below"
    return fresh


def same(c: dict[str, Any]) -> tuple[Any, ...]:
    """Two suggestions with the same key ask for the same thing."""
    return (
        c["action"],
        c["issue"],
        c["sprint"] if c["action"] == "sprint" else 0,
        c.get("title"),
        c.get("old"),
        c.get("new"),
    )


def expire(factory: Factory) -> None:
    """A suggestion about a sprint is too late once that sprint has started."""
    plan = factory.plan
    started = plan["n"] - (plan["phase"] == "plan")
    for c in (c for m in factory.chat for c in m["changes"]):
        late = c["action"] == "sprint" and c["sprint"] <= started
        if c["status"] == "open" and (late or (c["action"] == "backlog" and c["about"] <= started)):
            c["status"] = "too late"


def review(factory: Factory) -> None:
    """Look at the sprint before it starts. It starts by itself, unless there are objections to show.

    It can't block anyone: if the answer fails or takes too long, the sprint starts without it.
    """
    if factory.thinking:
        raise ValueError("The product manager is still thinking.")
    factory.quiet = threading.Event()
    mine = factory.review = Review(list(factory.plan["lists"][0]), factory.quiet)

    def too_late() -> None:
        if factory.review is mine and mine.state == "checking":
            factory.log("the product manager took too long: starting without its check")
            finish(factory, mine)

    timer = threading.Timer(REVIEW_SECONDS, too_late)
    timer.daemon = True

    def work() -> None:
        try:
            text, changes = objections(factory, mine.sprint)
            finish(factory, mine, text, changes)
        except Stopped:
            pass
        except Exception as e:
            why = Answer(False, str(e))
            factory.log("the product manager could not check the sprint: starting", None, why)
            finish(factory, mine)
        finally:
            timer.cancel()

    timer.start()
    threading.Thread(target=work, daemon=True).start()


def objections(factory: Factory, numbers: list[int]) -> tuple[str, list[dict[str, Any]]]:
    if factory.settings["agent"] == "practice":
        answer = practice_review(factory, numbers)
    else:
        question = f"{situation(factory)}\n\n{REVIEW.format(n=factory.plan['n'])}{HOW}"
        answer = reply(factory, question, ANSWER)
    return answer["reply"], suggestions(factory, {**answer, "ideas": []})[:3]


def finish(factory: Factory, mine: Review, text: str = "", changes: Sequence[dict[str, Any]] = ()) -> None:
    """The check has ended: show the objections, or start the sprint."""
    with factory.lock:
        if factory.review is not mine or mine.state != "checking":
            return  # the owners didn't wait, or it's already decided
        planning = factory.plan["phase"] == "plan"
        if planning and factory.plan["lists"][0] != mine.sprint:
            factory.review = None
            factory.log("the sprint changed while the product manager was checking it: press Play again")
            return
        if planning and changes:
            factory.chat.append({"who": "manager", "text": text, "changes": changes})
            mine.state = "objections"
            factory.log(f"the product manager objects to this sprint ({len(changes)})")
            return
        factory.review = None
    mine.quiet.set()
    try:
        factory.do("run", {"anyway": True})
    except Exception as e:
        factory.log(f"the sprint could not start: {e}", None, Answer(False, str(e)))


def practice_review(factory: Factory, numbers: list[int]) -> dict[str, Any]:
    time.sleep(float(os.environ.get("PRACTICE_SECONDS", "4")) / 2)
    over = {"action": "backlog", "issue": numbers[-1], "sprint": 0, "why": "The sprint is over its size."}
    changes = [over] if points(factory.plan, numbers) > factory.plan["size"] else []
    return {"reply": "Practice: this sprint is too big.", "changes": changes, "rules": []}


def describe(c: dict[str, Any]) -> str:
    if c["action"] == "rule":
        return f"{c['how']} rule '{c['new'] or c['old']}'"
    if c["action"] == "create":
        return f"new feature '{c['title']}'"
    return f"#{c['issue']} to {'sprint ' + str(c['sprint']) if c['action'] == 'sprint' else c['action']}"


def reply(factory: Factory, question: str, schema: dict[str, Any]) -> dict[str, Any]:
    """The model's answer. Raises Stopped if someone presses Stop meanwhile."""
    if factory.settings["agent"] == "practice":
        return practice_reply(factory, question)
    stop = factory.quiet
    answer = ask_for_json(factory.settings, ROLE.read_text(encoding="utf-8"), question, schema, stop)
    if stop.is_set():
        raise Stopped
    return answer


def practice_reply(factory: Factory, question: str) -> dict[str, Any]:
    """No model: one suggestion of each kind, to try the buttons. A rule only if you wrote "rule"."""
    first = next((n for n in factory.items if factory.state(n) == "waiting"), 0)
    empty: dict[str, Any] = {"changes": [], "ideas": [], "rules": [], "priorities": []}
    answer = {**empty, "reply": "This is practice: no model read your message."}
    why = "To try the button."
    if "rule" in question.rpartition("Owners: ")[2].partition("Answer the owners")[0]:
        return {**answer, "rules": [{"how": "add", "old": "", "new": "Practice rule: be nice.", "why": why}]}
    move = {
        "action": "sprint",
        "issue": first,
        "sprint": factory.plan["n"],
        "why": "It is first in the list.",
    }
    idea = {"title": "A practice idea", "body": "Nothing real.", "why": why, "theme": ""}
    rating = {"level": 4, "why": "practice", "complexity": "small", "complexity_why": "practice", "theme": ""}
    return {**answer, "changes": [move], "ideas": [idea], "priorities": [{"issue": first, **rating}]}


def store(factory: Factory, priorities: list[dict[str, Any]]) -> None:
    """Keep the manager's ratings, but not where the owners chose: that is final."""
    known = [p for p in priorities if p["issue"] in factory.items]
    if not known:
        return

    def rate(marks: dict[str, Mark], p: dict[str, Any], level: Any, why: str) -> None:
        if marks.get(str(p["issue"]), {}).get("by") != "you":
            marks[str(p["issue"])] = {"level": level, "why": why, "by": "manager"}

    def edit(plan: Plan) -> None:
        for p in known:
            if p["level"] in LEVELS:
                rate(plan["priorities"], p, p["level"], p["why"])
            if p["complexity"] in POINTS:
                rate(plan["complexity"], p, p["complexity"], p["complexity_why"])

    factory.change(edit)
    for p in known:
        if p.get("theme") in factory.themes() and not factory.items[p["issue"]].theme:
            factory.do("theme", p)


def prioritize(factory: Factory) -> None:
    """Rate the waiting items that lack something. If none does, rate again those that the owners didn't."""

    def work() -> None:
        plan, themes = factory.plan, factory.themes()
        both = plan["priorities"], plan["complexity"]
        waiting = [n for n in factory.items if factory.state(n) == "waiting"]
        todo = [
            n for n in waiting
            if any(str(n) not in marks for marks in both) or (themes and not factory.items[n].theme)
        ] or [n for n in waiting if any(marks[str(n)]["by"] != "you" for marks in both)]  # fmt: skip
        numbers = ", ".join(f"#{n}" for n in todo)
        question = (
            f"{situation(factory)}\n\nSet a priority and a complexity for each of these {len(todo)} items: {numbers}. "
            "Keep each reason under 10 words." + (" Also give each its theme." if themes else "")
        )
        store(factory, reply(factory, question, shape(priorities=many(PRIORITY)))["priorities"])

    think(factory, "priorities", work)


def decide(factory: Factory, message: int, which: int | None, yes: bool, text: str = "") -> None:
    """Accept or skip one suggestion, or all the open ones in a message. `text`: the owners' wording of a rule."""
    for k, c in enumerate(factory.chat[message]["changes"]):
        if c["status"] != "open" or (which is not None and k != int(which)):
            continue
        if not yes:
            c["status"] = "skipped"
            continue
        try:
            accept(factory, c, text)
            c["status"] = "done"
        except ValueError as e:
            c["status"] = f"not possible: {e}"


def accept(factory: Factory, c: dict[str, Any], text: str) -> None:
    if c["action"] == "create":
        new = {"title": c["title"], "body": c["body"], "kind": "feature", "theme": c["theme"]}
        factory.do("create", new)
    elif c["action"] == "rule":
        c["new"] = text.strip() or c["new"]
        decide_rule(factory, c["how"], c["old"], c["new"])
    elif c["action"] == "reject":
        factory.do("reject", {"issue": c["issue"], "why": c["why"]})
    elif c["action"] == "backlog":
        factory.do("plan", {"issue": c["issue"], "to": None})
    else:
        at = c["sprint"] - factory.plan["n"]
        if at < 0:
            raise ValueError(f"There is no sprint {c['sprint']} to plan.")
        factory.do("plan", {"issue": c["issue"], "to": at})
