"""Acceptance cases on prototype versions: validation, lifecycle, review gate, and release checklist."""
import re

from . import store
from .store import FactoryError

SENDER = "cases"  # the inbox sender of wrong-case asks (see relay.SENDER_ROUTING)
MAX_CASE_LEN = 500
MIN_PROPOSED = 5
MAX_PROPOSED = 10
MAX_TEST_REF_LEN = 500
MAX_REASON_LEN = 2000
MAX_NOTE_LEN = 1000

GWT_RE = re.compile(r"\bgiven\b.*\bwhen\b.*\bthen\b", re.IGNORECASE)
CASE_ID_RE = re.compile(r"^c([1-9][0-9]*)$")
REVIEW_RESULTS = ("passed", "failed", "not-tested")


def _require_str(raw, field, max_len=None, allow_empty=False, single_line=False):
    if not isinstance(raw, str):
        raise FactoryError(f"{field}: must be text")
    try:
        raw.encode("utf-8")
    except UnicodeEncodeError:
        raise FactoryError(f"{field}: must be valid UTF-8 text")
    s = raw.strip()
    if not allow_empty and not s:
        raise FactoryError(f"{field}: must not be empty")
    if single_line and s and ("\n" in s or "\r" in s or len(s.splitlines()) != 1):
        raise FactoryError(f"{field}: must be a single line")
    if max_len is not None and len(s) > max_len:
        raise FactoryError(f"{field}: must be at most {max_len} characters")
    return s


def validate_text(raw, field="text"):
    """Validate one acceptance case text: single line, <= 500 chars, given/when/then in order."""
    s = _require_str(raw, field, max_len=MAX_CASE_LEN, single_line=True)
    if not GWT_RE.search(s):
        raise FactoryError(f"{field}: must contain 'given', 'when', and 'then' in order")
    return s


def _latest_version(proto):
    versions = proto.get("versions") or []
    return max(versions, key=lambda v: v.get("v", 0), default=None)


def _max_case_seq(version):
    seq = version.get("cases_seq") or 0
    if type(seq) is not int or seq < 0:
        seq = 0
    for c in version.get("cases") or []:
        if isinstance(c, dict):
            m = CASE_ID_RE.match(str(c.get("id") or ""))
            if m:
                seq = max(seq, int(m.group(1)))
    return seq


def _find_proto_or_raise(protos, pid):
    proto = store.find_proto(protos, pid)
    if proto is None:
        raise FactoryError(f"no prototype {pid!r} (see: factory proto list)")
    return proto


def _approved_version(proto):
    """The newest validated or built version; it must carry approved cases."""
    target = store.proto_built_target(proto)
    if target.get("status") not in ("validated", "built"):
        raise FactoryError(f"{proto.get('id')} v{target.get('v')} is {target.get('status')}, not validated or built")
    if target.get("cases_approved") is None:
        raise FactoryError(f"{proto.get('id')} v{target.get('v')} has no approved cases")
    return target


def _find_case(version, case_id):
    for c in version.get("cases") or []:
        if isinstance(c, dict) and c.get("id") == case_id:
            return c
    raise FactoryError(f"no case {case_id!r} on v{version.get('v')}")


def _load_json_list(file_path):
    from . import review  # here, not at the top: review imports this module
    data = review._load_review_file(file_path)
    if not isinstance(data, list):
        raise FactoryError("cases file must be a JSON array")
    return data


def copy_from_previous(proto, new_version):
    """Copy cases from the newest prior version onto new_version (caller holds store.lock())."""
    prev = _latest_version(proto)
    if not prev or "cases" not in prev or prev["cases"] is None:
        return
    copied = []
    for c in prev["cases"]:
        if not isinstance(c, dict):
            continue
        copied.append({
            "id": c["id"],
            "text": c["text"],
            "manual": bool(c.get("manual", False)),
            "test": None,
            "from_v": prev["v"],
        })
    new_version["cases"] = copied
    new_version["cases_approved"] = None
    new_version["cases_pr"] = None
    new_version["cases_seq"] = _max_case_seq(prev)


