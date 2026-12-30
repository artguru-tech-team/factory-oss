"""Static catalogue of GTM packs and integrations, plus command runner for external checks/sources.

Plain Python, stdlib only. Data matches the validated v3 prototype with neutral placeholders.
"""
import json
import shlex
import subprocess

from . import config
from .store import FactoryError

CLIP = 500


def _pk(pid, name, purpose, ints, alone, ask, new=False):
    return {"id": pid, "name": name, "isNew": new, "purpose": purpose, "ints": ints, "alone": alone, "ask": ask}


def _in(iid, name, mode, default_key, what, steps, url, gain, unlock, fb, alt=None):
    d = {"id": iid, "name": name, "mode": mode, "defaultKey": default_key, "what": what,
         "steps": steps, "url": url, "gain": gain, "unlock": unlock, "fb": fb}
    if alt:
        d["alt"] = alt
    return d


PACKS = (
    _pk("build", "Build", "Turns a validated prototype into a pull request, with tests.", ["t3", "bitwarden"],
        ["Write code in a work tree", "Run tests and open a pull request"], ["Merge anything", "Start work without a validated prototype"]),
    _pk("fix", "Fix lane", "Takes bug reports, fixes them behind a gate, and opens a small pull request.", ["t3", "bitwarden"],
        ["Read logs and reproduce a bug", "Open a fix pull request"], ["Merge a fix", "Touch money or auth code"]),
    _pk("release", "Release", "Cuts the release branch, checks risk, deploys and watches health.", ["t3", "notion", "bitwarden"],
        ["Write the release notes", "Watch health after a deploy"], ["Merge the release", "Run a production migration", "Roll back"]),
    _pk("growth", "Growth", "Weekly numbers, experiments and ideas for what to change next.", ["amplitude", "openseo", "gsc", "notion"],
        ["Pull weekly numbers", "Write the report"], ["Start a paid experiment", "Change pricing"]),
    _pk("gtm", "GTM", "Gets the first 100 paying customers: prepares daily outreach, you approve it.",
        ["postiz", "openseo", "amplitude", "bitwarden", "composio", "sellbird"],
        ["Find threads and people worth a reply", "Write drafts and run the safety checks", "Schedule approved posts"],
        ["Send any message to a person", "Post a reply in a community", "Pick Scale, Change or Kill at day 100"], new=True),
    _pk("support", "Support", "Answers customer questions from the help docs and flags the rest.", ["composio", "notion"],
        ["Answer from the docs", "Tag and route tickets"], ["Refunds", "Anything about money or accounts"]),
    _pk("office", "Office", "Shows what every agent is doing on the public office page.", ["t3"],
        ["Update agent status", "Publish the idle desk view"], ["Change what the page shows publicly"]),
    _pk("suggestions", "Suggestions", "Collects ideas from visitors and ranks them for you.", ["t3", "notion"],
        ["Store and rank suggestions", "Merge duplicates"], ["Promote a suggestion to a project"]),
)

