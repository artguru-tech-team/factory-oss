---
name: gtm-watch
description: The Analyst's watch run. Digs into the alerts the morning scan raised (big jumps or drops in traffic, search, sales, failing data sources, goals falling behind), finds the cause and acts on it with tasks, decisions or a note to the owner. Use for "/gtm-watch", "why did X jump", or the scheduled watch task.
---

# GTM watch run (Analyst)

Run from the repo root; `CLAUDE.md` is binding, especially **"How every run works"**. `RUN=$(bin/gtm run start watch --by analyst)` first, `bin/gtm run finish $RUN --summary "N alerts: …"` at the end.

Every morning the server pulls fresh numbers and compares the last 7 days with the 7 before. Anything big becomes an alert: `bin/gtm alerts`. Read `bin/gtm learnings` first, then for each open alert (post a `bin/gtm run step` per alert):

1. **Find the cause, from data.** Use `bin/gtm analytics --product P --days 14 --json`, and read-only Composio tools through `bin/gtm composio exec` for detail: Search Console queries and pages (which query or page moved?), GA4 landing pages and sources (where did the visitors come from?), Freemius (installs, sales). Check Activity for what the team shipped around that date (`bin/gtm log` lines, done tasks).
2. **Act, in proportion:**
   - **A good jump** (new queries, a page taking off, a referral) → ride it: a `todo` task to double down (e.g. "Write 2 pages for the queries 'X', 'Y' that started ranking", `--agent builder`), or a decision if it needs the owner's choice.
   - **A drop** → name the likely cause; if it's fixable by an agent, a `todo` task; if it needs the owner, an `owner` task in the CLAUDE.md shape, or a decision.
   - **A failing source** → try `bin/gtm sync --source ID` once; if it still fails, an `owner` task with the exact fix (reconnect link, which key).
   - **A goal behind pace** → a decision with 2–3 ways to catch up, each with effort and expected impact.
   - **Noise** (tiny numbers, a one-day spike, a known cause) → dismiss it with the reason.
   - **A page that's down** isn't an alert: the production check (`bin/gtm health`) already made a priority-1 `Fix:` task for the Builder. If a drop lines up with one, say so in the alert note.
3. **Close it:** `bin/gtm alerts done ID --note "Cause: …; did: ACM-12" --by analyst` (or `alerts dismiss ID --note "…"`).
4. **Remember:** if you learned something durable ("Globex traffic comes from Google Images, not web search"), `bin/gtm learn P "…" --kind fact --by analyst`.

If something is worth the owner knowing today, say it in Chat in 2–3 lines with numbers (`bin/gtm chat reply "…" --by analyst`). Don't post when nothing changed.

Never publish, post, email or spend in this run.
