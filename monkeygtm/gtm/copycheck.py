"""The Copywriter's check: scores a script's hook, body and CTA before anyone builds the video or post.

Input: a JSON script (`gtm copy template` prints one). Output: a score per part (0-10), the issues with a fix
for each, and PASS/FAIL. A reel is only built from a script that passes (gtm-reels skill, section 2).
The checks are rules learned from the owner's scores (CLAUDE.md, playbook.md, learnings), not a model's taste:
the owner's past scores are read too, so a hook close to a flop fails and one close to a winner is noted.
"""
from __future__ import annotations

import json
import math
import re
from pathlib import Path
from urllib.parse import urlparse

from . import db
from .db import GtmError

WPS = 2.8          # Kokoro am_michael at ~1.1x speaks ~2.8 words a second
GAP = 0.2
# Owner's length rule (2026-12-02): Initech reels 18-25 s, other products 15-20 s.
LENGTH = {"initech": (18, 25)}
DEFAULT_LENGTH = (15, 20)
BANNED = ["discover", "unlock", "ultimate", "game-changer", "game changer", "revolutionary", "secret", "you won't believe",
          "insane", "mind-blowing", "level up", "supercharge", "elevate", "seamless", "effortless", "in today's world",
          "look no further", "boost your", "découvrez", "incroyable", "révolutionnaire", "ultime"]
CTA_VERBS = ["look up", "search", "check", "see", "find", "try", "get", "comment", "tell", "pick", "save", "follow", "order",
             "commente", "dis", "dis-le", "commande", "choisis", "écris", "regarde", "trouve", "tape", "clique"]
CONTRAST = ["?", " vs", "vs.", " only", " just", "from ", " to ", "→", " but ", "instead", "actually", " ou ", " mais ",
            "seulement", "que ", "who ", "what ", "why ", "how ", "qui ", "quel", "pourquoi", "comment "]
# Words that open a sentence without naming anything (so "One brand paid…" isn't a named subject by itself)
COMMON = {"one", "the", "a", "an", "who", "what", "why", "how", "under", "your", "you", "this", "these", "that", "my", "our",
          "same", "not", "no", "every", "small", "big", "only", "just", "guess", "see", "look", "ce", "cette", "un", "une",
          "le", "la", "les", "si", "tu", "ta", "ton", "tes", "qui", "quel", "quelle", "pas", "moi", "subs", "videos", "brand"}

TEMPLATE = {
    "product": "initech",
    "format": "reel",
    "voice": True,
    "target_seconds": 22,
    "hooks": [
        {"text": "On-screen hook, option 1 (<= 8 words, a number or a question)", "vo": "What the voice says first",
         "visual": "What frame 0 shows (the subject the hook names; for a question, the gap, not the answer)"},
        {"text": "Option 2", "vo": "…"},
        {"text": "Option 3", "vo": "…"},
    ],
    "pick": 0,
    "why": "Why this hook beats the other two",
    "beats": [
        {"on_screen": "Short text on screen", "vo": "Voice line", "visual": "What moves on screen (new each beat)",
         "source": "https://… (required when the beat has a number)"},
        {"on_screen": "…", "vo": "…", "visual": "…", "source": "", "payoff": True},
    ],
    "cta": {"on_screen": "Find your grind size. Free.", "vo": "Find your grind size, free, on acme dot example.",
            "url": "acme.example/grind-size"},
}


def _words(s: str) -> list[str]:
    return re.findall(r"[\w’'$%+.-]+", s or "")


def _num(s: str) -> bool:
    return bool(re.search(r"\d", s or "")) or bool(re.search(
        r"\b(one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|"
        r"eighteen|nineteen|twenty|thirty|forty|fifty|hundred|thousand|million|un|deux|trois|quatre|cinq|dix|vingt|cent)\b",
        (s or "").lower()))


def _banned(s: str) -> list[str]:
    low = (s or "").lower()
    return [b for b in BANNED if b in low]


def _sim(a: str, b: str) -> float:
    A = {w.lower() for w in _words(a) if len(w) > 2}
    B = {w.lower() for w in _words(b) if len(w) > 2}
    return len(A & B) / max(1, min(len(A), len(B))) if A and B else 0.0


def _secs(text: str) -> float:
    return len(_words(text)) / WPS


