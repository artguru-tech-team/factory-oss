# Setup in detail

Requirements, the Claude Code plugin and its agent skills, and other agent harnesses. The short version is in the [README](../README.md#quick-start).

## Install

Python 3.10+ with the standard library; PyJWT for the Cloudflare Access check and `cryptography` for the phone app's Web Push signing (`pip install pyjwt cryptography`). `gh` logged in, and `git`. Optional: the `factory-triage`, `factory-simplifier` and `factory-reviewer` agents are allowed to run the `graft` CLI for code graph search (`npm i -g @nanonets/graft`, then index each product repo per graft's docs); without it they use grep.

```sh
ln -s "$PWD/bin/factory" ~/.local/bin/factory   # or run bin/factory, or python3 -m factory
factory doctor                                    # says exactly which source is missing
```

### Agent skills

Agents work with the factory through five skills, five sub-agents, and a merge-gate hook, bundled as a Claude Code plugin (`v1.1.0`). Install it from your clone, inside Claude Code:

```
/plugin marketplace add /path/to/your/factory/clone
/plugin install factory@factory
```

| Skill | Needed for | Bundled |
|---|---|---|
| `factory` | Every agent session on a planned project: plans, updates, `factory ask` and answers | yes |
| `factory-policies` | Prototype-first feature builds and the mandatory PR review loop (plus `BRIEF.md` and `RESULT.md` templates) | yes |
| `release-manager` | Daily releases: `factory release plan` messages tell the release thread to follow it. Product-specific steps come from a `RELEASE.md` in each product repo (the skill lists what it holds) | yes |
| `intake` | The agent in the team's WhatsApp and Telegram groups: checks a report, asks the team for the missing piece, files it with `factory intake file` | yes |
| `implement` | Building a spec issue with agents through `factory implement`: commands in order, stages, and what to do on a failed decomposition, a conflict that reached the owner, a stuck builder or a stalled review | yes |
| a short-video skill | The release comms video; without one, jobs send with a static card | no, optional |

Plugin `1.1.0` adds the `factory-policies` skill, the six factory sub-agents in `agents/` (`factory-triage`, `factory-prototyper`, `factory-design-reviewer`, `factory-builder`, `factory-simplifier`, `factory-reviewer`), and a `PreToolUse` hook in `hooks/` (`merge_gate.py`) that blocks `gh pr merge` / `gh api .../pulls/<n>/merge` in `Bash`, and T3 Code's `pull_request_merge` tool, unless the exact head SHA carries a `factory/review=success` commit status from a trusted GitHub login. Trusted logins come from `FACTORY_REVIEW_TRUSTED` (comma-separated), else `factory config get review.trusted` (comma-separated), else `gh api user -q .login`. A `pull_request_merge` call must name `repository`, `number` and the PR's current full `expectedHeadSha`; with `stack` or `auto` it is refused. The gate looks up every PR on GitHub, so it also refuses a T3 Code merge on a GitLab project: it cannot verify the review there. Merges made through the PowerShell tool are not checked. A GitHub branch protection rule or ruleset requiring the `factory/review` status is the server-side control for what the hook cannot see.

The Skills view on the dashboard lists every skill installed on the machine (`~/.claude/skills`, `~/.agents/skills`, plugins) and how often Claude Code sessions call it. `factory/skills_groups.json` only sorts them into groups for that view; it installs nothing.

#### Other agent harnesses

The plugin installs into Claude Code only. Harnesses that load `SKILL.md` folders get the skills by symlinking each folder under `skills/` (`factory`, `factory-policies`, `implement`, `intake`, `release-manager`) from the clone into that harness's skill folder, for example `ln -s "$PWD/skills/factory" ~/.agents/skills/factory` (the shared `~/.agents/skills` folder several harnesses read) or into `~/.gemini/skills/` for Gemini-based harnesses; check your harness's docs for its folder. The five sub-agents in `agents/` and the merge-gate hook are Claude Code features: other harnesses do not get them, so nothing stops a `gh pr merge` they run. The factory's own merge paths still require `factory/review=success` on the exact head: `factory feature` from a trusted login (`review.trusted`, else the gh user); the merge batch (`factory merges`) and the develop-queue recheck (`factory release queue-recheck`, which the release-manager agent runs before its own `gh pr merge`) from any login, unless the repo is listed in `review.ci_creators`, which then also requires the CI review run. For anything else, make `factory/review` a required status check in the repo's branch protection; GitHub then checks that the status exists, not who posted it.
