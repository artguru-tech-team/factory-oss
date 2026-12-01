"""PR code review validation, risk-routed review plans, and storage in reviews.jsonl."""
import copy
import fnmatch
import json
import os
import re

from . import config, quota, sources, store
from .store import FactoryError

REL = "reviews.jsonl"
OVERRIDES_REL = "review-overrides.json"
LENSES = ("adversarial", "coupling", "spec", "security", "money", "privacy", "hygiene")
SIMPLIFY_LENS = "simplify"
PLAN_LENSES = (SIMPLIFY_LENS,) + LENSES
TIERS = ("low", "medium", "high", "money")
TIER_RANK = {tier: idx for idx, tier in enumerate(TIERS)}
DEFAULT_ROUNDS = 3
MONEY_MIN_ROUNDS = 2
DEFAULT_SIMPLIFY_MODEL = "sonnet"
DEFAULT_REVIEW_MODEL = "opus"
DEFAULT_UNIFORM_ON = frozenset({SIMPLIFY_LENS, "adversarial", "coupling", "spec"})
MAX_MODEL_LEN = 120
MAX_WHY_LEN = 500

MONEY_PATH_GLOBS = (
    "**/payout*",
    "**/wallet*",
    "**/payment*",
    "**/checkout*",
    "**/fee[s_./-]*",
    "**/withdraw*",
    "**/billing*",
    "**/pricing*",
    "**/ledger*",
    "**/stripe*",
    "**/invoice*",
    "**/refund*",
)
MIGRATION_PATH_GLOBS = (
    "**/migrations/**",
    "prisma/**",
    "**/prisma/**",
    "supabase/migrations/**",
    "**/*migration*.sql",
    "**/[0-9][0-9][0-9][0-9]_*.sql",
)
AUTH_PATH_GLOBS = (
    "**/auth/**",
    "**/middleware.*",
    "**/tokens/**",
    "**/session*",
)

_CLOSING_ISSUE_RE = re.compile(r"(?i)\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s+#([1-9][0-9]*)\b")
_FIELD_LINE_RE = re.compile(r"^\s*(?:[-*]\s*)?(Risk|Area|Kind|Level)\s*:\s*(.+?)\s*$", re.IGNORECASE | re.MULTILINE)
VERDICTS = ("clean", "not-clean")
AXES = ("standards", "spec")
SEVERITIES = ("blocker", "important", "nit")
REVIEW_KEYS = ("verdict", "findings", "rules_wanted")
FINDING_KEYS = ("axis", "severity", "path", "line", "title", "body", "evidence")
MAX_TITLE_LEN = 120
MAX_TEXT_LEN = 4000  # body, evidence, path and each rules_wanted entry

REPO_RE = re.compile(r"[A-Za-z0-9][\w.-]*/[A-Za-z0-9][\w.-]*")
SHA_RE = re.compile(r"[0-9a-f]{40}")


def _require_non_empty_str(val, field, max_len=MAX_TEXT_LEN):
    """Return val when it is a non-blank, storable string of at most max_len characters,
    else raise FactoryError naming field."""
    if not isinstance(val, str) or not val.strip():
        raise FactoryError(f"{field}: must be a non-empty string")
    if len(val) > max_len:
        raise FactoryError(f"{field}: must be at most {max_len} characters")
    try:
        val.encode("utf-8")
    except UnicodeEncodeError:
        raise FactoryError(f"{field}: must be valid text (it holds a lone surrogate)")
    return val


def _check_keys(obj, expected_order, prefix=""):
    """Ensure obj has every expected key and no unknown keys."""
    for key in expected_order:
        if key not in obj:
            path = f"{prefix}.{key}" if prefix else key
            raise FactoryError(f"{path}: missing required field")
    extra = sorted(set(obj) - set(expected_order))
    if extra:
        path = f"{prefix}.{extra[0]}" if prefix else extra[0]
        raise FactoryError(f"{path}: unknown field")


