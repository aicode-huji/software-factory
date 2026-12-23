"""What the screen shows: the whole state (every second or so), and the details of one issue."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from infra.hub import MARK, NEEDS_YOU, Comment, HubError, Item, name_of
from infra.job import NOTHING
from infra.plan import Plan, points

if TYPE_CHECKING:
    from infra.factory import Factory

SAID = re.compile(r"\*\*([\w-]+)\*\* \((\d+) s\)\s*")  # the start of an agent's answer: see Job.agent


def view(factory: Factory) -> dict[str, Any]:
    tracks, used, error = factory.tracks()
    with factory.lock:
        plan, review = factory.plan, factory.review
        finishing = factory.mode == "paused" and not factory.held
        return {
            "repo": factory.hub.repo,
            "laptop": factory.laptop,
            "mode": factory.mode,
            "tracks": tracks,
            "trouble": factory.replaced or error or factory.trouble,
            "plan": {k: v for k, v in plan.items() if k not in ("priorities", "complexity", "found_in")},
            "issues": [issue(factory, plan, i, used.get(n)) for n, i in sorted(factory.items.items())],
            "loads": [points(plan, numbers) for numbers in plan["lists"]],
            "events": [
                {k: e[k] for k in ("id", "at", "issue", "text", "ok")} for e in reversed(factory.events[-60:])
            ],
            "live": live(factory),
            "doing": factory.doing,
            "finishing": factory.place.get("issue") if finishing else None,
            "chat": factory.chat,
            "thinking": factory.thinking,
            "usage": factory.usage,
            "review": review.state if review and plan["phase"] == "plan" else "",
            "settings": {k: factory.settings.get(k) for k in ("agent", "model", "effort")},
        }


def issue(factory: Factory, plan: Plan, item: Item, track: str | None) -> dict[str, Any]:
    n, votes = item.number, re.search(r"Wanted by (\d+) players", item.body)
    note = factory.notes.get(name_of(n))
    return {
        "n": n,
        "title": item.title,
        "kind": item.kind,
        "theme": item.theme,
        "votes": int(votes[1]) if votes else 0,
        "state": factory.state(n),
        "place": {k: v for k, v in note.data.items() if k not in ("says", "does")} if note else None,
        "track": track,
        "priority": plan["priorities"].get(str(n)),
        "complexity": plan["complexity"].get(str(n)),
        "found": plan["found_in"].get(str(n)),
        "bugs": [int(bug) for bug, found in plan["found_in"].items() if n in found["features"]],
        "question": factory.questions.get(n),
    }


def live(factory: Factory) -> dict[str, dict[str, str]]:
    """The latest line of each agent that is working now: by issue number, or "candidate"."""
    found = {str(n.data["issue"]): n.data for name, n in factory.notes.items() if name.startswith("issue-")}
    if factory.place:
        found[str(factory.place["issue"])] = factory.place
    elif factory.steps:
        found["candidate"] = {s["kind"]: s["text"] for s in factory.steps}
    return {k: {w: str(d.get(w) or "") for w in ("says", "does")} for k, d in found.items()}


def details(factory: Factory, number: int) -> dict[str, Any]:
    """One issue, for its window: also its comments, and what the agents did."""
    item = factory.items[number]
    comments, trouble = [], ""
    try:
        comments = [read_comment(c) for c in factory.hub.comments(number)]
    except (HubError, OSError) as e:
        trouble = str(e)
    now = factory.steps if factory.place.get("issue") == number else []
    merged = re.findall(r"Merged in ([0-9a-f]{40})", " ".join(c["text"] for c in comments))
    return {
        "n": number,
        "title": item.title,
        "body": item.body,
        "url": item.url,
        "comments": comments,
        "steps": now or [s for e in factory.events if e["issue"] == number for s in e["steps"]],
        "trouble": trouble,
        "commit": merged[-1] if merged else "",
    }


def read_comment(c: Comment) -> dict[str, Any]:
    """For the screen: who said it, and what. The factory's own notes are small."""
    if not c.text.startswith(MARK):
        return {"factory": False, "small": False, "who": c.who, "at": c.at, "text": c.text}
    head, _, text = c.text.removeprefix(MARK).strip().partition("\n\n")
    laptop = head.strip("_").rpartition(", ")[2]
    if said := SAID.match(text):
        who, small, text = f"{said[1].replace('-', ' ')}, {laptop}, {said[2]} s", False, text[said.end() :]
    else:
        plain = " ".join(text.replace("**", "").split())
        who, small = f"factory, {laptop}", len(plain) < 300
        text = plain if small else text
    return {"factory": True, "small": small, "who": who, "at": c.at, "text": text}


def read_question(comments: list[Comment]) -> dict[str, Any]:
    """What a stuck issue asks, and what its last agent answered: from the comments, so both laptops know."""
    ours = [c.text.removeprefix(MARK).partition("\n\n")[2] for c in comments if c.text.startswith(MARK)]
    at = next((k for k in reversed(range(len(ours))) if ours[k].startswith(NEEDS_YOU)), None)
    if at is None:
        return {"text": "See the issue.", "answer": "", "nothing": False}
    text = ours[at].removeprefix(NEEDS_YOU).strip()
    before = ours[at - 1] if at else ""
    answer = before.partition("\n\n")[2] if SAID.match(before) else ""
    return {"text": text, "answer": answer, "nothing": text.startswith(NOTHING)}
