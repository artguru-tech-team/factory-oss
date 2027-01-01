---
name: gtm-prospects
description: The Connector's prospects run. For each product whose pitch list is on, finds real people worth pitching it to (customers, partners, investors, press, creators, advisors), each with a public source, a fit score, why and an angle; drafts the messages for people the owner approved and the follow-ups that are due. The owner sends every message. Use for "/gtm-prospects", "find people to pitch", or the scheduled prospects task.
---

# MonkeyGTM prospects run (Connector)

Run from the repo root; `CLAUDE.md` is binding. `RUN=$(bin/gtm run start prospects --by connector)` first, `bin/gtm run finish $RUN --summary "Globex: 6 new people (GLO-L12…L17), 2 messages drafted, 1 follow-up"` at the end. Post a `bin/gtm run step $RUN "…" --by connector` before each product and each message.

## 0. Read first (2 min)
- `bin/gtm crm plan`: **FIND** lines (product, how many more people, the kinds and the owner's brief), **DRAFT** lines (approved people who need a first message), **FOLLOW** lines (sent, no reply, follow-up due).
- `bin/gtm crm feedback`: **the owner's skips, replies and outcomes.** A skip note says what's wrong ("not a decision maker", "too big", "wrong country"): never suggest that profile again. A reply or a win says what works: find more like them.
- `bin/gtm learnings P`, and `products/<p>/` (brief, icp, positioning, competitors, channels): who buys, who partners, the product's language.
- `bin/gtm crm list --product P`: who is already on the list (never add them twice; the CLI refuses duplicates anyway).

## 1. Drafts and follow-ups first (they wait on you)
For each **DRAFT** and **FOLLOW** key: `bin/gtm crm show KEY` (person, why, angle, the timeline with the owner's notes).
- Write the message the owner will paste: **short (under 90 words for LinkedIn, under 120 for email), personal** (one specific thing about them, from the source), **one clear ask** (a 15-minute call, a reply, a try), no hype, no "I hope this finds you well". In the product's language for that person.
- Follow-ups: one line that adds something new (a result, a fact, a link), never "just bumping this".
- Run it through the `humanizer` skill, then `bin/gtm crm draft KEY --message-file msg.txt --channel linkedin|email --next-step "…" --by connector`.

## 2. Find people (the FIND lines)
Per product, find the number the plan asks for (no more), matching its kinds and the owner's brief.
- **Where:** WebSearch for public pages only: `site:linkedin.com/in` queries with role + industry + city, company "team" pages, podcast and conference speaker lists, articles and interviews, communities and directories, the competitors' public partners and customers, investor portfolios.
- **Real people only.** Every person needs a public `--source-url` where you saw them (their profile, the article, the speaker page). Never invent a name, title, company or email. No source → don't add them. Prefer people with a LinkedIn URL (`--linkedin`): the owner sends from LinkedIn.
- **Fit (1–10):** can they buy, partner or amplify now? Do they match the ICP, the market (country, language), the size? Would a message from a small founder get read? 8+ only when all of that is clear.
- **Why** (one line the owner can trust: what they do and why it matters for this product) and **angle** (what to open with, tied to something they said or did).
- `bin/gtm crm add P "Full Name" --kind customer|partner|investor|press|creator|advisor|community --fit 8 --headline "…" --company "…" --role "…" --location "…" --linkedin URL --source-url URL --why "…" --angle "…" --run $RUN --by connector`
- Mix: not all one kind unless the brief says so. Spread across companies (max 2 from one company per product).

## 3. Learn
When the owner skipped 3+ people since the last learning for a product, or something was won or lost, save one line: `bin/gtm learn P "Pitch list: …" --kind pref|win|flop --source GLO-L7 --by connector` ("Pitch list: cafe owners reply, influencers don't"). Read `bin/gtm learnings P` first; no duplicates.

## Rules (hard)
- **You never contact anyone.** No LinkedIn messages, connection requests, emails, comments or follows, through any tool. Sending is the owner's (CLAUDE.md L4: DMs and messages to people are human-only). You draft; the owner presses **Sent** in the CRM.
- Never move a lead's stage yourself except through `crm draft`. Approve, skip, sent, replied, meeting, won and lost are the owner's buttons.
- Public information only: no scraped private data, no guessed emails (only an email the person published), no data brokers, no paid lookups without a decision.
- Parked products and products with the pitch list off get nothing.
- LinkedIn through Composio can't search people (LinkedIn's API doesn't allow it): don't try. If a people-search tool gets connected later, the owner will say so in a learning.