def _validate_finding(item, index):
    """Validate one finding dict at findings[index] and return a clean copy."""
    prefix = f"findings[{index}]"
    if not isinstance(item, dict):
        raise FactoryError(f"{prefix}: must be an object")
    _check_keys(item, FINDING_KEYS, prefix)

    axis = item["axis"]
    if not isinstance(axis, str) or axis not in AXES:
        raise FactoryError(f"{prefix}.axis: must be one of {', '.join(AXES)}")

    severity = item["severity"]
    if not isinstance(severity, str) or severity not in SEVERITIES:
        raise FactoryError(f"{prefix}.severity: must be one of {', '.join(SEVERITIES)}")

    # null for a finding with no file, e.g. a spec requirement that is missing
    fpath = item["path"]
    if fpath is not None:
        fpath = _require_non_empty_str(fpath, f"{prefix}.path")

    line = item["line"]
    if line is not None and (type(line) is not int or line < 1):
        raise FactoryError(f"{prefix}.line: must be an integer >= 1 or null")

    title = _require_non_empty_str(item["title"], f"{prefix}.title", MAX_TITLE_LEN)

    body = _require_non_empty_str(item["body"], f"{prefix}.body")
    evidence = _require_non_empty_str(item["evidence"], f"{prefix}.evidence")

    return {
        "axis": axis,
        "severity": severity,
        "path": fpath,
        "line": line,
        "title": title,
        "body": body,
        "evidence": evidence,
    }


def validate_review(data):
    """Pure validator for a reviewer JSON verdict. Returns a clean copy or raises FactoryError."""
    if not isinstance(data, dict):
        raise FactoryError("review: must be a JSON object")
    _check_keys(data, REVIEW_KEYS)

    verdict = data["verdict"]
    if not isinstance(verdict, str) or verdict not in VERDICTS:
        raise FactoryError(f"verdict: must be one of {', '.join(VERDICTS)}")

    raw_findings = data["findings"]
    if not isinstance(raw_findings, list):
        raise FactoryError("findings: must be a list")
    findings = [_validate_finding(item, i) for i, item in enumerate(raw_findings)]

    raw_rules = data["rules_wanted"]
    if not isinstance(raw_rules, list):
        raise FactoryError("rules_wanted: must be a list")
    rules_wanted = [_require_non_empty_str(r, f"rules_wanted[{i}]") for i, r in enumerate(raw_rules)]

    if verdict == "not-clean" and not findings:
        raise FactoryError("findings: a not-clean verdict needs at least one finding")
    if verdict == "clean":
        for i, item in enumerate(findings):
            if item["severity"] in ("blocker", "important"):
                raise FactoryError(
                    f"verdict: cannot be 'clean' with findings[{i}].severity={item['severity']!r}"
                )

    return {
        "verdict": verdict,
        "findings": findings,
        "rules_wanted": rules_wanted,
    }


def parse_repo_pr(target):
    """Parse '<owner/repo>#<pr>' into (repo, pr_int) or raise FactoryError."""
    if not isinstance(target, str) or "#" not in target:
        raise FactoryError(f"target: expected <owner/repo>#<pr>, got {target!r}")
    repo, _, pr_str = target.strip().partition("#")
    if not REPO_RE.fullmatch(repo):
        raise FactoryError(f"repo: expected owner/repo, got {repo!r}")
    if not re.fullmatch(r"[0-9]+", pr_str) or int(pr_str) < 1:
        raise FactoryError(f"pr: must be a positive integer, got {pr_str!r}")
    return repo, int(pr_str)


def _reject_duplicate_keys(pairs):
    seen = {}
    for key, value in pairs:
        if key in seen:
            raise ValueError(f"duplicate key {key!r}")
        seen[key] = value
    return seen


def _reject_constant(token):
    raise ValueError(f"unexpected JSON constant {token!r}")


def _load_review_file(file_path):
    try:
        with open(file_path, encoding="utf-8") as f:
            return json.loads(f.read(), parse_constant=_reject_constant,
                              object_pairs_hook=_reject_duplicate_keys)
    except OSError as e:
        raise FactoryError(f"file: could not read {file_path!r}: {e.strerror or e}")
    except (UnicodeDecodeError, ValueError) as e:
        raise FactoryError(f"file: invalid JSON ({e})")


def record(target, sha, lens, model, file_path):
    """Validate inputs and review JSON, then append one record to reviews.jsonl under store.lock()."""
    repo, pr = parse_repo_pr(target)
    if not isinstance(sha, str) or not SHA_RE.fullmatch(sha):
        raise FactoryError(f"sha: must be a 40-char lowercase hex SHA, got {sha!r}")
    if not isinstance(lens, str) or lens not in LENSES:
        raise FactoryError(f"lens: must be one of {', '.join(LENSES)}")
    model = _require_non_empty_str(model, "model").strip()

    raw = _load_review_file(file_path)
    validated = validate_review(raw)

    entry = {
        "at": store.now_iso(),
        "repo": repo,
        "pr": pr,
        "sha": sha,
        "lens": lens,
        "model": model,
        "review": validated,
    }
    with store.lock():
        store.append_line(REL, entry)
    return entry


