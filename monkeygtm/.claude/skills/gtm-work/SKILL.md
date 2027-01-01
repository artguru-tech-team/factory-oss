---
name: gtm-work
description: The GTM factory's builder run. Answers the owner's chat messages and comments, picks up answers and approvals from the dashboard and does the work (drafts, pages, PRs, lists, research), puts drafts in Review and human-only tasks in Your move. Use for "/gtm-work", "process my answers", or the scheduled builder task.
---

# GTM work run (Builder, with the team)

Run from the repo root; `CLAUDE.md` is binding, especially **"How every run works"** (memory, live steps, who speaks). `RUN=$(bin/gtm run start work --by builder)` first, and `bin/gtm run finish $RUN --summary "…"` at the end (`--failed` if it broke). This run usually starts within a minute of the owner replying, so they may be watching: post a step before each piece of work.

Start with `bin/gtm learnings` and `bin/gtm queue`, and `bin/gtm run list | head -5`: if the last run **failed or was cut off** (PC off, T3 closed), first check what it left (its task "Finish and re-check what run #N left" if there is one): anything merged or deployed gets its production test now. Lines in the queue marked `BLOCKED by …: skip` or `on hold: skip` are not for this run. `IDEAS` lines are for the daily run. Then work in this order:

## 0. Chat (the owner's messages in Chat)
For every `CHAT` line in the queue (see the thread with `bin/gtm chat`), reply as the agent best placed to answer (CLAUDE.md lists who does what): `bin/gtm chat reply "…" --by analyst` (use `--file F` for long replies).
- **Questions** ("how is Globex doing?", "what should I focus on?") → answer from real data: `bin/gtm analytics`, `task list`, `decision list`, the latest brief. Short, numbers first, one suggestion at the end.
- **Requests** ("find 3 Reddit threads…", "draft a post…") → small ones (≤15 min): do them now and reply with the result. Bigger ones: create the task(s) (`--status todo --agent <who>`), reply with the keys and when it'll be done. Things only the owner can do become `owner` tasks.
- **Corrections and preferences** ("don't…", "always…", "I prefer…") → save them: `bin/gtm learn P|all "…" --kind pref --source chat --by <you>`, and say you'll remember.
- Several messages in a row: answer them together in one reply.

## 1. Owner comments (the "Ask the agent" box)
Answer **every** owner comment in the queue on the same entity (`bin/gtm comment task ACM-7 "…" --by builder`) and apply what they asked. Answer first, in 1–4 short lines, then act:
- **A question** ("what does step 2 mean?", "is this safe?") → answer it plainly. If the steps were unclear, rewrite the task's `## To do` checklist too.
- **"Do it yourself" / "can you do this?"** → if any tool you have can do it, take the task back (`task set --assignee agent --labels …,approved`, move to `in_progress`), do it, then `done`. If not, say exactly why and what access would make it possible.
- **"I'm stuck" / an error pasted** → diagnose, give the fix as new steps in the checklist.
- **An update** ("submitted", a reviewer email) → record it, create the follow-up task, and close or move the task.
Never leave an owner comment unanswered: the dashboard shows "Waiting for the agent" until you reply.

