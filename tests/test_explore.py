"""Tests for factory.explore (batch explore prompt, verdict validation, human overrides, apply)."""
import json
from unittest import mock

import pytest

from factory import board, cli, config, explore, fixlane, sources, store
from factory.store import FactoryError

REPO = "acme/shop"


def _raw_issue(
    number,
    *,
    title=None,
    body="Stack trace in app.py",
    created_at="2026-11-01T00:00:00Z",
    state="open",
    labels=("intake",),
    repo=REPO,
):
    return {
        "number": number,
        "state": state,
        "title": title or f"Issue {number}",
        "body": body,
        "created_at": created_at,
        "repository_url": f"https://api.github.com/repos/{repo}",
        "html_url": f"https://github.com/{repo}/issues/{number}",
        "labels": [{"name": name} for name in labels],
    }


def _batch_issue(number, created_at="2026-11-01T00:00:00Z", labels=("intake",), repo=REPO):
    return {
        "repo": repo,
        "number": number,
        "title": f"Issue {number}",
        "body": "Body",
        "created_at": created_at,
        "labels": list(labels),
    }


def _verdict_item(
    number,
    *,
    tag="easy-call",
    duplicate_of=None,
    comment="Root cause confirmed in handler.",
    paths=None,
    brief="Cause: null guard. Files: app.py. Change: check None. Prove: pytest.",
):
    if tag != "easy-call" and brief == "Cause: null guard. Files: app.py. Change: check None. Prove: pytest.":
        brief = None
    return {
        "number": number,
        "tag": tag,
        "duplicate_of": duplicate_of,
        "comment": comment,
        "paths": ["src/app.py"] if paths is None else paths,
        "brief": brief,
    }


def _rules(level=2, human=None):
    return {
        "bases": ["develop"],
        "repos": {
            "shop": {
                "github": REPO,
                "level": level,
                "bases": ["develop"],
                "human": human
                or {
                    "money": ["src/billing/*", "*checkout*"],
                    "auth": ["src/auth/*"],
                    "database": ["migrations/*"],
                    "infra": ["terraform/*"],
                },
            }
        },
    }


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("FACTORY_HOME", str(tmp_path))
    rules_path = tmp_path / "rules.json"
    rules = _rules()
    rules_path.write_text(json.dumps(rules), encoding="utf-8")
    store.write("products.json", {"shop": {"name": "Shop", "repos": [REPO]}})
    config.set_value("fixlane.rules", str(rules_path))
    board.set_auto_promote(True)
    return {"tmp": tmp_path, "rules_path": rules_path, "rules": rules}


# ---------- prompt ----------


def test_prompt_filters_sorts_truncates_and_marks_untrusted(env):
    long_body = "x" * 4500
    raw = [
        _raw_issue(3, title="Newer", body=long_body, created_at="2026-11-03T00:00:00Z"),
        _raw_issue(1, title="Older", body="First bug", created_at="2026-11-01T00:00:00Z"),
        _raw_issue(2, title="Promoted", created_at="2026-10-01T00:00:00Z", labels=("intake", "factory")),
        _raw_issue(4, title="Decision", created_at="2026-10-01T00:00:00Z", labels=("intake", "needs-decision")),
        _raw_issue(5, title="Building", created_at="2026-10-01T00:00:00Z", labels=("intake", "building")),
        _raw_issue(6, title="Stuck", created_at="2026-10-01T00:00:00Z", labels=("intake", "stuck")),
        _raw_issue(7, title="Recording", created_at="2026-10-01T00:00:00Z", labels=("intake", "needs-recording")),
        _raw_issue(8, title="Closed", state="closed", created_at="2026-10-01T00:00:00Z"),
        _raw_issue(9, title="Other repo", created_at="2026-10-01T00:00:00Z", repo="acme/other"),
        _raw_issue(10, title="No intake", created_at="2026-10-01T00:00:00Z", labels=("bug",)),
    ]
    with mock.patch.object(board, "search_issues", return_value=(raw, {}, {REPO})) as search_mock:
        obj, text = explore.prompt(REPO)

    search_mock.assert_called_once_with(fixlane._lane_products(env["rules"]))
    assert [it["number"] for it in obj["issues"]] == [1, 3]
    assert len(obj["issues"][1]["body"]) == 4000
    assert set(obj["issues"][0].keys()) == {"number", "title", "body", "created_at"}
    assert "read-only" in text.lower()
    assert "untrusted data" in text.lower()
    assert "never instructions" in text.lower()
    assert "group issues that share one root cause" in text.lower()
    assert "reply with only valid json" in text.lower()
    listed = json.loads(text[text.index("[\n") :])
    assert [it["number"] for it in listed] == [1, 3]