def list_reviews(repo=None, pr=None):
    """Return stored reviews newest last, optionally filtered by repo and/or pr."""
    if repo is not None and not REPO_RE.fullmatch(repo):
        raise FactoryError(f"repo: expected owner/repo, got {repo!r}")
    if pr is not None and (type(pr) is not int or pr < 1):
        raise FactoryError(f"pr: must be a positive integer, got {pr!r}")
    rows = store.read_lines(REL)
    if repo is not None:
        rows = [r for r in rows if r.get("repo") == repo]
    if pr is not None:
        rows = [r for r in rows if r.get("pr") == pr]
    return rows


# ---------- risk routing table & per-PR plan ----------

def _default_tier(tier):
    """Default routing config for one tier, matching today's uniform loop (and full floor for money)."""
    enabled = set(PLAN_LENSES) if tier == "money" else set(DEFAULT_UNIFORM_ON)
    return {
        "rounds": DEFAULT_ROUNDS,
        "lenses": {
            lens: {
                "on": lens in enabled,
                "model": DEFAULT_SIMPLIFY_MODEL if lens == SIMPLIFY_LENS else DEFAULT_REVIEW_MODEL,
            }
            for lens in PLAN_LENSES
        },
    }


def default_routing():
    """Return a fresh copy of the default routing table across all risk tiers."""
    return {tier: _default_tier(tier) for tier in TIERS}


def _validate_model(model, field="model"):
    val = _require_non_empty_str(model, field, max_len=MAX_MODEL_LEN).strip()
    if any(ch.isspace() or ord(ch) < 32 for ch in val):
        raise FactoryError(f"{field}: must not contain whitespace or control characters")
    return val


def _validate_tier_config(tier, raw_cfg):
    """Merge and validate one tier's config over defaults, enforcing the money floor."""
    cfg = _default_tier(tier)
    if raw_cfg is None:
        return cfg
    prefix = f"review.routing.{tier}"
    if not isinstance(raw_cfg, dict):
        raise FactoryError(f"{prefix}: must be a JSON object")
    extra = sorted(set(raw_cfg) - {"rounds", "lenses"})
    if extra:
        raise FactoryError(f"{prefix}.{extra[0]}: unknown field")

    if "rounds" in raw_cfg:
        rounds = raw_cfg["rounds"]
        if type(rounds) is not int or rounds < 1:
            raise FactoryError(f"{prefix}.rounds: must be an integer >= 1")
        cfg["rounds"] = rounds

    if "lenses" in raw_cfg:
        raw_lenses = raw_cfg["lenses"]
        if not isinstance(raw_lenses, dict):
            raise FactoryError(f"{prefix}.lenses: must be a JSON object")
        extra_lenses = sorted(set(raw_lenses) - set(PLAN_LENSES))
        if extra_lenses:
            raise FactoryError(f"{prefix}.lenses.{extra_lenses[0]}: unknown lens")
        for lens, lcfg in raw_lenses.items():
            lprefix = f"{prefix}.lenses.{lens}"
            if not isinstance(lcfg, dict):
                raise FactoryError(f"{lprefix}: must be a JSON object")
            extra_fields = sorted(set(lcfg) - {"on", "model"})
            if extra_fields:
                raise FactoryError(f"{lprefix}.{extra_fields[0]}: unknown field")
            if "on" in lcfg:
                if not isinstance(lcfg["on"], bool):
                    raise FactoryError(f"{lprefix}.on: must be a boolean")
                cfg["lenses"][lens]["on"] = lcfg["on"]
            if "model" in lcfg:
                cfg["lenses"][lens]["model"] = _validate_model(lcfg["model"], f"{lprefix}.model")

    if tier == "money":
        cfg["rounds"] = max(MONEY_MIN_ROUNDS, cfg["rounds"])
        for lens in PLAN_LENSES:
            cfg["lenses"][lens]["on"] = True
    elif not any(cfg["lenses"][lens]["on"] for lens in PLAN_LENSES):
        raise FactoryError(f"{prefix}.lenses: at least one lens must be enabled")
    return cfg