def _past(product: str) -> list[dict]:
    from . import posts
    return [p for p in posts.posts(product, limit=400) if p.get("score")]


def _domain(u: str) -> str:
    u = (u or "").strip()
    if not u:
        return ""
    if "//" not in u:
        u = "http://" + u
    return (urlparse(u).hostname or "").removeprefix("www.")


def check(script: dict) -> dict:
    product = script.get("product") or ""
    if not product:
        raise GtmError("the script needs a product")
    prods = {p["id"]: p for p in db.products()}
    if product not in prods:
        raise GtmError(f"no product {product}")
    voice = bool(script.get("voice", True))
    fmt = script.get("format", "reel")
    issues = {"hook": [], "body": [], "cta": [], "length": []}
    blockers: list[str] = []

    def bad(part, msg, fix, block=False, cost=0):
        issues[part].append({"issue": msg, "fix": fix, "blocker": block, "cost": cost})
        if block:
            blockers.append(f"{part}: {msg}")

    past = _past(product)
    flops = [p for p in past if p["score"] <= 5]
    wins = [p for p in past if p["score"] >= 8]

    # ---------------------------------------------------------------- hook
    hooks = script.get("hooks") or []
    if len(hooks) < 3:
        bad("hook", f"{len(hooks)} hook option(s)", "Write 3 hooks and pick the strongest (gtm-reels rule 1).", True, 2)
    pick = hooks[int(script.get("pick", 0))] if hooks else {"text": "", "vo": ""}
    ht, hv = pick.get("text", ""), pick.get("vo", "")
    hs = 10
    nw = len(_words(ht))
    if not ht:
        bad("hook", "no hook text", "Put the hook on screen at frame 0.", True, 10)
    if nw > 10:
        bad("hook", f"hook is {nw} words on screen", "Cut it to 8 words or fewer: one fact or one question.", False, 3)
    elif nw > 8:
        bad("hook", f"hook is {nw} words on screen", "Aim for 8 or fewer.", False, 1)
    if not _num(ht) and "?" not in ht:
        bad("hook", "no number and no question", "Lead with the most surprising specific number, or ask the question the viewer can't answer.", False, 3)
    if not any(m in f" {ht.lower()} " for m in CONTRAST) and not _num(ht):
        bad("hook", "no tension (question, contrast, 'only', 'from…to')", "Give the viewer a gap to close: a question or a contrast.", False, 2)
    # a named subject: a capitalised word that isn't just a sentence opener ("One", "Who", "Under"), or a known brand
    caps = re.findall(r"[A-ZÀ-Ý][A-Za-zÀ-ÿ’']+", ht or "")
    if not [t for t in caps if t.lower() not in COMMON]:
        bad("hook", "no named subject (a creator, brand or product)", "Name the real thing: the creator, the brand, the product.", False, 1)
    if voice:
        if not hv:
            bad("hook", "no voice line for the hook", "The voice starts by 0.3 s with the hook.", True, 3)
        elif _secs(hv) > 2.6:
            bad("hook", f"hook voice line takes ~{_secs(hv):.1f} s", "Say the hook in under ~2.5 s (7 words or fewer).", False, 2)
    for b in _banned(ht + " " + hv):
        bad("hook", f"generic word '{b}'", "Replace with the concrete fact.", False, 3)
    if not script.get("why"):
        bad("hook", "no reason given for the pick", "Say why this hook beats the other two (goes in --notes).", False, 1)
    # research (gtm-copy/hooks.md): frame 0 must show what the hook names; a question shows the gap, not the answer
    fv = (pick.get("visual") or "").strip()
    if not fv:
        bad("hook", "no frame-0 picture described", "Say what frame 0 shows: the subject the hook names (sound-off viewers only see this).", False, 2)
    for p in flops:
        if _sim(ht, p["title"]) >= 0.6:
            bad("hook", f"close to a flop: {p['key']} '{p['title']}' scored {p['score']}/10" + (f" ({p['feedback']})" if p.get("feedback") else ""),
                "Change the angle, or fix exactly what the owner's note says.", True, 4)
    near_win = [p for p in wins if _sim(ht, p["title"]) >= 0.5]
    hs -= sum(i["cost"] for i in issues["hook"])

    # ---------------------------------------------------------------- body
    beats = script.get("beats") or []
    lo, hi = LENGTH.get(product, DEFAULT_LENGTH)
    target = max(float(script.get("target_seconds") or (lo + hi) / 2), lo)
    need = max(2, math.ceil((target - 2.5 - 3.0) / 5.0))
    if len(beats) < need:
        bad("body", f"{len(beats)} beats for {target:.0f} s", f"Use at least {need} proof beats (one new visual every ~5 s).", True, 4)
    visuals = [b.get("visual", "").strip().lower() for b in beats]
    for i, b in enumerate(beats, 1):
        txt = f"{b.get('on_screen', '')} {b.get('vo', '')}"
        if not b.get("visual"):
            bad("body", f"beat {i} has no visual", "Say what moves on screen (a counter, a card, a photo swap…).", False, 1)
        if not b.get("on_screen"):
            bad("body", f"beat {i} has no on-screen text", "Each beat needs a short on-screen line (sound is often off).", False, 1)
        if voice and not b.get("vo"):
            bad("body", f"beat {i} has no voice line", "Add the line the voice says on this beat.", False, 1)
        if _num(txt) and not b.get("source"):
            bad("body", f"beat {i} has a number with no source", "Add the URL the number comes from, or cut the number.", True, 3)
        if len(_words(b.get("on_screen", ""))) > 12:
            bad("body", f"beat {i} on-screen text is {len(_words(b.get('on_screen', '')))} words", "12 words or fewer per beat.", False, 1)
        for w in _banned(txt):
            bad("body", f"beat {i}: generic word '{w}'", "Replace with the concrete fact.", False, 2)
    if len(set(v for v in visuals if v)) < len([v for v in visuals if v]):
        bad("body", "two beats share the same visual", "Every beat gets a new visual.", False, 2)
    # a question hook is paid in the next beat (curiosity gap, answered fast)
    if "?" in ht and beats:
        b1 = f"{beats[0].get('on_screen', '')} {beats[0].get('vo', '')}"
        if not ([t for t in re.findall(r"[A-ZÀ-Ý][A-Za-zÀ-ÿ’']+", b1) if t.lower() not in COMMON] or _num(b1)):
            bad("body", "the hook asks a question but beat 1 doesn't answer it", "Answer the hook in the next beat (2-4 s); waiting longer feels like bait.", False, 3)
    # a re-hook keeps people past the middle (a twist or second open loop)
    if len(beats) >= 3 and not any(re.search(r"\?|\bbut\b|not the only|not just|\beven\b|\bmais\b|pourtant|\bguess\b|here's the|the catch",
                                             f"{b.get('on_screen', '')} {b.get('vo', '')}", re.I) for b in beats[1:]):
        bad("body", "no re-hook after beat 1", "Add a twist or a second open loop mid-video ('And he's not the only one…').", False, 1)
    # sends per reach: the payoff should be useful to the viewer, so they forward it
    pay = next((b for b in beats if b.get("payoff")), None)
    you = r"\b(you|your|yours|tu|ton|ta|tes|vous|votre)\b"
    if pay is not None and not re.search(you, f"{pay.get('on_screen', '')} {pay.get('vo', '')} {(script.get('cta') or {}).get('on_screen', '')} {(script.get('cta') or {}).get('vo', '')}", re.I):
        bad("body", "the payoff isn't about the viewer", "Tie the payoff or CTA to them ('channels like yours'): that's what gets a reel sent on.", False, 1)
    if beats and not any(b.get("payoff") for b in beats):
        bad("body", "no payoff beat marked", "Mark the one thing to remember with \"payoff\": true.", False, 1)
    bs = 10 - sum(i["cost"] for i in issues["body"])

    # ---------------------------------------------------------------- cta
    cta = script.get("cta") or {}
    ct, cv, cu = cta.get("on_screen", ""), cta.get("vo", ""), cta.get("url", "")
    cs = 10
    if not ct:
        bad("cta", "no CTA on screen", "End with one action on screen.", True, 10)
    low = f" {ct} {cv} ".lower()
    if not any(re.search(rf"\b{re.escape(v)}\b", low) for v in CTA_VERBS):
        bad("cta", "no action verb", "Start with what to do: 'Look up…', 'Comment…', 'Commande…'.", True, 4)
    if len(_words(ct)) > 10:
        bad("cta", f"CTA is {len(_words(ct))} words on screen", "10 words or fewer.", False, 2)
    site = _domain(prods[product].get("url", ""))
    if cu:
        if "utm_" in cu or cu.startswith("http"):
            bad("cta", "URL has https:// or utm tags", "Show a clean link: site.com/page (owner's rule).", False, 2)
        if site and _domain(cu) != site:
            bad("cta", f"URL {_domain(cu)} is not the product's site {site}", "Link the product's own page.", True, 4)
    elif "comment" not in low and "commentaire" not in low:
        bad("cta", "no URL and no comment ask", "Give the clean product URL or ask a comment question.", False, 3)
    if not re.search(r"\b(free|gratuit|gratuite|dt|\$|€|livraison|now|today|maintenant)\b", low):
        bad("cta", "no reason to act now (free, a price, delivery)", "Lower the friction: 'free', the price, 'paiement à la livraison'.", False, 1)
    if voice and cv and _secs(cv) + 0.5 < 2.0:
        bad("cta", "CTA voice is under 2 s", "Hold the CTA at least 2 s (it's the last thing read).", False, 1)
    for w in _banned(ct + " " + cv):
        bad("cta", f"generic word '{w}'", "Say it plainly.", False, 2)
    cs -= sum(i["cost"] for i in issues["cta"])

    # ---------------------------------------------------------------- length
    lines = ([hv] if hv else []) + [b.get("vo", "") for b in beats if b.get("vo")] + ([cv] if cv else [])
    est = (sum(_secs(x) for x in lines) + GAP * len(lines) + 0.8) if voice else len(beats) * 3.0 + 4.5
    if fmt == "reel" and not lo <= est <= hi + 1:
        bad("length", f"script runs ~{est:.0f} s (rule for {product}: {lo}-{hi} s)",
            "Add a proof beat (too short) or cut words (too long). Owner, 2026-12-02: short reels felt too short.", True, 0)
    if voice and lines:
        wps = sum(len(_words(x)) for x in lines) / max(1.0, target)
        if wps > 3.3:
            bad("length", f"{wps:.1f} words a second for {target:.0f} s", "Too rushed: cut words or lengthen the target.", False, 0)

    score = {"hook": max(0, hs), "body": max(0, bs), "cta": max(0, cs)}
    ok = not blockers and all(v >= 7 for v in score.values())
    return {"product": product, "pass": ok, "score": score, "estimatedSeconds": round(est, 1), "lengthRule": [lo, hi],
            "hook": ht, "blockers": blockers, "issues": issues,
            "nearWinners": [{"key": p["key"], "title": p["title"], "score": p["score"]} for p in near_win],
            "bestHooks": [{"key": p["key"], "title": p["title"], "score": p["score"]}
                          for p in sorted(wins, key=lambda p: -p["score"])[:5]],
            "reminders": [l["text"] for l in _prefs(product)]}


