"""PR code review validation, risk-routed review plans, and storage in reviews.jsonl."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import os
import re
import shlex
import statistics
from urllib.parse import quote

from . import board, config, explore, fixlane, org, quota, release, sources, store, t3, tokens
from .store import FactoryError

REL = "reviews.jsonl"
LENSES = ("adversarial", "coupling", "spec", "security", "money", "privacy", "hygiene")
SIMPLIFY_LENS = "simplify"
PLAN_LENSES = (SIMPLIFY_LENS,) + LENSES
# Pure reading lenses do not require Bash commands when recording a clean verdict.
NO_COMMANDS_EXEMPT_LENSES = frozenset({"privacy", "security", "hygiene"})
TIERS = ("low", "medium", "high", "money")
TIER_RANK = {tier: idx for idx, tier in enumerate(TIERS)}
DEFAULT_ROUNDS = 3
MAX_ROUNDS = 4
MONEY_MIN_ROUNDS = 2
DEFAULT_SIMPLIFY_MODEL = "sonnet"
DEFAULT_REVIEW_MODEL = "opus"
DEFAULT_UNIFORM_ON = frozenset({SIMPLIFY_LENS, "adversarial", "coupling", "spec"})
MIN_ESTIMATE_SESSIONS = 5
ESTIMATE_LOOKBACK_DAYS = 30
ESTIMATES_REL = "review-estimates.json"
ESTIMATE_CACHE_VERSION = 1
ESTIMATE_CACHE_TTL = 3600
# Documented fallback per-session (usd, minutes) when fewer than MIN_ESTIMATE_SESSIONS exist for a model.
DEFAULT_MODEL_ESTIMATES = {
    "haiku": (0.05, 0.9),
    "flash": (0.06, 1.0),
    "sonnet": (0.22, 1.8),
    "pro": (0.26, 2.1),
    "gpt": (0.36, 2.4),
    "opus": (0.58, 3.1),
    "fable": (1.16, 3.5),
}
MAX_MODEL_LEN = 120
MAX_WHY_LEN = 500
MAX_REPO_LEN = 140  # GitHub: 39 owner + / + 100 name

# On top of release.py's red-path globs: review locks and raises on more than release scoring flags.
EXTRA_MONEY_GLOBS = ("**/withdraw*", "**/billing*", "**/pricing*", "**/ledger*", "**/stripe*",
                     "**/invoice*", "**/refund*")
EXTRA_MIGRATION_GLOBS = ("**/prisma/**", "**/*migration*.sql", "**/[0-9][0-9][0-9][0-9]_*.sql")
EXTRA_AUTH_GLOBS = ("**/tokens/**", "**/session*")

LABEL_RISK = {"risk:money": "money", "needs-human:money": "money", "risk:high": "high",
              "risk:critical": "high", "risk:medium": "medium", "risk:low": "low"}
AREA_RISK = {"money": "money", "auth": "high", "database": "high", "db": "high", "infra": "high",
             "build": "medium", "copy": "low", "docs": "low"}
KIND_RISK = {"fix": "medium", "refactor": "medium", "deps": "medium", "feature": "medium",
             "docs": "low", "copy": "low"}

# Authors whose BRIEF.md comment may lower the risk; any other text can only raise it.
TEAM_ASSOCIATIONS = frozenset({"OWNER", "MEMBER", "COLLABORATOR"})
_BRIEF_HEADING_RE = re.compile(r"^### BRIEF\.md\s*$", re.MULTILINE)
# ponytail: fixed names; a PR into any other base gets at least high. Make it config if a repo's
# mainline is called something else.
MAINLINE_BASES = ("main", "master", "develop")

# GitHub's closing keywords before #N, owner/repo#N or an issue URL
_CLOSING_ISSUE_RE = re.compile(
    r"(?i)\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)(?:\s*:\s*|\s+)"
    r"(?:(?:https://github\.com/)?([\w.-]+/[\w.-]+)(?:#|/issues/)|#)([1-9][0-9]*)\b")
# the value is stripped in code: a lazy `(.+?)\s*$` backtracks quadratically on a long run of spaces
_FIELD_LINE_RE = re.compile(r"^[ \t]*(?:[-*][ \t]*)?(Kind|Area|Level)[ \t]*:(.*)$",
                            re.IGNORECASE | re.MULTILINE)
MAX_FIELD_TEXT = 20000  # chars of one body or comment read for brief fields
MAX_CLOSING_ISSUES = 20  # distinct closing issues read per PR, each one a gh call
MAX_COMPARE_FILES = 300  # GitHub's compare API caps files[] at 300
_LINKED_QUERY = (
    "query($o:String!,$n:String!,$p:Int!){repository(owner:$o,name:$n){"
    "defaultBranchRef{name} pullRequest(number:$p){"
    "closingIssuesReferences(first:100){totalCount nodes{number repository{nameWithOwner}}}"
    "commits(first:100){totalCount nodes{commit{message}}}}}}"
)
VERDICTS = ("clean", "not-clean")
AXES = ("standards", "spec")
SEVERITIES = ("blocker", "important", "nit")
REVIEW_KEYS = ("verdict", "findings", "rules_wanted")
FINDING_KEYS = ("axis", "severity", "path", "line", "title", "body", "evidence")
MAX_TITLE_LEN = 120
MAX_TEXT_LEN = 4000  # body, evidence, path and each rules_wanted entry

_MODEL_NAME_RE = re.compile(r"opus|sonnet|haiku|fable|(?:claude|gpt|gemini)-[A-Za-z0-9._-]+")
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
    if len(repo) > MAX_REPO_LEN or not REPO_RE.fullmatch(repo):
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


_GIT_VALUE_FLAGS = frozenset({"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--super-prefix", "--exec-path", "--config-env"})
_GH_VALUE_FLAGS = frozenset({"-R", "--repo", "--hostname"})
_WRAPPER_BINARIES = frozenset({"env", "timeout", "command", "nohup", "nice"})


def _split_shell_segments(cmd):
    """Split a shell command on unquoted &&, ||, ;, |, and newlines."""
    segments, buf = [], []
    in_single = in_double = escaped = False
    i, n = 0, len(cmd)
    while i < n:
        ch = cmd[i]
        if escaped:
            buf.append(ch)
            escaped = False
        elif in_single:
            if ch == "'":
                in_single = False
            buf.append(ch)
        elif ch == "\\":
            escaped = True
            buf.append(ch)
        elif in_double:
            if ch == '"':
                in_double = False
            buf.append(ch)
        elif ch == "'":
            in_single = True
            buf.append(ch)
        elif ch == '"':
            in_double = True
            buf.append(ch)
        elif cmd[i:i + 2] in ("&&", "||"):
            segments.append("".join(buf))
            buf = []
            i += 2
            continue
        elif ch in (";", "|", "\n"):
            segments.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
        i += 1
    if buf:
        segments.append("".join(buf))
    return [s for s in segments if s.strip()]


def _unwrap_cmd_tokens(tokens):
    """Drop leading VAR=VAL env assignments and common wrapper commands (env, timeout, uv run, ...)."""
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", tok):
            i += 1
            continue
        base = os.path.basename(tok).lower()
        if base in _WRAPPER_BINARIES:
            i += 1
            while i < len(tokens) and tokens[i].startswith("-"):
                flag = tokens[i]
                i += 1
                if base == "timeout" and flag in ("-s", "-k", "--signal", "--kill-after"):
                    i += 1
                elif base == "nice" and flag == "-n":
                    i += 1
            if base == "timeout" and i < len(tokens) and not tokens[i].startswith("-"):
                i += 1  # skip duration
            continue
        if base in ("uv", "poetry", "pipenv") and i + 1 < len(tokens) and tokens[i + 1] == "run":
            i += 2
            continue
        break
    return tokens[i:]


def _git_subcommand(args):
    i = 0
    while i < len(args):
        tok = args[i]
        if tok == "--":
            return None
        if tok in _GIT_VALUE_FLAGS:
            i += 2
            continue
        if tok.startswith("-"):
            i += 1
            continue
        return tok
    return None


def _gh_subcommands(args):
    pos = []
    i = 0
    while i < len(args) and len(pos) < 2:
        tok = args[i]
        if tok in _GH_VALUE_FLAGS:
            i += 2
            continue
        if tok.startswith("-"):
            i += 1
            continue
        pos.append(tok)
        i += 1
    return pos


def _analyze_bash_command(cmd):
    """Return (reads_diff, runs_tests) for one Bash tool command string."""
    reads_diff = False
    runs_tests = False
    for seg in _split_shell_segments(cmd):
        try:
            tokens = shlex.split(seg)
        except ValueError:
            tokens = seg.split()
        tokens = _unwrap_cmd_tokens(tokens)
        if not tokens:
            continue
        prog = os.path.basename(tokens[0]).lower()
        args = tokens[1:]

        if prog == "git":
            sub = _git_subcommand(args)
            if sub in ("diff", "show", "diff-tree"):
                reads_diff = True
        elif prog == "gh":
            if _gh_subcommands(args) == ["pr", "diff"]:
                reads_diff = True

        if prog in ("pytest", "py.test", "vitest", "jest"):
            runs_tests = True
        elif prog in ("npx", "pnpm", "yarn", "bun", "bunx"):
            first = next((a for a in args if not a.startswith("-")), None)
            if first in ("vitest", "jest") or (prog in ("pnpm", "yarn", "bun") and first == "test"):
                runs_tests = True
        elif prog.startswith("python"):
            for idx, arg in enumerate(args):
                if arg == "-m" and idx + 1 < len(args):
                    if args[idx + 1].split(".")[0] in ("pytest", "unittest"):
                        runs_tests = True
                        break
                elif arg.startswith("-m") and len(arg) > 2:
                    if arg[2:].split(".")[0] in ("pytest", "unittest"):
                        runs_tests = True
                        break
        elif prog == "npm":
            pos = [a for a in args if not a.startswith("-")]
            if pos[:1] == ["test"] or (len(pos) >= 2 and pos[0] == "run" and (pos[1] == "test" or pos[1].startswith("test:"))):
                runs_tests = True
        elif prog == "node":
            before_sep = args[:args.index("--")] if "--" in args else args
            if "--test" in before_sep:
                runs_tests = True
        elif prog in ("go", "cargo"):
            first = next((a for a in args if not a.startswith("-")), None)
            if first == "test":
                runs_tests = True
    return reads_diff, runs_tests


def _parse_event_timestamp(raw_ts):
    if not isinstance(raw_ts, str) or not raw_ts.strip():
        return None
    try:
        dt = datetime.fromisoformat(raw_ts.strip())
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _read_transcript_evidence(transcript_path):
    """Extract evidence summary from a Claude Code subagent JSONL transcript."""
    transcript_path = _require_non_empty_str(transcript_path, "transcript")
    try:
        f = open(transcript_path, encoding="utf-8")
    except OSError as e:
        raise FactoryError(f"transcript: could not read {transcript_path!r}: {e.strerror or e}")

    diff_read = False
    commands = 0
    tests_run = False
    first_ts = None
    last_ts = None

    try:
        with f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(obj, dict):
                    continue

                ts = _parse_event_timestamp(obj.get("timestamp"))
                if ts is not None:
                    if first_ts is None:
                        first_ts = ts
                    last_ts = ts

                msg = obj.get("message")
                if not isinstance(msg, dict):
                    continue
                if obj.get("type") not in (None, "assistant") or msg.get("role") not in (None, "assistant"):
                    continue
                content = msg.get("content")
                if not isinstance(content, list):
                    continue
                for block in content:
                    if not isinstance(block, dict) or block.get("type") != "tool_use":
                        continue
                    name = block.get("name")
                    inp = block.get("input") if isinstance(block.get("input"), dict) else {}
                    if name == "Bash":
                        commands += 1
                        cmd = inp.get("command")
                        if isinstance(cmd, str) and cmd.strip():
                            rd, tr = _analyze_bash_command(cmd)
                            diff_read = diff_read or rd
                            tests_run = tests_run or tr
                    elif name == "Read":
                        fp = inp.get("file_path") or inp.get("path")
                        if isinstance(fp, str) and "diff" in os.path.basename(fp).lower():
                            diff_read = True
    except UnicodeDecodeError as e:
        raise FactoryError(f"transcript: invalid UTF-8 in {transcript_path!r}: {e}")

    duration_s = round(max(0.0, (last_ts - first_ts).total_seconds()), 3) if first_ts and last_ts else None
    return {
        "diff_read": diff_read,
        "commands": commands,
        "tests_run": tests_run,
        "duration_s": duration_s,
    }


def _review_flags(verdict, lens, evidence):
    """Compute quality flags for a recorded review (flag-only, never refuses)."""
    if verdict != "clean":
        return []
    flags = []
    if not evidence or not evidence.get("diff_read"):
        flags.append("no_diff_read")
    commands = evidence.get("commands", 0) if evidence else 0
    if commands == 0 and lens not in NO_COMMANDS_EXEMPT_LENSES:
        flags.append("no_commands")
    return flags


def record(target, sha, lens, model, file_path, transcript_path=None):
    """Validate inputs and review JSON, then append one record to reviews.jsonl under store.lock()."""
    repo, pr = parse_repo_pr(target)
    if not isinstance(sha, str) or not SHA_RE.fullmatch(sha):
        raise FactoryError(f"sha: must be a 40-char lowercase hex SHA, got {sha!r}")
    if not isinstance(lens, str) or lens not in LENSES:
        raise FactoryError(f"lens: must be one of {', '.join(LENSES)}")
    model = _require_non_empty_str(model, "model").strip()

    raw = _load_review_file(file_path)
    validated = validate_review(raw)
    evidence = _read_transcript_evidence(transcript_path) if transcript_path is not None else None
    flags = _review_flags(validated["verdict"], lens, evidence)

    entry = {
        "at": store.now_iso(),
        "repo": repo,
        "pr": pr,
        "sha": sha,
        "lens": lens,
        "model": model,
        "review": validated,
        "evidence": evidence,
        "flags": flags,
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
    # a whole name, never a substring: "evil=haiku" is not haiku (every tokens.MODEL_PRICES key fits)
    if not _MODEL_NAME_RE.fullmatch(val) or quota.family_of(val) == "all":
        raise FactoryError(
            f"{field}: unknown model {val!r}; use opus, sonnet, haiku, fable or a claude-*, gpt-* or gemini-* name")
    return val


def _check_rounds(rounds, field):
    if type(rounds) is not int or not 1 <= rounds <= MAX_ROUNDS:
        raise FactoryError(f"{field}: must be an integer from 1 to {MAX_ROUNDS}")
    return rounds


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
        cfg["rounds"] = _check_rounds(raw_cfg["rounds"], f"{prefix}.rounds")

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
    parts = [p.strip() for p in lenses.split(",") if p.strip()]
    if not parts:
        raise FactoryError("lenses: specify at least one lens")
    for lens in parts:
        if lens not in PLAN_LENSES:
            raise FactoryError(f"lenses: unknown lens {lens!r}; choose from {', '.join(PLAN_LENSES)}")
    return set(parts)


def _parse_models_arg(models):
    out = {}
    for item in models or []:
        lens, sep, model = item.partition("=")
        lens = lens.strip()
        if not sep:
            raise FactoryError(f"model: expected lens=model, got {item!r}")
        if lens not in PLAN_LENSES:
            raise FactoryError(f"model: unknown lens {lens!r}; choose from {', '.join(PLAN_LENSES)}")
        out[lens] = _validate_model(model, f"model.{lens}")
    return out


def routing_set(tier, lenses=None, rounds=None, models=None):
    """The CLI form of routing_update: `lenses` is "a,b" and each of `models` is "lens=model"."""
    enabled = None if lenses is None else _parse_lenses_arg(lenses)
    return routing_update(tier, enabled=enabled, rounds=rounds, picked=_parse_models_arg(models))


def routing_update(tier, enabled=None, rounds=None, picked=None):
    """Update one tier in config review.routing, enforcing the money-tier lock. `enabled` is a set of
    lenses, `picked` a {lens: model} dict; both already parsed (see routing_set, serve.save_review_routing)."""
    if tier not in TIERS:
        raise FactoryError(f"tier: must be one of {', '.join(TIERS)}")
    if enabled is None and rounds is None and not picked:
        raise FactoryError("pass at least one of --lenses, --rounds, or --model")
    if enabled is not None and not (enabled and enabled <= set(PLAN_LENSES)):
        raise FactoryError(f"lenses: choose at least one of {', '.join(PLAN_LENSES)}")
    if not set(picked or {}) <= set(PLAN_LENSES):
        raise FactoryError(f"model: unknown lens; choose from {', '.join(PLAN_LENSES)}")
    picked = {lens: _validate_model(model, f"model.{lens}") for lens, model in (picked or {}).items()}
    if rounds is not None:
        _check_rounds(rounds, "rounds")
    if tier == "money":
        if enabled is not None and enabled != set(PLAN_LENSES):
            raise FactoryError("money tier is locked: all lenses must remain enabled")
        if rounds is not None and rounds < MONEY_MIN_ROUNDS:
            raise FactoryError(f"money tier is locked: minimum rounds is {MONEY_MIN_ROUNDS}")

    def change(raw):
        cfg = _validate_tier_config(tier, raw)
        if enabled is not None:
            for lens in PLAN_LENSES:
                cfg["lenses"][lens]["on"] = lens in enabled
        if rounds is not None:
            cfg["rounds"] = rounds
        for lens, model in picked.items():
            cfg["lenses"][lens]["model"] = model
        return cfg

    return {"tier": tier, **config.update(f"review.routing.{tier}", change)}


def _model_family_alias(norm):
    for alias in ("opus", "sonnet", "haiku", "fable"):
        if norm == alias or norm.startswith(f"claude-{alias}"):
            return alias
    return None


def _default_model_estimate(model):
    norm = tokens.canonical_model(model)
    if alias := _model_family_alias(norm):
        return DEFAULT_MODEL_ESTIMATES[alias]
    if "gemini" in norm:
        return DEFAULT_MODEL_ESTIMATES["flash"] if "flash" in norm else DEFAULT_MODEL_ESTIMATES["pro"]
    if "gpt" in norm:
        return DEFAULT_MODEL_ESTIMATES["gpt"]
    return DEFAULT_MODEL_ESTIMATES["sonnet"]


def _empty_stats():
    return {
        role: {"exact": {}, "alias": {}, "free": {}}
        for role in ("simplifier", "reviewer")
    }


def _file_mtime(path, with_wal=False):
    if not path:
        return None
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        return None
    if with_wal:
        try:
            mtime = max(mtime, os.path.getmtime(path + "-wal"))
        except OSError:
            pass
    return mtime


def _cache_is_valid(cached, t3_mtime, usage_mtime, now_ts):
    if not isinstance(cached, dict) or cached.get("version") != ESTIMATE_CACHE_VERSION:
        return False
    stats = cached.get("stats")
    if not isinstance(stats, dict) or not all(r in stats for r in ("simplifier", "reviewer")):
        return False
    if (cached.get("t3_mtime") is None and t3_mtime is not None) or (
        cached.get("usage_mtime") is None and usage_mtime is not None
    ):
        return False
    if cached.get("t3_mtime") == t3_mtime and cached.get("usage_mtime") == usage_mtime:
        return True
    computed_at = cached.get("computed_at")
    return isinstance(computed_at, (int, float)) and 0 <= (now_ts - computed_at) < ESTIMATE_CACHE_TTL


def _summarize_buckets(raw):
    out = _empty_stats()
    for role in ("simplifier", "reviewer"):
        for kind in ("exact", "alias", "free"):
            for key, samples in raw[role][kind].items():
                out[role][kind][key] = {
                    "count": len(samples),
                    "usd": round(statistics.median(u for u, _ in samples), 6),
                    "minutes": round(statistics.median(m for _, m in samples), 4),
                }
    return out


def _load_review_session_stats(now=None):
    """Collect per-model (usd, minutes) medians from single-lens T3 review/simplify sessions.

    Uses t3.load_projections + org.session_role (separate simplifier and reviewer buckets),
    bounds telemetry lookback to ESTIMATE_LOOKBACK_DAYS without writing tokens-cache.json,
    and caches per-model medians in review-estimates.json keyed by DB/usage mtimes (at most once/hour).
    """
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)

    t3_mtime = _file_mtime(t3.db_path(), with_wal=True)
    usage_mtime = _file_mtime(tokens.cache_path())
    try:
        cached = store.read(ESTIMATES_REL, None)
    except Exception:
        cached = None
    if _cache_is_valid(cached, t3_mtime, usage_mtime, now.timestamp()):
        return cached["stats"]

    since_sec = (now - timedelta(days=ESTIMATE_LOOKBACK_DAYS)).timestamp()
    try:
        with closing(t3.connect()) as con:
            proj = t3.load_projections(con, include_gone=True, with_runs=True)
    except Exception:
        return _empty_stats()

    threads = proj["threads"]
    runs_by_tid = proj["runs_by_tid"]
    native_by_tid = proj["native_by_tid"]
    session_model = proj["session_model"]

    parent_tids = set()
    for tid, t in threads.items():
        lineage = (t.get("payload") or {}).get("lineage") or {}
        if not isinstance(lineage, dict):
            continue
        for key in ("parentThreadId", "rootThreadId"):
            anc = lineage.get(key)
            if isinstance(anc, str) and anc and anc != tid:
                parent_tids.add(anc)

    candidates = []
    for tid, t in threads.items():
        if tid in parent_tids:
            continue
        payload = t.get("payload") or {}
        role = org.session_role({
            "task": t["title"],
            "branch": payload.get("branch") if isinstance(payload, dict) else "",
        })
        if role not in ("reviewer", "simplifier"):
            continue
        runs = runs_by_tid.get(tid, ())
        if any(r["status"] in t3.FAILED for r in runs):
            continue
        completed = [r for r in runs if r["status"] == "completed"]
        if len(completed) != 1:
            continue
        run = completed[0]
        t0, t1 = run["requested"], run["completed"]
        if not t0 or not t1 or t1 <= t0:
            continue
        w_start, w_end = t0.timestamp(), t1.timestamp()
        if w_start < since_sec:
            continue
        candidates.append((tid, role, run, w_start, w_end, (w_end - w_start) / 60.0))

    raw = _empty_stats()
    if candidates:
        try:
            ro_cache = tokens.load_tokens_cache()
            events, _ = tokens.load_events(since_sec, now=now, cache_data=ro_cache)
        except Exception:
            return _empty_stats()

        events_by_sid = {}
        for e in events:
            sid = e.get("session_id")
            if sid and e.get("cost") is not None:
                events_by_sid.setdefault(sid, []).append(e)

        for tid, role, run, w_start, w_end, mins in candidates:
            sids = native_by_tid.get(tid) or [tid]
            priced = [
                e
                for sid in sids
                for e in events_by_sid.get(sid, ())
                if w_start <= e["time"] <= w_end
            ]
            if not priced:
                continue
            usd = sum(e["cost"] for e in priced)
            raw_model = run["model"] or session_model.get(tid) or next(
                (e.get("model") for e in priced if e.get("model")), ""
            )
            norm = tokens.canonical_model(raw_model)
            if not norm:
                continue
            if usd > 0:
                raw[role]["exact"].setdefault(norm, []).append((usd, mins))
                if alias := _model_family_alias(norm):
                    raw[role]["alias"].setdefault(alias, []).append((usd, mins))
            elif norm not in tokens.MODEL_PRICES:
                raw[role]["free"].setdefault(norm, []).append((0.0, mins))

    stats = _summarize_buckets(raw)
    try:
        store.write(ESTIMATES_REL, {
            "version": ESTIMATE_CACHE_VERSION,
            "computed_at": now.timestamp(),
            "t3_mtime": t3_mtime,
            "usage_mtime": usage_mtime,
            "stats": stats,
        })
    except Exception:
        pass
    return stats


def _model_estimate(model, stats, role="reviewer"):
    """Return (usd_per_session, minutes_per_session, basis) for one lens model."""
    norm = tokens.canonical_model(model)
    role_stats = stats.get(role, {}) if isinstance(stats, dict) else {}

    exact = role_stats.get("exact", {}).get(norm)
    if exact and exact.get("count", 0) >= MIN_ESTIMATE_SESSIONS:
        return exact["usd"], exact["minutes"], "measured"

    alias = _model_family_alias(norm)
    alias_entry = role_stats.get("alias", {}).get(alias) if alias else None
    if alias_entry and alias_entry.get("count", 0) >= MIN_ESTIMATE_SESSIONS:
        return alias_entry["usd"], alias_entry["minutes"], "measured"

    free_entry = role_stats.get("free", {}).get(norm)
    if free_entry and free_entry.get("count", 0) >= MIN_ESTIMATE_SESSIONS:
        return 0.0, free_entry["minutes"], "free"
    if norm.endswith("-free"):
        return 0.0, _default_model_estimate(model)[1], "free"

    usd, mins = _default_model_estimate(model)
    return usd, mins, "default"


def _plan_steps(plan):
    """Extract (rounds, [(lens, model), ...]) from either a plan() dict or a routing_table() tier dict."""
    if not isinstance(plan, dict):
        raise FactoryError("plan: must be a JSON object")
    rounds = plan.get("rounds", DEFAULT_ROUNDS)
    if type(rounds) is not int or rounds < 1:
        raise FactoryError("plan.rounds: must be a positive integer")
    raw_lenses = plan.get("lenses")
    if isinstance(raw_lenses, dict):
        steps = [
            (lens, raw_lenses[lens]["model"])
            for lens in PLAN_LENSES
            if isinstance(raw_lenses.get(lens), dict) and raw_lenses[lens].get("on")
        ]
    elif isinstance(raw_lenses, list):
        steps = [
            (s["lens"], s["model"])
            for s in raw_lenses
            if isinstance(s, dict) and s.get("lens") and s.get("model")
        ]
    else:
        raise FactoryError("plan.lenses: must be a list or object")
    return rounds, steps


def estimate(plan, _stats=None, now=None):
    """Estimate {usd, minutes, basis} for a review plan or tier config.

    Computes median per-session cost (from tokens.py priced events) and duration from recorded
    single-lens T3 reviewer/simplifier sessions per lens model when >= 5 sessions exist, else
    falls back to DEFAULT_MODEL_ESTIMATES with basis='default' (or 'free' for zero-cost models).
    Simplify runs once sequentially; reviewer lenses run in parallel across rounds. Never calls the network.
    """
    rounds, steps = _plan_steps(plan)
    if not steps:
        return {"usd": 0.0, "minutes": 0.0, "basis": "default"}

    stats = _stats if _stats is not None else _load_review_session_stats(now=now)
    total_usd = 0.0
    simplify_mins = 0.0
    max_parallel_mins = 0.0
    step_bases = set()

    for lens, model in steps:
        is_simplify = lens == SIMPLIFY_LENS
        per_usd, per_mins, step_basis = _model_estimate(
            model, stats, role="simplifier" if is_simplify else "reviewer"
        )
        step_bases.add(step_basis)
        if is_simplify:
            total_usd += per_usd
            simplify_mins = per_mins
        else:
            total_usd += per_usd * rounds
            if per_mins > max_parallel_mins:
                max_parallel_mins = per_mins

    total_mins = simplify_mins + (max_parallel_mins * rounds)
    if "default" in step_bases:
        basis = "default"
    elif step_bases == {"free"}:
        basis = "free"
    else:
        basis = "measured"
    return {
        "usd": round(total_usd, 4),
        "minutes": round(total_mins, 1),
        "basis": basis,
    }


def uniform_baseline(_stats=None, now=None):
    """Today's uniform review loop (simplify on sonnet; adversarial, coupling, spec on opus;
    3 rounds) with its cost and duration estimate."""
    plan_dict = {
        "rounds": DEFAULT_ROUNDS,
        "lenses": [
            {
                "lens": lens,
                "model": DEFAULT_SIMPLIFY_MODEL if lens == SIMPLIFY_LENS else DEFAULT_REVIEW_MODEL,
            }
            for lens in PLAN_LENSES
            if lens in DEFAULT_UNIFORM_ON
        ],
    }
    plan_dict["estimate"] = estimate(plan_dict, _stats=_stats, now=now)
    return plan_dict


def routing_summary(now=None):
    """Return (json_data, text) for `factory review routing`: per-tier estimates and uniform baseline."""
    table = routing_table()
    stats = _load_review_session_stats(now=now)
    estimates = {tier: estimate(table[tier], _stats=stats) for tier in TIERS}
    baseline = uniform_baseline(_stats=stats)
    data = {tier: {**table[tier], "estimate": estimates[tier]} for tier in TIERS}
    data["uniform_baseline"] = baseline
    return data, format_routing_table(table, baseline=baseline, estimates=estimates)


def format_routing_table(table, baseline, estimates):
    """Format the routing table with per-tier estimates and uniform-loop baseline for CLI output."""
    lines = []
    for tier in TIERS:
        cfg = table[tier]
        est = estimates[tier]
        on = [f"{l}({cfg['lenses'][l]['model']})" for l in PLAN_LENSES if cfg["lenses"][l]["on"]]
        off = [l for l in PLAN_LENSES if not cfg["lenses"][l]["on"]]
        lock = f" (locked, min {MONEY_MIN_ROUNDS})" if tier == "money" else ""
        est_str = f"${est['usd']:.2f} (~{est['minutes']:.1f}m, {est['basis']})"
        line = f"{tier:<6}\trounds={cfg['rounds']}{lock}\test={est_str}\tlenses: {', '.join(on)}"
        if off:
            line += f"\toff: {', '.join(off)}"
        lines.append(line)

    b_est = baseline["estimate"]
    b_on = [f"{s['lens']}({s['model']})" for s in baseline["lenses"]]
    lines.append(
        f"uniform\trounds={baseline['rounds']} (baseline)"
        f"\test=${b_est['usd']:.2f} (~{b_est['minutes']:.1f}m, {b_est['basis']})"
        f"\tlenses: {', '.join(b_on)}"
    )
    return "\n".join(lines)


def _overrides(raw):
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise FactoryError("review.overrides must be a JSON object")
    return raw


def get_override(repo, pr):
    """Return the per-PR override stored in config review.overrides, or None."""
    entry = _overrides(config.get("review.overrides")).get(f"{repo.lower()}#{pr}")
    if entry is not None and (not isinstance(entry, dict) or entry.get("tier") not in TIERS):
        raise FactoryError(f"review.overrides[{repo.lower()}#{pr}]: needs a tier among {', '.join(TIERS)}")
    return entry


def override(target, tier=None, why=None, off=False):
    """Set or clear a per-PR review routing override in config review.overrides."""
    repo, pr = parse_repo_pr(target)
    # one dict under one key: repo names may hold dots, which a dotted config key would split
    key = f"{repo.lower()}#{pr}"
    if off:
        if tier is not None or why is not None:
            raise FactoryError("--off cannot be combined with --tier or --why")
        found = []

        def drop(raw):
            rest = dict(_overrides(raw))
            found.append(rest.pop(key, None) is not None)
            return rest

        config.update("review.overrides", drop)
        return {"repo": repo, "pr": pr, "removed": found[0]}

    if tier not in TIERS:
        raise FactoryError(f"tier: must be one of {', '.join(TIERS)}")
    clean_why = _require_non_empty_str(why, "why", max_len=MAX_WHY_LEN).strip()
    entry = {"tier": tier, "why": clean_why, "at": store.now_iso()}
    config.update("review.overrides", lambda raw: {**_overrides(raw), key: entry})
    return {"repo": repo, "pr": pr, **entry}


def _label_signals(labels):
    """(tier, reason) for each risk label; any other needs-human:* label is high."""
    out = []
    for label in sorted(labels):
        low = label.lower()
        tier = LABEL_RISK.get(low) or ("high" if low.startswith("needs-human:") else None)
        if tier:
            out.append((tier, f"label: {label}"))
    return out


def _brief_signals(text):
    """(tier, reason) for the Kind, Area and Level fields of a BRIEF.md. Every line counts, so a
    repeated field can only raise the risk."""
    fields = {"kind": [], "area": [], "level": []}
    text = text or ""
    for key, val in _FIELD_LINE_RE.findall(text[:MAX_FIELD_TEXT]):
        val = val.strip()
        if val and not (val.startswith("<") and val.endswith(">")):
            fields[key.lower()].append(val.lower())
    out = []
    if len(text) > MAX_FIELD_TEXT:  # what is left unread could hold a risk field
        out.append(("high", f"text over {MAX_FIELD_TEXT} chars, rest not read"))
    for key, name, table in (("area", "Area", AREA_RISK), ("kind", "Kind", KIND_RISK)):
        for val in fields[key]:
            out += [(table[w], f"triage {name}: {w}") for w in re.split(r"[^a-z]+", val) if w in table]
    if any(v.startswith("l1") for v in fields["level"]) and any(tier == "medium" for tier, _ in out):
        out.append(("high", "triage Level: L1"))
    return out


def _human_globs(repo):
    """The repo's own path globs from fixlane.rules; {} when fixlane.rules is unset. Raises when it
    is set and cannot be read in full, so that plan() locks the PR."""
    if not config.get("fixlane.rules"):
        return {}
    rules = fixlane.load_rules()
    if not isinstance(rules.get("repos", {}), dict):
        raise FactoryError("fixlane rules: repos is not an object")
    human = explore.human_globs(repo, rules)
    if human is None:
        return {}
    if not isinstance(human, dict):
        raise FactoryError("fixlane rules: human is not an object")
    for area in ("money", "database", "auth"):
        globs = human.get(area, [])
        if not isinstance(globs, list) or not all(isinstance(g, str) for g in globs):
            raise FactoryError(f"fixlane rules: human.{area} is not a list of globs")
    return human


def _inspect_files(files, human):
    """Classify changed PR paths into money, migration, and auth matches."""
    areas = {
        "money": (*release.MONEY_GLOBS, *EXTRA_MONEY_GLOBS, *human.get("money", ())),
        "migration": (*release.MIGRATION_GLOBS, *EXTRA_MIGRATION_GLOBS, *human.get("database", ())),
        "auth": (*release.AUTH_GLOBS, *EXTRA_AUTH_GLOBS, *human.get("auth", ())),
    }
    return {area: [f for f in files if any(release._match_glob(f.lower(), g.lower()) for g in globs)]
            for area, globs in areas.items()}


def _gh_view(gh, kind, repo, number, fields):
    data = gh(kind, "view", str(number), "--repo", repo, "--json", fields)
    if not isinstance(data, dict):
        raise FactoryError(f"gh {kind} view {repo}#{number} returned no object")
    return data


def _pr_files(gh, repo, pr):
    """The PR's files from the REST list, which alone names a renamed file's old path. GitHub stops at
    3000; plan() locks a PR whose changedFiles is higher than what came back."""
    out = []
    for page in range(1, 31):
        batch = gh("api", f"repos/{repo}/pulls/{pr}/files?per_page=100&page={page}")
        if not isinstance(batch, list):
            raise FactoryError(f"gh file list of {repo}#{pr} returned no list")
        out += batch
        if len(batch) < 100:
            break
    return out


def _pr_context(gh, repo, pr):
    """Return (linked_issues, default_branch, commit_messages, commits_lock) in one GraphQL call."""
    owner, _, name = repo.partition("/")
    data = gh("api", "graphql", "-f", f"query={_LINKED_QUERY}", "-f", f"o={owner}", "-f", f"n={name}",
              "-F", f"p={pr}")
    repo_data = data["data"]["repository"]
    default_branch = (repo_data.get("defaultBranchRef") or {}).get("name") or None
    pr_node = repo_data["pullRequest"]
    refs = pr_node["closingIssuesReferences"]
    if refs["totalCount"] > len(refs["nodes"]):
        raise FactoryError(f"{repo}#{pr} links more issues than one page holds")
    linked = [(n["repository"]["nameWithOwner"], str(n["number"])) for n in refs["nodes"]]
    commits_conn = pr_node.get("commits") or {}
    nodes = commits_conn.get("nodes") or []
    total_commits = commits_conn.get("totalCount")
    commits_lock = None
    if isinstance(total_commits, int) and total_commits > len(nodes):
        commits_lock = f"commit list incomplete ({len(nodes)} of {total_commits}): full loop"
    messages = [((n.get("commit") or {}).get("message") or "") for n in nodes if isinstance(n, dict)]
    return linked, default_branch, messages, commits_lock


def _commit_messages(commits):
    """Extract commit messages from GraphQL, REST, or gh-pr-view commit objects."""
    out = []
    nodes = commits.get("nodes") if isinstance(commits, dict) else commits
    for item in nodes or []:
        if isinstance(item, str):
            out.append(item)
        elif isinstance(item, dict):
            if "message" in item:
                out.append(item.get("message") or "")
            elif isinstance(item.get("commit"), dict):
                out.append(item["commit"].get("message") or "")
            else:
                head = item.get("messageHeadline") or ""
                body = item.get("messageBody") or ""
                if head.endswith("…") and body.startswith("…"):
                    out.append(head[:-1] + body[1:])
                else:
                    out.append(f"{head}\n{body}" if body else head)
    return out


def _is_mainline(base, default_branch):
    return bool((default_branch and base == default_branch) or (base in MAINLINE_BASES))


def _stack_files(gh, repo, default_branch, head_ref):
    """Return (files, lock_reason) for the whole stack diff default_branch...head_ref in one gh call."""
    if not head_ref:
        return [], "head commit unknown for stacked PR: full loop"
    base = default_branch or "main"
    data = gh("api", f"repos/{repo}/compare/{quote(base, safe='')}...{quote(head_ref, safe='')}")
    if not isinstance(data, dict) or not isinstance(data.get("files"), list):
        raise FactoryError(f"gh compare {repo} {base}...{head_ref} returned no file list")
    files = data["files"]
    lock = f"stack file list truncated at {MAX_COMPARE_FILES}: full loop" if len(files) >= MAX_COMPARE_FILES else None
    return files, lock


def _item_signals(item, trusted):
    """(tier, reason, may_lower) for a PR or issue. Only labels and a team member's BRIEF.md comment
    may lower the risk, and only on a trusted item; bodies and other comments can only raise it."""
    out = [(*s, trusted) for s in _label_signals(board._labels(item))]
    out += [(*s, False) for s in _brief_signals(item.get("body"))]
    for comment in item.get("comments") or []:
        text = comment.get("body") or ""
        brief = (trusted and comment.get("authorAssociation") in TEAM_ASSOCIATIONS
                 and bool(_BRIEF_HEADING_RE.search(text)))
        out += [(*s, brief) for s in _brief_signals(text)]
    return out


def _route_for_model(model):
    """The first open route for model per `factory quota route`, or None. Review code is private, so
    never a free model."""
    family = quota.family_of(model)
    claude = family == "claude-gpt" and "gpt" not in model.lower()
    try:
        route = quota.board(needs_claude=claude, private=True)["route"]
    except Exception:  # routing is advice: a broken quota cache never changes which lenses run
        return None
    picks = ([route["pick"]] if route["pick"] else []) + route["later"]
    return next((r for r in picks if claude or r["family"] == family), None)


def plan(target, pr_data=None, gh_json=None, include_estimate=False):
    """Compute the risk-routed review plan for '<owner/repo>#<pr>'. Whatever cannot be checked
    (gh, the closing issues, the full file list, fixlane.rules) locks the PR to the money plan.
    A closed issue can lower the risk only when the PR body or commits name it, it is in this repo
    and the PR is not from a fork: otherwise whoever wrote the PR picks the issue."""
    repo, pr = parse_repo_pr(target)
    gh = gh_json or sources.gh_json
    locks, items, linked, commit_msgs, gh_error = [], [], [], [], None
    default_branch, stack_entries = None, []
    try:
        if pr_data is None:
            pr_data = _gh_view(gh, "pr", repo, pr, "body,headRefOid,baseRefName,isCrossRepository,"
                                                   "labels,changedFiles,comments")
            items.append((pr_data, True))
            pr_data["files"] = _pr_files(gh, repo, pr)
            linked, default_branch, commit_msgs, commits_lock = _pr_context(gh, repo, pr)
            if commits_lock:
                locks.append(commits_lock)
            if not _is_mainline(pr_data.get("baseRefName"), default_branch):
                stack_entries, stack_lock = _stack_files(
                    gh, repo, default_branch, pr_data.get("headRefOid") or pr_data.get("headRefName")
                )
                if stack_lock:
                    locks.append(stack_lock)
        else:
            items.append((pr_data, True))
            default_branch = pr_data.get("defaultBranchName")
            stack_entries = pr_data.get("stack_files") or []
        commit_msgs = commit_msgs + _commit_messages(pr_data.get("commits"))
        own = pr_data.get("isCrossRepository") is False
        refs = {}
        for text in [pr_data.get("body") or "", *commit_msgs]:
            for other, number in _CLOSING_ISSUE_RE.findall(text):
                other = other or repo
                refs.setdefault((other.lower(), number), (other, own and other.lower() == repo.lower()))
        for other, number in linked:  # not named in the body or commits: can only raise
            refs.setdefault((other.lower(), number), (other, False))
        if len(refs) > MAX_CLOSING_ISSUES:
            locks.append(f"{len(refs)} closing issues, first {MAX_CLOSING_ISSUES} read: full loop")
        for (_, number), (other, trusted) in list(refs.items())[:MAX_CLOSING_ISSUES]:
            items.append((_gh_view(gh, "issue", other, number, "body,labels,comments"), trusted))
    except Exception as e:
        gh_error = board._err(e)
        locks.append(f"gh unreachable: {gh_error}")
        pr_data = pr_data or {}

    entries = pr_data.get("files") or []
    # both ends of a rename: moving a money file to a neutral name still touches it
    files = list(dict.fromkeys(
        path for f in (*entries, *stack_entries)
        for path in (f.get("filename") or f.get("path"), f.get("previous_filename")) if path
    ))
    changed = pr_data.get("changedFiles")
    if isinstance(changed, int) and changed > len(entries):
        locks.append(f"file list incomplete ({len(entries)} of {changed}): full loop")
    try:
        human = _human_globs(repo)
    except Exception:
        human = {}
        locks.append("fixlane.rules unreadable: full loop")
    paths = _inspect_files(files, human)

    signals = [s for item, trusted in items for s in _item_signals(item, trusted)]
    triage_risk = max((tier for tier, _, _ in signals), key=TIER_RANK.get, default="unknown")
    if (not any(may_lower for _, _, may_lower in signals)
            and TIER_RANK.get(triage_risk, 0) < TIER_RANK["high"]):
        triage_risk = "unknown"  # free text alone never goes under the untriaged plan

    ovr = get_override(repo, pr)
    wanted = ovr["tier"] if ovr else ("high" if triage_risk == "unknown" else triage_risk)
    money_locked = bool(locks) or triage_risk == "money" or bool(paths["money"])
    base = pr_data.get("baseRefName")
    # a stacked PR's file list hides what its base branch carries, and a retarget keeps the head SHA
    odd_base = not _is_mainline(base, default_branch)
    sensitive = bool(paths["migration"] or paths["auth"] or odd_base)
    if money_locked:
        eff_tier = "money"
    elif sensitive:
        eff_tier = max(wanted, "high", key=TIER_RANK.get)
    else:
        eff_tier = wanted
    overridden = bool(ovr) and not money_locked and eff_tier == ovr["tier"]
    override_blocked = bool(ovr) and eff_tier != ovr["tier"]
    unknown_fallback = triage_risk == "unknown" and eff_tier == "high" and not overridden

    why = []
    if unknown_fallback:
        why.append("unknown risk: high plan")
    elif triage_risk == "unknown":
        why.append("unknown risk")
    why += locks
    why += [reason if may_lower else f"{reason} (can only raise)" for _, reason, may_lower in signals]
    why += [f"money path: {f}" for f in paths["money"]]
    why += [f"migration: {f}" for f in paths["migration"]]
    why += [f"auth: {f}" for f in paths["auth"]]
    if (paths["migration"] or paths["auth"]) and not money_locked:
        why.append("migration or auth path: security lens on")
    floor = "migration or auth path" if paths["migration"] or paths["auth"] else f"base branch {base}"
    if sensitive and not money_locked and TIER_RANK[wanted] < TIER_RANK["high"]:
        why.append(f"{floor}: raised to high")
    if money_locked:
        why.append(f"money lock: all lenses, min {MONEY_MIN_ROUNDS} rounds")
    if override_blocked:
        blocker = "money lock" if money_locked else floor
        why.append(f"override to {ovr['tier']} blocked by {blocker} ({ovr.get('why', '')})")
    elif overridden:
        why.append(f"override: {ovr['tier']} ({ovr.get('why', '')})")

    tier_cfg = routing_table()[eff_tier]  # the table already holds the money floor
    if paths["migration"] or paths["auth"]:
        # a plan is a floor: these paths never lose the security lens, whatever the tier's table says
        lenses = {**tier_cfg["lenses"], "security": {**tier_cfg["lenses"]["security"], "on": True}}
        tier_cfg = {**tier_cfg, "lenses": lenses}
    routes = {}
    steps, skipped = [], []
    for lens in PLAN_LENSES:
        lcfg = tier_cfg["lenses"][lens]
        if not lcfg["on"]:
            skipped.append(lens)
            continue
        model = lcfg["model"]
        if model not in routes:
            routes[model] = _route_for_model(model)
        routed = routes[model] or {}
        steps.append({
            "lens": lens,
            "model": model,
            "account": routed.get("id"),
            "account_label": routed.get("label"),
            "family": routed.get("family"),
        })

    plan_dict = {
        "repo": repo,
        "pr": pr,
        "sha": pr_data.get("headRefOid") or None,
        "base": base,
        "triage_risk": triage_risk,
        "effective_tier": eff_tier,
        "unknown_fallback": unknown_fallback,
        "money_locked": money_locked,
        "gh_error": gh_error,
        "security_forced": bool(paths["migration"] or paths["auth"]),
        "overridden": overridden,
        "override": ovr,
        "override_blocked": override_blocked,
        "why": list(dict.fromkeys(why)),
        "rounds": tier_cfg["rounds"],
        "lenses": steps,
        "skipped_lenses": skipped,
    }
    if include_estimate:
        plan_dict["estimate"] = estimate(plan_dict)
    return plan_dict


def format_plan(p):
    """Format a review plan dictionary for CLI output."""
    sha_part = f" ({p['sha'][:7]})" if p.get("sha") else ""
    if p["unknown_fallback"]:
        risk_line = "triage risk: unknown risk: high plan"
    else:
        risk_line = f"triage risk: {p['triage_risk']}"
        if p["effective_tier"] != p["triage_risk"]:
            risk_line += f" (effective: {p['effective_tier']})"

    est = p.get("estimate") or estimate(p)
    lines = [
        f"PR: {p['repo']}#{p['pr']}{sha_part}",
        risk_line,
        f"why: {'; '.join(p['why']) if p['why'] else 'default'}",
        f"rounds: {p['rounds']}",
        f"estimate: ${est['usd']:.2f} (~{est['minutes']:.1f}m, basis: {est['basis']})",
        f"lenses ({len(p['lenses'])}):",
    ]
    for step in p["lenses"]:
        acct = f"  [account: {step['account']}]" if step.get("account") else ""
        lines.append(f"  {step['lens']:<12}\t{step['model']}{acct}")
    if p["skipped_lenses"]:
        lines.append(f"skipped: {', '.join(p['skipped_lenses'])}")
    return "\n".join(lines)


def plan_summary_for_brief(target, gh_json=None):
    """Return concise review-plan lines for a reviewer brief. Never raises: a brief must go out."""
    try:
        p = plan(target, gh_json=gh_json)
    except Exception as e:
        return (
            f"\nReview plan unavailable ({board._err(e)}): run the full loop, every lens "
            f"({', '.join(PLAN_LENSES)}), at least {MONEY_MIN_ROUNDS} and at most {DEFAULT_ROUNDS} rounds."
        )
    lens_parts = [
        f"{s['lens']} ({s['model']}" + (f" via {s['account']}" if s.get("account") else "") + ")"
        for s in p["lenses"]
    ]
    why = "; ".join(p["why"]) if p["why"] else p["effective_tier"]
    lock_note = " [MONEY LOCKED]" if p["money_locked"] else ""
    confirm = f" Confirm with `factory review plan {target}`" + (" once gh answers." if p["gh_error"] else ".")
    return (
        f"\nReview plan ({p['effective_tier']}{lock_note}, max {p['rounds']} rounds, {why}): "
        + ", ".join(lens_parts) + "." + confirm
    )