def routing_table():
    """Return the validated routing table from config (review.routing), falling back to defaults."""
    raw = config.get("review.routing")
    if raw is None:
        return default_routing()
    if not isinstance(raw, dict):
        raise FactoryError("review.routing must be a JSON object")
    extra = sorted(set(raw) - set(TIERS))
    if extra:
        raise FactoryError(f"review.routing.{extra[0]}: unknown risk tier")
    return {tier: _validate_tier_config(tier, raw.get(tier)) for tier in TIERS}


def _parse_lenses_arg(lenses):
    if isinstance(lenses, str):
        parts = [p.strip() for p in lenses.split(",") if p.strip()]
    elif isinstance(lenses, (list, tuple, set, frozenset)):
        parts = [str(p).strip() for p in lenses if isinstance(p, str) and p.strip()]
    else:
        raise FactoryError("lenses: must be a comma-separated list of lens names")
    if not parts:
        raise FactoryError("lenses: specify at least one lens")
    for lens in parts:
        if lens not in PLAN_LENSES:
            raise FactoryError(f"lenses: unknown lens {lens!r}; choose from {', '.join(PLAN_LENSES)}")
    return set(parts)


def _parse_models_arg(models):
    if not models:
        return {}
    if isinstance(models, dict):
        out = {}
        for lens, model in models.items():
            if lens not in PLAN_LENSES:
                raise FactoryError(f"model: unknown lens {lens!r}; choose from {', '.join(PLAN_LENSES)}")
            out[lens] = _validate_model(model, f"model.{lens}")
        return out
    out = {}
    for item in models:
        if not isinstance(item, str) or "=" not in item:
            raise FactoryError(f"model: expected lens=model, got {item!r}")
        lens, _, model = item.partition("=")
        lens = lens.strip()
        if lens not in PLAN_LENSES:
            raise FactoryError(f"model: unknown lens {lens!r}; choose from {', '.join(PLAN_LENSES)}")
        out[lens] = _validate_model(model, f"model.{lens}")
    return out


def routing_set(tier, lenses=None, rounds=None, models=None):
    """Update one tier in config review.routing, enforcing the money-tier lock."""
    if tier not in TIERS:
        raise FactoryError(f"tier: must be one of {', '.join(TIERS)}")
    if lenses is None and rounds is None and not models:
        raise FactoryError("pass at least one of --lenses, --rounds, or --model")

    table = routing_table()
    cur = copy.deepcopy(table[tier])

    if lenses is not None:
        enabled = _parse_lenses_arg(lenses)
        if tier == "money" and enabled != set(PLAN_LENSES):
            raise FactoryError("money tier is locked: all lenses must remain enabled")
        for lens in PLAN_LENSES:
            cur["lenses"][lens]["on"] = lens in enabled

    if rounds is not None:
        if type(rounds) is not int or rounds < 1:
            raise FactoryError("rounds: must be an integer >= 1")
        if tier == "money" and rounds < MONEY_MIN_ROUNDS:
            raise FactoryError(f"money tier is locked: minimum rounds is {MONEY_MIN_ROUNDS}")
        cur["rounds"] = rounds

    for lens, model in _parse_models_arg(models).items():
        cur["lenses"][lens]["model"] = model

    config.set_value(f"review.routing.{tier}", json.dumps(cur, ensure_ascii=False), as_json=True)
    return {"tier": tier, **cur}


def format_routing_table(table):
    """Format the routing table for CLI text output."""
    lines = []
    for tier in TIERS:
        cfg = table[tier]
        on = [f"{l}({cfg['lenses'][l]['model']})" for l in PLAN_LENSES if cfg["lenses"][l]["on"]]
        off = [l for l in PLAN_LENSES if not cfg["lenses"][l]["on"]]
        lock = f" (locked, min {MONEY_MIN_ROUNDS})" if tier == "money" else ""
        line = f"{tier:<6}\trounds={cfg['rounds']}{lock}\tlenses: {', '.join(on)}"
        if off:
            line += f"\toff: {', '.join(off)}"
        lines.append(line)
    return "\n".join(lines)


def _load_overrides():
    data = store.read(OVERRIDES_REL, {})
    if not isinstance(data, dict):
        raise FactoryError(f"{OVERRIDES_REL} is not a JSON object")
    return data


def _find_override_keys(overrides, repo, pr):
    target_low = f"{repo.lower()}#{pr}"
    return [k for k in overrides if isinstance(k, str) and k.lower() == target_low]


