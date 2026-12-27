"""Email each person the asks that wait on them, the way they chose on the Team screen.

team.people.<id>.notify is `inbox` (send nothing), `digest` (one email each weekday at digest_time UTC listing
what waits on them) or `instant` (the digest, and one email as soon as an urgent gate waits on them).
team.waiting_on() says what waits on whom, the same rule the Inbox page draws.

Settings (all instance values, none in code):
  secret `mail-key`      the provider's API key (`factory secret set mail-key`)
  config notify.from     the sender address, one the provider has verified
  config notify.provider `sendgrid` (default) or `resend`
  config notify.url      the dashboard's https address: an invite from the People screen is mailed only when it is set
Only titles, ids and project ids go into a mail, never an item's context.

`factory notify run` is a cron job. Nothing is sent for a person on `inbox`, and nothing at all while no one
has chosen digest or instant, so installing the job before the key is set is safe. State is notify.json:
which gates were mailed and the day of each digest.
"""
import json
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

from . import config, rewrite, secrets, store, team
from .store import FactoryError

STATE = "notify.json"
PROVIDERS = {
    "sendgrid": "https://api.sendgrid.com/v3/mail/send",
    "resend": "https://api.resend.com/emails",
}
TIMEOUT = 15


def _payload(provider, sender, to, subject, text):
    if provider == "resend":
        return {"from": sender, "to": [to], "subject": subject, "text": text}
    return {"personalizations": [{"to": [{"email": to}]}], "from": {"email": sender},
            "subject": subject, "content": [{"type": "text/plain", "value": text}]}


def _post(url, key, body):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST", headers={
        "Authorization": "Bearer " + key, "Content-Type": "application/json", "User-Agent": "factory-notify"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT):
            return
    except urllib.error.HTTPError as e:  # the status only: the body can echo the request
        raise FactoryError(f"the mail provider refused the mail (HTTP {e.code}); check the key and notify.from")
    except (urllib.error.URLError, OSError) as e:
        raise FactoryError(f"could not reach the mail provider: {type(e).__name__}")


def _settings():
    provider, sender = config.get("notify.provider", "sendgrid"), config.get("notify.from")
    if provider not in PROVIDERS:
        raise FactoryError(f"notify.provider must be one of {', '.join(PROVIDERS)}")
    if not isinstance(sender, str) or "@" not in sender:
        raise FactoryError("set the sender first: factory config set notify.from <verified address>")
    return provider, sender, secrets.get_secret("mail-key")


INVITE_STATE = "invite-mail.json"  # {address: [iso time of each invite mail]}, in this instance's own files
INVITE_MAILS_PER_DAY = 3


def _rate_key(to):
    """The address with the +tag of its local part dropped, so sam+1@x and sam+2@x share one limit."""
    local, _, domain = to.partition("@")
    return f"{local.split('+')[0]}@{domain}"


def _recent_invites(times, now):
    """The times in the last 24 hours. An entry that is not a readable time counts as absent."""
    out = []
    for t in times if isinstance(times, list) else []:
        try:
            if datetime.fromisoformat(t.replace("Z", "+00:00")) > now - timedelta(days=1):
                out.append(t)
        except (ValueError, AttributeError):
            pass
    return out


def _reserve_invite(to):
    """Take one of the day's invite mails for this address, under the lock, before anything is sent: parallel invites
    cannot send a fourth. A mail that then fails keeps its slot. Remove and invite again must not mail without end."""
    key, now = _rate_key(to), datetime.now(timezone.utc)
    try:
        with store.lock():
            st = store.read(INVITE_STATE, {})
            st = {a: r for a, t in (st.items() if isinstance(st, dict) else []) if (r := _recent_invites(t, now))}
            if len(st.get(key, [])) >= INVITE_MAILS_PER_DAY:
                raise FactoryError(f"{INVITE_MAILS_PER_DAY} invite mails already went to this address in the last 24 hours: share the link instead, or try tomorrow")
            st[key] = [*st.get(key, []), store.iso(now)]
            store.write(INVITE_STATE, st)
    except OSError as e:  # not recorded, so not sent: the limit must hold
        raise FactoryError(f"could not record the invite mail ({type(e).__name__}): share the link instead")


def invite(to, role, path):
    """Mail an invite to the instance page (config notify.url + path). False when mail is not set up (notify.url,
    notify.from and the mail-key secret): the People screen then shows the link. Raises FactoryError when the
    provider refuses."""
    base, sender = config.get("notify.url"), config.get("notify.from")
    if not (isinstance(base, str) and base.startswith("https://") and isinstance(sender, str) and "@" in sender):
        return False
    try:
        provider, sender, key = _settings()
    except FactoryError:  # no key: not set up
        return False
    _reserve_invite(to)
    text = f"You were invited to the factory dashboard as a {role}.\n\nOpen {base.rstrip('/')}{path} and sign in with this address."
    _post(PROVIDERS[provider], key, _payload(provider, sender, to, "You are invited to the factory", text))
    return True


def send(to, subject, text):
    """Mail one plain-text message from this instance. False when mail is not set up (notify.from, mail-key);
    raises FactoryError when the provider refuses."""
    try:
        provider, sender, key = _settings()
    except FactoryError:
        return False
    _post(PROVIDERS[provider], key, _payload(provider, sender, to, subject, text))
    return True


