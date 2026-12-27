#!/usr/bin/env python3
"""A stand-in for the rewrite model (inbox.rewrite.command): reads the prompt on stdin, prints a rewrite as JSON.
The item's title picks the behaviour: "DROP" drops every amount, "FAILONCE" fails on its first call (a marker file
next to this home), "SLOW" sleeps 5 s. Anything else is a good rewrite that keeps every value."""
import json
import os
import re
import sys
import time

prompt = sys.stdin.read()
title = re.search(r"^title: (.*)$", prompt, re.M).group(1)
short = re.search(r"^short: (.*)$", prompt, re.M).group(1)
context = prompt.split("\ncontext:\n", 1)[1].split("\noptions:\n", 1)[0].strip()
kind = re.search(r"^kind: (.*)$", prompt, re.M).group(1)

if "FAILONCE" in title:
    marker = os.path.join(os.environ["FACTORY_HOME"], "failed-once")
    if not os.path.exists(marker):
        open(marker, "w").close()
        sys.exit(1)
if "SLOW" in title:
    time.sleep(5)

line = " ".join(context.split())
if "DROP" in title:
    line = re.sub(r"\S*\d\S*", "", line)
out = {"title": "Decide: " + re.sub(r"\S*\d\S*", "", title)[:60].strip() if "DROP" in title else "Decide: " + (title if len(title) <= 70 else title[:70].rsplit(" ", 1)[0]),
       "short": "Next: answer a or b, about 1 min" + (" " + short if any(c.isdigit() for c in short) else ""),
       "lines": [line] if line else [], "steps": ["Open the page.", "Pick a or b."] if kind == "action" else []}
print("Here is the rewrite:\n" + json.dumps(out))