def get_override(repo, pr):
    """Return the stored per-PR override dict for (repo, pr), or None."""
    overrides = _load_overrides()
    keys = _find_override_keys(overrides, repo, pr)
    if not keys:
        return None
    entry = overrides[keys[0]]
    return entry if isinstance(entry, dict) else None


def override(target, tier=None, why=None, off=False):
    """Set or clear a per-PR review routing override in review-overrides.json."""
    repo, pr = parse_repo_pr(target)
    if off:
        if tier is not None or why is not None:
            raise FactoryError("--off cannot be combined with --tier or --why")
        with store.lock():
            overrides = _load_overrides()
            keys = _find_override_keys(overrides, repo, pr)
            for k in keys:
                del overrides[k]
            if keys:
                store.write(OVERRIDES_REL, overrides)
        return {"repo": repo, "pr": pr, "removed": bool(keys)}

    if tier not in TIERS:
        raise FactoryError(f"tier: must be one of {', '.join(TIERS)}")
    clean_why = _require_non_empty_str(why, "why", max_len=MAX_WHY_LEN).strip()
    entry = {"tier": tier, "why": clean_why, "at": store.now_iso()}
    key = f"{repo}#{pr}"
    with store.lock():
        overrides = _load_overrides()
        for k in _find_override_keys(overrides, repo, pr):
            del overrides[k]
        overrides[key] = entry
        store.write(OVERRIDES_REL, overrides)
    return {"repo": repo, "pr": pr, **entry}


def _match_glob(path, pattern):
    low_p = path.lower()
    low_pat = pattern.lower()
    return fnmatch.fnmatchcase(low_p, low_pat) or fnmatch.fnmatchcase("/" + low_p, low_pat)


def _pick_higher_risk(cur, candidate):
    if candidate is None:
        return cur
    if cur is None or TIER_RANK[candidate] > TIER_RANK[cur]:
        return candidate
    return cur


def _normalize_labels(labels):
    out = []
    for item in labels or []:
        if isinstance(item, dict) and isinstance(item.get("name"), str) and item["name"].strip():
            out.append(item["name"].strip())
        elif isinstance(item, str) and item.strip():
            out.append(item.strip())
    return out


def _normalize_files(files):
    out = []
    for item in files or []:
        if isinstance(item, str) and item.strip():
            out.append(item.strip())
        elif isinstance(item, dict):
            path = item.get("path") or item.get("filename")
            if isinstance(path, str) and path.strip():
                out.append(path.strip())
    return out


def _normalize_comments(comments):
    out = []
    for item in comments or []:
        if isinstance(item, str) and item.strip():
            out.append(item)
        elif isinstance(item, dict) and isinstance(item.get("body"), str) and item["body"].strip():
            out.append(item["body"])
    return out


def _extract_label_signals(labels):
    """Return (risk, money_label, reasons) from GitHub labels."""
    risk = None
    money_label = False
    reasons = []
    for lbl in labels:
        low = lbl.lower()
        if low in ("risk:money", "needs-human:money"):
            risk = _pick_higher_risk(risk, "money")
            money_label = True
            reasons.append(f"label: {lbl}")
        elif low in ("risk:high", "risk:critical", "needs-human:auth", "needs-human:database", "needs-human:infra"):
            risk = _pick_higher_risk(risk, "high")
            reasons.append(f"label: {lbl}")
        elif low.startswith("needs-human:"):
            risk = _pick_higher_risk(risk, "high")
            reasons.append(f"label: {lbl}")
        elif low == "risk:medium":
            risk = _pick_higher_risk(risk, "medium")
            reasons.append(f"label: {lbl}")
        elif low == "risk:low":
            risk = _pick_higher_risk(risk, "low")
            reasons.append(f"label: {lbl}")
    return risk, money_label, reasons


