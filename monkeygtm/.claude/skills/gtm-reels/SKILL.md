---
name: gtm-reels
description: The Editor's reels run. Every 8 hours it makes 1-2 short vertical videos (reels) for the products in the posts rotation, animated with GSAP in HyperFrames, hook in the first second, motion in every frame, a Kokoro voiceover or sound effects (never music), real data. They land on the Posts tab where the owner scores them, and the Editor learns from those scores. Use for "/gtm-reels", "make reels", "make a video", or the scheduled reels task.
---

# MonkeyGTM reels run (Editor)

Run from the repo root; `CLAUDE.md` is binding. `RUN=$(bin/gtm run start reels --by editor)` first, `bin/gtm run finish $RUN --summary "Made INI-P40 (8.5 s hook test), ACM-P30"` at the end. Post a `bin/gtm run step $RUN "…" --by editor` before each reel, naming the tools (HyperFrames, GSAP, Kokoro, motion_check).

**Read the `hyperframes` skill first** (the render contract and work loop: check → snapshot → render). Then this file, then `playbook.md` next to it (what scored, what didn't: you keep it up to date).

## 0. Read first (3 min)
- `bin/gtm posts reels`: which products to make reels for (**one reel per pick**; picks come from today's quota: each posting product gets its daily reels, owner 2026-12-01, `gtm posts daily`), each one's last reels with the owner's scores and notes, and its **best-scored image posts**: the proven concepts to turn into motion (owner, 2026-11-30: "inspire from the approved posts"). Open those PNGs and look at them.
- `bin/gtm posts feedback --reels`: the owner's reel scores. **Do more of what scored 8+, never repeat what scored ≤ 5 without fixing the note.** Their words beat your taste.
- `playbook.md` (this folder), `bin/gtm learnings P`, `products/<p>/posts.md` (binding per-product rules, e.g. real product photos never altered), and the brand kit `products/<p>/brand/` (the only source of colors, fonts, logos).

## 1. The owner's rules for every reel (2026-11-30)
1. **The hook is the whole game.** The first frame already shows the hook (never a logo intro, never an empty frame, never text still rising in at 0 s: set it visible at frame 0 and animate *on top*). The first 1.5 s carry the single most surprising, specific fact or question (a big contrast: 3 → 100, "Who roasts your favourite espresso?", 266 orders in one month), in big type, moving. Voice starts by 0.3 s. Write 3 hook options, pick the strongest, say why in `--notes`.
2. **Never a still frame.** Something visibly moves at every moment: a camera that keeps travelling (pan, push, parallax across 2-3 depth layers), plus a **new motion beat every 0.5-1 s** (a word lands, a number counts, a bar grows, a card flips in, a punch-in zoom on the number the voice is saying). A slow 1-2 % drift doesn't count: `motion_check.py` measures it and fails any still stretch over 0.6 s.
3. **Vibrant, animation-full, GSAP-heavy.** Use GSAP properly (it and all its plugins are free: load `gsap@3.15.0` plus `SplitText`, `Flip`, `MotionPathPlugin`, `DrawSVGPlugin`, `MorphSVGPlugin`, `CustomEase` from `cdn.jsdelivr.net/npm/gsap@3.15.0/dist/`): per-word and per-character kinetic type (SplitText, staggered from the centre, `back.out`/`expo.out`), counters, scale punches on stressed words, clip-path and mask wipes, whip pans with motion blur between scenes, zoom-through transitions, SVG lines that draw, shapes that morph, a highlight that sweeps, light sweeps over cards, depth (layers moving at different speeds). Energy matches the voice: a beat lands on the word. Keep it in the brand kit's look; vibrant ≠ random colours.
4. **Real product, real data.** Live pages and screenshots, the store's own photos, numbers from the product's site or our data sources. Never invent a number, a review or a person. No AI faces.
5. **Sound:** a voiceover when the product's language has a good Kokoro voice (English: `am_michael`), or sound effects tied to each action; **never music** (the owner adds trending sounds in the app). No fitting voice for the language: text + effects. VO at ≈ −14 LUFS, effects-only at ≈ −16, peaks ≤ −1 dB.
6. **Length: 15-20 s, longer for data stories (18-25 s)** (owner, 2026-12-02: 9-11 s reels were too short; keep every beat moving instead of cutting beats), 1080×1920, text inside the safe zone (x 120-880 above y 840, x 120-780 below; y 288-1248), every word ≥ 32 px, a loop-friendly ending (the last frame flows into the first).

## 2. Plan the reel (write it before code)
**The Copywriter writes the script first** (`gtm-copy` skill, `--by copywriter`): 3 hooks + the pick, proof beats with sources, payoff, CTA, as `script.json`. **`bin/gtm copy check script.json` must say PASS before you build anything**; put its scores in `--notes`. Then the board:
`state/posts/_work/<run id>/<key>/board.md`: the hook (3 options → the pick), the 4-6 beats with times, what moves in each, the VO line per beat, the sounds, the source URL of every number. Beats: **Hook (0-1.5 s) → Proof (2-4 beats, each with a new visual) → Payoff (the one thing to remember) → CTA (last 1.5-2 s, product URL or "comment X")**.

## 3. Build
- Project per reel under `state/posts/_work/<run id>/<key>/` (copy `hyperframes.json` + `package.json` from an existing reel project). Fonts and logos from the brand kit into `assets/`.
- Data and screenshots: Playwright: page text, chart labels, brand favicons (`google.com/s2/favicons?domain=…&sz=128`).
- Voice: Kokoro (`kokoro-tts <txt> <wav> --voice am_michael --lang en-us --speed 1.05`, run where its model files are). One file per sentence → you know when each line starts; sync beats to those times. Write brand names the way they're said ("initech dot example", not the spelling).
- Text set from JS goes through tween `onUpdate` (seekable), not `tl.call`.

## 4. Check (all must pass before storing)
1. `npx hyperframes check` clean of errors (safe-zone warnings fixed, not ignored).
2. `npx hyperframes snapshot --at <hook 0, 0.5, 1, then each beat>`: **open the contact sheet and look**: is the hook readable in frame 0? Does each beat look different?
3. Render (`npx hyperframes render -o x.mp4 -q delivery --skill=hyperframes`), then loudness: `bash lib/loudness.sh x.mp4` (edit the target to −14 for VO).
4. **`python .claude/skills/gtm-reels/motion_check.py x.mp4`**: must say PASS (no still stretch > 0.6 s, the first frame has content, hook motion ≥ 6). Fix and re-render until it passes.
5. With a voice: transcribe it (faster-whisper `base.en` on a 16 kHz mono f32 dump, see `lib/`) and compare with the script: wrong words or names → respell and regenerate.

## 5. Store it (the owner scores it on the Posts tab)
`bin/gtm posts add P --title "<the hook>" --caption-file cap.txt --file x.mp4 --format story --layout reel --concept "one line" --notes "hook options + why, beats, motion_check numbers, voice" --image-source "hyperframes+gsap(+kokoro)" --self-score N --run $RUN --by editor`
- Reels are published like posts (owner, 2026-12-01): with the product's post switch on, `posts add` schedules it at the next free slot on Instagram (Reels), the Facebook Page (video) and Buffer channels (TikTok). Otherwise it waits for the owner (48 h auto-accept). So it must be finished: 9:16 MP4 (H.264 + AAC), 3–90 s, under 100 MB, no music (sound effects or voice only), no text in the outer 10 % (app UI covers it).
- Caption: the product's language, humanized, a clean link (no UTM), and the credit line of every CC BY sound you used (`state/posts/_samples/sfx-lib/CREDITS.md`).
- `--self-score`: strict. A reel that only passed the motion check is a 6, not an 8.

## 6. Self-improve (every run)
- Before making anything: compare the owner's scores of your last reels with your self-scores. Gap ≥ 2 → write down what you misjudged.
- After 3+ new reel scores for a product, add one line to **`playbook.md`** (Worked / Didn't / Try next, with the post keys) and, when it changes future choices, `bin/gtm learn P "Reels: …" --kind pref --source KEY --by editor`. No duplicates.
- Each run tries **one** new technique from `playbook.md`'s "Try next" list on one reel, and says which in `--notes`, so the scores show what works.

## Rules
- Make at most what `posts reels` says (default 2). Quality over count.
- Clean `state/posts/_work/<run id>/` at the end (the stored post keeps its copy).
- Never publish, DM or comment. Never send product numbers or private plans to an image model.
- Settle any subagent threads at the end (CLAUDE.md "Keep T3 clean").
