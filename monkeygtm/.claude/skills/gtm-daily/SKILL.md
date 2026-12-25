---
name: gtm-daily
description: The GTM factory's morning run. Scout pulls fresh signals, Strategist pitches 1–3 ideas as decisions in the owner's inbox, Reporter files a short daily brief. Use for the daily GTM run, "/gtm-daily", "give me ideas for X", or the scheduled morning task.
---

# GTM daily run (Scout → Strategist → Reporter)

Run from the repo root; `CLAUDE.md` is binding, especially **"How every run works"**. `RUN=$(bin/gtm run start daily --by scout)` first, and `bin/gtm run finish $RUN --summary "N signals, N pitches"` at the end (`--failed` if it broke). Work on every `active` product (`bin/gtm product list`), or only the one the owner named. Each section is one agent: act with its `--by` and post `bin/gtm run step $RUN "…" --by <agent>` as you go (e.g. "Scanning r/webdev for Acme").

## 0. Catch up
- If `bin/gtm queue` has CHAT, COMMENT, DECISION or doable TASK lines, run the `gtm-work` skill first.
- **Re-check what's on hold, once a day:** every task labelled `blocked`, `waiting` or `scheduled`, and every one with a `## Blocked by` section. Still held → leave it. Free now → remove the label and put it in `todo`. Held by the owner for 3+ days → look for a way around (another tool, another access) before waiting longer.
- **Sweep stale reviews, once a day:** every task in `bin/gtm task list --status review` that has waited more than 3 days:
  - **Our own site or code** (a page, a post on our own site, an SEO fix, a PR: L3a) and `bin/gtm schedule` says autopilot on → it never needed the owner. Comment "L3a under autopilot: shipping it myself (it waited N days)" and move it to `todo`; the next work run ships it the "Ship it yourself" way.
  - **Superseded** (a newer task covers it, the moment passed, the page changed) → `task move KEY canceled` with a comment saying what replaced it.
  - **A real L3b** (money, prices, social posts, messages to people, deleting, legal claims) → leave it in Review, but make sure its description starts with `**If you approve:** …` (add it with `task set --description-file`), so it clears in one tap in Rapid fire.
- `bin/gtm learnings P` (never pitch something listed under "didn't work" again without a new angle; follow every rule), `bin/gtm alerts all`.
- Read `products/P/` (brief, icp, positioning, channels), `bin/gtm project list --product P`, `bin/gtm decision list --product P`, `bin/gtm task list --product P`, and the last 3 `signals/*-P.md`.

## 1. Scout → `signals/YYYY-MM-DD-P.md`
What **changed** since the last run, from whatever is reachable (say which sources failed):
- Own data: run `bin/gtm sync`, then `bin/gtm analytics --product P --days 7` and `--days 30`. Note big moves (±20%) and failed sources. Results due on running projects: record them with `bin/gtm metric`.
- Community: new threads where the ICP asks for what the product solves (URL + the exact question).
- Competitors: launches, pricing, new pages, active ads.
- Search: new keyword or results-page openings.
Each signal: one line, a source URL, "so what" in ≤15 words. 5–15 max.

## 2. Strategist → start, ask, or queue
For SEO openings, plan with the seo-skills (CLAUDE.md "SEO work"): `customer-journey` and `reddit-serp` for what people search and ask AI, `blitz-seo` to pick one money page per product, `vs-and-alternatives` for competitor pages. Name the skill in the idea or task.
Sort every idea by who it needs (CLAUDE.md "Start, then tell"):
- **Agent-only, free, reversible, one task** → a `todo` task. No decision.
- **Agent-only, free, reversible, a project or weekly effort** → `bin/gtm ask … --reco a --auto`: it starts now and the owner can Stop it. Max 2 per product per week.
- **Needs the owner** (money, prices, social posts, their time, a real fork in strategy) → a normal decision, max 3 open per product. A mixed idea: start the agent part, ask only the owner's part.

**Keep Ideas full.** `bin/gtm ideas` must show **5 ready ideas for every active product** when this run ends. For each missing one: `bin/gtm task add P "<verb + outcome>" --description-file F --priority 1-3 --by strategist` (status `backlog`), where F says what gets made, where it goes, what "done" looks like, and which number it should move. Only ideas an agent can finish alone at L0–L3a, ranked by how much they move the product's goal; take them from today's signals, the search data, the competitors file and the wins in `learnings`. An empty Ideas list means the afternoon runs have nothing to do.

**A product with no goal** (`bin/gtm ideas` says so): ask one decision with 2–3 goals built from its real numbers (metric, target, date), recommend one.

Normal decisions are for the best impact-to-owner-time ideas, tied to the focus channels or a running project:
`bin/gtm ask --product P --title "<action, ≤10 words>" --body-file F --option … --reco … --why "…" --effort "You: X min · Agents: Y h" --impact "… (guess)" --project ACM-Px --by strategist`
- The body: what gets made, where it goes, how it's measured, what's L3/L4.
- A project that needs a call (scale / iterate / kill) gets a decision with those options.
- **Before pitching a channel or a launch, check the playbook** (a growth-playbook MCP, if one is connected, read-only) with a generic question ("launch a free WordPress plugin", "grow an Instagram account from zero"). Use what fits, and cite it in the body as `Playbook: <passage summary> (<source URL>)`. Our own numbers beat the playbook. If the tool isn't there (not signed in), skip it; don't stop.

## 3. Reporter → `bin/gtm report all --kind daily --file F --by reporter`
≤20 lines:
```
# Daily brief, <date>
**Waiting on you:** N (D-…, ACM-… in Review, ACM-… Your move)
## What changed
- 3 bullets max
## What the agents did
- from the Activity feed since yesterday
## Started without you
- D-0xx title (press Stop on Home to undo), or "nothing"
## Today's one thing
- line 1 of `bin/gtm focus`: the item that unblocks the most, with its key and minutes
```

This run plans; the work runs that follow it ship. Never post, email or spend in this run.