def set_cases(pid, file_path):
    """Propose acceptance cases on the latest waiting version of prototype pid."""
    raw = _load_json_list(file_path)
    parsed = []
    for i, item in enumerate(raw):
        prefix = f"cases[{i}]"
        if not isinstance(item, dict):
            raise FactoryError(f"{prefix}: must be an object")
        extra = sorted(set(item) - {"text", "manual"})
        if extra:
            raise FactoryError(f"{prefix}.{extra[0]}: unknown field")
        if "text" not in item:
            raise FactoryError(f"{prefix}.text: missing required field")
        txt = validate_text(item["text"], f"{prefix}.text")
        manual = item.get("manual", False)
        if type(manual) is not bool:
            raise FactoryError(f"{prefix}.manual: must be a boolean")
        parsed.append((txt, manual))

    with store.lock():
        protos = store.protos()
        proto = _find_proto_or_raise(protos, pid)
        latest = _latest_version(proto)
        if latest.get("status") != "waiting" or latest.get("cases_approved") is not None:
            raise FactoryError(
                f"{pid} v{latest.get('v')} cannot accept proposed cases "
                f"(status={latest.get('status')}, approved={bool(latest.get('cases_approved'))})"
            )
        seq = _max_case_seq(latest)
        built = []
        for txt, manual in parsed:
            seq += 1
            built.append({"id": f"c{seq}", "text": txt, "manual": manual, "test": None})
        latest["cases"] = built
        latest["cases_seq"] = seq
        latest["cases_approved"] = None
        latest["cases_pr"] = None
        store.save_protos(protos)

    warnings = []
    if len(built) < MIN_PROPOSED or len(built) > MAX_PROPOSED:
        warnings.append(f"expected {MIN_PROPOSED} to {MAX_PROPOSED} cases, got {len(built)}")
    return {"id": pid, "v": latest["v"], "cases": built, "warnings": warnings}


def case_state(case, approved):
    """Human-readable state token for one case."""
    if not approved:
        return "waiting"
    if isinstance(case.get("wrong"), dict):
        return f"wrong:{case['wrong'].get('ask', '?')}"
    if case.get("manual"):
        chk = case.get("checked")
        if isinstance(chk, dict) and chk.get("at"):
            return "manual:checked"
        return "manual:unchecked"
    if case.get("test"):
        return f"tested:{case['test']}"
    return "untested"


def format_version_lines(version, indent="  "):
    """Format cases metadata and items for CLI show output; empty list when version has no cases."""
    has_cases = "cases" in version and version["cases"] is not None
    if not has_cases and version.get("cases_approved") is None and version.get("cases_pr") is None:
        return []
    case_list = version.get("cases") or []
    approved = version.get("cases_approved")
    pr = version.get("cases_pr")
    head = f"{indent}cases: {len(case_list)} ({'approved ' + approved if approved else 'unapproved'})"
    if pr:
        head += f" pr={pr}"
    lines = [head]
    for c in case_list:
        kind = "manual" if c.get("manual") else "auto"
        st = case_state(c, approved)
        extra = f" (from v{c['from_v']})" if c.get("from_v") is not None else ""
        lines.append(f"{indent}  {c['id']} [{kind}] [{st}] {c['text']}{extra}")
    return lines


def show_cases(pid, v=None):
    """Return (obj, text) for `factory proto cases show`."""
    proto = _find_proto_or_raise(store.protos(), pid)
    if v is None:
        ver = _latest_version(proto)
    else:
        ver = next((x for x in proto.get("versions", []) if x.get("v") == v), None)
        if ver is None:
            raise FactoryError(f"no version v{v} on {pid}")
    case_list = ver.get("cases") or []
    obj = {
        "id": pid,
        "v": ver["v"],
        "status": ver.get("status"),
        "cases_approved": ver.get("cases_approved"),
        "cases_pr": ver.get("cases_pr"),
        "cases": case_list,
    }
    header = f"{pid} v{ver['v']} ({ver.get('status')})"
    body = format_version_lines(ver, indent="  ") or ["  no cases"]
    return obj, "\n".join([header] + body)


