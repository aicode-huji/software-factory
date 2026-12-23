"""What is tested on a release candidate, before you are asked to release it. This file is yours to change.

All the changes of the sprint are together here for the first time.

    candidate.issues                     the issues that were merged in this sprint
    candidate.run("name", "command")     runs a command in the product's folder; passes if it exits with 0
    candidate.agent("name", "...")       runs an agent with prompts/name.md; returns its answer as text
    candidate.record("name", ok, "...")  writes down a result that you decided yourself

If one of the results failed, the factory doesn't offer the version for release.
"""

from __future__ import annotations

from infra.job import Candidate


def test_candidate(candidate: Candidate) -> None:
    candidate.run("the product's own tests", "./check")
