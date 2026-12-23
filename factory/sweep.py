"""The error sweep: read new/busy production errors from Sentry and SigNoz, and severe slow
queries from PlanetScale, every morning, and file each, once, as an `intake` issue in the right
product repo.

Plain Python, no LLM. Sentry is read with a read-only auth token, SigNoz with a Viewer-role
API key, PlanetScale with a service token. Issues are filed with the `intake` label plus
`source:sentry` / `source:signoz` / `source:planetscale`.
The sources are independent: one failing never stops the others.
"""
import copy
import hashlib
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

from . import secrets, sources, store
from .store import FactoryError

SWEEP_REL = "sweep.json"
HISTORY_MAX = 30

# `intake` is shared with the board; source:* labels are created by the sweep as needed.
INTAKE_LABEL = "intake"
INTAKE_LABEL_DESC = "Filed by an automated error sweep"
INTAKE_LABEL_COLOR = "7057ff"
SOURCE_LABEL_DESC = {"sentry": "Filed by the Sentry sweep", "signoz": "Filed by the SigNoz sweep",
                     "planetscale": "Filed by the slow query sweep",
                     "team-chat": "Filed from the team chat", "support": "Filed by the support chat sweep",
                     "retro": "Filed by the weekly retro"}
SOURCE_LABEL_COLOR = {"sentry": "3626e3", "signoz": "e16537", "planetscale": "f35815",
                      "team-chat": "1d76db", "support": "1d76db", "retro": "1d76db"}
NEEDS_LABEL_DESC = "Needs a human check"
NEEDS_LABEL_COLOR = "d93f0b"

DEFAULT_SWEEP = {
    "sentry": {"base_url": "https://de.sentry.io", "org": "", "projects": {}},
    "signoz": {"base_url": "", "services": {}, "default_repo": None},
    # slow queries: `databases` maps "<db>/<branch>" to a repo; severe = both thresholds reached
    "planetscale": {"base_url": "https://api.planetscale.com", "org": "", "databases": {},
                    "p99_ms": 1000, "min_count": 100},
    "min_events": 5,
    "max_per_repo": 5,
    "include_performance": False,
    "foreign_filter": True,
    # Next.js control-flow signals (notFound(), redirect()) are thrown as errors but are not bugs
    "ignore": ["NEXT_HTTP_ERROR_FALLBACK", "NEXT_REDIRECT", "NEXT_NOT_FOUND"],
    "history": [],
}

SENTRY_PAGES_MAX = 5
SIGNOZ_LIMIT = 50
PLANETSCALE_PAGE = 100
SQL_MAX = 2000
# the 24 h window still holds pre-fix runs after a close, and a merged fix deploys later
SLOW_REGRESSION_GRACE = timedelta(days=3)


# ---------- config ----------


def sweep():
    """sweep.json, refused unless it has the expected shape (a bad shape would crash a run)."""
    data = store.read(SWEEP_REL, copy.deepcopy(DEFAULT_SWEEP))
    ok = isinstance(data, dict)
    if ok:
        # a sweep.json written before the planetscale source has no block: use the defaults
        ps = data.setdefault("planetscale", copy.deepcopy(DEFAULT_SWEEP["planetscale"]))
        sentry = data.get("sentry")
        signoz = data.get("signoz")
        ok = (
            isinstance(sentry, dict)
            and isinstance(sentry.get("base_url"), str)
            and isinstance(sentry.get("org"), str)
            and isinstance(sentry.get("projects"), dict)
            and all(isinstance(k, str) and isinstance(v, str) for k, v in sentry.get("projects", {}).items())
            and isinstance(signoz, dict)
            and isinstance(signoz.get("base_url"), str)
            and isinstance(signoz.get("services"), dict)
            and all(isinstance(k, str) and isinstance(v, str) for k, v in signoz.get("services", {}).items())
            and (signoz.get("default_repo") is None or isinstance(signoz.get("default_repo"), str))
            and isinstance(ps, dict)
            and isinstance(ps.get("base_url"), str)
            and isinstance(ps.get("org"), str)
            and isinstance(ps.get("databases"), dict)
            and all(isinstance(k, str) and isinstance(v, str) for k, v in ps.get("databases", {}).items())
            and all(type(ps.get(k)) is int and ps.get(k) >= 1 for k in ("p99_ms", "min_count"))
            and type(data.get("min_events")) is int and data.get("min_events") >= 1
            and type(data.get("max_per_repo")) is int and data.get("max_per_repo") >= 1
            and isinstance(data.get("include_performance"), bool)
            and isinstance(data.get("foreign_filter", True), bool)
            and isinstance(data.get("ignore", []), list) and all(isinstance(x, str) for x in data.get("ignore", []))
            and isinstance(data.get("history"), list)
        )
    if not ok:
        raise FactoryError(f"{store.path(SWEEP_REL)} is not a sweep config: fix or restore it")
    return data


def save_sweep(data):
    store.write(SWEEP_REL, data)


def _sentry_conf(cfg):
    sentry = cfg.get("sentry") or {}
    base = (sentry.get("base_url") or "").rstrip("/")
    org = sentry.get("org") or ""
    if not base or not org:
        raise FactoryError("sweep sentry is not configured (factory sweep config set sentry.base_url <url>, sentry.org <slug>)")
    if not (base.startswith("http://") or base.startswith("https://")):
        raise FactoryError(f"bad sentry.base_url {base!r}: must start with http:// or https://")
    return base, org


def _signoz_conf(cfg):
    signoz = cfg.get("signoz") or {}
    base = (signoz.get("base_url") or "").rstrip("/")
    if not base:
        raise FactoryError("sweep signoz is not configured (factory sweep config set signoz.base_url <url>)")
    if not (base.startswith("http://") or base.startswith("https://")):
        raise FactoryError(f"bad signoz.base_url {base!r}: must start with http:// or https://")
    return base


def planetscale_configured(cfg):
    ps = cfg.get("planetscale") or {}
    return bool(ps.get("org") and ps.get("databases"))


def _planetscale_conf(cfg):
    ps = cfg.get("planetscale") or {}
    base = (ps.get("base_url") or "").rstrip("/")
    if not base or not planetscale_configured(cfg):
        raise FactoryError("sweep planetscale is not configured (factory sweep config set planetscale.org <org>, "
                           "factory sweep map planetscale <db>/<branch> <owner/repo>)")
    if not (base.startswith("http://") or base.startswith("https://")):
        raise FactoryError(f"bad planetscale.base_url {base!r}: must start with http:// or https://")
    return base, ps


# ---------- HTTP (stdlib urllib only) ----------


class NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        host = urllib.parse.urlparse(newurl).netloc or newurl
        raise FactoryError(f"redirected to {host}: refusing to send credentials")


_opener = urllib.request.build_opener(NoRedirectHandler)