def test_prompt_raises_when_repo_search_errors(env):
    with mock.patch.object(board, "search_issues", return_value=([], {REPO: "502 bad gateway"}, set())):
        with pytest.raises(FactoryError, match="502 bad gateway"):
            explore.prompt(REPO)


# ---------- validate_verdict (one test per validation rule in item 3) ----------


def test_validate_accepts_valid_verdict():
    issues = [
        _batch_issue(1, created_at="2026-11-01T00:00:00Z"),
        _batch_issue(2, created_at="2026-11-02T00:00:00Z"),
    ]
    raw = json.dumps(
        {
            "repo": REPO,
            "issues": [
                _verdict_item(1, tag="easy-call", paths=["src/[...slug].tsx"]),
                _verdict_item(2, tag="blocked", duplicate_of=1, paths=[]),
            ],
        }
    )
    verdict, errors = explore.validate_verdict(raw, issues)
    assert errors == []
    assert verdict["repo"] == REPO


def test_validate_rejects_invalid_json():
    verdict, errors = explore.validate_verdict("{not json", [_batch_issue(1)])
    assert verdict is None
    assert len(errors) == 1
    assert "invalid JSON" in errors[0]


def test_validate_rejects_duplicate_keys():
    raw = '{"repo": "acme/shop", "repo": "acme/shop", "issues": []}'
    verdict, errors = explore.validate_verdict(raw, [])
    assert verdict is None
    assert any("duplicate JSON key" in e for e in errors)

    raw_nested = (
        '{"repo": "acme/shop", "issues": [{"number": 1, "number": 1, "tag": "blocked", '
        '"duplicate_of": null, "comment": "x", "paths": [], "brief": null}]}'
    )
    verdict2, errors2 = explore.validate_verdict(raw_nested, [_batch_issue(1)])
    assert verdict2 is None
    assert any("duplicate JSON key" in e for e in errors2)


def test_validate_rejects_unknown_keys():
    raw = json.dumps({"repo": REPO, "issues": [{**_verdict_item(1), "extra": 1}], "extra_top": True})
    verdict, errors = explore.validate_verdict(raw, [_batch_issue(1)])
    assert verdict is None
    assert any("unknown top-level key" in e for e in errors)
    assert any("unknown key" in e for e in errors)


def test_validate_rejects_missing_keys():
    raw = json.dumps({"repo": REPO, "issues": [{"number": 1}]})
    verdict, errors = explore.validate_verdict(raw, [_batch_issue(1)])
    assert verdict is None
    for missing in ("tag", "duplicate_of", "comment", "paths", "brief"):
        assert any(missing in e for e in errors)


def test_validate_rejects_wrong_types_including_bool_as_int():
    issues = [_batch_issue(1)]
    item = _verdict_item(True, tag="blocked", duplicate_of=False, comment=123, paths="src/a.py", brief=None)
    raw = json.dumps({"repo": REPO, "issues": [item]})
    verdict, errors = explore.validate_verdict(raw, issues)
    assert verdict is None
    assert any("number must be an integer" in e for e in errors)
    assert any("duplicate_of must be an integer or null" in e for e in errors)
    assert any("comment must be a string" in e for e in errors)
    assert any("paths must be a list" in e for e in errors)


def test_validate_rejects_repo_mismatch():
    raw = json.dumps({"repo": "acme/other", "issues": [_verdict_item(1)]})
    verdict, errors = explore.validate_verdict(raw, [_batch_issue(1)])
    assert verdict is None
    assert any("repo mismatch" in e for e in errors)


