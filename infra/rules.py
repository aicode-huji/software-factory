"""The rules that the owners decided: the last part of the product's DESIGN.md. Nothing else in it is touched."""

from __future__ import annotations

import shutil
from typing import TYPE_CHECKING

from infra.job import Copy

if TYPE_CHECKING:
    from infra.factory import Factory

TITLE = "## Rules we decided"
NONE = "(None yet. Add one line each time two features disagree and you choose.)"


def tidy(rule: str) -> str:
    return " ".join(rule.split()).removeprefix("- ").strip()


def edit_rules(text: str, how: str, old: str, new: str) -> str:
    """The document with one rule added, changed or removed."""
    old, new = tidy(old), tidy(new)
    if how != "remove" and not 0 < len(new) <= 300:
        raise ValueError("A rule is one line, with at most 300 characters.")
    before, part, after = split(text)
    rules = [tidy(line) if line.strip().startswith("- ") else None for line in part]
    if how == "add":
        if new in rules:
            raise ValueError("That is already a rule.")
        while part and not part[-1].strip():
            part.pop()
        part.append(f"- {new}")
    elif old not in rules:
        raise ValueError("That rule isn't there any more.")
    else:
        at = rules.index(old)
        part[at : at + 1] = [f"- {new}"] if how == "change" else []
        if not any(line.strip() for line in part):
            part = [NONE]
    if after and part[-1].strip():
        part.append("")
    return "\n".join([*before, *part, *after]) + "\n"


def split(text: str) -> tuple[list[str], list[str], list[str]]:
    """The document's lines up to the title of the rules, the rules, and what comes after them."""
    lines = (text.rstrip() or "# Design").splitlines()
    start = next((k for k, line in enumerate(lines, 1) if line.strip().lower() == TITLE.lower()), None)
    if start is None:
        return [*lines, "", TITLE], [], []
    end = next((k for k in range(start, len(lines)) if lines[k].startswith("#")), len(lines))
    rules = [line for line in lines[start:end] if not line.strip().startswith("(None yet")]
    return lines[:start], rules, lines[end:]


def decide_rule(factory: Factory, how: str, old: str, new: str) -> None:
    """Commit one rule to main. If main moved meanwhile, do it again on the newest one."""
    for _ in range(5):
        copy = Copy(factory, "rule")
        try:
            file = copy.folder / "DESIGN.md"
            before = file.read_text(encoding="utf-8") if file.exists() else ""
            file.write_text(edit_rules(before, how, old, new), encoding="utf-8")
            verb = {"add": "New rule", "change": "Changed rule", "remove": "Removed rule"}[how]
            copy.git("add", "DESIGN.md")
            copy.git("commit", "-q", "-m", f"{verb}: {tidy(new or old)}", "-m", "Decided by the owners.")
            if copy.push():
                return factory.log(f"{verb.lower()} in DESIGN.md: {tidy(new or old)}")
        finally:
            shutil.rmtree(copy.folder.parent, ignore_errors=True)
    raise ValueError("Main kept moving. Try again.")
