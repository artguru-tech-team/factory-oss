<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/brand/lockup-horizontal-on-dark.svg">
    <img alt="factory" src="docs/brand/lockup-horizontal.svg" height="56">
  </picture>
</p>

<p align="center">
  One page for the owner of an AI software factory: what waits on you, where every project stands, what each agent is doing, and what it costs.
</p>

<p align="center">
  <a href="https://github.com/artguru-tech-team/factory-oss/actions/workflows/tests.yml"><img alt="tests" src="https://github.com/artguru-tech-team/factory-oss/actions/workflows/tests.yml/badge.svg"></a>
  <a href="../../releases"><img alt="release" src="https://img.shields.io/github/v/release/artguru-tech-team/factory-oss"></a>
  <a href="LICENSE"><img alt="license: MIT" src="https://img.shields.io/badge/license-MIT-blue"></a>
</p>

<p align="center">
  <a href="#quick-start">Quick start</a> ·
  <a href="#your-first-feature">First feature</a> ·
  <a href="#how-it-works">How it works</a> ·
  <a href="#documentation">Docs</a> ·
  <a href="../../issues/250">Roadmap</a>
</p>

![The factory dashboard: the owner's inbox on the left, project cards with progress, risk and the latest agent update on the right](docs/img/dashboard.png)

<sub>Screenshot of the validated prototype, with synthetic data.</sub>

## What it does

You run many coding agents across several products. The factory is where they report and where you decide.

- **Inbox.** Agents ask you questions with `factory ask` and add a recommended option. You answer on the page and the factory sends your answer back to the agent's session. Reversible low-risk choices are applied by default and marked as applied. Prod, money, secrets and merges wait for you. [→ Using the dashboard](docs/DASHBOARD.md)
- **Projects.** Build plans with phases and merged PRs, metric loops with a target, and a run lane for bugs. Each card shows if the project is on track, at risk or off track, and the last agent update. [→ Commands](docs/COMMANDS.md)
- **Features from idea to release.** `factory feature "<idea>"` runs a prototyper, waits for your validation, runs a builder and a reviewer, then waits for your merge answer and publishes a GitHub Release. [→ Features](docs/COMMANDS.md)
- **Agents and costs.** What each agent is doing, its success rate, and token use per agent and per provider (Claude, Antigravity, OpenCode) over 24 h, 7 d and 30 d. The Org chart shows the factory's own agents (supervisor, product manager, release manager and others): who each reports to, when it runs, its command, and whether it is ok, late or failing.
- **Releases and merges.** A daily release manager, and one merge question each weekday that covers every review-clean PR, so you answer once a day instead of once per PR. [→ Releases and merges](docs/RELEASE.md)
- **More lanes.** A product manager view and growth experiments are on for every product (turn growth off with `factory pack off growth --product <id>`). A go-to-market pack, support digests from Chatwoot and error sweeps from Sentry and SigNoz stay off until you configure them. [→ Agent lanes](docs/LANES.md), [support lanes](docs/SUPPORT.md)

It is plain Python with the standard library, a JSON state folder and one static HTML page. It needs no database and no build step for the page.

## Quick start

You need Python 3.10+, `git`, and the GitHub CLI (`gh`) logged in.

```sh
git clone https://github.com/artguru-tech-team/factory-oss.git factory && cd factory
python3 -m pip install -r requirements.txt          # PyJWT and cryptography
mkdir -p ~/.local/bin && ln -sf "$PWD/bin/factory" ~/.local/bin/factory
export PATH="$HOME/.local/bin:$PATH" FACTORY_HOME=~/.factory   # add this line to your shell profile
factory --help                                      # prints the command list if the link and PATH are right
```

If `pip` refuses with `externally-managed-environment`, run `sudo apt install python3-jwt python3-cryptography` on Debian or Ubuntu. With Homebrew Python on macOS, run `python3 -m pip install --user --break-system-packages -r requirements.txt`.

Add a product and let `factory doctor` tell you what is still missing:

```sh
factory product set acme --name Acme --repo you/your-repo
factory doctor                                      # each failing check says what is wrong
factory build && factory serve                      # listens on 127.0.0.1:3045 only
```

Open `http://127.0.0.1:3045/?k=$(cat ~/.factory/.key)`. The `?k=` key protects the page on this machine. To reach it from your phone or another computer, put it behind a login. [Server, API and hosting](docs/SERVER.md) shows the Cloudflare Access setup.

> [!NOTE]
> Today every command refuses to run without `FACTORY_HOME` unless it runs from the original instance's live checkout. That is why the quick start exports it. The [stranger test](docs/plans/stranger-test.md) lists this and the other known first-run gaps.

### Agent skills

Agents learn the CLI from a Claude Code plugin in this repo: five skills, six sub-agents and a hook that blocks `gh pr merge` until the PR head has passed review. Inside Claude Code:

```
/plugin marketplace add /path/to/your/factory/clone
/plugin install factory@factory
```

Claude Code needs `FACTORY_HOME` in its environment too, or the merge-gate hook refuses every merge. Other harnesses that read `SKILL.md` folders can use the skills through a symlink, for example into `~/.agents/skills`. [Setup in detail](docs/SETUP.md) covers every skill and harness.

## Your first feature

Without the T3 Code app, agents run as headless Claude Code sessions (`claude -p`, logged in):

```sh
factory config set runner.backend claude            # the default, t3, needs T3 Code
factory project add web --product acme --kind build --name "Website"
factory feature "Add a dark mode toggle to the settings page" --repo you/your-repo --project web
factory feature advance --all                       # moves each feature one stage; put it in cron
```

The feature stops twice for you. The first stop is the prototype validation, and the second is the merge. Both appear in the inbox on the page. In the stranger test, one feature went from idea to a GitHub Release on a fork in 21 minutes.

## How it works

```
agents ──factory CLI──▶ ~/.factory/*.json ──factory build──▶ factory.html ──factory serve──▶ you
   ▲                                                                                        │
   └──────────────────────── your answers, through the relay ◀──────────────────────────────┘
```

- **Agents write only through the CLI.** No agent edits the JSON files. Every write is atomic and holds one lock. [State and events](docs/STATE.md) lists each file.
- **The page is built from the state.** `factory build` fills `template/factory.html`. The server serves it and saves your answers.
- **Answers go back to the agent.** With T3, the relay pushes each answer into the agent's thread through a webhook, and undelivered messages wait in an outbox. With the `claude` backend, `factory feature advance` reads your decision and starts the next agent.
- **T3 Code is optional.** With T3, the factory also reads its agent list, threads and token use. Without it, those views stay empty and features run on the `claude` backend.

The design decisions behind this are in [`docs/adr/`](docs/adr/README.md).

## Documentation

| Read this | To |
|---|---|
| [Setup in detail](docs/SETUP.md) | install the plugin, skills, sub-agents and merge gate, or use another agent harness |
| [Commands](docs/COMMANDS.md) | see every `factory` command, and how an agent should use the CLI |
| [Configuration](docs/CONFIG.md) | set config keys and defaults, and give teammates roles |
| [State and events](docs/STATE.md) | find what each file in `~/.factory` holds, and read the event log |
| [Using the dashboard](docs/DASHBOARD.md) | use the inbox, snooze, and the + Idea menu |
| [Server, API and hosting](docs/SERVER.md) | run `factory serve`, call its HTTP API, use the phone app, and run a live instance with cron |
| [Releases and merges](docs/RELEASE.md) | run the daily release manager and the merge batch |
| [Agent lanes](docs/LANES.md) | turn on the product manager, growth agent, GTM pack and weekly retro |
| [Support lanes](docs/SUPPORT.md) | set up support digests, the support sweep and the weekly bug summary |
| [Office](docs/OFFICE.md) | show your agents at work on a public page |
| [Instances](docs/INSTANCES.md) | run several factories on one machine |
| [Scheduled jobs](docs/CRONS.md) | see every cron job and what it does |

The validated prototype is [`prototype/factory.html`](prototype/factory.html) (synthetic data). The page's design rules are in [DESIGN.md](docs/DESIGN.md), the product context in [PRODUCT.md](docs/PRODUCT.md), the data contract in [DATA.md](docs/DATA.md) and the validated decisions in [DECISIONS.md](docs/DECISIONS.md). `factory --help` and `factory <group> --help` print the command list from the code.

## Contributing

Bugs and ideas go in [issues](../../issues), and the public roadmap is [issue #250](../../issues/250). [CONTRIBUTING.md](CONTRIBUTING.md) explains how to run the tests and how pull requests close issues.

## License

[MIT](LICENSE)