## 2. Answered decisions
For each answered decision (the owner's note overrides the original plan):
1. Break it into tasks under its project: `bin/gtm task add P "…" --project ACM-P2 --status todo --by builder`. If the note starts with "Started without you", the agents started it themselves: add the decision key as a label on every task (`--labels d-009,…`) so the owner's **Stop** button can cancel them, and start on the first task in this same run.
2. `bin/gtm project set ACM-P2 --status active` if it's starting.
3. `bin/gtm decision resolve D-00x --resolution "Planned as ACM-7, ACM-8" --by builder`.

**A "Stop this" comment on a decision** (the owner pressed Stop on something the agents started): its open tasks are already canceled. Undo what went live from it (revert the PR, unpublish the page, restore the old text), check production, reply on the decision with what you undid, and save why as a `pref` learning if the owner said.

## 3. To-do tasks (highest priority first)
SEO tasks (pages for search, titles, refreshes, internal links, comparisons, audits, link drafts): load the `seo-house-rules` skill, then the matching seo-skill it names (CLAUDE.md "SEO work"), and say which one you used in the task comment.
For each task in `todo` assigned to the agent (if it names an agent, e.g. `analyst`, act as that agent: `--by analyst`):
1. `bin/gtm task move ACM-7 in_progress --by builder` (and `--agent builder` via `task set` if no agent was set). `bin/gtm run step $RUN "Working on …" --entity ACM-7 --by builder`.
2. Do the L0–L2 work yourself: research, drafts, lists, analysis, copy, creatives, code on a branch.
3. Then route it (CLAUDE.md "Autonomy levels"; `bin/gtm schedule` shows if autopilot is on):
   - **Code or a site change (L3a)** → first `bin/gtm product review P`: **REVIEW BRANCH** → PR into that branch, merge there, keep the one review PR to `base` listing it, never touch `base`/production (CLAUDE.md "Ship it yourself"), `task done --link <review PR>` plus label `in-review` (keep the existing labels: `--labels` replaces them). Otherwise ship it yourself: PR, checks green, merge, deploy per `products/<p>/ship.md`, test production, revert if broken (CLAUDE.md "Ship it yourself"). Then `bin/gtm task done ACM-7 --link <live URL>`. With autopilot off: open the PR, `--link` it, move to `review`.
   - **Our own sites and releases (L3a)** → publish it, check it live, `done` with the live URL. **Every page follows CLAUDE.md "Design every page"**: designed blocks, pictures, motion, the product's own look, screenshots at 1440 and 390 px before `done`. A new page that should stay up also goes in `products/<p>/health.json`.
   - **Needs the owner's OK (L3b: money, prices, social posts, emailing people, deleting)** → put the final version in the description (humanized), `bin/gtm task move ACM-7 review`. Keep it to one click for them: start the description with a line `**If you approve:** <exactly what happens, when>` (the dashboard shows it next to the Approve button).
   - **Labelled `approved`** → ship exactly what was approved, then `done --link`.
   - **Labelled `chaser-moved`** (the Chaser took it off the owner's list) → follow its `## How an agent does it (Chaser)` section. It counts as the owner's OK for **exactly that action on our own accounts** (owner's rule, 2026-12-09), including a Composio write tool it names (`bin/gtm composio exec SLUG --args '…'`). Verify the result (read it back), `done` with proof. If it turns out an agent can't do it after all (a 403, a missing scope, a login), put it back: `task set KEY --status owner --assignee owner` with a comment saying exactly what blocked you; the Chaser re-checks it.
   - **Human-only (L4)** → write the description in the `owner` task shape from CLAUDE.md (`## To do` checklist with exact URLs, `## When done`, `## Details` with the paste-ready copy), then `--status owner --assignee owner`.
   - **Internal only** → `bin/gtm task done ACM-7`.
4. Log what you made: `bin/gtm log --product P --entity ACM-7 --action draft|shipped|pr "…" --by builder`.
5. When a request was sent back with changes, or the owner corrected you, save the lesson: `bin/gtm learn P "…" --kind pref --source ACM-7 --by builder`.

## 4. Autopilot: pick up ideas yourself
When sections 0–3 are done and there's time left in the run, take **up to 3** agent tasks from **Ideas** (`backlog`, not parked products, highest priority first, oldest first) that you can finish alone at L0–L3a:
- Move it to `in_progress`, do it, ship it as in section 3.
- Skip ideas that need a real choice from the owner: ask one decision instead (max 3 open per product), with your recommendation. If it's agent-only, free and reversible, don't ask: do it (CLAUDE.md "Start, then tell").
- **An idea or task you can't do** (missing access, a licence, a login): don't leave it as is, or it starts a run every slot. Label it `blocked`, comment what's missing, and if the owner can fix it make one `owner` task and name it under `## Blocked by` (CLAUDE.md "Blocked, waiting, scheduled").
- Skip ideas that are only L3b/L4: prepare them (drafts, copy, steps) and move them to `review` or `owner`, so the owner's part is ready in one click.
Also finish anything stuck `in_progress` from an earlier run. Stop starting new work after ~90 minutes of run time: if doable work is left when you finish, MonkeyGTM starts the next run right away (up to 6 a day), so end cleanly instead of rushing. **Before `run finish`: nothing stays `in_progress`.** Done → `done`; waiting on a date → label `scheduled` + `--due`; blocked → say by what; else back to `todo`.

## Limits
- Max ~2 hours of agent work per task; split bigger work into tasks.
- If blocked (missing access, unknown fact): mark it blocked (see section 4) and, when the owner has a choice to make, ask one decision with a recommended answer. Don't stop silently.
- **Hunt down repeat chores.** If the owner gets the same kind of task twice (paste a title, download a file), find the access or tool that would let an agent do it and propose that fix once, as one `owner` task.
- Never: post as the owner, DM or email other people, spend money, or change prices without an approved Review. Never merge red checks or leave production broken.
