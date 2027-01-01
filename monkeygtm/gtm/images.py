"""Paid image generation (Gemini API key) with hard spending guardrails.

The ONLY way agents may use the Gemini key. Antigravity's free quota is always tried first (gtm-posts skill);
this is the paid fallback. Every guard is enforced here, in code, before any request leaves the PC:

- allowlist: only the cheap image models below, at 1K. Anything else (Pro, 2K, 4K) is refused.
- caps: per call, per run, per day, per month (USD). A request that would cross a cap is refused.
- one retry at most, and only on a 5xx; a 429 or 4xx stops at once.
- a ledger (state/images-ledger.jsonl) records every request with its cost; failed requests cost 0.
- one email to the owner at 80 % and at 100 % of the monthly cap.
- a lock file, so parallel runs can't both squeeze under the cap.

Budget: state/images-budget.json (`gtm images budget --monthly 10 --daily 1 --per-run 4`).
Key: secret `gemini-api-key` (never printed, never in tasks).
"""
from __future__ import annotations

import base64
import datetime as dt
import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path

from . import secrets
from .db import STATE, GtmError

KEY = "gemini-api-key"
LEDGER = STATE / "images-ledger.jsonl"
BUDGET = STATE / "images-budget.json"
LOCK = STATE / "images.lock"
API = "https://generativelanguage.googleapis.com/v1beta"

# USD per 1K image, standard tier (ai.google.dev/gemini-api/docs/pricing, read 2026-11-29). Order = preference.
MODELS = {
    "gemini-nano-banana-2.1": 0.0336,
    "gemini-3.1-flash-lite-image": 0.0336,
    "gemini-2.5-flash-image": 0.039,
}
DEFAULT_MODEL = "gemini-nano-banana-2.1"
SIZE = "1K"  # the only size allowed: posts are 1080 px wide
MAX_PRICE = 0.05  # no single image may cost more than this, whatever the table says
RATIOS = {"1:1", "2:3", "3:2", "3:4", "4:3", "4:5", "5:4", "9:16", "16:9"}
DEFAULTS = {"monthly": 10.0, "daily": 1.0, "per_run": 4, "enabled": True}