def apply_validate(latest, patch):
    """Validate and apply cases on `latest` during POST /api/protos action=validate.
    Caller holds store.lock(). Returns None on success or an error string for HTTP 400."""
    if "cases" not in patch:
        if latest.get("cases"):
            return "this version has acceptance cases and the page is out of date: reload it and try again"
        return None

    raw = patch["cases"]
    if not isinstance(raw, list):
        return "cases must be a list"

    existing_by_id = {
        c["id"]: c for c in (latest.get("cases") or [])
        if isinstance(c, dict) and isinstance(c.get("id"), str)
    }
    for cid, c in existing_by_id.items():  # rebuilding or clearing the cases would drop the question and strand its inbox item
        q = c.get("wrong") or c.get("wrong_done")
        if isinstance(q, dict):
            return (f"case {cid} has an open wrong question (inbox item {q.get('ask')}): answer it and let the "
                    f"builder run `factory proto cases settle` before editing the cases")
    open_ids = {x.get("id") for x in store.inbox().get("items", [])}
    for cid, c in existing_by_id.items():  # a pending manual-check question would lose its case the same way
        ask = (c.get("check_ask") or {}).get("ask")
        if ask in open_ids:
            return f"case {cid} waits for your answer on its manual check (inbox item {ask}): answer it first"
    now = store.now_iso()
    if len(raw) == 0:
        if patch.get("no_cases") is not True:
            return "cases cannot be empty unless no_cases is true"
        latest["cases"] = []
        latest["cases_approved"] = now
        latest.setdefault("cases_pr", None)
        return None

    seq = _max_case_seq(latest)
    seen_ids = set()
    validated = []
    allowed_keys = {"id", "text", "manual", "test", "from_v"}

    for i, item in enumerate(raw):
        prefix = f"cases[{i}]"
        if not isinstance(item, dict):
            return f"{prefix}: must be an object"
        extra = sorted(set(item) - allowed_keys)
        if extra:
            return f"{prefix}.{extra[0]}: unknown field"
        if "text" not in item:
            return f"{prefix}.text: missing required field"
        try:
            txt = validate_text(item["text"], f"{prefix}.text")
        except FactoryError as e:
            return str(e)
        manual = item.get("manual", False)
        if type(manual) is not bool:
            return f"{prefix}.manual: must be a boolean"

        cid = item.get("id")
        if cid is not None:
            if not isinstance(cid, str) or cid not in existing_by_id:
                return f"{prefix}.id: unknown case id {cid!r}"
            if cid in seen_ids:
                return f"{prefix}.id: duplicate case id {cid!r}"
            seen_ids.add(cid)
        else:
            seq += 1
            cid = f"c{seq}"

        entry = {"id": cid, "text": txt, "manual": manual, "test": None}
        if cid in existing_by_id and existing_by_id[cid].get("from_v") is not None:
            entry["from_v"] = existing_by_id[cid]["from_v"]
        validated.append(entry)

    latest["cases"] = validated
    latest["cases_seq"] = seq
    latest["cases_approved"] = now
    latest["cases_pr"] = None
    return None


def link_pr(pid, target_pr):
    """Link an owner/repo#N PR to the latest validated version with approved cases."""
    from . import review  # here, not at the top: review imports this module
    norm_pr = "{}#{}".format(*review.parse_repo_pr(target_pr))
    with store.lock():
        protos = store.protos()
        proto = _find_proto_or_raise(protos, pid)
        target = _approved_version(proto)
        for p in protos:
            for v in p.get("versions") or []:
                if (p.get("id"), v.get("v")) == (pid, target.get("v")):
                    continue
                if (v.get("cases_pr") or "").lower() == norm_pr.lower():
                    if p.get("id") != pid:
                        raise FactoryError(f"{norm_pr} is already linked to {p['id']} v{v.get('v')}")
                    v["cases_pr"] = None
        target["cases_pr"] = norm_pr
        store.save_protos(protos)
    return {"id": pid, "v": target["v"], "cases_pr": norm_pr}


def set_test(pid, case_id, test_ref):
    """Attach a test reference to one case on the latest validated version with approved cases."""
    clean_ref = _require_str(test_ref, "test", max_len=MAX_TEST_REF_LEN, single_line=True)
    with store.lock():
        protos = store.protos()
        proto = _find_proto_or_raise(protos, pid)
        target = _approved_version(proto)
        case = _find_case(target, case_id)
        if case.get("test") != clean_ref:
            case["test_at"] = store.now_iso()  # a spec review recorded before this did not judge this test
        case["test"] = clean_ref
        store.save_protos(protos)
    return {"id": pid, "v": target["v"], "case": case}