def check():
    """For factory doctor: a line when mail is ready or not wanted, a FactoryError naming the fix when someone
    chose mail and the key or sender is missing."""
    if all(p["notify"] == "inbox" for p in team.parse(config.get("team"))[0] or []):
        return "nobody asked for mail"
    provider, _, _ = _settings()
    return f"ready ({provider})"


def _line(it):
    return f"- {it['id']}: {' '.join(str(rewrite.title(it)).split())} ({it['project']})"


def _key(it):
    """What was mailed about an item: its id, and for one sent to a person also when it was sent and last nudged."""
    d = it.get("delegation")
    return f"{it['id']}@{d.get('sentAt')}/{d.get('nudgedAt', '')}" if isinstance(d, dict) and it.get("kind") != "urgent" else it["id"]


def _state():
    st = store.read(STATE, {})
    st = st if isinstance(st, dict) else {}
    gates, digest = st.get("gates"), st.get("digest")  # a hand-edited value of the wrong shape counts as nothing sent
    return {"gates": {k: v for k, v in gates.items() if isinstance(v, list)} if isinstance(gates, dict) else {},
            "digest": {k: v for k, v in digest.items() if isinstance(v, str)} if isinstance(digest, dict) else {}}


def _due(people, waiting, st, now):
    """The mails that should go out now: (person, subject, text, state change)."""
    day, weekday, clock = f"{now:%Y-%m-%d}", now.weekday() < 5, f"{now:%H:%M}"
    out = []
    for p in people:
        mine = waiting[p["id"]]
        if p["notify"] == "instant":
            sent = st["gates"].get(p["id"], [])
            # an urgent gate, or an item the owner sent them (again after a nudge): one mail each
            keys = {it["id"]: _key(it) for it in mine if it.get("kind") == "urgent" or it.get("delegation")}
            new = [it for it in mine if it["id"] in keys and keys[it["id"]] not in sent]
            if new:
                more = f" (and {len(new) - 1} more)" if len(new) > 1 else ""
                out.append((p, f"[Factory] Waiting on you: {' '.join(str(rewrite.title(new[0])).split())}{more}",
                            "These need you:\n" + "\n".join(_line(it) for it in new) + "\n\nOpen Today to answer.",
                            ("gates", p["id"], sent + [keys[it["id"]] for it in new])))
        if p["notify"] in ("digest", "instant") and weekday and clock >= p["digest_time"] and st["digest"].get(p["id"]) != day:
            if mine:
                out.append((p, f"[Factory] Daily digest: {len(mine)} waiting on you",
                            "Waiting on you:\n" + "\n".join(_line(it) for it in mine) + "\n\nOpen Today to answer.",
                            ("digest", p["id"], day)))
            else:  # nothing to say today: no mail, and no second look until tomorrow
                out.append((p, None, None, ("digest", p["id"], day)))
    return out


def run(dry=False, now=None):
    """Send what is due. Returns (data, line). A failed send is reported as an error at the end and keeps its state, so
    the next run tries it again; the other people's mails still go and mails already sent are not repeated. Delivery is
    at least once: if the provider accepts a mail but the answer times out, that mail is sent again on the next run."""
    now = now or datetime.now(timezone.utc)
    people = team.parse(config.get("team"))[0]
    if not people or all(p["notify"] == "inbox" for p in people):
        return {"sent": 0, "due": 0}, "ok: nobody asked for mail, nothing to send"
    with store.lock("notify.lock", wait=False) as got:  # two overlapping runs would mail the same thing twice
        if not got:
            return {"sent": 0, "due": 0}, "ok: another run is sending, nothing done"
        return _run(people, dry, now)


def _run(people, dry, now):
    box = store.read("inbox.json", {"items": []})
    waiting = team.waiting_on(people, box.get("items", []), store.read("answers.json", {}))
    due = _due(people, waiting, _state(), now)
    mails = [d for d in due if d[1]]
    if dry:
        lines = [f"would mail {p['id']}: {subject}" for p, subject, _, _ in mails]
        return {"sent": 0, "due": len(mails), "mails": [{"to": p["id"], "subject": s} for p, s, _, _ in mails]}, \
            "\n".join(lines) or "ok: nothing due"
    sent, failed = 0, []
    if mails:
        provider, sender, key = _settings()
    for p, subject, text, (kind, pid, value) in due:
        if subject:
            try:
                _post(PROVIDERS[provider], key, _payload(provider, sender, p["email"], subject, text))
            except Exception as e:  # any failure of one send: it must not hold back everyone else's mail
                failed.append(f"{p['id']}: {e if isinstance(e, FactoryError) else type(e).__name__}")
                continue
            sent += 1
        st = _state()  # saved after each mail, so a later failure does not send it twice
        st[kind][pid] = value
        store.write(STATE, st)
    if failed:
        raise FactoryError(f"sent {sent}, failed {len(failed)}: " + "; ".join(failed))
    return {"sent": sent, "due": len(mails)}, f"ok: sent {sent} mail{'s' if sent != 1 else ''}"
