"""The dashboard's screen names, read from its own menu (GROUPS in template/factory.html), so a message that names
a screen follows it when it moves. A screen is keyed by its view, the path that does not change on a move."""
import functools
import json
import os
import re

TEMPLATE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "template", "factory.html")


@functools.lru_cache(maxsize=None)
def names():
    """{view: "Group > Tab[ > Pill]"}. GROUPS is JSON but for its bare keys: tests/test_build.py holds it to that."""
    out = {}
    try:
        with open(TEMPLATE, encoding="utf-8") as f:
            body = f.read().split("const GROUPS=", 1)[1].split("\n};", 1)[0] + "}"
        for group in json.loads(re.sub(r"([{,]\s*)(\w+):", r'\1"\2":', body)).values():
            for tab in group["tabs"]:
                for pill in tab[2] if isinstance(tab[2], list) else [[None, None, tab[2]]]:
                    out[pill[2]] = " > ".join(filter(None, (group["label"], tab[1], pill[1])))
    except Exception:  # a screen name is never worth a lost memo: tests/test_build.py catches a menu that does not parse
        return {}
    return out


def name(view):
    return names().get(view) or view.replace("/", " > ")