def flag_wrong(pid, case_id, reason, proposed, thread=None):
    """File an inbox question asking the owner to accept proposed wording or keep the case."""
    clean_reason = _require_str(reason, "--reason", max_len=MAX_REASON_LEN)
    clean_proposed = validate_text(proposed, "--proposed")
    clean_thread = _require_str(thread, "--thread", max_len=128, single_line=True) if thread else None

    with store.lock():
        protos = store.protos()
        proto = _find_proto_or_raise(protos, pid)
        target = _approved_version(proto)
        case = _find_case(target, case_id)
        if case.get("wrong"):
            ask_id = case["wrong"].get("ask") if isinstance(case["wrong"], dict) else case["wrong"]
            raise FactoryError(f"case {case_id} on {pid} v{target['v']} already has an open wrong question ({ask_id})")
        if case.get("wrong_done"):
            done = case["wrong_done"]
            ask_id = done.get("ask") if isinstance(done, dict) else done
            raise FactoryError(
                f"case {case_id} on {pid} v{target['v']} has an unsettled wrong question ({ask_id}); "
                f"run `factory proto cases settle` first"
            )
        now = store.now_iso()
        context = (
            f"Prototype {pid} v{target['v']}, case {case_id}:\n"
            f"Current: {case['text']}\n"
            f"Proposed: {clean_proposed}\n"
            f"Reason: {clean_reason}"
        )
        item = store.insert_ask_item(
            project=proto.get("project") or "",
            kind="urgent",
            title=f"Wrong acceptance case {case_id} on {pid} v{target['v']}",
            short="Wrong acceptance case",
            context=context,
            options=[["a", "Accept the new wording"], ["b", "Keep the case"]],
            reco="a",
            why=clean_reason,
            sender=SENDER,
            thread=clean_thread,
            at=now,
            extra={"case": f"{pid} v{target['v']} {case_id}"},
        )
        case.pop("wrong_done", None)
        case["wrong"] = {"ask": item["id"], "reason": clean_reason, "proposed": clean_proposed, "at": now}
        store.save_protos(protos)
    return {"id": pid, "v": target["v"], "ask": item["id"], "case": case}


def _apply_choice(case, choice):
    """Apply the owner's a or b on a flagged case. The wording and test from before the answer stay in
    `wrong_done`, so a later answer to the same open item starts from them: the latest answer wins."""
    q = case.pop("wrong", None) or case.pop("wrong_done")
    before = {"text": q.get("text", case["text"]), "test": q["test"] if "test" in q else case.get("test")}
    text, test = (q["proposed"], None) if choice == "a" else (before["text"], before["test"])
    if text != case["text"]:
        case["text_at"] = store.now_iso()  # an older review did not judge this wording
        case.pop("checked", None)
    case.update(text=text, test=test, wrong_done={**q, **before, "choice": choice})


def apply_answers(pairs):
    """Apply owner answers [(item, choice), ...] to the cases they ask about (caller holds store.lock()), in memory:
    an answer that raises leaves protos.json as it was. Leaves the inbox items open so the
    builder's thread still receives the answer. Other items: nothing is read.
    Returns (ids of manual-check sign-offs, which nothing else needs to act on; save()). The caller records the
    answers first, then calls save(): a failed save leaves the answer on record, which `settle` applies later."""
    pairs = [(it, ch) for it, ch in pairs if it.get("case") and ch in ("a", "b")]
    none_ids = [it["id"] for it, _ in pairs if str(it.get("case")).startswith("none ")]  # read by the gate itself
    pairs = [(it, ch) for it, ch in pairs if it["id"] not in none_ids]
    if not pairs:
        return none_ids, lambda: None
    protos = store.protos()
    cases_ = [c for proto in protos for ver in proto.get("versions") or [] for c in ver.get("cases") or []]
    changed, signed = False, []
    for item, choice in pairs:
        for case in cases_:
            chk = case.get("check_ask") or {}
            if chk.get("ask") == item["id"]:  # the owner's sign-off of a manual case; the latest answer wins
                if choice == "a" and chk.get("text", case["text"]) != case["text"]:
                    # The owner was shown older wording: a Yes does not sign off the new one. The builder may ask
                    # again with the new wording; serve keeps a question with a thread open (the thread hears the
                    # answer) and closes a threadless one, which nobody else would close.
                    case.pop("check_ask", None)
                    changed = True
                    signed.append(item["id"])
                    break
                if choice == "a":
                    case["checked"] = {"at": store.now_iso(), "note": chk.get("note") or "", "ask": item["id"]}
                else:
                    case.pop("checked", None)
                changed = True
                signed.append(item["id"])
                break
            q = case.get("wrong") or case.get("wrong_done") or {}
            if isinstance(q, dict) and q.get("ask") == item["id"]:  # an old string `wrong` is not answered here
                if q.get("choice") != choice:
                    _apply_choice(case, choice)
                    changed = True
                break
    return signed + none_ids, (lambda: store.save_protos(protos)) if changed else (lambda: None)