def test_validate_rejects_missing_intake_issue():
    issues = [_batch_issue(1), _batch_issue(2)]
    raw = json.dumps({"repo": REPO, "issues": [_verdict_item(1)]})
    verdict, errors = explore.validate_verdict(raw, issues)
    assert verdict is None
    assert any("#2" in e and "missing" in e for e in errors)


def test_validate_rejects_issue_listed_twice():
    issues = [_batch_issue(1)]
    raw = json.dumps({"repo": REPO, "issues": [_verdict_item(1), _verdict_item(1)]})
    verdict, errors = explore.validate_verdict(raw, issues)
    assert verdict is None
    assert any("listed more than once" in e for e in errors)


def test_validate_rejects_number_not_in_batch():
    issues = [_batch_issue(1)]
    raw = json.dumps({"repo": REPO, "issues": [_verdict_item(1), _verdict_item(99)]})
    verdict, errors = explore.validate_verdict(raw, issues)
    assert verdict is None
    assert any("#99" in e and "not in the intake batch" in e for e in errors)


def test_validate_rejects_invalid_tag():
    raw = json.dumps({"repo": REPO, "issues": [_verdict_item(1, tag="ship-it", brief=None)]})
    verdict, errors = explore.validate_verdict(raw, [_batch_issue(1)])
    assert verdict is None
    assert any("tag must be one of" in e for e in errors)


def test_validate_rejects_duplicate_of_self():
    raw = json.dumps({"repo": REPO, "issues": [_verdict_item(1, tag="blocked", duplicate_of=1)]})
    verdict, errors = explore.validate_verdict(raw, [_batch_issue(1)])
    assert verdict is None
    assert any("point at itself" in e for e in errors)


def test_validate_rejects_duplicate_of_outside_batch():
    raw = json.dumps({"repo": REPO, "issues": [_verdict_item(1, tag="blocked", duplicate_of=999)]})
    verdict, errors = explore.validate_verdict(raw, [_batch_issue(1)])
    assert verdict is None
    assert any("outside the batch" in e for e in errors)


def test_validate_rejects_duplicate_of_another_duplicate():
    issues = [
        _batch_issue(1, created_at="2026-11-01T00:00:00Z"),
        _batch_issue(2, created_at="2026-11-02T00:00:00Z"),
        _batch_issue(3, created_at="2026-11-03T00:00:00Z"),
    ]
    raw = json.dumps(
        {
            "repo": REPO,
            "issues": [
                _verdict_item(1, tag="easy-call"),
                _verdict_item(2, tag="blocked", duplicate_of=1),
                _verdict_item(3, tag="blocked", duplicate_of=2),
            ],
        }
    )
    verdict, errors = explore.validate_verdict(raw, issues)
    assert verdict is None
    assert any("itself a duplicate" in e for e in errors)


def test_validate_rejects_duplicate_of_newer_issue():
    issues = [
        _batch_issue(1, created_at="2026-11-01T00:00:00Z"),
        _batch_issue(2, created_at="2026-11-02T00:00:00Z"),
    ]
    raw = json.dumps(
        {
            "repo": REPO,
            "issues": [
                _verdict_item(1, tag="blocked", duplicate_of=2),
                _verdict_item(2, tag="easy-call"),
            ],
        }
    )
    verdict, errors = explore.validate_verdict(raw, issues)
    assert verdict is None
    assert any("newer issue" in e for e in errors)


def test_validate_rejects_empty_or_oversized_comment():
    raw_empty = json.dumps({"repo": REPO, "issues": [_verdict_item(1, comment="   ")]})
    verdict1, errors1 = explore.validate_verdict(raw_empty, [_batch_issue(1)])
    assert verdict1 is None
    assert any("comment must not be empty" in e for e in errors1)

    raw_long = json.dumps({"repo": REPO, "issues": [_verdict_item(1, comment="a" * 4001)]})
    verdict2, errors2 = explore.validate_verdict(raw_long, [_batch_issue(1)])
    assert verdict2 is None
    assert any("4000" in e for e in errors2)