def _extract_brief_signals(text):
    """Extract triage risk from factory-triage / BRIEF.md fields (Risk, Area, Kind, Level)."""
    if not isinstance(text, str) or not text.strip():
        return None, []
    fields = {}
    for match in _FIELD_LINE_RE.finditer(text):
        key = match.group(1).lower()
        val = match.group(2).strip()
        if not val or (val.startswith("<") and val.endswith(">")):
            continue
        fields[key] = val

    risk = None
    reasons = []

    raw_risk = (fields.get("risk") or "").lower()
    if raw_risk:
        tok = re.split(r"[\s,|/]+", raw_risk)[0]
        if tok == "critical":
            tok = "high"
        if tok in TIERS:
            risk = _pick_higher_risk(risk, tok)
            reasons.append(f"triage Risk: {tok}")

    raw_area = (fields.get("area") or "").lower()
    if raw_area:
        tokens = [t for t in re.split(r"[\s,|/]+", raw_area) if t]
        for tok in tokens:
            if tok == "money":
                risk = _pick_higher_risk(risk, "money")
                reasons.append("triage Area: money")
            elif tok in ("auth", "database", "db", "infra"):
                risk = _pick_higher_risk(risk, "high")
                reasons.append(f"triage Area: {tok}")
            elif tok == "build":
                risk = _pick_higher_risk(risk, "medium")
                reasons.append("triage Area: build")
            elif tok in ("customer-copy", "copy", "docs"):
                risk = _pick_higher_risk(risk, "low")
                reasons.append(f"triage Area: {tok}")

    raw_kind = (fields.get("kind") or "").lower()
    raw_level = (fields.get("level") or "").lower()
    if raw_kind and risk is None:
        tok = re.split(r"[\s,|/]+", raw_kind)[0]
        if tok in ("docs", "copy"):
            risk = "low"
            reasons.append(f"triage Kind: {tok}")
        elif tok in ("fix", "refactor", "deps", "feature"):
            if raw_level.startswith("l1"):
                risk = "high"
                reasons.append(f"triage Kind: {tok} (L1)")
            else:
                risk = "medium"
                reasons.append(f"triage Kind: {tok}")

    if raw_level.startswith("l1") and risk == "medium":
        risk = "high"
        reasons.append("triage Level: L1")

    return risk, reasons


def _fixlane_human_globs(repo):
    """Optional per-repo human globs from fixlane.rules if configured; empty dict when unavailable."""
    if not repo:
        return {}
    try:
        from . import fixlane
        rules = fixlane.load_rules()
        _, rcfg = fixlane.match_repo_rule(repo, rules)
        human = rcfg.get("human") if isinstance(rcfg, dict) else None
        return human if isinstance(human, dict) else {}
    except Exception:
        return {}


def _inspect_files(files, repo=None):
    """Classify changed PR paths into money, migration, and auth matches."""
    human = _fixlane_human_globs(repo)
    extra_money = tuple(p for p in (human.get("money") or []) if isinstance(p, str))
    extra_mig = tuple(p for p in (human.get("database") or []) if isinstance(p, str))
    extra_auth = tuple(p for p in (human.get("auth") or []) if isinstance(p, str))

    money_files, migration_files, auth_files = [], [], []
    for f in files:
        if any(_match_glob(f, pat) for pat in MONEY_PATH_GLOBS + extra_money):
            money_files.append(f)
        if any(_match_glob(f, pat) for pat in MIGRATION_PATH_GLOBS + extra_mig):
            migration_files.append(f)
        if any(_match_glob(f, pat) for pat in AUTH_PATH_GLOBS + extra_auth):
            auth_files.append(f)
    return {"money": money_files, "migration": migration_files, "auth": auth_files}


def _fixlane_issue_context(repo, pr):
    """Check fixlane.json for an issue brief/labels linked to this PR, without failing if absent."""
    try:
        if not os.path.exists(store.path("fixlane.json")):
            return None
        state = store.read("fixlane.json", {})
    except Exception:
        return None
    tasks = state.get("tasks") if isinstance(state, dict) else None
    if not isinstance(tasks, dict):
        return None
    repo_low = repo.lower()
    for t in tasks.values():
        if not isinstance(t, dict):
            continue
        t_repo = (t.get("github") or t.get("repo") or "").lower()
        if t.get("pr") == pr and (t_repo == repo_low or repo_low.endswith("/" + t_repo)):
            return {"body": t.get("body") or "", "labels": t.get("labels") or [], "comments": []}
    return None


def _fetch_pr_context(repo, pr, gh_json=None):
    gh = gh_json or sources.gh_json
    pr_data = gh(
        "pr", "view", str(pr), "--repo", repo, "--json",
        "number,title,body,headRefOid,headRefName,labels,files,comments",
    )
    if not isinstance(pr_data, dict):
        raise FactoryError(f"could not read PR {repo}#{pr}")
    return pr_data


def _maybe_fetch_closing_issue(repo, pr_data, gh_json=None):
    body = pr_data.get("body") or ""
    m = _CLOSING_ISSUE_RE.search(body)
    if not m:
        return None
    gh = gh_json or sources.gh_json
    try:
        issue_data = gh("issue", "view", m.group(1), "--repo", repo, "--json", "body,labels,comments")
        return issue_data if isinstance(issue_data, dict) else None
    except Exception:
        return None


