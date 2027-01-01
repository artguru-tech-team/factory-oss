"""Reel motion check: fails a video that has a still stretch or a weak hook.

Usage: python .claude/skills/gtm-reels/motion_check.py reel.mp4 [--max-still 0.6] [--json]

It samples the video at 12 fps (downscaled, grey), measures how much each frame differs from the one before,
and reports:
- still stretches: runs longer than --max-still seconds where nothing visibly moves (owner, 2026-11-30:
  "I don't like video frames to stay still");
- the hook: how much happens in the first 1.5 s, and whether the first frame already has content;
- a motion score per second, so you can see where the video goes flat.
Exit code 1 when it fails, so a run can't miss it.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys

import numpy as np

FPS, W, H = 12, 108, 192
STILL = 0.0025   # mean abs difference (0-1) under this = no visible motion between two samples


def frames(path: str) -> np.ndarray:
    raw = subprocess.run(["ffmpeg", "-loglevel", "error", "-i", path, "-vf", f"fps={FPS},scale={W}:{H},format=gray",
                          "-f", "rawvideo", "-"], capture_output=True, check=True).stdout
    return np.frombuffer(raw, np.uint8).reshape(-1, H, W).astype(np.float32) / 255.0


def check(path: str, max_still: float = 0.6) -> dict:
    f = frames(path)
    d = np.abs(np.diff(f, axis=0)).mean(axis=(1, 2))  # motion between sample i and i+1
    runs, start = [], None
    for i, v in enumerate(d):
        if v < STILL:
            start = i if start is None else start
        elif start is not None:
            runs.append((start, i)); start = None
    if start is not None:
        runs.append((start, len(d)))
    still = [{"from": round(a / FPS, 2), "to": round(b / FPS, 2), "seconds": round((b - a) / FPS, 2)}
             for a, b in runs if (b - a) / FPS > max_still]
    per_sec = [round(float(d[i:i + FPS].mean()) * 1000, 1) for i in range(0, len(d), FPS)]
    hook = d[: int(1.5 * FPS)]
    first_frame_content = float(f[0].std())
    res = {
        "file": path, "seconds": round(len(f) / FPS, 2), "maxStill": max_still,
        "stillStretches": still,
        "longestStill": max([s["seconds"] for s in still], default=round(max(((b - a) / FPS for a, b in runs), default=0), 2)),
        "hookMotion": round(float(hook.mean()) * 1000, 1),          # higher = more happening in the first 1.5 s
        "firstFrameHasContent": first_frame_content > 0.04,         # an empty/flat first frame loses the scroll
        "motionPerSecond": per_sec,
    }
    res["ok"] = not still and res["firstFrameHasContent"] and res["hookMotion"] >= 6
    res["why"] = ([f"still for {s['seconds']} s at {s['from']}–{s['to']} s" for s in still]
                  + ([] if res["firstFrameHasContent"] else ["the first frame is empty or flat"])
                  + ([] if res["hookMotion"] >= 6 else [f"weak hook: motion {res['hookMotion']} in the first 1.5 s (want ≥ 6)"]))
    return res


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("video"); ap.add_argument("--max-still", type=float, default=0.6); ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    r = check(a.video, a.max_still)
    if a.json:
        print(json.dumps(r, indent=1))
    else:
        print(("PASS" if r["ok"] else "FAIL") + f"  {r['file']}  ({r['seconds']} s)")
        print(f"  hook motion (first 1.5 s): {r['hookMotion']}  · first frame has content: {r['firstFrameHasContent']}")
        print(f"  longest still stretch: {r['longestStill']} s (max {r['maxStill']})")
        for w in r["why"]:
            print("  ✗ " + w)
        print("  motion per second: " + " ".join(f"{x:g}" for x in r["motionPerSecond"]))
    sys.exit(0 if r["ok"] else 1)