def _prefs(product: str) -> list[dict]:
    from . import team
    return [l for l in team.learnings(product) if l["kind"] in ("pref", "flop") and
            re.search(r"reel|hook|copy|caption|cta", l["text"], re.I)][:8]


def check_file(path: str) -> dict:
    p = Path(path)
    try:
        script = json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise GtmError(f"{path} is not valid JSON: {e}")
    rep = check(script)
    p.with_suffix(".check.json").write_text(json.dumps(rep, indent=2, ensure_ascii=False), encoding="utf-8")
    return rep


def render(rep: dict) -> str:
    out = [f"{'PASS' if rep['pass'] else 'FAIL'}  hook {rep['score']['hook']}/10 · body {rep['score']['body']}/10 · "
           f"cta {rep['score']['cta']}/10 · ~{rep['estimatedSeconds']} s (rule {rep['lengthRule'][0]}-{rep['lengthRule'][1]} s)",
           f"hook: {rep['hook']}"]
    for part in ("hook", "body", "cta", "length"):
        for i in rep["issues"][part]:
            out.append(f"  {'✗' if i['blocker'] else '·'} {part}: {i['issue']}  →  {i['fix']}")
    if rep["nearWinners"]:
        out.append("close to a winner: " + ", ".join(f"{p['key']} {p['score']}/10" for p in rep["nearWinners"]))
    if rep["bestHooks"]:
        out.append("owner's best titles: " + " | ".join(f"{p['title']} ({p['score']})" for p in rep["bestHooks"]))
    for r in rep["reminders"]:
        out.append(f"remember: {r}")
    return "\n".join(out)