def _route_for_model(model, accounts_rows):
    """Pick the next healthy account for model per `factory quota route`, or None when unavailable."""
    if not accounts_rows:
        return None
    low = (model or "").lower()
    needs_claude = any(k in low for k in ("claude", "opus", "sonnet", "haiku"))
    try:
        res = quota.route(accounts_rows, needs_claude=needs_claude, private=needs_claude)
    except Exception:
        return None
    pick = res.get("pick")
    if not pick:
        return None
    return {
        "account": pick.get("id"),
        "account_label": pick.get("label"),
        "family": pick.get("family"),
    }


def _quota_accounts_safe():
    try:
        b = quota.board()
        return b.get("accounts") or []
    except Exception:
        return []


def plan(target, pr_data=None, issue_data=None, gh_json=None):
    """Compute the risk-routed review plan for '<owner/repo>#<pr>'."""
    repo, pr = parse_repo_pr(target)
    if pr_data is None:
        pr_data = _fetch_pr_context(repo, pr, gh_json=gh_json)
    elif not isinstance(pr_data, dict):
        raise FactoryError("pr_data: must be a JSON object")

    labels = _normalize_labels(pr_data.get("labels"))
    files = _normalize_files(pr_data.get("files"))
    texts = [pr_data.get("body") or "", *_normalize_comments(pr_data.get("comments"))]

    triage_risk, money_label, risk_reasons = _extract_label_signals(labels)
    for txt in texts:
        r_txt, r_reasons = _extract_brief_signals(txt)
        triage_risk = _pick_higher_risk(triage_risk, r_txt)
        risk_reasons.extend(r_reasons)

    if issue_data is None and triage_risk is None:
        issue_data = _fixlane_issue_context(repo, pr) or _maybe_fetch_closing_issue(repo, pr_data, gh_json=gh_json)
    if isinstance(issue_data, dict):
        i_labels = _normalize_labels(issue_data.get("labels"))
        i_risk, i_money, i_reasons = _extract_label_signals(i_labels)
        triage_risk = _pick_higher_risk(triage_risk, i_risk)
        money_label = money_label or i_money
        risk_reasons.extend(i_reasons)
        for txt in [issue_data.get("body") or "", *_normalize_comments(issue_data.get("comments"))]:
            r_txt, r_reasons = _extract_brief_signals(txt)
            triage_risk = _pick_higher_risk(triage_risk, r_txt)
            risk_reasons.extend(r_reasons)

    triage_risk = triage_risk or "unknown"
    paths = _inspect_files(files, repo=repo)
    money_locked = (triage_risk == "money") or money_label or bool(paths["money"])

    table = routing_table()
    ovr = get_override(repo, pr)

    base_tier = "high" if triage_risk == "unknown" else triage_risk
    eff_tier = base_tier
    overridden = False
    override_blocked = False

    if money_locked:
        eff_tier = "money"
        if ovr and ovr.get("tier") != "money":
            override_blocked = True
    elif ovr and ovr.get("tier") in TIERS:
        eff_tier = ovr["tier"]
        overridden = True

    tier_cfg = table[eff_tier]
    rounds = max(MONEY_MIN_ROUNDS, tier_cfg["rounds"]) if money_locked else tier_cfg["rounds"]

    accounts_rows = _quota_accounts_safe()
    steps = []
    skipped = []
    for lens in PLAN_LENSES:
        lcfg = tier_cfg["lenses"][lens]
        enabled = True if money_locked else lcfg["on"]
        if not enabled:
            skipped.append(lens)
            continue
        routed = _route_for_model(lcfg["model"], accounts_rows)
        steps.append({
            "lens": lens,
            "model": lcfg["model"],
            "account": routed["account"] if routed else None,
            "account_label": routed["account_label"] if routed else None,
            "family": routed["family"] if routed else None,
        })

    why = []
    unknown_fallback = (triage_risk == "unknown" and not money_locked and not overridden)
    if unknown_fallback:
        why.append("unknown risk: high plan")
    elif triage_risk == "unknown":
        why.append("unknown risk")
    for r in risk_reasons:
        if r not in why:
            why.append(r)
    for f in paths["money"]:
        why.append(f"money path: {f}")
    for f in paths["migration"]:
        why.append(f"migration: {f}")
    for f in paths["auth"]:
        why.append(f"auth: {f}")
    if money_locked:
        why.append(f"money lock: all lenses, min {MONEY_MIN_ROUNDS} rounds")
    if override_blocked and ovr:
        why.append(f"override to {ovr['tier']} blocked by money lock ({ovr.get('why', '')})")
    elif overridden and ovr:
        why.append(f"override: {ovr['tier']} ({ovr.get('why', '')})")

    head_sha = pr_data.get("headRefOid")
    if not isinstance(head_sha, str) or not head_sha.strip():
        head_sha = None

    return {
        "repo": repo,
        "pr": pr,
        "sha": head_sha,
        "triage_risk": triage_risk,
        "effective_tier": eff_tier,
        "unknown_fallback": unknown_fallback,
        "money_locked": money_locked,
        "overridden": overridden,
        "override": ovr,
        "override_blocked": override_blocked,
        "why": why,
        "rounds": rounds,
        "lenses": steps,
        "skipped_lenses": skipped,
        "effort_ignored": True,
    }