def budget() -> dict:
    try:
        raw = json.loads(BUDGET.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        raw = {}
    return {**DEFAULTS, **{k: v for k, v in raw.items() if k in DEFAULTS}}


def set_budget(monthly=None, daily=None, per_run=None, enabled=None) -> dict:
    b = budget()
    if monthly is not None:
        if not 0 <= monthly <= 50:
            raise GtmError("monthly cap must be 0–50 USD (raising it above 50 is a code change, on purpose)")
        b["monthly"] = round(float(monthly), 2)
    if daily is not None:
        if not 0 <= daily <= b["monthly"]:
            raise GtmError("daily cap must be between 0 and the monthly cap")
        b["daily"] = round(float(daily), 2)
    if per_run is not None:
        if not 0 <= per_run <= 10:
            raise GtmError("per-run cap must be 0–10 images")
        b["per_run"] = int(per_run)
    if enabled is not None:
        b["enabled"] = bool(enabled)
    STATE.mkdir(parents=True, exist_ok=True)
    BUDGET.write_text(json.dumps(b, indent=2) + "\n", encoding="utf-8")
    return b


def _ledger() -> list[dict]:
    try:
        return [json.loads(l) for l in LEDGER.read_text(encoding="utf-8").splitlines() if l.strip()]
    except FileNotFoundError:
        return []


def spend(now: dt.datetime | None = None) -> dict:
    now = now or dt.datetime.now().astimezone()
    rows = _ledger()
    month, day = now.strftime("%Y-%m"), now.strftime("%Y-%m-%d")
    m = [r for r in rows if r["at"][:7] == month]
    d = [r for r in m if r["at"][:10] == day]
    b = budget()
    return {"month": round(sum(r["cost"] for r in m), 4), "today": round(sum(r["cost"] for r in d), 4),
            "imagesMonth": sum(1 for r in m if r["ok"]), "imagesToday": sum(1 for r in d if r["ok"]),
            "failedMonth": sum(1 for r in m if not r["ok"]),
            "monthly": b["monthly"], "daily": b["daily"], "perRun": b["per_run"], "enabled": b["enabled"],
            "keySet": bool(secrets.get(KEY)), "model": DEFAULT_MODEL, "price": MODELS[DEFAULT_MODEL]}


def _record(row: dict) -> None:
    STATE.mkdir(parents=True, exist_ok=True)
    with LEDGER.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


class _Lock:
    def __enter__(self):
        STATE.mkdir(parents=True, exist_ok=True)
        for _ in range(120):
            try:
                self.fd = os.open(LOCK, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                return self
            except FileExistsError:
                try:  # a lock older than 5 min was left by a crash
                    if time.time() - LOCK.stat().st_mtime > 300:
                        LOCK.unlink()
                        continue
                except FileNotFoundError:
                    continue
                time.sleep(1)
        raise GtmError("image budget is locked by another run; try again in a minute")

    def __exit__(self, *a):
        os.close(self.fd)
        try:
            LOCK.unlink()
        except FileNotFoundError:
            pass


def check(model: str, run: str = "") -> float:
    """The price this image will cost, or GtmError saying which guard refused it."""
    b = budget()
    if not b["enabled"]:
        raise GtmError("paid images are switched off (gtm images budget --on)")
    if model not in MODELS:
        raise GtmError(f"model {model} is not allowed; allowed: {', '.join(MODELS)}")
    price = MODELS[model]
    if price > MAX_PRICE:
        raise GtmError(f"{model} costs {price} per image, above the {MAX_PRICE} limit")
    if not secrets.get(KEY):
        raise GtmError(f"no Gemini key yet (secret {KEY})")
    s = spend()
    if s["month"] + price > b["monthly"] + 1e-9:
        raise GtmError(f"monthly cap reached: ${s['month']:.2f} of ${b['monthly']:.2f}; make this post code-only")
    if s["today"] + price > b["daily"] + 1e-9:
        raise GtmError(f"daily cap reached: ${s['today']:.2f} of ${b['daily']:.2f}; make this post code-only")
    if run:
        used = sum(1 for r in _ledger() if r.get("run") == str(run) and r["ok"])
        if used >= b["per_run"]:
            raise GtmError(f"this run already made {used} paid images (cap {b['per_run']}); make the rest code-only")
    return price


def _post(url: str, body: dict, key: str) -> dict:
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json", "x-goog-api-key": key})
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.loads(r.read().decode("utf-8"))


def _find_b64(obj) -> str | None:
    """The first base64 image in either API's response shape."""
    if isinstance(obj, dict):
        for k in ("inlineData", "inline_data"):
            if isinstance(obj.get(k), dict) and obj[k].get("data") and "image" in str(obj[k].get("mimeType") or obj[k].get("mime_type") or "image"):
                return obj[k]["data"]
        if isinstance(obj.get("output_image"), dict) and obj["output_image"].get("data"):
            return obj["output_image"]["data"]
        if obj.get("type") == "image" and obj.get("data"):
            return obj["data"]
        for v in obj.values():
            f = _find_b64(v)
            if f:
                return f
    elif isinstance(obj, list):
        for v in obj:
            f = _find_b64(v)
            if f:
                return f
    return None


def _request(model: str, prompt: str, ratio: str, key: str, refs: list[Path]) -> bytes:
    """Interactions API first (current docs); generateContent if this key/model doesn't know it."""
    parts = [{"inlineData": {"mimeType": "image/png" if p.suffix.lower() == ".png" else "image/jpeg",
                             "data": base64.b64encode(p.read_bytes()).decode()}} for p in refs]
    try:
        inp = prompt if not refs else [{"type": "text", "text": prompt}] + [
            {"type": "image", "mime_type": x["inlineData"]["mimeType"], "data": x["inlineData"]["data"]} for x in parts]
        res = _post(f"{API}/interactions", {"model": model, "input": inp, "response_format": {
            "type": "image", "mime_type": "image/png", "aspect_ratio": ratio, "image_size": SIZE}}, key)
    except urllib.error.HTTPError as e:
        if e.code not in (400, 404):
            raise
        res = _post(f"{API}/models/{model}:generateContent", {
            "contents": [{"parts": [{"text": prompt}] + parts}],
            "generationConfig": {"responseModalities": ["IMAGE"],
                                 "imageConfig": {"aspectRatio": ratio, "imageSize": SIZE}}}, key)
    b64 = _find_b64(res)
    if not b64:
        raise GtmError("the API answered without an image (blocked prompt?)")
    return base64.b64decode(b64)


def generate(prompt: str, out: str, ratio: str = "3:4", model: str = DEFAULT_MODEL, run: str = "",
             product: str = "", refs: list[str] | None = None) -> dict:
    if ratio not in RATIOS:
        raise GtmError(f"aspect ratio must be one of {', '.join(sorted(RATIOS))}")
    ref_paths = [Path(r) for r in (refs or [])][:3]
    for p in ref_paths:
        if not p.exists():
            raise GtmError(f"reference image not found: {p}")
    with _Lock():
        price = check(model, run)
        key = secrets.get(KEY)
        row = {"at": dt.datetime.now().astimezone().isoformat(timespec="seconds"), "model": model, "size": SIZE,
               "ratio": ratio, "run": str(run or ""), "product": product, "out": str(out), "ok": False, "cost": 0.0,
               "prompt": prompt[:200]}
        err = ""
        for attempt in (1, 2):  # one retry, only on a server error
            try:
                data = _request(model, prompt, ratio, key, ref_paths)
                Path(out).parent.mkdir(parents=True, exist_ok=True)
                Path(out).write_bytes(data)
                row.update(ok=True, cost=price)
                break
            except urllib.error.HTTPError as e:
                err = f"HTTP {e.code}: {e.read().decode('utf-8', 'replace')[:200]}"
                if e.code < 500 or attempt == 2:
                    break
                time.sleep(20)
            except (urllib.error.URLError, OSError, ValueError, GtmError) as e:
                err = str(e)[:200]
                break
        row["error"] = err
        _record(row)
    _alert()
    if not row["ok"]:
        raise GtmError(f"no image: {err}")
    s = spend()
    return {"out": str(out), "model": model, "cost": price, "month": s["month"], "monthly": s["monthly"],
            "today": s["today"], "daily": s["daily"]}


def _alert() -> None:
    s = spend()
    if not s["monthly"]:
        return
    pct = s["month"] / s["monthly"]
    level = 100 if pct >= 0.999 else 80 if pct >= 0.8 else 0
    if not level:
        return
    try:
        from . import notify
        notify.system_alert(f"images-budget-{level}-{dt.date.today():%Y-%m}",
                            f"MonkeyGTM: paid images at {level}% of the monthly cap",
                            f"Gemini images this month: ${s['month']:.2f} of ${s['monthly']:.2f} "
                            f"({s['imagesMonth']} images). "
                            + ("Paid images are stopped until next month; posts go code-only."
                               if level == 100 else "At the cap, posts go code-only by themselves."),
                            every_hours=24 * 31)
    except Exception:
        pass
