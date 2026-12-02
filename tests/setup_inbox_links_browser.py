#!/usr/bin/env python3
"""Setup for the inbox links browser test: support digest, mixed links, and hostile cleaner checks.
Prints one JSON line with the URL, FACTORY_HOME, and item ids; serves until killed.
"""
import json, os, shutil, subprocess, sys, tempfile
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
from factory import digest, retro, serve, store, suggest_digest, support_outputs, support_weekly
from tests import datasource_env


def main():
    now = datetime(2026, 12, 2, 10, 0, tzinfo=timezone.utc)
    tmp = tempfile.mkdtemp(prefix="factory-inbox-links-")
    os.environ["FACTORY_HOME"] = tmp
    os.environ.update(datasource_env(tmp))

    store.write("products.json", {"acme": {"name": "Acme", "repos": ["acme/app"]}})
    os.makedirs(store.path("products/acme/projects"), exist_ok=True)
    store.write("products/acme/projects/support-inbox.json", {
        "id": "support-inbox", "product": "acme", "kind": "run", "name": "Support Triage",
        "feat": "", "prio": 10, "next": [], "prs": [], "match": [], "createdAt": store.iso(now),
    })
    store.write("roadmap.json", {"sources": {}, "items": [
        {"id": "R1", "product": "acme", "lane": "now", "rank": 1, "title": "Order tracking status"},
    ]})
    cfg = {
        "enabled": True, "project": "support-inbox",
        "chatwoot": {"base_url": "https://chat.example.com", "account_id": 1, "inboxes": [1]},
        "llm": {"base_url": "https://gw.example.com/v1", "model": "model-a", "usd_per_mtok": 1.0},
        "question": "Top 3 customer asks this week", "days": 7, "max_conversations": 300,
        "max_chars_per_conversation": 1200, "daily_cap_usd": 1.0, "history": [],
    }
    store.write("digest.json", cfg)

    asks = digest.validate_reply({"asks": [
        {"title": "Export billing CSV", "count": 14, "conversation_ids": [101, 102],
         "summary": "Admins ask to export monthly billing rows as CSV. My name is Pat Roe and [evil](https://evil.example/x)."},
        {"title": "Order tracking broken", "count": 7, "conversation_ids": [201],
         "summary": "Customers report tracking links fail to load after dispatch. Several ask for live delivery status in their account."},
        {"title": "Slow mobile checkout", "count": 4, "conversation_ids": [],
         "summary": "Mobile shoppers see delays when switching payment methods at checkout."},
    ]}, list(range(1, 210)))

    digest_item = digest.post_digest(asks, 84, 7, cfg, now=now)
    links_item = store.add_ask_item(
        "support-inbox", "action", "Review checkout fix", "Action for you",
        (
            "Checklist: [Release checklist](https://docs.example.com/releases/checklist)\n"
            "Link: https://github.com/acme/app/pull/42.\n"
            "Issue: (https://github.com/acme/app/issues/99)!\n"
            "Report: https://portal.example.com/reports/weekly/2026-12/summary/export-status-with-a-very-long-path?tab=details&filter=open,\n"
            "Guide: (https://example.org/docs/guide_(v2)).\n"
            "Unsafe: [Bad one](javascript:alert(1)) [Bad two](javascript:void) [Bad three](data:text/html,hi)\n"
            "Spoof URL: [https://good.example/ok](https://evil.example/phish)\n"
            "Spoof domain: [trusted.example](https://phish.example/steal)\n"
            "Spoof punct: [**paypal.com**](https://evil.example/p1) [//paypal.com](https://evil.example/p2) "
            "[support@paypal.com](https://evil.example/p3) [PR:other/repo#99](https://evil.example/p4)\n"
            "Same host: [docs.example.com](https://docs.example.com/page)\n"
            "Spoof GH: [good/repo#12](https://github.com/evil/repo/pull/99)\n"
            "Real GH: [acme/app#77](https://github.com/acme/app/pull/77)\n"
            "Bidi: [Safe\u202e \u200blabel](https://safe.example/path)\n"
            "Creds: [Creds](https://user:pass@evil.example/x) https://user@evil.example/y https://@evil.example/z\n"
            "Bad host: https:///missing-host [BadHost](https:///missing-host)\n"
            "HTML label: [<b>Bold label</b>](https://example.com/html) <img src=x onerror=alert(1)>"
        ),
        [["done", "Done"], ["blocked", "Blocked"]], None, "", "claude", None, at=store.iso(now),
    )

    hostile_inputs = [
        "https://evil.example/phish", "http://evil.example/a?x=1", "foohttps://evil.example/x",
        "barhttp://evil.example/y", "ｈｔｔｐｓ://evil.example/fw", "ｗｗｗ．ｅｖｉｌ．ｃｏｍ/fw",
        "［click］（ｈｔｔｐｓ：／／evil.example/fwmd）", "https://user:pass@evil.example/login",
        "[click here](https://evil.example/x)", "[https://good.example](https://evil.example/x)",
        "[click](http://evil.example/foo(bar))", "[click](https://evil.example/a?q=1)",
        "[click](javascript:alert(1))", "[click](  https://evil.example/x )", "prefix](https://evil.example/x)",
        "ht\u200btps://evil.example/x", "\u202eevil.example/https://evil.example/y", "www.evil.example/phish",
        "[[nested](https://a.example)](https://b.example)", "h[](javascript:alert(1))ttps://evil.example/glue",
        "[h](javascript:1)ttps://evil.example/glue2", "http://[](javascript:1)evil.example/glue3",
        "<a href='https://evil.example/html'>click</a>",
    ]
    cleaners = [
        store.strip_links, digest.clean_text, retro._clean_line,
        support_weekly._clean_title, suggest_digest._mask_contacts, support_outputs._clean_text,
    ]
    hostile_item = store.add_ask_item(
        "support-inbox", "action", store.strip_links("Sanitized outside text foohttps://evil.example/title"),
        "Sanitized hostile strings", "\n".join(fn(s) for fn in cleaners for s in hostile_inputs),
        [["done", "Done"]], None, "", "claude", None, at=store.iso(now),
    )

    key = store.key()
    bin_path = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "bin", "factory"))
    subprocess.check_call([bin_path, "build"], stdout=subprocess.DEVNULL)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), serve.Handler)
    sys.stdout.write(json.dumps({
        "url": f"http://127.0.0.1:{srv.server_address[1]}/?k={key}",
        "factoryHome": tmp, "digestId": digest_item["id"], "linksId": links_item["id"], "hostileId": hostile_item["id"],
    }) + "\n")
    sys.stdout.flush()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
