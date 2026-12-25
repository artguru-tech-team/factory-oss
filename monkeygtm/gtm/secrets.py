"""Local secrets: one value per file in state/secrets/ (git-ignored). Never printed in full."""
from __future__ import annotations

import os
import re

from .db import STATE, GtmError

DIR = STATE / "secrets"
NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")


def _path(name: str):
    if not NAME.match(name or ""):
        raise GtmError("secret names use a-z, 0-9, - and _ (e.g. composio-api-key)")
    return DIR / name


def get(name: str) -> str | None:
    try:
        v = _path(name).read_text(encoding="utf-8").strip()
        return v or None
    except FileNotFoundError:
        return None


def set(name: str, value: str) -> None:
    value = (value or "").strip()
    if not value:
        raise GtmError("empty secret")
    DIR.mkdir(parents=True, exist_ok=True)
    p = _path(name)
    p.write_text(value + "\n", encoding="utf-8")
    try:
        os.chmod(p, 0o600)
    except OSError:
        pass


def remove(name: str) -> None:
    _path(name).unlink(missing_ok=True)


def names() -> list[str]:
    return sorted(p.name for p in DIR.glob("*") if p.is_file()) if DIR.exists() else []


def masked(name: str) -> str:
    v = get(name)
    return "not set" if not v else (f"…{v[-4:]}" if len(v) > 8 else "set")
