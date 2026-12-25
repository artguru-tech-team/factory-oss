<img src="gtm/web/img/monkey-head-rim.svg" width="72" height="72" alt="MonkeyGTM">

# MonkeyGTM

Factory runs the agents that build a product. MonkeyGTM runs the ones that get it in front of people.

They look for openings, pitch ideas, write pages and social posts, find people worth contacting and read the numbers. The owner decides on one page, and does the few jobs that need a human.

![Home: three things to do today, quick approvals, and what the agents shipped](docs/img/home.png)

Every product, person and number in the pictures is made up.

## Try it

You need Python 3.11 or newer. There is nothing to install.

```sh
python demo.py                  # fills an empty database with 3 made-up products
bin/gtm serve --no-schedule     # then open http://127.0.0.1:3050
```

On Windows, the second line is `gtm.cmd serve --no-schedule`. Agents start paused, so nothing runs on your Claude plan until you press Resume. To start over, stop the server and delete the `state/` folder.

## How it works

1. A morning run pulls the numbers, looks for openings and turns the best ones into one to three decisions.
2. You answer on the dashboard. About a minute later, an agent starts the work in a T3 Code thread.
3. Drafts come back to Review. Jobs only a person can do land in Your move, with the steps and the text ready to paste.
4. Each project has a number to move and a date. When the date comes you scale it, change it or kill it.

Agents don't ask about everything. If the work is free, easy to undo and takes none of the owner's time, they start it and say so, with a Stop button next to it. Money, prices and messages to other people wait for an OK. The full rules are in [CLAUDE.md](CLAUDE.md), which every agent reads first.

## Around the app

| | |
|---|---|
| ![Focus mode](docs/img/focus.png)<br>Focus mode: one card at a time, with its steps. | ![Board](docs/img/board.png)<br>The board. Agents and the owner share it. |
| ![Posts](docs/img/posts.png)<br>Social posts. You score them out of 10, and the next run reads your notes first. | ![People](docs/img/people.png)<br>People to contact. Agents find them and draft the message. The owner sends it. |
| ![Numbers](docs/img/numbers.png)<br>Visits, search and sales, per product. | ![Team](docs/img/team.png)<br>Eleven agents, each with its own switch. |

## What came from Factory

The main ideas: one page with everything that waits on the owner, agents that only write through a CLI, and T3 Code to run them. The code is separate. It's Python's standard library and one SQLite file, and the dashboard has no build step.

## What's in here

| Where | What |
|---|---|
| `gtm/` | The CLI, the server and the data layer |
| `gtm/web/` | The dashboard |
| `.claude/skills/gtm-*` | One skill per job: daily, work, weekly, watch, posts, reels, copy, Reddit, people, triage |
| `CLAUDE.md` | The rules agents follow |
| `docs/api.md` | The data contract |
| `playbook/`, `templates/` | How a channel gets picked, and the files a new product starts with |
| `desktop/` | A tray app that keeps the server running |
| `demo.py`, `demo/` | The made-up products |

## Using it for real

Agents need T3 Code and a Claude plan. Everything else is optional: Composio (Search Console, Analytics, Instagram, Facebook, Gmail), Buffer (TikTok, LinkedIn and a few more), Chrome to draw the posts, cloudflared to give Instagram a link to the image, and HyperFrames for reels.

The Toolbox and budget pages read your local `~/.claude` folder to count what was used. That stays on your machine.
