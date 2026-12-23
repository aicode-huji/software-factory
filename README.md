# LGTM Industries

**We merge. You worry.**

This is a software factory. You choose bugs and features. Agents build them, one at a time on each laptop, with nobody at the keyboard. You try the result, and release it.

This factory is simple on purpose: **one agent does everything, and its change goes to main without a test**. Before a merge, the factory checks only the code's style and types. Nobody checks that it works. Making it better is your job.

## Start

You need git, Python 3.9 or newer, [gh](https://cli.github.com) (logged in: `gh auth login`), and Claude Code or Codex. On Linux and WSL also: `sudo apt install bubblewrap socat`.

    gh repo create my-factory --private --template aicode-huji/software-factory --clone
    cd my-factory
    python3 factory.py setup                         # makes your board, my-board, next to this folder
    python3 factory.py                               # open http://localhost:8700

Setup first checks your tools and logins. Then it makes a private repo for your board, clones it, turns its `backlog.json` into GitHub issues (about 2 minutes), and lets an agent do a small test. If it stops in the middle, run it again: it goes on from there. `python3 factory.py doctor` repeats the checks. For a board that exists: `python3 factory.py setup OWNER/REPO`.

**With a partner.** Choose whose board and factory you both use. The owner runs, in the factory's folder:

    python3 factory.py invite PARTNER

The partner closes their own factory, and runs in *its* folder:

    python3 factory.py join OWNER

It accepts the two invitations, clones both repos into a new folder called `OWNER`, and connects. The partner's own board and factory stay as they were.

**Alone, as both laptops.** Clone your factory a second time, and open it on another port. Setup makes it laptop B:

    gh repo clone my-factory my-factory-b
    cd my-factory-b
    python3 factory.py setup
    python3 factory.py --port 8701

**A or B?** Setup chooses: A for the first computer, B for the second. You keep your letter if you run it again in the same folder. A new clone looks like a new computer. To give it your old letter, add `--laptop A --replace`.

To try a change to the factory without GitHub and without using your plan: `python3 factory.py practice ../pixel-board`. The agents there are pretend: they only add a file.

## What you change

| File | What it decides |
|---|---|
| `pipeline.py` | What happens to one issue: which agents, in which order, and what if something fails |
| `release.py` | What is tested on a release candidate |
| `prompts/` | What each agent is told. `job.agent("reviewer")` uses `prompts/reviewer.md` |
| `infra/` | Everything else. Change it when you need to |

A change to the first three is used from the next issue on. After a change in `infra/`, restart the factory. `./check` runs the factory's own tests.

In `infra/`:

| File | What it does |
|---|---|
| `factory.py` | The shared plan, and the worker: takes an issue, runs its track, prepares a release candidate |
| `job.py` | What `pipeline.py` and `release.py` get: `job` and `candidate`, with the merge |
| `agents.py` | Starts Claude Code or Codex, and runs commands, in a sandbox. `steps.py` reads what they do meanwhile |
| `ui/`, `web.py`, `view.py`, `actions.py` | The screen: the page, its web server, what it shows, and one function for each thing it can ask for |
| `manager.py`, `rules.py` | The product manager, and the rules in `DESIGN.md` |
| `hub.py`, `plan.py`, `tree.py` | GitHub (and practice without it), the shape of the plan, and the git tree |
| `setup.py`, `start.py`, `account.py`, `tools.py`, `usage.py` | The first steps, Ruff and mypy, and how much of your plan is left |

## How it works

- **Each issue** gets a fresh copy of the product in `runs/`, on its own branch. The agent works there. When it finishes, the factory squashes the change into one commit, rebases it onto the newest main, runs the product's `./lint` (style and types), and pushes it to main. If `./lint` fails, the agent gets one more try, and then the issue needs you. The product's tests run only on the release candidate, until you change that.
- **Ruff and mypy**, which `./lint` needs, are in `.tools/`. Setup installs them there, in the versions of `tools.txt`. To run `./lint` by hand, be in the board's folder, next to the factory's.
- **The git tree** at the bottom of the screen shows main, its tags, any other branch on GitHub, and the issues being worked on. Click a commit to see what it changed.
- **Two laptops** never talk to each other. Both read and write GitHub. Before starting an issue, a laptop claims it there, and only one can win.
- **The plan** (sprints, priorities, who works on what) is also on GitHub, in refs called `refs/factory/...`. You won't see them on the website. You will see the issues, comments, labels, milestones, tags and releases.
- **Agents are fenced in.** They can write only in their copy, and their commands have no network. They can read most files on your computer. If an agent may not edit (`can_edit=False`), whatever it changes in the copy is undone when it ends. With Codex, they also can't start a web server, so they can't try the product in a browser.
- **When you press Play** on a new sprint, the product manager looks for a serious problem first. You can always build anyway. It can also suggest rules for the product's `DESIGN.md`. A rule you accept is committed to main.
- **The product manager rates** each issue's priority, from 1 (very low) to 5 (very high), and its complexity: small, medium or large. A sprint's size counts small as 1, medium as 2 and large as 5. Click a tag to decide yourself.
- **Themes** group the backlog. A theme is a label such as `theme: Drawing tools`. You can change an issue's theme in its window. To start a new one, add such a label to an issue on GitHub. The product manager gives a theme to new issues without one when it rates them.
- **On a box**, you see what the agent says and does right now. Click it for all the steps so far. "What happened" keeps them.
- **An issue that needs you** gets the label `needs you`, and a question. Your answer is a comment, and the next agent reads it. You can also close the issue, or take it out of the sprint. While an issue in the sprint needs you, no release candidate is made.

The agents use your own Claude or Codex plan. Press Stop when you aren't watching. The top of the screen shows how much of it is left, on this laptop only.

The idea of a factory that works through GitHub issues, and of claiming an issue with a git ref, comes from Elan Bash's software factory lab.