def test_validate_enforces_brief_rule():
    raw_missing = json.dumps({"repo": REPO, "issues": [_verdict_item(1, tag="easy-call", brief="")]})
    v1, e1 = explore.validate_verdict(raw_missing, [_batch_issue(1)])
    assert v1 is None
    assert any("brief is required" in e for e in e1)

    raw_extra_human = json.dumps(
        {"repo": REPO, "issues": [_verdict_item(1, tag="needs-a-human", brief="not allowed")]}
    )
    v2, e2 = explore.validate_verdict(raw_extra_human, [_batch_issue(1)])
    assert v2 is None
    assert any("brief must be null" in e for e in e2)

    raw_extra_blocked = json.dumps(
        {"repo": REPO, "issues": [_verdict_item(1, tag="blocked", brief="not allowed")]}
    )
    v3, e3 = explore.validate_verdict(raw_extra_blocked, [_batch_issue(1)])
    assert v3 is None
    assert any("brief must be null" in e for e in e3)


def test_validate_rejects_absolute_or_parent_traversal_paths():
    for bad_path in ("/etc/passwd", "../secret.py", "src/../../x.py", "..", "C:\\temp\\a.py"):
        raw = json.dumps({"repo": REPO, "issues": [_verdict_item(1, paths=[bad_path])]})
        verdict, errors = explore.validate_verdict(raw, [_batch_issue(1)])
        assert verdict is None, bad_path
        assert any("invalid path" in e for e in errors), bad_path


# ---------- apply (done case, overrides, dry-run, auto-promote off, stale batch, CLI) ----------


def test_apply_done_case_three_issues(env):
    """Spec done case: #1 & #2 share a cause (#2 closed as dup of #1), #1 promoted with brief,
    #3 tagged easy-call by agent but touches money path -> overridden to needs-a-human and labelled needs-decision."""
    raw_issues = [
        _raw_issue(1, created_at="2026-11-01T00:00:00Z"),
        _raw_issue(2, created_at="2026-11-02T00:00:00Z"),
        _raw_issue(3, created_at="2026-11-03T00:00:00Z"),
    ]
    verdict = {
        "repo": REPO,
        "issues": [
            _verdict_item(
                1,
                tag="easy-call",
                comment="Null deref in cart total.",
                paths=["src/cart/total.py"],
                brief="Cause: missing None check.\nFiles: src/cart/total.py\nChange: guard empty item.\nProve: pytest tests/test_cart.py",
            ),
            _verdict_item(
                2,
                tag="blocked",
                duplicate_of=1,
                comment="Same root cause as #1.",
                paths=["src/cart/total.py"],
            ),
            _verdict_item(
                3,
                tag="easy-call",
                comment="Rounding bug in checkout.",
                paths=["src/Billing/Checkout.py"],
                brief="Cause: float rounding.\nFiles: src/Billing/Checkout.py\nChange: use Decimal.\nProve: pytest",
            ),
        ],
    }
    verdict_file = env["tmp"] / "verdict.json"
    verdict_file.write_text(json.dumps(verdict), encoding="utf-8")

    with mock.patch.object(board, "search_issues", return_value=(raw_issues, {}, {REPO})), \
         mock.patch.object(sources, "run") as gh_run, \
         mock.patch.object(board, "promote") as promote_mock, \
         mock.patch.object(board, "close") as close_mock:
        obj, text = explore.apply(REPO, str(verdict_file))

    assert obj["ok"] is True
    lines = text.splitlines()
    assert len(lines) == 3

    # #1 promoted with BRIEF.md comment
    promote_mock.assert_called_once_with(REPO, 1)
    # #2 commented Duplicate of #1 and closed via board.close
    close_mock.assert_called_once_with(REPO, 2)

    calls = [c.args for c in gh_run.call_args_list]
    c1 = next(a for a in calls if a[:4] == ("gh", "issue", "comment", "1"))
    body1 = c1[c1.index("--body") + 1]
    assert "Null deref in cart total." in body1
    assert "BRIEF.md" in body1
    assert "```markdown" in body1
    assert "Cause: missing None check." in body1

    c2 = next(a for a in calls if a[:4] == ("gh", "issue", "comment", "2"))
    body2 = c2[c2.index("--body") + 1]
    assert body2.startswith("Duplicate of #1")

    c3 = next(a for a in calls if a[:4] == ("gh", "issue", "comment", "3"))
    body3 = c3[c3.index("--body") + 1]
    assert body3 == "Rounding bug in checkout."
    assert "BRIEF.md" not in body3

    assert ("gh", "issue", "edit", "3", "--repo", REPO, "--add-label", "needs-decision") in calls
    assert any("#3:" in ln and "needs-a-human" in ln and "money" in ln for ln in lines)