def settle_wrong(pid, case_id):
    """Apply the owner's stored answer to a flagged wrong case and resolve its inbox item."""
    with store.lock():
        protos = store.protos()
        proto = _find_proto_or_raise(protos, pid)
        target = _approved_version(proto)
        case = _find_case(target, case_id)
        wrong = case.get("wrong")
        done = case.get("wrong_done")
        box = store.inbox()
        if isinstance(wrong, dict) and wrong.get("ask"):
            ask_id = wrong["ask"]
            is_open = any(x.get("id") == ask_id for x in box["items"])
            ans = store.read("answers.json", {}).get(ask_id) or next(
                (x.get("answer") for x in box["resolved"] if x.get("id") == ask_id), None)
            if ans and ans.get("by"):  # only the owner's answer changes a case (serve refuses others; old data too)
                raise FactoryError(f"inbox item {ask_id} was answered by {(ans['by'].get('name') if isinstance(ans['by'], dict) else None) or 'someone else'}, "
                                   "not the owner: the owner must answer it")
            if ans:
                choice = ans.get("choice")
            elif is_open:
                raise FactoryError(f"inbox item {ask_id} is not answered yet")
            else:
                choice = "b"  # closed without an answer: the approved wording stays
            if choice not in ("a", "b"):
                raise FactoryError(f"unexpected answer {choice!r} for {ask_id}; expected 'a' or 'b'")
            _apply_choice(case, choice)
        elif isinstance(done, dict) and done.get("ask"):
            ask_id = done["ask"]
            choice = done.get("choice")
            is_open = any(x.get("id") == ask_id for x in box["items"])
        else:
            raise FactoryError(f"case {case_id} on {pid} v{target['v']} has no open wrong question")
        case.pop("wrong_done", None)
        if is_open:
            store.close_item(ask_id)
        store.save_protos(protos)
    return {"id": pid, "v": target["v"], "ask": ask_id, "choice": choice, "case": case}


def check_manual(pid, case_id, note="", thread=None):
    """Ask the owner to confirm that a manual acceptance case was checked on the latest validated/built version.
    The case is marked checked only by the owner's Yes (apply_answers): a builder cannot sign off its own work."""
    clean_note = _require_str(note, "--note", max_len=MAX_NOTE_LEN, allow_empty=True, single_line=True) if note else ""
    clean_thread = _require_str(thread, "--thread", max_len=128, single_line=True) if thread else None
    with store.lock():
        protos = store.protos()
        proto = _find_proto_or_raise(protos, pid)
        target = _approved_version(proto)
        case = _find_case(target, case_id)
        if not case.get("manual"):
            raise FactoryError(f"case {case_id} on {pid} v{target['v']} is not a manual case")
        open_ask = (case.get("check_ask") or {}).get("ask")
        if open_ask and any(x.get("id") == open_ask for x in store.inbox().get("items", [])):
            raise FactoryError(f"case {case_id} on {pid} v{target['v']} already waits for the owner ({open_ask})")
        now = store.now_iso()
        item = store.insert_ask_item(
            project=proto.get("project") or "",
            kind="urgent",
            title=f"Manual acceptance case {case_id} on {pid} v{target['v']} checked?",
            short="Confirm a manual check",
            context=f"Prototype {pid} v{target['v']}, case {case_id}:\n{case['text']}\nBuilder's note: {clean_note or '(none)'}",
            options=[["a", "Yes, it was checked"], ["b", "No, not checked"]],
            reco="a",
            why="Only the owner signs off a manual acceptance case for the release.",
            sender=SENDER,
            thread=clean_thread,
            at=now,
            extra={"case": f"{pid} v{target['v']} {case_id}"},
        )
        case["check_ask"] = {"ask": item["id"], "note": clean_note, "at": now, "text": case["text"]}
        store.save_protos(protos)
    return {"id": pid, "v": target["v"], "ask": item["id"], "case": case}


def linked_versions(repo, pr):
    """Return [(proto, version), ...] whose cases_pr matches repo#pr and cases are approved."""
    target = f"{repo}#{pr}".lower()
    out = []
    for proto in store.protos():
        for v in proto.get("versions") or []:
            if (v.get("cases_pr") or "").lower() == target and v.get("cases_approved") is not None:
                out.append((proto, v))
    return out