def format_plan(p):
    """Format a review plan dictionary for CLI output."""
    sha_part = f" ({p['sha'][:7]})" if p.get("sha") else ""
    if p["triage_risk"] == "unknown":
        risk_line = f"triage risk: unknown risk: high plan (effective: {p['effective_tier']})"
        if p["effective_tier"] == "high":
            risk_line = "triage risk: unknown risk: high plan"
    else:
        risk_line = f"triage risk: {p['triage_risk']}"
        if p["effective_tier"] != p["triage_risk"]:
            risk_line += f" (effective: {p['effective_tier']})"

    lines = [
        f"PR: {p['repo']}#{p['pr']}{sha_part}",
        risk_line,
        f"why: {'; '.join(p['why']) if p['why'] else 'default'}",
        f"rounds: {p['rounds']}",
        f"lenses ({len(p['lenses'])}):",
    ]
    for step in p["lenses"]:
        acct = f"  [account: {step['account']}]" if step.get("account") else ""
        lines.append(f"  {step['lens']:<12}\t{step['model']}{acct}")
    if p["skipped_lenses"]:
        lines.append(f"skipped: {', '.join(p['skipped_lenses'])}")
    return "\n".join(lines)


def plan_summary_for_brief(target, gh_json=None):
    """Return concise review-plan lines for a reviewer brief, never raising on gh failure."""
    try:
        p = plan(target, gh_json=gh_json)
    except Exception:
        return (
            f"\nRun `factory review plan {target}` and execute its planned lenses, "
            "models, and max rounds (never lower a money lock)."
        )
    lens_parts = [
        f"{s['lens']} ({s['model']}" + (f" via {s['account']}" if s.get("account") else "") + ")"
        for s in p["lenses"]
    ]
    why = "; ".join(p["why"]) if p["why"] else p["effective_tier"]
    lock_note = " [MONEY LOCKED]" if p["money_locked"] else ""
    return (
        f"\nReview plan ({p['effective_tier']}{lock_note}, max {p['rounds']} rounds, {why}): "
        + ", ".join(lens_parts)
        + f". Confirm with `factory review plan {target}`."
    )


def plan_status(target, sha, pr_data=None, issue_data=None, gh_json=None):
    """Check recorded verdicts in reviews.jsonl for (target, sha) against the PR's review plan."""
    repo, pr = parse_repo_pr(target)
    if not isinstance(sha, str) or not SHA_RE.fullmatch(sha):
        raise FactoryError(f"sha: must be a 40-char lowercase hex SHA, got {sha!r}")

    p = plan(target, pr_data=pr_data, issue_data=issue_data, gh_json=gh_json)
    required = [s["lens"] for s in p["lenses"] if s["lens"] in LENSES]

    latest = {}
    for row in list_reviews(repo=repo, pr=pr):
        if row.get("sha") == sha and row.get("lens") in LENSES:
            latest[row["lens"]] = row

    missing = [lens for lens in required if lens not in latest]
    dirty = [lens for lens in required if lens in latest and latest[lens]["review"]["verdict"] != "clean"]
    completed = [lens for lens in required if lens in latest]

    return {
        "repo": repo,
        "pr": pr,
        "sha": sha,
        "plan": p,
        "required_lenses": required,
        "completed_lenses": completed,
        "missing_lenses": missing,
        "dirty_lenses": dirty,
        "clean": not missing and not dirty,
    }
