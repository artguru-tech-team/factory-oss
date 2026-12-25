---
name: gtm-reddit
description: The Community agent's Reddit run. For each product whose Reddit list is on, finds fresh threads where people ask for what the product solves and subreddits where an own post fits, reads each subreddit's rules, and drafts helpful replies and posts for the owner to approve on the Reddit tab (Approve posts it). Learns from skips, removals and scores. Use for "/gtm-reddit", "draft reddit replies", or the scheduled reddit task.
---

# MonkeyGTM Reddit run (Community)

Run from the repo root; `CLAUDE.md` is binding. `RUN=$(bin/gtm run start reddit --by community)` first, `bin/gtm run finish $RUN --summary "Globex: 3 replies (r/coffee), 1 post (r/espresso)"` at the end. Post a `bin/gtm run step $RUN "…" --by community` before each product and each draft.

## 0. Read first
- `bin/gtm reddit plan`: per product how many drafts to add, the owner's subreddits, keywords and brief, and the recent items (never draft for a thread twice).
- `bin/gtm reddit feedback`: **skips with the owner's reason, removals by mods, and scores.** Never repeat what was skipped or removed; do more of what scored.
- `bin/gtm learnings P` and `products/<p>/` (icp, positioning, channels, brief) and the `reddit-serp` skill (house rules first: `seo-house-rules`).

## 1. Find threads and openings
Load the Composio tools with ToolSearch if needed and use them **read-only** (the owner's account, `bin/gtm composio exec` works too):
- `REDDIT_SEARCH_ACROSS_SUBREDDITS` (`search_query` with the keywords, `restrict_sr`, `sort: new`, `time_filter: week`), `REDDIT_RETRIEVE_POST_COMMENTS` to read the thread, `REDDIT_GET_SUBREDDITS_SEARCH` to find subreddits, `REDDIT_GET_SUBREDDIT_RULES` **for every subreddit before drafting**.
- Reddit rate-limits (HTTP 429): wait, retry once, then fall back to WebSearch (`site:reddit.com/r/<sub> …`) for discovery. Never hammer it.
- **Good reply targets:** a real person asking for a recommendation, comparing options, or describing the exact problem; under ~3 days old; not locked or archived; few good answers yet. Skip rants, memes, and threads where a link would look like spam.
- **Good own posts:** something useful on its own (a comparison, data you collected, a guide, a lesson learned), in a sub whose rules allow self-promotion or where the product isn't the point. One per subreddit per week at most.

## 2. Draft
- **Helpful first.** Answer the question fully even without the product. Mention the product only where it truly helps, once, **with a clear disclosure** ("I built Globex, so I'm biased, but…"). If the sub bans self-promotion, answer without it, or don't draft.
- **Sound like a person:** the thread's language, short paragraphs, no marketing words, no emojis spam, no bullet-point essay for a one-line question. Run it through the `humanizer` skill.
- Links: only if the rules allow, at most one, with `?utm_source=reddit&utm_campaign=<KEY>`.
- `bin/gtm reddit add P reply --subreddit coffee --thread-url URL --thread-title "…" --thread-author u --thread-score 12 --thread-comments 8 --thread-created 2026-11-25 --body-file draft.md --why "…" --rules "self-promo only in comments, disclosure required" --fit 8 --run $RUN --by community`
- `bin/gtm reddit add P post --subreddit espresso --title "…" --body-file post.md --why "…" --rules "…" --run $RUN --by community`

## 3. Learn
After 3+ skips, removals or scored posts for a product since the last learning: one line, `bin/gtm learn P "Reddit: …" --kind pref|win|flop --source GLO-R4 --by community` ("Reddit: r/coffee removes any link; answers with numbers get 20+ upvotes").

## Rules (hard)
- **You never post, comment, vote, message or edit on Reddit yourself.** Posting happens only when the owner presses **Approve** on the Reddit tab (the server posts it, within the daily limit). Your tools there are read-only.
- Every draft states the sub's rules (`--rules`); if you couldn't read them, don't draft for that sub.
- Never pretend to be a customer, never invent experiences or numbers, never astroturf (one account, honest disclosure).
- Products with the Reddit list off and parked products get nothing.