def validate_review_cases(raw_cases, require_non_empty_str):
    """Validate the optional 'cases' array in a review JSON payload."""
    if not isinstance(raw_cases, list):
        raise FactoryError("cases: must be a list")
    out = []
    seen = set()
    for i, item in enumerate(raw_cases):
        prefix = f"cases[{i}]"
        if not isinstance(item, dict):
            raise FactoryError(f"{prefix}: must be an object")
        for key in ("id", "result", "evidence"):
            if key not in item:
                raise FactoryError(f"{prefix}.{key}: missing required field")
        extra = sorted(set(item) - {"id", "result", "evidence"})
        if extra:
            raise FactoryError(f"{prefix}.{extra[0]}: unknown field")
        cid = require_non_empty_str(item["id"], f"{prefix}.id")
        if cid in seen:
            raise FactoryError(f"{prefix}.id: duplicate case id {cid!r}")
        seen.add(cid)
        result = item["result"]
        if not isinstance(result, str) or result not in REVIEW_RESULTS:
            raise FactoryError(f"{prefix}.result: must be one of {', '.join(REVIEW_RESULTS)}")
        evidence = require_non_empty_str(item["evidence"], f"{prefix}.evidence")
        out.append({"id": cid, "result": result, "evidence": evidence})
    return out


def lane_branch(repo, pr):
    """The PR's head branch when some feature in repo has a prototype but no PR yet (the lane opens it on
    factory/feat/<id>), else None. Reads GitHub: call it before store.lock(). Best effort: None when gh fails."""
    from . import feature  # here, not at the top: feature imports review, which imports this module
    if not any(str(r.get("repo") or "").lower() == repo.lower() and r.get("proto_id") and not r.get("pr")
               for r in feature._list_features()):
        return None
    try:
        info = feature._gh_json("pr", "view", str(pr), "-R", repo, "--json", "headRefName")
    except Exception:  # GitHub down leaves only the PR-number match
        return None
    return info.get("headRefName") if isinstance(info, dict) else None


def _refuse_unlinked_feature_pr(repo, pr, branch=None):
    """A feature-lane PR whose prototype has approved cases must be linked before its spec review counts:
    forgetting `link` would otherwise skip the whole case gate. branch: from lane_branch()."""
    from . import feature
    for rec in feature._list_features():
        if str(rec.get("repo") or "").lower() != repo.lower() or not rec.get("proto_id"):
            continue
        if str(rec.get("pr") or "") != str(pr) and (rec.get("pr") or branch != f"factory/feat/{rec.get('id')}"):
            continue
        proto = next((p for p in store.protos() if p.get("id") == rec["proto_id"]), None)
        if not proto:
            continue
        try:
            target = _approved_version(proto)  # the version `link` would link: refuse only when that would succeed
        except FactoryError:
            continue
        if target.get("cases"):
            raise FactoryError(f"cases: {repo}#{pr} builds prototype {proto['id']} (feature {rec['id']}) but is not "
                               f"linked: run `factory proto cases link {proto['id']} {repo}#{pr}` first")


def _unlinked_protos(repo):
    """Ids of prototypes built in repo (their release product's repo, or a feature record's) whose approved,
    not yet built version has cases and no linked PR: one of them may be what an unlinked PR builds."""
    from . import feature, release  # here, not at the top: both import modules that import this one
    try:
        prods = release.release().get("products") or {}
    except Exception:  # an unreadable release.json still leaves the feature records
        prods = {}
    recs = feature._list_features()
    out = []
    for proto in store.protos():
        prod = prods.get(proto.get("product")) if isinstance(prods, dict) else None
        repos = {str(r.get("repo") or "").lower() for r in recs if r.get("proto_id") == proto.get("id")}
        repos.add(str((prod or {}).get("repo") or "").lower())
        if repo.lower() not in repos:
            continue
        try:
            target = _approved_version(proto)
        except FactoryError:
            continue
        if target.get("cases") and target.get("status") != "built" and not target.get("cases_pr"):
            out.append(proto["id"])
    return out


def _require_declared_prototype(repo, pr, validated_review):
    """An unlinked PR in a repo with a prototype waiting for its PR: the spec reviewer, not the builder, says which
    prototype the PR builds ("none" when it builds none of them). A named one must be linked first."""
    pending = _unlinked_protos(repo)
    if not pending:
        return
    said = validated_review.get("prototype")
    if said == "none":
        return
    if said in pending:
        raise FactoryError(f"cases: {repo}#{pr} builds prototype {said} but is not linked: run "
                           f"`factory proto cases link {said} {repo}#{pr}` first")
    raise FactoryError(f"cases: {repo}#{pr} is not linked, and prototype(s) {', '.join(pending)} wait for their PR "
                       f"in {repo}: the spec review must say \"prototype\": \"<id>\" for the one this PR builds, "
                       f"or \"prototype\": \"none\"" + (f" (got {said!r})" if said else ""))


def _owner_choice(ask_id):
    """The owner's choice on inbox item ask_id (open or resolved), or None: an answer with `by` is not the owner's."""
    ans = store.read("answers.json", {}).get(ask_id) or next(
        (x.get("answer") for x in store.inbox().get("resolved", []) if x.get("id") == ask_id), None)
    return ans.get("choice") if isinstance(ans, dict) and not ans.get("by") else None