INTS = (
    _in("t3", "T3 Code", "connect", "T3_TOKEN", "Runs agents as threads you can read and stop.",
        ["Open T3 Code settings, then Remote.", "Copy the access token. Save it in Bitwarden as T3_TOKEN."], "T3 Code settings > Remote",
        ["Agents run on their own in work trees", "You read, stop and redirect any thread"], "agent threads you can read and stop",
        "Run agents from a terminal by hand. No thread view."),
    _in("postiz", "Postiz", "connect", "POSTIZ_API_KEY", "Self-hosted post scheduler.",
        ["Run Postiz with docker compose on your server.", "Open its settings and create an API key.", "Save it in Bitwarden as POSTIZ_API_KEY."],
        "https://postiz.example.com/settings",
        ["Posts go out on schedule by themselves instead of a copy-paste task each day", "Post analytics feed the next run, so the agent repeats what worked"],
        "scheduled posts and post analytics", "Each approved post becomes a manual task with the text and the time."),
    _in("openseo", "OpenSEO", "connect", "OPENSEO_API_KEY", "Rank tracking and AI-answer visibility.",
        ["Run OpenSEO on your server.", "Create an API key in its settings.", "Save it in Bitwarden as OPENSEO_API_KEY."],
        "https://openseo.example.com/settings",
        ["Rank changes and AI-answer visibility appear next to each channel", "The day-100 verdict uses data, not a feeling", "Keyword ideas feed Reddit replies and posts"],
        "rank and AI-answer numbers", "You type numbers by hand, or judge by customer count only."),
    _in("bitwarden", "Bitwarden", "connect", "BW_CLIENTSECRET", "Keeps every key in one vault.",
        ["Create a Bitwarden account or use your own server.", "Create an API key under Account settings.", "Save it as BW_CLIENTID and BW_CLIENTSECRET on the server."],
        "https://vault.bitwarden.com/#/settings/security/security-keys",
        ["Agents read keys from the vault, never from chat", "You stop pasting secrets into settings"], "safe key storage",
        "Keys live in a local .env file on the server."),
    _in("notion", "Notion", "connect", "NOTION_TOKEN", "Wiki for plans, reports and decisions.",
        ["Create an internal integration in Notion.", "Share your wiki page with it.", "Save the token in Bitwarden as NOTION_TOKEN."],
        "https://www.notion.so/profile/integrations",
        ["Plans and reports land where you already read", "Every document gets a link in an index"], "plans and reports in your wiki",
        "Reports stay as files in the repo."),
    _in("amplitude", "Amplitude", "connect", "AMPLITUDE_KEY", "Product analytics.",
        ["Open Amplitude, then Org settings, then Projects.", "Copy the API key and secret.", "Save both in Bitwarden as AMPLITUDE_KEY and AMPLITUDE_SECRET."],
        "https://analytics.amplitude.com/settings",
        ["Paying customers count themselves, so the goal bar moves without you", "Weekly numbers need no typing"],
        "an automatic customer count", "You type the paying-customer count by hand each week."),
    _in("composio", "Composio", "connect", "COMPOSIO_API_KEY", "One login for 1,000+ apps.",
        ["Create a Composio account.", "Connect the apps you want (Gmail, Sheets, Reddit read).", "Save the API key in Bitwarden as COMPOSIO_API_KEY."],
        "https://app.composio.dev/settings",
        ["One login gives agents Gmail, Sheets and more without custom code", "Saves about a day per new tool", "Support and GTM can read your inbox for replies"],
        "1,000+ apps with one login", "Only the tools on this page work. Anything else is a manual task."),
    _in("buffer", "Buffer", "connect", "BUFFER_TOKEN", "Hosted post scheduler, an alternative to Postiz.",
        ["Create a Buffer account and connect your social profiles.", "Create an access token in Buffer developer settings.", "Save it in Bitwarden as BUFFER_TOKEN."],
        "https://buffer.com/developers/apps",
        ["Scheduled posts with no server to run", "Good if you do not want to self-host Postiz"],
        "scheduled posts without self-hosting", "Each approved post becomes a manual task with the text and the time.", alt="postiz"),
    _in("gsc", "Google Search Console", "consent", "GSC_KEY", "Real clicks and queries for your site.",
        ["Add your site in Search Console and verify it.", "Connect it inside OpenSEO, or create a service account.", "Save the key in Bitwarden as GSC_KEY."],
        "https://search.google.com/search-console",
        ["Rank numbers get real clicks behind them", "The agent sees which pages already win and writes more like them"],
        "real clicks and queries", "OpenSEO estimates only. No click data."),
    _in("sellbird", "Sellbird", "later", "", "Cold email in small, checked batches.",
        ["Not available yet. Planned for circle 3 (strangers)."], "Not available yet",
        ["Cold email goes out in small checked batches", "Replies come back into Today's batch", "Unlocks the cold circle"],
        "cold email for circle 3", "Pitches stay drafts. You send them yourself from your mailbox."),
)

PACKS_BY_ID = {p["id"]: p for p in PACKS}
INTS_BY_ID = {i["id"]: i for i in INTS}
IPRIO = ("postiz", "openseo", "bitwarden", "amplitude", "composio", "gsc", "notion", "t3", "buffer")


def run_cmd(key, input_text=None):
    """Run a configured command string (shell=False, 60 s) and return stdout text, or raise FactoryError."""
    cmd_str = config.get(key)
    if not isinstance(cmd_str, str) or not cmd_str.strip():
        raise FactoryError(f"config {key} is not set")
    try:
        args = shlex.split(cmd_str)
    except ValueError as e:
        raise FactoryError(f"bad command in {key}: {e}")
    kw = {"input": input_text.encode("utf-8")} if input_text is not None else {"stdin": subprocess.DEVNULL}
    try:
        proc = subprocess.run(args, capture_output=True, timeout=60, shell=False, **kw)
    except FileNotFoundError:
        raise FactoryError(f"command not found: {args[0]!r}")
    except subprocess.TimeoutExpired:
        raise FactoryError("timed out after 60 s")
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="replace").strip()
        raise FactoryError(f"exited {proc.returncode}" + (f": {err[:CLIP]}" if err else ""))
    return proc.stdout.decode("utf-8", errors="replace")


def pull_source(kind, product):
    """Run config gtm.source.<kind>.<product> and return {name, value, detail} (same JSON contract as growth.source)."""
    raw = run_cmd(f"gtm.source.{kind}.{product}")
    try:
        data = json.loads(raw)
        name = str(data["name"]).strip()
        value = str(data["value"])[:CLIP]
        detail = str(data.get("detail") or "")[:CLIP]
    except (ValueError, KeyError, TypeError) as e:
        raise FactoryError(f"bad JSON output: {e}")
    if not name:
        raise FactoryError("bad JSON output: empty name")
    return {"name": name, "value": value, "detail": detail}