USER_AGENT = "factory-sweep/1.0"


def _request(method, url, headers=None, body=None, timeout=30):
    """One HTTP request. Returns (status, headers, body bytes). Raises FactoryError on any
    failure; the message carries the URL, never the Authorization header value."""
    # a named User-Agent: proxies such as Cloudflare block Python's default "Python-urllib/x.y" (403)
    req = urllib.request.Request(url, method=method, headers={"User-Agent": USER_AGENT, **(headers or {})})
    if body is not None:
        req.data = json.dumps(body).encode("utf-8")
        req.add_header("Content-Type", "application/json")
    try:
        with _opener.open(req, timeout=timeout) as resp:
            return resp.status, resp.headers, resp.read()
    except FactoryError:
        raise
    except urllib.error.HTTPError as e:
        raise FactoryError(f"{method} {url} -> HTTP {e.code}")
    except urllib.error.URLError as e:
        raise FactoryError(f"{method} {url} -> {e.reason}")


def _json(method, url, headers=None, body=None, source="source", timeout=30):
    status, hdrs, raw = _request(method, url, headers=headers, body=body, timeout=timeout)
    if not raw:
        return status, hdrs, None
    try:
        return status, hdrs, json.loads(raw.decode("utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise FactoryError(f"{source} returned non-JSON (login page?)")


def _iso(ts):
    return datetime.fromisoformat(str(ts).replace("Z", "+00:00"))


def _parse_ts(ts):
    if not ts:
        return None
    if isinstance(ts, (int, float)):
        sec = ts / 1e9 if ts > 1e11 else ts
        return datetime.fromtimestamp(sec, timezone.utc)
    s = str(ts).strip()
    if s.isdigit():
        val = int(s)
        sec = val / 1e9 if val > 1e11 else val
        return datetime.fromtimestamp(sec, timezone.utc)
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except (ValueError, TypeError):
        return None


def _within_24h(ts, now):
    try:
        dt = _parse_ts(ts)
        return dt is not None and dt >= now - timedelta(hours=24)
    except (ValueError, TypeError):
        return False


def _err_text(e):
    """Error text safe for history, logs and doctor. Our own FactoryErrors and network errors keep
    their message; anything else (e.g. http.client's ValueError, which quotes header values)
    keeps only its class name, so a credential can never reach sweep.json or a log."""
    if isinstance(e, (FactoryError, urllib.error.URLError, TimeoutError, json.JSONDecodeError)):
        return (str(e).splitlines() or [type(e).__name__])[0]
    return type(e).__name__


def _origin(url):
    u = urllib.parse.urlparse(url)
    return u.scheme.lower(), (u.hostname or "").lower(), u.port or {"https": 443, "http": 80}.get(u.scheme.lower())


def _to_ns_str(ts):
    if ts is None:
        return ""
    if isinstance(ts, (int, float)):
        return str(int(ts))
    s = str(ts).strip()
    if s.isdigit():
        return s
    # exact nanoseconds: SigNoz matches the timestamp exactly, so no float and no microsecond cut
    m = re.match(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d{1,9}))?(Z|[+-]\d{2}:\d{2})$", s)
    if not m:
        return s
    try:
        dt = datetime.fromisoformat(m.group(1) + (m.group(3).replace("Z", "+00:00")))
    except ValueError:
        return s
    frac = int((m.group(2) or "0").ljust(9, "0"))
    return str(int(dt.timestamp()) * 1_000_000_000 + frac)


# ---------- Injection protection ----------


def _clean_source_text(s):
    if s is None:
        return ""
    s = str(s)
    while "<!--" in s or "-->" in s:  # repeat: "<<!--!--" must not leave a "<!--" behind
        s = s.replace("<!--", "").replace("-->", "")
    return s


def _safe_inline(text):
    text = " ".join(_clean_source_text(text).split())  # a newline would end the code span
    if not text:
        return "—"
    runs = re.findall(r"`+", text)
    max_run = max((len(r) for r in runs), default=0)
    delim = "`" * (max_run + 1)
    pad = " " if text.startswith("`") or text.endswith("`") else ""
    return f"{delim}{pad}{text}{pad}{delim}"


def _safe_fence(lines):
    if isinstance(lines, list):
        text = "\n".join(_clean_source_text(line) for line in lines)
    else:
        text = _clean_source_text(lines)
    runs = re.findall(r"`+", text)
    max_run = max((len(r) for r in runs), default=0)
    fence = "`" * max(3, max_run + 1)
    return [fence] + text.splitlines() + [fence]


def _format_title(source, title):
    clean = re.sub(r"[\r\n]+", " ", _clean_source_text(title)).strip()
    return clean[:200]


# ---------- Sentry ----------


def _link_next(headers, base_url=None):
    """The next-page URL from a `Link` header, or None. Follows Sentry's
    `rel="next"; results="true"` cursor and stops when results="false".
    The Sentry Link next URL is followed only when its scheme+host equal base_url's."""
    link = headers.get("Link") or headers.get("link")
    if not link:
        return None
    for part in link.split(","):
        if 'rel="next"' not in part:
            continue
        if 'results="false"' in part:
            return None
        try:
            nxt = part[part.index("<") + 1:part.index(">")]
        except ValueError:
            return None
        if base_url:
            if _origin(nxt) != _origin(base_url):
                return None
        return nxt
    return None


def _sentry_issues(base, org, project, token):
    """All pages (max SENTRY_PAGES_MAX) of unresolved errors for one project."""
    path = (f"{base}/api/0/projects/{urllib.parse.quote(org)}/{urllib.parse.quote(project)}/issues/"
            "?query=is:unresolved%20lastSeen:-24h&statsPeriod=24h")
    headers = {"Authorization": f"Bearer {token}"}
    issues, url = [], path
    for _ in range(SENTRY_PAGES_MAX):
        status, hdrs, data = _json("GET", url, headers=headers, source="sentry")
        if status != 200:
            raise FactoryError(f"GET {url} -> HTTP {status}")
        if isinstance(data, list):
            issues.extend(data)
        nxt = _link_next(hdrs, base_url=base)
        if not nxt:
            break
        url = nxt
    return issues


def _sentry_event(base, org, issue_id, token, which="latest"):
    """The issue's latest (or oldest) event."""
    status, _, data = _json(
        "GET", f"{base}/api/0/organizations/{urllib.parse.quote(org)}/issues/{issue_id}/events/{which}/",
        headers={"Authorization": f"Bearer {token}"}, source="sentry")
    if status != 200:
        raise FactoryError(f"GET {which} event -> HTTP {status}")
    return data or {}


def _events_24h(issue):
    total = 0
    for bucket in (issue.get("stats") or {}).get("24h") or []:
        if isinstance(bucket, (list, tuple)) and len(bucket) > 1 and isinstance(bucket[1], (int, float)):
            total += bucket[1]
    return int(total)


def ignored(text, cfg):
    """True when the error text contains one of the config's ignore substrings (case-sensitive)."""
    patterns = cfg.get("ignore", DEFAULT_SWEEP["ignore"])
    return any(p.strip() and p in (text or "") for p in patterns)


def keep_sentry(issue, cfg, now):
    """Whether an unresolved Sentry issue is worth filing: error category always (performance
    only with include_performance), and busy (24 h events >= min_events), new, or regressed."""
    if ignored(f"{issue.get('title') or ''} {(issue.get('metadata') or {}).get('value') or ''}", cfg):
        return False
    cat = issue.get("issueCategory") or ""
    if cat == "performance":
        if not cfg.get("include_performance"):
            return False
    elif cat != "error":
        return False
    if _events_24h(issue) >= cfg["min_events"]:
        return True
    if _within_24h(issue.get("firstSeen"), now):
        return True
    return issue.get("substatus") == "regressed"


def sentry_frames(event):
    """Up to 8 in-app stack frames (filename, function, lineNo) from the exception entry,
    using the LAST exception value that has in-app frames (chained exceptions)."""
    last_frames = []
    for entry in event.get("entries") or []:
        if entry.get("type") != "exception":
            continue
        for value in (entry.get("data") or {}).get("values") or []:
            frames = (value.get("stacktrace") or {}).get("frames") or []
            in_app = [
                {"filename": f.get("filename") or "", "function": f.get("function") or "",
                 "lineNo": f.get("lineNo")}
                for f in frames if f.get("inApp")
            ]
            if in_app:
                last_frames = in_app
    return last_frames[:8]


def collect_sentry(cfg, now):
    """Kept Sentry issues as candidate dicts, one per mapped project."""
    token = secrets.get_secret("sentry-token")
    base, org = _sentry_conf(cfg)
    sentry = cfg.get("sentry") or {}
    out = []
    for project, repo in (sentry.get("projects") or {}).items():
        for issue in _sentry_issues(base, org, project, token):
            if not keep_sentry(issue, cfg, now):
                continue
            key = str(issue.get("shortId") or issue.get("id"))
            out.append({
                "source": "sentry",
                "repo": repo,
                "key": key,
                "marker": marker("sentry", key),
                "count": _events_24h(issue),
                "raw": issue,
                "lastSeen": issue.get("lastSeen"),
                "title": f"[Sentry] {issue.get('title') or 'Unknown error'}",
            })
    return out, []


# ---------- SigNoz ----------


def _ns(now):
    return now.timestamp() * 1_000_000_000


def signoz_list(base, key, now, limit=SIGNOZ_LIMIT, hours=24, service=None, offset=0):
    """POST /api/v1/listErrors over the last 24 h, ordered by exceptionCount. SigNoz reads
    `start`/`end` as nanosecond timestamps encoded as JSON strings."""
    end_ns = int(_ns(now))
    start_ns = int(_ns(now - timedelta(hours=hours)))
    body = {"start": str(start_ns), "end": str(end_ns), "order": "descending",
            "orderParam": "exceptionCount", "limit": limit, "offset": offset}
    if service:
        body["serviceName"] = service
    status, _, data = _json("POST", f"{base}/api/v1/listErrors",
                            headers={"SIGNOZ-API-KEY": key}, body=body, source="signoz")
    if status != 200:
        raise FactoryError(f"POST listErrors -> HTTP {status}")
    if data is None:  # SigNoz sends null for an empty list
        return []
    if isinstance(data, dict):
        keys = [k for k in ("data", "errors", "list") if k in data]
        data = (data[keys[0]] or []) if keys else None
    if not isinstance(data, list):
        raise FactoryError("POST listErrors returned an unexpected body")
    return data


def signoz_detail(base, key, group_id, last_seen):
    """GET /api/v1/errorFromGroupID for the stacktrace at the group's last seen time."""
    ts_ns = _to_ns_str(last_seen)
    status, _, data = _json(
        "GET", f"{base}/api/v1/errorFromGroupID?groupID={urllib.parse.quote(str(group_id))}"
               f"&timestamp={urllib.parse.quote(ts_ns)}",
        headers={"SIGNOZ-API-KEY": key}, source="signoz")
    if status != 200:
        raise FactoryError(f"GET errorFromGroupID -> HTTP {status}")
    return data or {}


EXTENSION_PREFIXES = (
    "chrome-extension://",
    "moz-extension://",
    "safari-extension://",
    "safari-web-extension://",
    "webkit-masked-url://",
)
BROWSER_TAGS = ("client.kind", "client.source", "client.path", "client.app", "user_agent.original")
EXTENSION_SCRIPTS = {
    "inpage.js",
    "inpage.iife.js",
    "contentscript.js",
    "content-script.js",
    "popup.js",
}


def signoz_trace(base, key, trace_id):
    """GET /api/v1/traces/{traceID} for the trace spans."""
    status, _, data = _json(
        "GET", f"{base}/api/v1/traces/{urllib.parse.quote(str(trace_id))}",
        headers={"SIGNOZ-API-KEY": key}, source="signoz")
    if status != 200:
        raise FactoryError(f"GET traces -> HTTP {status}")
    return data or []


def _script_name(source):
    clean = source.split("#", 1)[0].split("?", 1)[0]
    return re.sub(r"(?::\d+)+$", "", clean.rsplit("/", 1)[-1])


def client_span_tags(trace_json, span_id):
    """The tags of our browser reporter's `client.error` span `span_id` in a SigNoz trace,
    or None when the span is missing or is not a browser report."""
    if not span_id or not isinstance(trace_json, list) or not trace_json or not isinstance(trace_json[0], dict):
        return None
    cols, events = trace_json[0].get("columns"), trace_json[0].get("events")
    if not isinstance(cols, list) or not isinstance(events, list):
        return None
    idx = {c: i for i, c in enumerate(cols) if isinstance(c, str)}
    if "SpanId" not in idx or "Name" not in idx:
        return None
    span_row = next((r for r in events if isinstance(r, list) and len(r) > idx["SpanId"] and r[idx["SpanId"]] == span_id), None)
    if span_row is None or len(span_row) <= idx["Name"] or span_row[idx["Name"]] != "client.error":
        return None
    tags = {}
    if "TagsKeys" in idx and "TagsValues" in idx and len(span_row) > max(idx["TagsKeys"], idx["TagsValues"]):
        keys, vals = span_row[idx["TagsKeys"]], span_row[idx["TagsValues"]]
        if isinstance(keys, list) and isinstance(vals, list):
            tags = {k: v for k, v in zip(keys, vals) if isinstance(k, str)}
    return tags


def foreign_reason(trace_json, span_id):
    """Return a reason when a SigNoz browser error span came from an extension or host-app
    bridge instead of our scripts, or None otherwise."""
    tags = client_span_tags(trace_json, span_id)
    if tags is None:
        return None
    source = tags.get("client.source")
    if not isinstance(source, str) or not source.strip():
        # Only an uncaught error names its script; a captured console.error never does,
        # so a missing source is evidence only for client.kind "error".
        if tags.get("client.kind") == "error":
            return "browser error with no script source (host app or extension)"
        return None
    src = source.strip()
    name = _script_name(src)
    if src.lower().startswith(EXTENSION_PREFIXES) or name.lower() in EXTENSION_SCRIPTS:
        return f"extension script {name or src}"
    return None


# Scripts the browser itself injects (Chrome on iOS, in-app browsers), not ours
INJECTED_PREFIXES = EXTENSION_PREFIXES + ("app:///executors/",)


def sentry_page_path(event):
    """The path of the page the event happened on (lowercase, no trailing slash), or None."""
    url = next((((e.get("data") or {}).get("url")) for e in event.get("entries") or []
                if e.get("type") == "request"), None)
    if not url:  # tags come as {"key", "value"} objects or as [key, value] pairs
        pairs = [(t.get("key"), t.get("value")) if isinstance(t, dict) else tuple(t)[:2] for t in event.get("tags") or []]
        url = next((v for k, v in pairs if k == "url"), None)
    if not isinstance(url, str) or not url:
        return None
    return urllib.parse.urlparse(url).path.rstrip("/").lower()


def _foreign_frame(filename, page_path):
    """True only for a frame we can positively place outside our code: `<anonymous>`, an
    extension or browser-injected script, or the page document itself as the file (a script
    the browser or a third party ran inline: `app:///en/products` on the page `/en/products`).
    Anything else, a blank name or an extensionless bundle included, may be ours.
    ponytail: an inline script we ship ourselves would also be judged foreign; skipped keys stay
    in the run history, and `foreign_filter false` turns the filter off."""
    name = re.split(r"[?#]", filename or "", maxsplit=1)[0].lower()
    if name == "<anonymous>" or name.startswith(INJECTED_PREFIXES):
        return True
    return name.startswith("app:///") and name[6:].rstrip("/") == page_path


def sentry_foreign_reason(event):
    """Return a reason when every in-app frame of a Sentry event, across all its chained
    exceptions, is foreign (see `_foreign_frame`), or None. An event with no frames, or one
    of an unexpected shape, proves nothing."""
    try:
        names = [f.get("filename") or "" for e in event.get("entries") or [] if e.get("type") == "exception"
                 for v in (e.get("data") or {}).get("values") or []
                 for f in (v.get("stacktrace") or {}).get("frames") or [] if f.get("inApp")]
        page = sentry_page_path(event)
        if not names or not all(_foreign_frame(n, page) for n in names):
            return None
    except (AttributeError, TypeError, ValueError):
        return None
    names = ", ".join(sorted({n or "?" for n in names}))[:200]
    return "no stack frame in our scripts (" + re.sub(r"[\x00-\x1f\x7f]", "?", names) + ")"


def signoz_frames(stacktrace):
    """The first 8 non-empty lines of a stacktrace string."""
    return [ln for ln in (stacktrace or "").splitlines() if ln.strip()][:8]


def keep_signoz(group, cfg, now):
    if ignored(f"{group.get('exceptionType') or ''} {group.get('exceptionMessage') or ''}", cfg):
        return False
    if (group.get("exceptionCount") or 0) >= cfg["min_events"]:
        return True
    return _within_24h(group.get("firstSeen"), now)


def collect_signoz(cfg, now):
    """Kept SigNoz error groups as candidate dicts, mapped to repos. Returns
    (candidates, unmapped_service_names) so the run can report groups with no repo."""
    key = secrets.get_secret("signoz-key")
    base = _signoz_conf(cfg)
    signoz = cfg.get("signoz") or {}
    out, unmapped = [], []
    for group in signoz_list(base, key, now):
        if not keep_signoz(group, cfg, now):
            continue
        service = group.get("serviceName") or ""
        repo = (signoz.get("services") or {}).get(service) or signoz.get("default_repo")
        if not repo:
            unmapped.append(service or "?")
            continue
        group_id = str(group.get("groupID") or "")
        out.append({
            "source": "signoz",
            "repo": repo,
            "key": group_id,
            "marker": marker("signoz", group_id),
            "count": int(group.get("exceptionCount") or 0),
            "raw": group,
            "lastSeen": group.get("lastSeen"),
            "title": f"[SigNoz] {group.get('exceptionType') or 'error'}: "
                     f"{(group.get('exceptionMessage') or '')[:80]}",
        })
    return out, unmapped


# ---------- PlanetScale slow queries ----------


def _planetscale_token():
    token = secrets.get_secret("planetscale-token")
    if ":" not in token:
        raise FactoryError("secret 'planetscale-token' must be <token id>:<token> "
                           "(set it: factory secret set planetscale-token)")
    return token


def planetscale_insights(base, org, target, token, limit=PLANETSCALE_PAGE):
    """(rows, next_page): the last day's query statistics of one "<db>/<branch>", slowest p99 first."""
    db, _, branch = target.partition("/")
    if not db or not branch or "/" in branch:
        raise FactoryError(f"bad planetscale database {target!r}: use <db>/<branch>")
    org, db, branch = (urllib.parse.quote(x, safe="") for x in (org, db, branch))
    status, _, data = _json(
        "GET", f"{base}/v1/organizations/{org}/databases/{db}/branches/{branch}/insights"
               f"?period=1d&per_page={limit}&sort=p99Latency&dir=desc",
        headers={"Authorization": token}, source="planetscale")
    if status != 200 or not isinstance(data, dict) or not isinstance(data.get("data"), list):
        raise FactoryError(f"GET insights -> HTTP {status}, unexpected body")
    return data["data"], data.get("next_page")


def _normalize_sql(sql, keyspace):
    """One spelling per query: the API fingerprints it apart with and without its schema prefix."""
    text = sql.replace("`", "")
    if keyspace:
        # repeated: a table can have its schema's name (shop.shop.id and shop.id are one column)
        text = re.sub(rf"(?<![\w.$])(?:{re.escape(keyspace)}\.)+", "", text, flags=re.IGNORECASE)
    return " ".join(text.split()).lower()


def group_slow_queries(target, rows):
    """Merge the rows of one database that are the same query: {key: group}."""
    groups = {}
    for r in rows:
        keyspace, sql = r.get("keyspace") or "", r.get("normalized_sql") or ""
        norm = _normalize_sql(sql, keyspace) or str(r.get("fingerprint"))
        key = hashlib.sha256(f"{target}\n{norm}".encode("utf-8", "replace")).hexdigest()[:16]
        g = groups.setdefault(key, {"key": key, "database": target, "sql": sql, "statement": r.get("statement_type"),
                                    "tables": [], "count": 0, "p99": 0.0, "time": 0.0, "rows_ratio": 0.0,
                                    "share": 0.0, "last_run": None})
        n = int(r.get("query_count") or 0)
        total = g["count"] + n
        for field, source in (("time", "time_per_query"), ("rows_ratio", "rows_read_per_returned")):
            if total:  # weighted by run count
                g[field] = (g[field] * g["count"] + float(r.get(source) or 0) * n) / total
        g["count"] = total
        g["p99"] = max(g["p99"], float(r.get("p99_latency") or 0))
        g["share"] += float(r.get("sum_total_duration_percent") or 0)
        seen = r.get("last_run_at")
        if _parse_ts(seen) and (not g["last_run"] or _parse_ts(seen) > _parse_ts(g["last_run"])):
            g["last_run"] = seen
        for table in r.get("tables") or []:
            name = _normalize_sql(str(table), keyspace)
            if name and name not in g["tables"]:
                g["tables"].append(name)
    return groups


def _ms(value):
    return f"{value / 1000:.1f} s" if value >= 1000 else f"{value:.0f} ms"


def collect_planetscale(cfg, report):
    """Severe slow queries (p99 and run count both over their threshold, rated after merging) as
    candidates. `report` receives what is not a candidate: per-database errors, databases whose
    page was cut while still slow, and every group over p99_ms for the dry-run listing."""
    base, ps = _planetscale_conf(cfg)
    token = _planetscale_token()
    out = []
    for target, repo in ps["databases"].items():
        try:  # one failing database never stops the others
            rows, next_page = planetscale_insights(base, ps["org"], target, token)
            groups = group_slow_queries(target, rows)
            # rows are sorted by p99: if the last one is still slow, the next page may hold severe ones
            cut = bool(next_page and rows and float(rows[-1].get("p99_latency") or 0) >= ps["p99_ms"])
        except Exception as e:
            report["errors"][f"planetscale {target}"] = _err_text(e)
            continue
        if cut:
            report["cut"].append(f"planetscale {target}")
        for g in groups.values():
            if g["p99"] < ps["p99_ms"]:
                continue
            severe = g["count"] >= ps["min_count"]
            title = (f"Slow query on {', '.join(g['tables'][:3]) or 'unknown tables'}: "
                     f"p99 {_ms(g['p99'])}, {g['count']} runs a day")
            report["slow"].append(f"planetscale {repo} {g['key']}: {'severe' if severe else 'mild'}: "
                                  f"{_format_title('planetscale', title)}")
            if severe:
                out.append({"source": "planetscale", "repo": repo, "key": g["key"],
                            "marker": marker("planetscale", g["key"]), "count": g["count"], "raw": g,
                            "lastSeen": g["last_run"], "title": title})
    return out, []


# ---------- issue bodies ----------


def marker(source, key):
    return f"factory-sweep: {source}:{key}"


def _fmt_ts(ts):
    return ts if isinstance(ts, str) else ""


def sentry_body(issue, frames):
    lines = [
        f"24h events: {_events_24h(issue)}",
        f"Total events: {issue.get('count') if issue.get('count') is not None else '—'}",
        f"Users: {issue.get('userCount') if issue.get('userCount') is not None else '—'}",
        f"First seen: {_fmt_ts(issue.get('firstSeen'))}",
        f"Last seen: {_fmt_ts(issue.get('lastSeen'))}",
        f"Culprit: {_safe_inline(issue.get('culprit'))}",
        f"Link: {issue.get('permalink') or ''}",
    ]
    if frames:
        frame_lines = [f"{f['filename']}:{f['lineNo']} in {f['function']}" for f in frames]
        lines += ["", "Stack (in-app frames):"] + _safe_fence(frame_lines)
    lines += ["", marker("sentry", issue.get("shortId") or issue.get("id"))]
    return "\n".join(lines)


def signoz_body(group, frames, base):
    group_id = str(group.get("groupID") or "")
    ts_ns = _to_ns_str(group.get("lastSeen"))
    link = f"{base}/error-detail?groupId={urllib.parse.quote(group_id)}"
    if ts_ns:
        link += f"&timestamp={urllib.parse.quote(ts_ns)}"
    lines = [
        f"24h events: {group.get('exceptionCount') if group.get('exceptionCount') is not None else '—'}",
        f"Service: {_safe_inline(group.get('serviceName'))}",
        f"First seen: {_fmt_ts(group.get('firstSeen'))}",
        f"Last seen: {_fmt_ts(group.get('lastSeen'))}",
        f"Link: {link}",
    ]
    if frames:
        lines += ["", "Stack:"] + _safe_fence(frames)
    lines += ["", marker("signoz", group_id)]
    return "\n".join(lines)


def planetscale_body(g):
    lines = [
        f"p99 latency: {_ms(g['p99'])}",
        f"Runs in the last 24 h: {g['count']}",
        f"Average time per run: {_ms(g['time'])}",
        f"Rows read per row returned: {g['rows_ratio']:.1f}",
        f"Share of total database time: {g['share']:.1f}%",
        f"Database: {_safe_inline(g['database'])}",
        f"Tables: {_safe_inline(', '.join(g['tables']))}",
        f"Statement: {_safe_inline(g['statement'])}",
        f"Last run: {_safe_inline(g['last_run'])}",
        "",
        "Query (cut at 2,000 characters):" if len(g["sql"]) > SQL_MAX else "Query:",
        *_safe_fence(g["sql"][:SQL_MAX]),
        "",
        marker("planetscale", g["key"]),
    ]
    return "\n".join(lines)


# ---------- filing ----------


def list_source_issues(repo, source=None, state="all", label=None, since=None):
    """Raw issue rows carrying the `source:<source>` label or a custom `label` (pull requests dropped),
    read with the REST issues API (not search: `gh issue list --label` goes through the search index, which lags).
    `since` (an ISO timestamp) keeps the issues updated after it: opening or closing one updates it.
    A read failure raises: the caller must not file blind (that would duplicate every open issue)."""
    items = []
    lbl = label if label is not None else f"source:{source}"
    tail = f"&since={urllib.parse.quote(since)}" if since else ""
    for page in range(1, 11):
        url = (f"repos/{repo}/issues?state={state}&per_page=100&page={page}&labels="
               + urllib.parse.quote(lbl) + tail)
        batch = sources.gh_json("api", url)
        if not isinstance(batch, list):
            raise FactoryError(f"listing {repo} issues returned {type(batch).__name__}")
        items.extend(it for it in batch if "pull_request" not in it)
        if len(batch) < 100:
            break
    return items


def marker_map(items, source):
    """{marker: issue} from raw issue rows. Only bodies whose LAST non-empty line is exactly a
    marker count. An open issue wins; among closed ones the most recently closed wins."""
    by_marker = {}
    prefix = f"factory-sweep: {source}:"
    for it in items:
        lines = [ln.strip() for ln in (it.get("body") or "").splitlines() if ln.strip()]
        if not lines or not lines[-1].startswith(prefix):
            continue
        issue = {"number": it.get("number"), "state": (it.get("state") or "").upper(),
                 "stateReason": it.get("state_reason") or "", "closedAt": it.get("closed_at"),
                 "title": it.get("title") or ""}
        cur = by_marker.get(lines[-1])
        if cur is None or _better_prior(issue, cur):
            by_marker[lines[-1]] = issue
    return by_marker


def list_sweep_issues(repo, source):
    """{marker: issue} for this repo's existing sweep issues, read once per run (see
    `list_source_issues` for why the REST API)."""
    return marker_map(list_source_issues(repo, source), source)


def _better_prior(new, cur):
    if cur["state"] == "OPEN":
        return False
    if new["state"] == "OPEN":
        return True
    return (new.get("closedAt") or "") > (cur.get("closedAt") or "")


def candidate_body(c, cfg):
    """The issue body, with stack frames when the detail call works (a failing detail call files
    the issue without frames)."""
    frames = []
    if c["source"] == "sentry":
        try:
            base, org = _sentry_conf(cfg)
            c["event"] = _sentry_event(base, org, c["raw"].get("id"), secrets.get_secret("sentry-token"))
            frames = sentry_frames(c["event"])
        except Exception:
            c["event"] = {}
        return sentry_body(c["raw"], frames)
    if c["source"] == "planetscale":
        return planetscale_body(c["raw"])
    base = _signoz_conf(cfg)
    try:
        detail = signoz_detail(base, secrets.get_secret("signoz-key"), c["key"], c.get("lastSeen"))
        frames = signoz_frames(detail.get("exceptionStacktrace"))
        c["detail"] = detail
    except Exception:
        frames = []
    return signoz_body(c["raw"], frames, base)


def ensure_labels(repo, source, labels=()):
    from . import board
    board._ensure_label(repo, INTAKE_LABEL, INTAKE_LABEL_DESC, INTAKE_LABEL_COLOR)
    label = f"source:{source}"
    board._ensure_label(repo, label, SOURCE_LABEL_DESC[source], SOURCE_LABEL_COLOR[source])
    for extra in labels:
        board._ensure_label(repo, extra, NEEDS_LABEL_DESC, NEEDS_LABEL_COLOR)


def create_issue(repo, title, body, source, labels=()):
    argv = ["gh", "issue", "create", "--repo", repo, "--title", title, "--body", body,
            "--label", INTAKE_LABEL, "--label", f"source:{source}"]
    for label in labels:
        argv += ["--label", label]
    out = sources.run(*argv)
    number = (out or "").strip().rstrip("/").split("/")[-1]
    try:
        return int(number)
    except ValueError:
        return number


# ---------- run ----------


def collect(source, cfg, now, report=None):
    if source == "sentry":
        return collect_sentry(cfg, now)
    if source == "signoz":
        return collect_signoz(cfg, now)
    if source == "planetscale":
        return collect_planetscale(cfg, report)
    raise FactoryError(f"unknown source {source!r}")


def _prior_skip(c, prior):
    """(skip reason, regression_of) for a candidate and its prior sweep issue (or None): an open
    one or one closed before the error came back is "already filed", one closed as not planned is
    "dismissed"; one closed as completed and seen again after the close is filed as a regression."""
    if prior is None:
        return None, None
    st = (prior.get("state") or "").upper()
    if st == "OPEN":
        return "already filed", None
    if st != "CLOSED":
        return None, None
    reason = (prior.get("stateReason") or "").lower()
    if reason == "completed":
        closed_at = _parse_ts(prior.get("closedAt"))
        last_seen = _parse_ts(c.get("lastSeen"))
        grace = SLOW_REGRESSION_GRACE if c["source"] == "planetscale" else timedelta(0)
        if last_seen and closed_at and last_seen > closed_at + grace:
            return None, prior.get("number")
        return "already filed", None
    return "dismissed", None  # not planned, or a reason we do not know


def run(source="all", dry=False, now=None):
    now = now or datetime.now(timezone.utc)
    cfg = sweep()
    which = [source]
    if source == "all":  # planetscale joins only once configured
        which = ["sentry", "signoz"] + (["planetscale"] if planetscale_configured(cfg) else [])
    results, filed, errors = [], [], {}
    candidates, skipped = [], {}
    report = {"errors": {}, "cut": [], "slow": []}  # filled by planetscale only

    for src in which:
        try:
            cands, unmapped = collect(src, cfg, now, report)
            candidates.extend(cands)
            for svc in unmapped:
                skipped.setdefault("no repo mapped", []).append(f"signoz {svc}")
                results.append(f"signoz: skipped no repo mapped for service {svc}")
        except Exception as e:
            # Exception class + first line, and never header values
            err_msg = _err_text(e)
            errors[src] = err_msg
            results.append(f"{src}: error: {err_msg}")

    for name, msg in report["errors"].items():
        errors[name] = msg
        results.append(f"{name}: error: {msg}")
    for name in report["cut"]:
        skipped.setdefault("page cut", []).append(name)
        results.append(f"{name}: only the {PLANETSCALE_PAGE} slowest rows were read and the last is still "
                       "over p99_ms: more slow queries may exist")
    if dry:
        results.extend(report["slow"])

    # errors before slow queries (a query's run count dwarfs an error count and would take the
    # whole cap), then biggest 24 h count first; then per-repo cap and dedupe, then file
    candidates.sort(key=lambda c: (c["source"] != "planetscale", c["count"]), reverse=True)
    per_repo, ensured = {}, set()
    seen_markers = set()
    repo_issues = {}
    lines, outcome, reserved = [None] * len(candidates), [None] * len(candidates), set()

    def get_prior_issues(repo, src):
        k = (repo, src)
        if k not in repo_issues:
            try:
                repo_issues[k] = list_sweep_issues(repo, src)
            except Exception as e:  # a failed read is kept for the run too: fail closed, one call
                repo_issues[k] = e
        if isinstance(repo_issues[k], Exception):
            raise repo_issues[k]
        return repo_issues[k]

    def handle(i, cap):
        """Settle candidate i: write its one result line and return "filed", "skipped" (before
        any fetch), "cap", "foreign" or "error"."""
        c = candidates[i]
        repo, m, key, src = c["repo"], c["marker"], c["key"], c["source"]

        # Item 2: In-run seen set of markers: never file the same marker twice in one run
        if m in seen_markers:
            skipped.setdefault("already filed", []).append(f"{src} {repo} {key}")
            lines[i] = f"{src} {repo} {key}: skipped (already filed in run)"
            return "skipped"

        try:
            priors = get_prior_issues(repo, src)
        except Exception as e:  # never file blind: that would duplicate every open issue
            skipped.setdefault("cannot list existing issues", []).append(f"{src} {repo} {key}")
            lines[i] = f"{src} {repo} {key}: skipped (cannot list existing issues: {_err_text(e)})"
            return "skipped"
        prior = priors.get(m)
        why, regression_of = _prior_skip(c, prior)
        if why:
            seen_markers.add(m)
            skipped.setdefault(why, []).append(f"{src} {repo} {key}")
            lines[i] = f"{src} {repo} {key}: skipped ({why} #{prior.get('number')})"
            return "skipped"

        if cap and per_repo.get(repo, 0) >= cfg["max_per_repo"]:
            seen_markers.add(m)
            skipped.setdefault("cap", []).append(f"{src} {repo} {key}")
            lines[i] = f"{src} {repo} {key}: skipped (cap)"
            return "cap"

        if dry:
            per_repo[repo] = per_repo.get(repo, 0) + 1
            seen_markers.add(m)
            lines[i] = (f"{src} {repo} {key}: would file", f": {_format_title(src, c['title'])} ({c['count']} in 24 h)")
            return "filed"

        body = candidate_body(c, cfg)  # detail fetch only for issues that will be filed
        title = _format_title(src, c["title"])

        if src == "sentry" and cfg.get("foreign_filter", True):
            reason = sentry_foreign_reason(c.get("event"))
            if reason:  # anyone can send the latest event: the issue's first event must be foreign too
                try:
                    base, org = _sentry_conf(cfg)
                    oldest = _sentry_event(base, org, c["raw"].get("id"), secrets.get_secret("sentry-token"), "oldest")
                except Exception:
                    oldest = {}
                if not sentry_foreign_reason(oldest):
                    reason = None
            if reason:
                seen_markers.add(m)
                skipped.setdefault("foreign", []).append(f"{src} {repo} {key}")
                lines[i] = f"{src} {repo} {key}: skipped (foreign source: {reason}): {title}"
                return "foreign"

        if src == "signoz" and cfg.get("foreign_filter", True):
            detail = c.get("detail") or {}
            trace_id, span_id = detail.get("traceID"), detail.get("spanID")
            if trace_id and span_id:
                try:
                    trace = signoz_trace(_signoz_conf(cfg), secrets.get_secret("signoz-key"), trace_id)
                    reason = foreign_reason(trace, span_id)
                    tags = client_span_tags(trace, span_id) or {}
                except Exception:
                    reason, tags = None, {}
                if reason:
                    seen_markers.add(m)
                    skipped.setdefault("foreign", []).append(f"{src} {repo} {key}")
                    lines[i] = f"{src} {repo} {key}: skipped (foreign source: {reason}): {title}"
                    return "foreign"
                # The fix agent reads the issue: give it the evidence the trace holds
                # Values come from a public endpoint: render each as inert inline code, and keep
                # the dedupe marker as the body's last line (marker_map reads only that line).
                shown = [(k, tags[k]) for k in BROWSER_TAGS if str(tags.get(k) or "").strip()]
                if shown:
                    head, marker = body.rstrip().rsplit("\n", 1)
                    report = "\n".join(f"- `{k}`: {_safe_inline(str(v)[:300])}" for k, v in shown)
                    body = f"{head}\n\n**Browser report (from the trace span)**\n{report}\n\n{marker}"

        if regression_of is not None:
            body = f"Regression of #{regression_of}\n\n{body}"

        try:  # one failing issue never stops the run
            if (repo, src) not in ensured:
                ensure_labels(repo, src)
                ensured.add((repo, src))
            number = create_issue(repo, title, body, src)
            per_repo[repo] = per_repo.get(repo, 0) + 1
            seen_markers.add(m)
            filed.append({"repo": repo, "number": number, "source": src, "title": title})
            lines[i] = (f"{src} {repo} {key}: filed #{number}", "")
            return "filed"
        except Exception as e:
            err_line = str(e).splitlines()[0] if str(e) else type(e).__name__
            skipped[m] = f"error: {err_line}"
            lines[i] = f"{src} {repo} {key}: error: {err_line}"
            return "error"

    # Pass 1: each source with something to file on a repo gets one of its max_per_repo slots
    # (sources in the order above), so 5+ new errors a day never starve the slow queries. A
    # source's candidates are tried in order until one is filed; at most max_per_repo of them
    # reach the foreign filter or create_issue, which bounds trace fetches.
    by_repo = {}  # repo -> {source -> [candidate index]}, both in sorted order
    for i, c in enumerate(candidates):
        by_repo.setdefault(c["repo"], {}).setdefault(c["source"], []).append(i)
    for repo, by_src in by_repo.items():
        for idxs in by_src.values():
            if per_repo.get(repo, 0) >= cfg["max_per_repo"]:
                break
            tries = 0
            for i in idxs:
                outcome[i] = handle(i, cap=False)
                if outcome[i] == "filed":
                    reserved.add(i)
                    break
                if outcome[i] != "skipped":
                    tries += 1
                    if tries >= cfg["max_per_repo"]:
                        break

    # Pass 2: everything else, in order, under the plain per-repo cap
    for i in range(len(candidates)):
        if outcome[i] is None:
            outcome[i] = handle(i, cap=True)

    # A pass-1 filing is a "reserved slot" when the cap alone would have stopped it: the repo's
    # filed or capped candidates ahead of it in the order already reach max_per_repo.
    ahead = {}
    for i, c in enumerate(candidates):
        n = ahead.get(c["repo"], 0)
        line = lines[i]
        if isinstance(line, tuple):  # a filed line is (head, tail): the label goes between them
            slot = " (reserved slot)" if i in reserved and n >= cfg["max_per_repo"] else ""
            line = line[0] + slot + line[1]
        results.append(line)
        if outcome[i] in ("filed", "cap"):
            ahead[c["repo"]] = n + 1

    summary = {"source": source, "dry": dry, "swept": len(candidates),
               "filed": [{"repo": f["repo"], "number": f["number"], "source": f["source"]} for f in filed],
               "skipped": skipped, "skipped_foreign": len(skipped.get("foreign", [])), "error": errors}
    if not dry:
        _record_history(cfg, now, summary)
    text = "\n".join(results) or "no errors to file"
    return summary, text


def _record_history(cfg, now, summary):
    """Append one run to history under the lock, re-reading sweep.json so a concurrent
    `sweep map` / `config set` is kept."""
    source, swept = summary.get("source", "all"), summary.get("swept", 0)
    filed, skipped, errors = summary.get("filed", []), summary.get("skipped", {}), summary.get("error", {})
    entry = {
        "at": store.iso(now),
        "source": source,
        "swept": swept,
        "filed": [{"repo": f["repo"], "number": f["number"], "source": f["source"]} for f in filed],
        "skipped": skipped,
        "error": errors,
    }
    with store.lock():
        fresh = sweep()
        hist = fresh.setdefault("history", [])
        hist.append(entry)
        del hist[:-HISTORY_MAX]
        save_sweep(fresh)
        cfg["history"] = hist


# ---------- counts (release-manager error checks) ----------

COUNT_PAGES_MAX = 10
WATCH_SINCE_ENV = "FACTORY_WATCH_SINCE"  # set by `release watch`: count only errors after it started
WATCH_MERGED_ENV = "FACTORY_WATCH_MERGED"  # set by whoever starts the watch: when the release was merged


def _sentry_total(base, org, token, project, end, hours, cfg):
    """Error and message events (everything but transactions) for one Sentry project in the
    `hours` before `end`. Sentry no longer serves a default dataset on this endpoint (HTTP 410),
    so the query names the errors dataset, which holds error and message events."""
    start = end - timedelta(hours=hours)
    skip = "".join(f' !message:"*{p}*"' for p in cfg.get("ignore", DEFAULT_SWEEP["ignore"])
                   if p.strip() and not set(p) & set('"*\\'))  # Sentry would read these as syntax
    q = urllib.parse.quote(f"!event.type:transaction project:{project}{skip}")
    status, _, data = _json(
        "GET", f"{base}/api/0/organizations/{urllib.parse.quote(org)}/events/?field=count()&query={q}"
               f"&dataset=errors&project=-1&start={start:%Y-%m-%dT%H:%M:%S}&end={end:%Y-%m-%dT%H:%M:%S}",
        headers={"Authorization": f"Bearer {token}"}, source="sentry")
    rows = data.get("data") if isinstance(data, dict) else None
    if status != 200 or not isinstance(rows, list) or not rows or "count()" not in rows[0]:
        raise FactoryError(f"sentry events -> HTTP {status}, unexpected body")
    return int(rows[0]["count()"] or 0)


def _signoz_total(base, key, service, end, hours, cfg):
    """Exceptions for one SigNoz service in the `hours` before `end`, summed over every error
    group not on the sweep's ignore list. Raises rather than undercount when there are more
    groups than it pages through."""
    # ponytail: pages sort by exceptionCount only, so ties may shift a group across pages (±noise)
    total = 0
    for page in range(COUNT_PAGES_MAX):
        groups = signoz_list(base, key, end, limit=1000, hours=hours, service=service, offset=page * 1000)
        total += sum(int(g.get("exceptionCount") or 0) for g in groups if g.get("serviceName") == service
                     and not ignored(f"{g.get('exceptionType') or ''} {g.get('exceptionMessage') or ''}", cfg))
        if len(groups) < 1000:
            return total
    raise FactoryError(f"signoz {service}: more than {COUNT_PAGES_MAX * 1000} error groups, count is unreliable")


def count(source, target, baseline=False, now=None, minutes=60, since=None, before=None):
    """Errors in the last `minutes` (or since `since`, if later), or with baseline=True the
    mean for a window of that length over the 24 hours before it, rounded down. A baseline with
    before= (the merge time) is at least the hour ending then, scaled to the window: a release must
    not be blamed for errors that were already there.
    The release `errors` judge adds a Poisson margin, so short windows stay quiet.
    `target` is a Sentry project slug or a SigNoz service name."""
    now = now or datetime.now(timezone.utc)
    if minutes < 1:
        raise FactoryError("--minutes must be 1 or more")
    window = timedelta(minutes=minutes)
    if since is not None:
        since = since if since.tzinfo else since.replace(tzinfo=timezone.utc)
        if now - window < since < now:
            window = now - since
    if window < timedelta(minutes=1):
        return 0  # the watch just started: nothing to judge yet (Sentry rejects start == end)
    cfg = sweep()
    if source == "sentry":
        base, org = _sentry_conf(cfg)
        token = secrets.get_secret("sentry-token")
        total = lambda end, hours: _sentry_total(base, org, token, target, end, hours, cfg)
    else:
        base, key = _signoz_conf(cfg), secrets.get_secret("signoz-key")
        total = lambda end, hours: _signoz_total(base, key, target, end, hours, cfg)
    if not baseline:
        return total(now, window / timedelta(hours=1))
    seconds = int(window.total_seconds())
    mean = total(now - window, 24) * seconds // 86400
    if before is None:
        return mean
    try:
        before = before if before.tzinfo else before.replace(tzinfo=timezone.utc)
        if before > now - window:  # a merge time inside the judged window would count the release's own errors
            return mean
        return max(mean, total(before, 1) * seconds // 3600)
    except Exception:  # an unreadable hour leaves the 24 h mean
        return mean


# ---------- doctor ----------


def doctor_sentry():
    if not os.path.exists(store.path(SWEEP_REL)):
        return "not configured"
    cfg = sweep()
    sentry = cfg.get("sentry") or {}
    base = (sentry.get("base_url") or "").rstrip("/")
    org = sentry.get("org") or ""
    if not base or not org:
        return "not configured"
    token = secrets.get_secret("sentry-token")
    _sentry_conf(cfg)
    status, _, _ = _json("GET", f"{base}/api/0/organizations/{urllib.parse.quote(org)}/",
                         headers={"Authorization": f"Bearer {token}"}, source="sentry")
    if status != 200:
        raise FactoryError(f"GET organizations -> HTTP {status}")
    return "ok"


def doctor_signoz():
    if not os.path.exists(store.path(SWEEP_REL)):
        return "not configured"
    cfg = sweep()
    signoz = cfg.get("signoz") or {}
    base = (signoz.get("base_url") or "").rstrip("/")
    if not base:
        return "not configured"
    key = secrets.get_secret("signoz-key")
    _signoz_conf(cfg)
    signoz_list(base, key, datetime.now(timezone.utc), limit=1)
    return "ok"


def doctor_planetscale():
    base, ps = _planetscale_conf(sweep())
    token = _planetscale_token()
    for target in ps["databases"]:
        planetscale_insights(base, ps["org"], target, token, limit=1)
    return "ok"


def doctor_checks():
    out = []

    def check(name, fn):
        try:
            res = fn()
            out.append((name, True, res or "ok"))
        except Exception as e:
            out.append((name, False, str(e)))

    check("sweep sentry", doctor_sentry)
    check("sweep signoz", doctor_signoz)
    try:
        configured = planetscale_configured(sweep())
    except Exception:  # a bad sweep.json already fails the two checks above
        configured = False
    if configured:
        check("sweep planetscale", doctor_planetscale)
    return out