def _named_all(ask_id, pending):
    """True when inbox item ask_id (open or resolved) named every prototype in pending as waiting."""
    box = store.inbox()
    asked = next((x.get("none_of") for x in box.get("items", []) + box.get("resolved", []) if x.get("id") == ask_id), None)
    return set(pending) <= set(asked or ())


def none_ask(repo, pr, sha):
    """A spec review says repo#pr at sha builds none of the prototypes waiting for their PR in repo: the owner
    confirms it (decision a3309). Returns the inbox item holding that confirmation, reused for the same head while
    it is open or once the owner said yes; a new head gets a new item and the PR's older open one is closed.
    None when no prototype waits. Caller holds store.lock()."""
    pending = _unlinked_protos(repo)
    if not pending:
        return None
    key = f"{repo}#{pr}".lower()
    open_ids = {x.get("id") for x in store.inbox().get("items", [])}
    mine = [r for r in store.read_lines("reviews.jsonl")
            if isinstance(r, dict) and r.get("none_for") == key and r.get("none_ask")]
    # The yes is about the reviewed diff: a later push is new code the owner has not seen
    prev = next((r["none_ask"] for r in reversed(mine) if r.get("sha") == sha), None)
    # Reused only while it named every prototype waiting now: one that started waiting later was never shown
    if prev and _named_all(prev, pending) and (prev in open_ids or _owner_choice(prev) == "a"):
        return prev
    for old in {r["none_ask"] for r in mine} & open_ids:  # an older head's question: nobody needs to answer it now
        store.close_item(old, superseded=True)
    protos = {p.get("id"): p for p in store.protos()}
    item = store.insert_ask_item(
        project=(protos.get(pending[0]) or {}).get("project") or "",
        kind="urgent",
        title=f"Does {repo}#{pr} at {sha[:7]} build none of the waiting prototypes ({', '.join(pending)})?",
        short="Confirm a reviewer's \"none\"",
        context=(f"The spec reviewer of {repo}#{pr} says this PR builds none of the prototypes waiting for their PR "
                 f"in {repo}: {', '.join(pending)}. If it does build one, its acceptance cases must be checked: "
                 f"answer No and the builder links it (`factory proto cases link <proto> {repo}#{pr}`)."),
        options=[["a", "Right, it builds none of them"], ["b", "No, it builds one of them"]],
        reco="a",
        why="A reviewer's \"none\" skips the acceptance-case check, so only you confirm it.",
        sender=SENDER,
        thread=None,
        at=store.now_iso(),
        extra={"case": f"none {key}", "none_of": list(pending)},
    )
    return item["id"]


def spec_review_missing(repo, pr, sha):
    """Why a PR linked to approved cases is not review-clean at sha: no clean spec review of that exact commit
    judged every linked version after its cases last changed. None when the PR is not linked or its cases are
    empty. Fails closed: an empty sha never matches. Local reads only."""
    specs = [r for r in store.read_lines("reviews.jsonl") if sha
             if isinstance(r, dict) and r.get("lens") == "spec" and r.get("sha") == sha
             and str(r.get("repo") or "").lower() == repo.lower() and r.get("pr") == pr]
    latest = specs[-1] if specs else {}  # a newer spec review of the same head (after a link) replaces a "none"
    none_ok = False
    if latest.get("none_ask"):  # the reviewer said "none" at this head: only the owner's yes makes that count
        ask = latest["none_ask"]
        choice = _owner_choice(ask)
        if choice == "b":
            return (f"{repo}#{pr}: the owner says it builds a waiting prototype (inbox item {ask}): link it with "
                    f"`factory proto cases link <proto> {repo}#{pr}` and run the spec review again")
        if choice != "a":
            return f"{repo}#{pr}: its spec review says it builds no waiting prototype; the owner has not confirmed it yet (inbox item {ask})"
        if not _named_all(ask, _unlinked_protos(repo)):
            return (f"{repo}#{pr}: a prototype started waiting after the owner confirmed \"none\" (inbox item {ask}): "
                    f"it needs a new spec review of {(sha or 'its head')[:7]}")
        none_ok = True
    linked = [(p, v) for p, v in linked_versions(repo, pr) if v.get("cases")]
    if not linked:
        pending = [] if none_ok else _unlinked_protos(repo)
        if pending:  # no spec review of this head said which prototype it builds: the cases may be skipped
            return (f"{repo}#{pr} is unlinked in a repo where prototype(s) {', '.join(pending)} wait for their PR: it "
                    f"needs a spec review of {(sha or 'its head')[:7]} that links it or says \"none\" (the owner confirms)")
        return None
    keys = {version_key(p["id"], v["v"]) for p, v in linked}
    for p, v in linked:  # a question filed after the review: no review judged the case as it will stand
        for c in v.get("cases") or []:
            if isinstance(c, dict) and (c.get("wrong") or c.get("wrong_done")):
                return f"{repo}#{pr}: case {c.get('id')} of {p['id']} has an open wrong question: settle it first"
    since = max([str(v.get("cases_approved") or "") for _, v in linked]
                + [str(c.get(k) or "") for _, v in linked for c in v.get("cases") or [] if isinstance(c, dict)
                   for k in ("text_at", "test_at")])
    if ((latest.get("review") or {}).get("verdict") == "clean"  # the newest spec review: a later not-clean one wins
            and keys <= set(latest.get("cases_for") or []) and str(latest.get("at") or "") >= since):
        return None
    names = ", ".join(sorted(keys))
    return (f"{repo}#{pr} is linked to the acceptance cases of {names}: it needs a clean spec review of "
            f"{(sha or 'its head')[:7]} that judged them as they stand now")