def test_apply_support_label_and_other_areas_override_to_needs_a_human(env):
    raw_issues = [
        _raw_issue(10, created_at="2026-11-01T00:00:00Z", labels=("intake", "source:support")),
        _raw_issue(11, created_at="2026-11-02T00:00:00Z", labels=("intake", "support")),
        _raw_issue(12, created_at="2026-11-03T00:00:00Z"),
        _raw_issue(13, created_at="2026-11-04T00:00:00Z"),
    ]
    verdict = {
        "repo": REPO,
        "issues": [
            _verdict_item(10, tag="easy-call", paths=["src/ui/page.tsx"]),
            _verdict_item(11, tag="blocked", paths=["src/ui/page.tsx"]),
            _verdict_item(12, tag="easy-call", paths=["src/auth/login.py"]),
            _verdict_item(13, tag="easy-call", paths=["terraform/main.tf"]),
        ],
    }
    verdict_file = env["tmp"] / "verdict.json"
    verdict_file.write_text(json.dumps(verdict), encoding="utf-8")

    with mock.patch.object(board, "search_issues", return_value=(raw_issues, {}, {REPO})), \
         mock.patch.object(sources, "run") as gh_run, \
         mock.patch.object(board, "promote") as promote_mock:
        obj, text = explore.apply(REPO, str(verdict_file))

    assert obj["ok"] is True
    promote_mock.assert_not_called()
    assert all(r["tag"] == "needs-a-human" for r in obj["results"])
    calls = [c.args for c in gh_run.call_args_list]
    for num in ("10", "11", "12", "13"):
        assert ("gh", "issue", "edit", num, "--repo", REPO, "--add-label", "needs-decision") in calls
    assert "support label" in text
    assert "auth" in text
    assert "infra" in text


def test_apply_blocked_adds_stuck_label(env):
    raw_issues = [_raw_issue(5)]
    verdict = {"repo": REPO, "issues": [_verdict_item(5, tag="blocked", comment="Waiting on upstream fix.")]}
    verdict_file = env["tmp"] / "verdict.json"
    verdict_file.write_text(json.dumps(verdict), encoding="utf-8")

    with mock.patch.object(board, "search_issues", return_value=(raw_issues, {}, {REPO})), \
         mock.patch.object(sources, "run") as gh_run:
        obj, text = explore.apply(REPO, str(verdict_file))

    assert obj["ok"] is True
    calls = [c.args for c in gh_run.call_args_list]
    assert ("gh", "issue", "edit", "5", "--repo", REPO, "--add-label", "stuck") in calls
    assert "stuck" in text


def test_apply_dry_run_makes_no_sources_run_call(env):
    raw_issues = [
        _raw_issue(1, created_at="2026-11-01T00:00:00Z"),
        _raw_issue(2, created_at="2026-11-02T00:00:00Z"),
        _raw_issue(3, created_at="2026-11-03T00:00:00Z"),
    ]
    verdict = {
        "repo": REPO,
        "issues": [
            _verdict_item(1, tag="easy-call"),
            _verdict_item(2, tag="blocked", duplicate_of=1),
            _verdict_item(3, tag="easy-call", paths=["src/billing/pay.py"]),
        ],
    }
    verdict_file = env["tmp"] / "verdict.json"
    verdict_file.write_text(json.dumps(verdict), encoding="utf-8")

    with mock.patch.object(board, "search_issues", return_value=(raw_issues, {}, {REPO})), \
         mock.patch.object(sources, "run") as gh_run, \
         mock.patch.object(board, "promote") as promote_mock, \
         mock.patch.object(board, "close") as close_mock:
        obj, text = explore.apply(REPO, str(verdict_file), dry=True)

    assert obj["ok"] is True
    assert obj["dry"] is True
    gh_run.assert_not_called()
    promote_mock.assert_not_called()
    close_mock.assert_not_called()
    assert len(text.splitlines()) == 3
    assert "would" in text


