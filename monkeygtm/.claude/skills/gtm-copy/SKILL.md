---
name: gtm-copy
description: The Copywriter's job. Writes the script of a reel or post (3 hooks and the pick, the proof beats, the payoff, the call to action, the caption) as a JSON script, checks it with `bin/gtm copy check` until it passes, then hands it to the Editor or Designer. Use before building any reel, for "/gtm-copy", "write the hook", "improve the script", or when a post or reel scored low on its words.
---

# MonkeyGTM copy (Copywriter)

Run from the repo root; `CLAUDE.md` is binding. Act with `--by copywriter`. Inside a reels or posts run, post a
`bin/gtm run step $RUN "Copywriter: script for …, gtm copy check" --by copywriter` before you write.

**Nothing gets built before its script passes `bin/gtm copy check`.**

## 1. Read first
- `bin/gtm posts feedback --reels` (or without `--reels` for image posts): what scored 8+ and the words in those titles; what scored ≤ 5 and the owner's note.
- **`hooks.md` (this folder)**: what makes a hook stop the scroll (platform guidance + practitioner research), the hook shapes and the frame-0 checklist.
- `bin/gtm learnings P` (prefs and flops win over your taste), `.claude/skills/gtm-reels/playbook.md`, `products/<p>/posts.md`.
- The source page of every fact you'll use. Copy numbers from it exactly; keep the URL.

## 2. Write the script
`bin/gtm copy template > state/posts/_work/<run>/<key>/script.json`, then fill it in.
- **3 hooks**, each a different shape, then pick one and say why (`"why"`):
  - *the number that surprises*: "One café grinds 19 kilos a day." / "3 → 100 bags a month."
  - *the question the viewer can't answer*: "Who roasts your favourite espresso?"
  - *the contrast*: "25 settings. You only use 2."
  - *identity* (products people own): "If you know this sound, you're awake."
  On screen ≤ 8 words, a named subject, a number or a question. The voice says it in under 2.5 s.
  Each hook says what **frame 0 shows** (`visual`): picture, text and voice say the same thing. A question hook is answered in beat 1.
- Mid-video **re-hook** (a twist or second open loop), and a payoff that's **useful to the viewer** (it's what gets a reel sent on).
- **Body = proof beats**, one new visual each (a counter, a leaderboard, a proof video, a second example). Every number has a `source` URL. Mark the one thing to remember with `"payoff": true`.
- **CTA**: one action verb, the clean product URL (no https://, no utm) or a comment question, and a reason to act now (free, the price, a deadline). Held ≥ 2 s.
- **Length** (owner, 2026-12-02): Initech reels 18-25 s, other products 15-20 s. Fill the time with proof beats, never with slower speech.
- Voice lines are written the way they're said ("initech dot example").
- Caption: the product's language, run through the `humanizer` skill.

## 3. Check
`bin/gtm copy check script.json` scores hook, body and CTA out of 10 and lists every issue with its fix
(✗ = blocker). It also flags a hook close to one of the owner's flops, and lists the owner's best titles and the
reel/hook learnings. Fix and re-run until **PASS** (no ✗, each part ≥ 7). The report is saved as `script.check.json`.
Put the three hooks, the pick and the scores in the post's `--notes`.

## 4. Learn
When the owner scores a reel or post, compare its words with the score. A pattern seen 3+ times (a hook shape that
wins, a word that flops) → one `bin/gtm learn P "Copy: …" --kind pref --source KEY --by copywriter`, and add it to
`gtm/copycheck.py` when it's a rule a script can be checked against.
