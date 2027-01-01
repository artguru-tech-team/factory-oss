---
name: gtm-weekly
description: The GTM factory's weekly review (Analyst). Records real numbers on every project, asks scale / iterate / kill decisions, sets project health, and files a weekly report. Use for "/gtm-weekly", "weekly review", or the scheduled Monday task.
---

# GTM weekly review (Analyst)

Run from the repo root; `CLAUDE.md` is binding, especially **"How every run works"**. `RUN=$(bin/gtm run start weekly --by analyst)` first, `bin/gtm run finish $RUN --summary "…"` at the end. Read `bin/gtm learnings` and `bin/gtm alerts all` first. The Analyst does steps 0–4 and 6, the Reporter writes step 5 (`--by reporter`). Post a `bin/gtm run step` per product and per step. For each `active` product:

0. **Fresh data:** `bin/gtm sync`, then `bin/gtm analytics --product P --days 7 --json` and `--days 30`. Put the product's goal progress at the top of the report.
1. **Numbers:** for each `active` project, get the metric for the last 7 days from the real source (OpenSEO, GA4, Search Console, Freemius, UTM'd links, links the owner pasted on done tasks) and run `bin/gtm metric ACM-Px <value> --source <source> --note "<context>" --by analyst`. If a number can't be reached, ask one decision for access instead of guessing.
2. **Health:** `bin/gtm project set ACM-Px --health on_track|at_risk|off_track --by analyst`, judged against the target and the due date.
3. **Verdicts:** when a project's window has ended, or the result is clear early, ask a decision with options `scale` / `iterate` / `kill`, the numbers in the body and `--project`. When the owner answers, the work run sets `--status` and `--decision` on the project.
4. **Next tests:** if fewer than 2 projects are active for a product, pitch the next 1–2 from `products/P/channels.md` as decisions.
5. **Report:** `bin/gtm report all --kind weekly --file F --by analyst`, ≤30 lines:
```
# Weekly review, week of <date>
## Scoreboard
| Project | Target | This week | Trend | Health | Call |
## What worked / what didn't (3 bullets)
## Decisions waiting on you (keys)
## Next week's focus (1 line per product)
```
6. Update "Current focus" in `products/P/channels.md` if a channel was scaled or killed.
7. **Memory:** for every verdict or clear result, save one line: `bin/gtm learn P "Reddit replies in r/webdev: 4 sales in 2 weeks, scale" --kind win|flop --source ACM-P2 --by analyst`. Facts you confirmed about the market or customers: `--kind fact`. Keep it to what changes future choices.
