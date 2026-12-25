# The operating loop

## 1. Facts first
Every agent reads `products/<name>/` before producing anything. If `icp.md` or `positioning.md` is thin, fix that before making content. Generic inputs produce generic output.

## 2. Research
- **Competitors:** pages, pricing, and how they acquire users (ads running in the Meta Ad Library, Google ads, which pages rank, who links to them, where they launched).
- **Search demand:** keywords, gaps in the search results, and what AI assistants answer for the category's questions.
- **Customer language:** Reddit, reviews, forums, support tickets. Save exact quotes; they become ad copy, headlines and pitches.

Every research file is dated and lists its sources.

## 3. Pick channels
Score each channel with [channel-scoring.md](channel-scoring.md). Run **2–3 channels at a time**, never all of them. Usually one channel ends up driving most growth, and the job is to find it cheaply.

## 4. Run small tests
Every test gets a row in `experiments.md` before it starts:
- **Hypothesis:** "If we do X for audience Y, we get Z."
- **Metric and threshold:** what counts as a win, decided up front.
- **Budget:** time and money, with a hard cap.
- **Window:** usually 2 weeks.

## 5. Measure, then decide
Weekly review: update the ledger, then **kill**, **iterate** or **scale** each test. A test with no decision is not finished.

## Rules
- **Human approval** for anything that goes public, spends money or contacts a person.
- **Never automate community presence.** No bot posting on Reddit or in Discords, no auto-DMs, no fake accounts. AI drafts, a human posts from a real account.
- **No thin pages.** Programmatic SEO only when every page has unique, real data on it.
- **Tracking before spend.** No paid ads until conversions are tracked end to end (UTMs → signup → paid).
- **UTM every link** we place: `utm_source=<channel>&utm_campaign=<experiment-id>`.
- **Humanize** all public copy before it ships.
