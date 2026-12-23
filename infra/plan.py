"""The shared plan: its shape, and what priorities and complexities mean."""

from __future__ import annotations

from typing import Any

Plan = dict[str, Any]
Mark = dict[str, Any]  # a priority or a complexity: {"level", "why", "by"}
LEVELS = {1: "very low", 2: "low", 3: "medium", 4: "high", 5: "very high"}  # priorities
POINTS = {"small": 1, "medium": 2, "large": 5}  # complexities, and how much of a sprint each takes


def new_plan() -> Plan:
    return {
        "n": 1,  # the current sprint
        "phase": "plan",  # plan -> build -> check -> decide -> plan
        "lists": [[], []],  # issues of this sprint, the next one, and so on: do_plan adds more
        "rc": 0,
        "candidate": None,
        "releases": [],
        "priorities": {},  # issue -> its mark
        "complexity": {},  # issue -> its mark
        "found_in": {},  # bug -> {"version", "features"}
        "size": 10,  # how many points fit in a sprint
    }


def build_again(plan: Plan) -> None:
    """The candidate is not good enough: back to building, unless the other laptop has just released it."""
    if plan["phase"] == "decide":
        plan.update(phase="build", candidate=None)


def points(plan: Plan, numbers: list[int]) -> int:
    """How much work these issues are. One without a complexity counts as medium."""
    return sum(POINTS[plan["complexity"].get(str(n), {}).get("level", "medium")] for n in numbers)


def level_name(level: int | str) -> str:
    """`4 high` for a priority. A complexity is a word already."""
    return f"{level} {LEVELS[level]}" if isinstance(level, int) else level