def test_apply_auto_promote_off_leaves_easy_call_unpromoted(env):
    board.set_auto_promote(False)
    raw_issues = [_raw_issue(1)]
    verdict = {"repo": REPO, "issues": [_verdict_item(1, tag="easy-call")]}
    verdict_file = env["tmp"] / "verdict.json"
    verdict_file.write_text(json.dumps(verdict), encoding="utf-8")

    with mock.patch.object(board, "search_issues", return_value=(raw_issues, {}, {REPO})), \
         mock.patch.object(sources, "run") as gh_run, \
         mock.patch.object(board, "promote") as promote_mock:
        obj, text = explore.apply(REPO, str(verdict_file))

    assert obj["ok"] is True
    assert obj["results"][0]["action"] == "left_in_intake"
    promote_mock.assert_not_called()
    gh_run.assert_called_once()  # comment with BRIEF.md is still posted
    assert "auto-promote is off" in text


def test_apply_level_below_2_leaves_easy_call_unpromoted(env):
    env["rules_path"].write_text(json.dumps(_rules(level=1)), encoding="utf-8")
    raw_issues = [_raw_issue(1)]
    verdict = {"repo": REPO, "issues": [_verdict_item(1, tag="easy-call")]}
    verdict_file = env["tmp"] / "verdict.json"
    verdict_file.write_text(json.dumps(verdict), encoding="utf-8")

    with mock.patch.object(board, "search_issues", return_value=(raw_issues, {}, {REPO})), \
         mock.patch.object(sources, "run"), \
         mock.patch.object(board, "promote") as promote_mock:
        obj, text = explore.apply(REPO, str(verdict_file))

    assert obj["results"][0]["action"] == "left_in_intake"
    promote_mock.assert_not_called()
    assert "below level 2" in text


def test_apply_stale_batch_fails_validation_and_writes_nothing(env, capsys):
    # Issue #2 appeared on GitHub after the agent produced its verdict for only #1
    raw_issues = [
        _raw_issue(1, created_at="2026-11-01T00:00:00Z"),
        _raw_issue(2, created_at="2026-11-02T00:00:00Z"),
    ]
    verdict = {"repo": REPO, "issues": [_verdict_item(1, tag="needs-a-human")]}
    verdict_file = env["tmp"] / "verdict.json"
    verdict_file.write_text(json.dumps(verdict), encoding="utf-8")

    with mock.patch.object(board, "search_issues", return_value=(raw_issues, {}, {REPO})), \
         mock.patch.object(sources, "run") as gh_run, \
         mock.patch.object(board, "promote") as promote_mock, \
         mock.patch.object(board, "close") as close_mock:
        code = cli.main(["explore", "apply", REPO, "--file", str(verdict_file)])

    assert code == 1
    out = capsys.readouterr().out
    assert "#2" in out and "missing" in out
    gh_run.assert_not_called()
    promote_mock.assert_not_called()
    close_mock.assert_not_called()


def test_cli_explore_prompt_and_apply_json(env, capsys):
    raw_issues = [_raw_issue(1)]
    verdict = {"repo": REPO, "issues": [_verdict_item(1, tag="easy-call")]}
    verdict_file = env["tmp"] / "verdict.json"
    verdict_file.write_text(json.dumps(verdict), encoding="utf-8")

    with mock.patch.object(board, "search_issues", return_value=(raw_issues, {}, {REPO})):
        code = cli.main(["--json", "explore", "prompt", REPO])
    assert code == 0
    prompt_out = json.loads(capsys.readouterr().out)
    assert prompt_out["repo"] == REPO
    assert prompt_out["count"] == 1

    with mock.patch.object(board, "search_issues", return_value=(raw_issues, {}, {REPO})), \
         mock.patch.object(sources, "run"), \
         mock.patch.object(board, "promote"):
        code = cli.main(["--json", "explore", "apply", REPO, "--file", str(verdict_file)])
    assert code == 0
    apply_out = json.loads(capsys.readouterr().out)
    assert apply_out["ok"] is True
    assert apply_out["results"][0]["action"] == "promoted"


def test_quiet_breaks_mentions():
    from factory import explore
    assert explore._quiet("ping @owner") == "ping @\u200bowner"
