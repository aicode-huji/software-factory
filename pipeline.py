"""What happens to one issue, from start to merged. This file is yours to change.

Each track is a function that gets a job and moves it along:

    job.issue                     number, title, body, kind ("bug" or "feature")
    job.agent("general-agent")    runs an agent with prompts/general-agent.md; returns its answer as text
    job.agent("x", "...")         the same, with something extra to tell it
    job.checks()                  runs the product's ./check; the result has .ok and .output
    job.merge()                   squashes the change into one commit, rebases it onto main, runs the product's
                                  ./lint (style and types), and pushes it to main. If ./lint fails, the agent
                                  gets one more try. It does NOT run the product's tests, so nothing checks that
                                  the change works, unless the track calls job.checks() before.
                                  If it did, and main has moved, merge() runs them again
    job.ask_people("...")         stops here, and asks you. After you answer, the issue
                                  starts again from the beginning, in a fresh copy

Each agent sees the issue, your comments on it, and what the agents before it answered.
The floor on the screen is drawn from TRACKS. Save this file, and the next issue uses it.
"""

from __future__ import annotations

from infra.job import Issue, Job


def everything(job: Job) -> None:
    job.agent("general-agent")
    job.merge()


# name of the track -> (the function, the stations to draw for it: agents, "checks", "merge")
TRACKS = {
    "all issues": (everything, ["general-agent"]),
}


def choose_track(issue: Issue) -> str:
    return "all issues"