def check_review(repo, pr, validated_review, branch=None):
    """Enforce acceptance-case rules for lens='spec' reviews when a prototype version links this PR.
    Returns the versions it checked as ["<proto>@v<n>", ...] (empty when there is nothing to check)."""
    linked = linked_versions(repo, pr)
    if not linked:
        _refuse_unlinked_feature_pr(repo, pr, branch)
        _require_declared_prototype(repo, pr, validated_review)
        return []
    by_id = {}
    for proto, v in linked:
        for c in v.get("cases") or []:
            cid = c["id"]
            if cid in by_id:
                raise FactoryError(f"cases: duplicate case id {cid!r} across linked prototype versions")
            by_id[cid] = c
    if not by_id:
        return []  # the owner approved this prototype without cases

    if "cases" not in validated_review:
        names = ", ".join(f"{p['id']} v{v['v']}" for p, v in linked)
        raise FactoryError(f"cases: spec review for {repo}#{pr} requires 'cases' (linked to {names})")

    submitted = validated_review["cases"]
    seen = set()
    for rc in submitted:
        cid = rc["id"]
        if cid not in by_id:
            raise FactoryError(f"cases: unknown case id {cid!r}")
        seen.add(cid)

    missing = [cid for cid in by_id if cid not in seen]
    if missing:
        raise FactoryError(f"cases: missing case id(s): {', '.join(missing)}")

    if validated_review["verdict"] == "clean":
        for cid, c in by_id.items():
            if c.get("wrong") or c.get("wrong_done"):  # answered but not settled is still open
                raise FactoryError(f"verdict: cannot be 'clean' while case {cid} has an open wrong question")
        for rc in submitted:
            cid = rc["id"]
            if rc["result"] == "failed":
                raise FactoryError(f"verdict: cannot be 'clean' when case {cid} failed")
            if rc["result"] == "not-tested" and not by_id[cid].get("manual"):
                raise FactoryError(f"verdict: cannot be 'clean' when non-manual case {cid} is not-tested")
            if not by_id[cid].get("manual") and not by_id[cid].get("test"):
                raise FactoryError(f"verdict: cannot be 'clean' when non-manual case {cid} has no test "
                                   "(the builder attaches it with `factory proto cases test`)")
    return [version_key(p["id"], v["v"]) for p, v in linked]


def version_key(pid, v):
    return f"{pid}@v{v}"


def release_checklist_lines(repo, ship_nums):
    """Checklist lines for manual cases on prototypes linked to PRs in `ship_nums`."""
    if not repo or not ship_nums:
        return []
    lines = []
    try:
        for num in ship_nums:
            for proto, v in linked_versions(repo, num):
                for c in v.get("cases") or []:
                    if not c.get("manual"):
                        continue
                    chk = c.get("checked")
                    if isinstance(chk, dict) and chk.get("at"):
                        note = chk.get("note") or ""
                        done = f" (done: {note})" if note else " (done)"
                        lines.append(f"  - [x] {proto['id']} {c['id']} (#{num}): {c['text']}{done}")
                    else:
                        lines.append(f"  - [ ] {proto['id']} {c['id']} (#{num}): {c['text']}")
    except FactoryError as e:
        return [f"  - could not read prototypes: {e}"]
    return lines
