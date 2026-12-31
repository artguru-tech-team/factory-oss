import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from factory import review_trust

HOOK_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "hooks",
    "merge_gate.py",
)


def load_merge_gate():
    spec = importlib.util.spec_from_file_location("merge_gate", HOOK_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


merge_gate = load_merge_gate()


class MergeGateTest(unittest.TestCase):
    def setUp(self):
        gate = mock.patch.object(merge_gate, "case_gate", return_value=None)  # tested on its own below
        self.case_gate = gate.start()
        self.addCleanup(gate.stop)

    def test_a_pr_linked_to_acceptance_cases_needs_their_spec_review(self):
        sha = "ab" * 20
        pr_view = mock.Mock(returncode=0, stdout=json.dumps({"headRefOid": sha, "url": "https://github.com/acme/app/pull/12"}), stderr="")
        st = mock.Mock(returncode=0, stdout=json.dumps([
            {"context": "factory/review", "state": "success", "creator": {"login": "alice"}}]), stderr="")
        self.case_gate.return_value = "acme/app#12 is linked to the acceptance cases of p@v1: it needs a clean spec review"
        with mock.patch.dict(os.environ, {"FACTORY_REVIEW_TRUSTED": "alice"}, clear=False), \
             mock.patch.object(merge_gate.subprocess, "run", side_effect=[pr_view, st]):
            out = self._run_main({"tool_name": "Bash", "tool_input": {"command": "gh pr merge 12 -R acme/app"}})
        hook_out = json.loads(out)["hookSpecificOutput"]
        self.assertEqual(hook_out["permissionDecision"], "deny")
        self.assertIn("acceptance cases", hook_out["permissionDecisionReason"])
        self.case_gate.assert_called_once_with("acme/app", "https://github.com/acme/app/pull/12", sha, None)

    def test_case_gate_reads_the_factory_cli_and_fails_closed(self):
        real = load_merge_gate().case_gate
        run = merge_gate.subprocess.run
        cases_ = [
            (mock.Mock(returncode=0, stdout="ok", stderr=""), None),
            (mock.Mock(returncode=3, stdout="blocked: needs a spec review\n", stderr=""), "needs a spec review"),
            (mock.Mock(returncode=2, stdout="", stderr="invalid choice: 'gate'"),  # an older CLI: blocks too
             "could not check the acceptance cases (invalid choice: 'gate')"),
            (mock.Mock(returncode=1, stdout="", stderr="boom"), "could not check the acceptance cases (boom)"),
            (FileNotFoundError(), None),  # no factory on this machine at all
        ]
        with mock.patch.dict(os.environ, {"FACTORY_HOME": "/tmp/fh"}), mock.patch("subprocess.run", side_effect=[FileNotFoundError()]):
            self.assertIn("no factory CLI", real("acme/app", "https://github.com/acme/app/pull/12", "ab" * 20))
        env = {k: v for k, v in os.environ.items() if k != "FACTORY_HOME"}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch("os.path.isdir", return_value=True), \
             mock.patch("subprocess.run", side_effect=[FileNotFoundError()]):  # the live host: ~/.factory, no env var
            self.assertIn("no factory CLI", real("acme/app", "https://github.com/acme/app/pull/12", "ab" * 20))
        for res, want in cases_:
            with self.subTest(res=res), mock.patch.dict(os.environ, env, clear=True), \
                 mock.patch("os.path.isdir", return_value=False), \
                 mock.patch("subprocess.run", side_effect=[res]) as m:
                self.assertEqual(real("acme/app", "https://github.com/acme/app/pull/12", "ab" * 20), want)
                self.assertEqual(m.call_args.args[0][:4], ["factory", "proto", "cases", "gate"])
        self.assertIs(merge_gate.subprocess.run, run)

    def _run_main(self, payload):
        stdin = io.StringIO(json.dumps(payload))
        stdout = io.StringIO()
        with mock.patch("sys.stdin", stdin), mock.patch("sys.stdout", stdout):
            with self.assertRaises(SystemExit) as ctx:
                merge_gate.main()
        self.assertEqual(ctx.exception.code, 0)
        return stdout.getvalue()

    def test_non_bash_tool_passes(self):
        with mock.patch.object(merge_gate.subprocess, "run") as m_run:
            out = self._run_main({"tool_name": "Read", "tool_input": {"file_path": "README.md"}})
        self.assertEqual(out, "")
        m_run.assert_not_called()

    def _t3(self, args, statuses_by=None, head="cd" * 20):
        view = mock.Mock(returncode=0, stdout=json.dumps({
            "headRefOid": head, "url": "https://github.com/acme/app/pull/12", "baseRefName": "main"}), stderr="")
        sts = [{"context": "factory/review", "state": "success", "creator": {"login": statuses_by}}] if statuses_by else []
        st = mock.Mock(returncode=0, stdout=json.dumps(sts), stderr="")
        with mock.patch.dict(os.environ, {"FACTORY_REVIEW_TRUSTED": "alice"}, clear=False), \
             mock.patch.object(merge_gate.subprocess, "run", side_effect=[view, st]) as m_run:
            out = self._run_main({"tool_name": "mcp__t3-code__pull_request_merge", "tool_input": args})
        return out, m_run

    def _reason(self, out):
        self.assertNotEqual(out, "", "the merge was allowed")
        hook_out = json.loads(out)["hookSpecificOutput"]
        self.assertEqual(hook_out["permissionDecision"], "deny")
        return hook_out["permissionDecisionReason"]

    def test_t3_merge_needs_the_review_status(self):
        args = {"repository": "acme/app", "number": 12, "expectedHeadSha": "cd" * 20, "method": "merge"}
        for login in ("mallory", None):
            with self.subTest(login=login):
                self.assertIn("no factory/review=success status", self._reason(self._t3(args, login)[0]))

    def test_t3_merge_of_the_reviewed_head_is_allowed(self):
        for sent in ("cd" * 20, "CD" * 20):
            with self.subTest(sent=sent):
                out, m_run = self._t3({"repository": "acme/app", "number": 12, "expectedHeadSha": sent}, "alice")
                self.assertEqual(out, "")
                self.assertEqual(m_run.call_count, 2)
                self.assertEqual(m_run.call_args_list[0].args[0][:6], ["gh", "pr", "view", "12", "-R", "acme/app"])

    def test_t3_merge_of_another_commit_than_the_checked_head_is_denied(self):
        for sent in ("ab" * 20, "cd" * 4, None):
            with self.subTest(sent=sent):
                out, m_run = self._t3({"repository": "acme/app", "number": 12, "expectedHeadSha": sent}, "alice")
                reason = self._reason(out)
                self.assertIn("expectedHeadSha is not the head", reason)
                self.assertIn("cd" * 20, reason)
                self.assertEqual(m_run.call_count, 1)

    def test_t3_merge_the_gate_cannot_check_is_denied(self):
        for args, want in (
            ({"repository": "acme/app", "number": 12, "stack": True}, "stack merge"),
            ({"repository": "acme/app", "number": 12, "auto": True}, "merge without `auto`"),
            ({"number": 12}, "does not say which PR"),
            ({"repository": "acme/app"}, "does not say which PR"),
            ({"repository": "app", "number": 12}, "does not say which PR"),
            ({"repository": "acme/app", "number": "12a"}, "does not say which PR"),
            ({}, "does not say which PR"),
        ):
            with self.subTest(args=args):
                out, m_run = self._t3(args, "alice")
                self.assertIn(want, self._reason(out))
                m_run.assert_not_called()

    def test_t3_failed_lookup_names_the_arguments_of_the_tool(self):
        bad = mock.Mock(returncode=1, stdout="", stderr="offline")
        with mock.patch.dict(os.environ, {"FACTORY_REVIEW_TRUSTED": "alice"}, clear=False), \
             mock.patch.object(merge_gate.subprocess, "run", return_value=bad):
            out = self._run_main({"tool_name": "mcp__t3-code__pull_request_merge",
                                  "tool_input": {"repository": "acme/app", "number": 12}})
        self.assertIn("Check `repository` and `number`", self._reason(out))

    def _powershell(self, command):
        with mock.patch.object(merge_gate.subprocess, "run") as m_run, \
             mock.patch.object(merge_gate.subprocess, "Popen") as m_popen:
            out = self._run_main({"tool_name": "PowerShell", "tool_input": {"command": command}})
        m_run.assert_not_called()
        m_popen.assert_not_called()
        return out

    def test_powershell_command_naming_gh_and_merge_is_denied(self):
        for cmd in ("gh pr merge 12 -R acme/app",
                    "GH PR Merge 12",
                    "gh.exe pr merge 12",
                    '& "C:\\Program Files\\GitHub CLI\\gh.exe" pr merge 12',
                    "& 'gh' pr merge 12",
                    "gh api -X PUT repos/a/b/pulls/12/merge",
                    "gh api -X POST repos/a/b/pulls/12/merge-async",
                    'gh api -X POST repos/a/b/pulls/12/me"rge"-async',
                    'gh api -X POST ("repos/a/b/pulls/" + $n + "/merge-async")',
                    "g'h' pr me'rge' 12",
                    "g`h pr mer`ge 12",
                    "$n = 12\ngh pr view $n\ngh pr `\n  merge $n",
                    "Write-Output merge; gh pr view 12"):
            with self.subTest(cmd=cmd):
                reason = self._reason(self._powershell(cmd))
                steps = ["not checked in PowerShell", "gh pr merge <number> -R <owner/repo>` in the Bash tool",
                         "T3 Code's merge tool", "ask the owner to merge on GitHub", "reword or split"]
                at = [reason.find(s) for s in steps]
                self.assertNotIn(-1, at, reason)
                self.assertEqual(at, sorted(at), reason)
                self.assertNotIn("script", reason)

    def test_powershell_command_without_both_words_passes(self):
        for cmd in ("gh pr view 12 --json mergeable",
                    "gh pr list --state merged",
                    "git merge gh-pages",
                    "git merge main",
                    "gh pr merge-notes",
                    "gh pr view 12",
                    "Get-Content high_merge.txt",
                    "gh run list --workflow auto-merge",
                    "gh pr view 12 --json automerge",
                    "gh api repos/acme/merge-async/pulls/5",
                    "gh pr view 5 -R acme/merge-async",
                    ""):
            with self.subTest(cmd=cmd):
                self.assertEqual(self._powershell(cmd), "")

    def test_merge_async_is_denied_without_a_lookup(self):
        for path in ("repos/acme/app/pulls/12/merge-async", "/repos/acme/app/pulls/12/me''rge-async",
                     '"repos/acme/app/pulls/$N/merge-async"', "https://api.github.com/repos/acme/app/pulls/12/merge-async?x=1"):
            with self.subTest(path=path), mock.patch.object(merge_gate.subprocess, "run") as m_run:
                out = self._run_main({"tool_name": "Bash", "tool_input": {"command": f"gh api -X POST {path}"}})
                self.assertIn("can also merge the PRs below", self._reason(out))
                m_run.assert_not_called()

    def test_a_command_that_only_mentions_merge_async_passes(self):
        for cmd in ("printf '%s' repos/acme/app/pulls/12/merge-async",
                    "gh api repos/acme/merge-async/pulls/5",
                    "gh api repos/acme/app/pulls/5 --jq '\"repos/acme/app/pulls/{number}/merge-async\"'",
                    "gh api repos/acme/app/pulls/5 --jq '.body + \"/merge-async\"'"):
            with self.subTest(cmd=cmd):
                self.assertEqual(self._run_main({"tool_name": "Bash", "tool_input": {"command": cmd}}), "")

    def test_hook_is_registered_for_both_shells_and_the_t3_merge_tool(self):
        with open(os.path.join(os.path.dirname(HOOK_PATH), "hooks.json"), encoding="utf-8") as f:
            entries = json.load(f)["hooks"]["PreToolUse"]
        matchers = [e["matcher"] for e in entries if "merge_gate.py" in e["hooks"][0]["command"]]
        self.assertEqual(matchers, ["Bash|PowerShell|mcp__t3-code__pull_request_merge"])

    def test_script_reads_utf8_input_whatever_the_platform_encoding(self):
        # the real __main__ with gh and factory faked: the lookup succeeds only if cwd arrives intact
        driver = """
import json, os, runpy, subprocess, sys
def run(argv, cwd=None, **kw):
    if argv[1] == "pr" and not os.path.isdir(cwd):
        return subprocess.CompletedProcess(argv, 1, "", "no such directory")
    out = {"headRefOid": "a" * 40, "url": "https://github.com/acme/app/pull/12"} if argv[1] == "pr" else [
        {"context": "factory/review", "state": "success", "creator": {"login": "alice"}}]
    return subprocess.CompletedProcess(argv, 0, json.dumps(out), "")
subprocess.run = run
runpy.run_path(sys.argv[1], run_name="__main__")
"""
        with tempfile.TemporaryDirectory() as tmp:
            cwd = os.path.join(tmp, "Zo\u00eb")
            os.mkdir(cwd)
            payload = {"tool_name": "Bash", "tool_input": {"command": "gh pr merge 12 -R acme/app"}, "cwd": cwd}
            env = {**os.environ, "PYTHONIOENCODING": "cp1252", "FACTORY_REVIEW_TRUSTED": "alice"}
            r = subprocess.run([sys.executable, "-c", driver, HOOK_PATH], env=env, capture_output=True,
                               input=json.dumps(payload, ensure_ascii=False).encode("utf-8"))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout, b"")

    def test_command_without_merge_passes(self):
        with mock.patch.object(merge_gate.subprocess, "run") as m_run:
            out = self._run_main({"tool_name": "Bash", "tool_input": {"command": "gh pr view 12 -R acme/app"}})
        self.assertEqual(out, "")
        m_run.assert_not_called()

    def test_targets_extracts_repo_and_pr(self):
        self.assertEqual(list(merge_gate.targets("gh pr merge 12 -R acme/app")), [("acme/app", "12")])
        self.assertEqual(
            list(merge_gate.targets("gh pr merge https://github.com/acme/app/pull/7")),
            [("acme/app", "7")],
        )
        self.assertEqual(
            list(merge_gate.targets("gh api repos/acme/app/pulls/3/merge")),
            [("acme/app", "3")],
        )

    def test_trusted_reads_env_first_then_config_then_gh_user(self):
        with mock.patch.dict(os.environ, {"FACTORY_REVIEW_TRUSTED": "alice, bob"}, clear=False):
            with mock.patch.object(merge_gate.subprocess, "run") as m_run:
                self.assertEqual(merge_gate.trusted_accounts(), {"alice", "bob"})
            m_run.assert_not_called()

        with mock.patch.dict(os.environ, {"FACTORY_REVIEW_TRUSTED": ""}, clear=False):
            cfg_res = mock.Mock(returncode=0, stdout="carol,dave\n", stderr="")
            with mock.patch.object(merge_gate.subprocess, "run", return_value=cfg_res) as m_run:
                self.assertEqual(merge_gate.trusted_accounts(), {"carol", "dave"})
            m_run.assert_called_once_with(
                ["factory", "config", "get", "review.trusted"],
                capture_output=True,
                text=True,
                timeout=10,
            )

        with mock.patch.dict(os.environ, {"FACTORY_REVIEW_TRUSTED": ""}, clear=False):
            responses = [
                mock.Mock(returncode=1, stdout="", stderr="not set"),
                mock.Mock(returncode=0, stdout="octocat\n", stderr=""),
            ]
            with mock.patch.object(merge_gate.subprocess, "run", side_effect=responses) as m_run:
                self.assertEqual(merge_gate.trusted_accounts(), {"octocat"})
            self.assertEqual(m_run.call_count, 2)

    def test_main_allows_trusted_success_and_denies_missing_or_untrusted(self):
        sha = "abcdef1234567890" * 2 + "abcdef12"
        pr_view = mock.Mock(
            returncode=0,
            stdout=json.dumps({"headRefOid": sha, "url": "https://github.com/acme/app/pull/12"}),
            stderr="",
        )
        ok_statuses = mock.Mock(
            returncode=0,
            stdout=json.dumps([
                {"context": "factory/review", "state": "success", "creator": {"login": "alice"}},
            ]),
            stderr="",
        )
        with mock.patch.dict(os.environ, {"FACTORY_REVIEW_TRUSTED": "alice"}, clear=False):
            with mock.patch.object(merge_gate.subprocess, "run", side_effect=[pr_view, ok_statuses]):
                out = self._run_main({
                    "tool_name": "Bash",
                    "tool_input": {"command": "gh pr merge 12 -R acme/app"},
                })
        self.assertEqual(out, "")

        bad_statuses = mock.Mock(
            returncode=0,
            stdout=json.dumps([
                {"context": "factory/review", "state": "success", "creator": {"login": "mallory"}},
            ]),
            stderr="",
        )
        with mock.patch.dict(os.environ, {"FACTORY_REVIEW_TRUSTED": "alice"}, clear=False):
            with mock.patch.object(merge_gate.subprocess, "run", side_effect=[pr_view, bad_statuses]):
                out = self._run_main({
                    "tool_name": "Bash",
                    "tool_input": {"command": "gh pr merge 12 -R acme/app"},
                })
        parsed = json.loads(out)
        hook_out = parsed["hookSpecificOutput"]
        self.assertEqual(hook_out["permissionDecision"], "deny")
        self.assertIn("skills/factory-policies/SKILL.md", hook_out["permissionDecisionReason"])

    def _decision(self, statuses, trusted="alice"):
        sha = "ab" * 20
        pr_view = mock.Mock(returncode=0, stdout=json.dumps({"headRefOid": sha, "url": "https://github.com/acme/app/pull/12"}), stderr="")
        st = mock.Mock(returncode=0, stdout=json.dumps(statuses), stderr="")
        with mock.patch.dict(os.environ, {"FACTORY_REVIEW_TRUSTED": trusted}, clear=False), \
             mock.patch.object(merge_gate.subprocess, "run", side_effect=[pr_view, st]):
            out = self._run_main({"tool_name": "Bash", "tool_input": {"command": "gh pr merge 12 -R acme/app"}})
        return json.loads(out)["hookSpecificOutput"]["permissionDecision"] if out else "allow"

    def test_status_cases(self):
        ok = {"context": "factory/review", "state": "success", "creator": {"login": "alice"}}
        self.assertEqual(self._decision([ok]), "allow")
        self.assertEqual(self._decision([]), "deny")  # no status at all
        self.assertEqual(self._decision([{"context": "ci", "state": "success", "creator": {"login": "alice"}}]), "deny")
        self.assertEqual(self._decision([{**ok, "state": "pending"}]), "deny")
        self.assertEqual(self._decision([{**ok, "state": "failure"}, ok]), "deny")  # the newest entry counts
        self.assertEqual(self._decision([ok, {**ok, "state": "failure"}]), "allow")

    def test_targets_gh_root_flags_and_wrappers(self):
        for cmd, want in [("gh -R acme/app pr merge 5", [("acme/app", "5")]),
                          ("gh --repo acme/app pr merge 5", [("acme/app", "5")]),
                          ("gh --repo=acme/app pr merge 5", [("acme/app", "5")]),
                          ("/usr/bin/gh pr merge 3", [(None, "3")]),
                          ("(gh pr merge 4)", [(None, "4")]),
                          ("gh pr view 3 && gh pr merge 3 --auto", [(None, "3")]),
                          ("gh -Racme/app pr merge 5", [("acme/app", "5")]),
                          ("gh -R=acme/app pr merge 5", [("acme/app", "5")]),
                          ("gh pr merge 5 -Racme/app", [("acme/app", "5")]),
                          ("gh pr merge 5 -R=acme/app", [("acme/app", "5")]),
                          ("gh pr merge 5 --repo acme/app", [("acme/app", "5")]),
                          ("gh pr merge 5 -sR acme/app", [("acme/app", "5")]),
                          ("gh pr merge 5 -dRacme/app", [("acme/app", "5")]),
                          ("gh pr merge 5 -s -d", [(None, "5")]),
                          ("gh -R", [])]:
            self.assertEqual(list(merge_gate.targets(cmd)), want, cmd)

    def test_repo_shift_without_explicit_repo_denies(self):
        for cmd in ("cd ../other && gh pr merge 5", "pushd ../other && gh pr merge 5",
                    "GH_REPO=acme/other gh pr merge 5"):
            with mock.patch.object(merge_gate.subprocess, "run") as m_run:
                out = self._run_main({"tool_name": "Bash", "tool_input": {"command": cmd}})
            self.assertEqual(json.loads(out)["hookSpecificOutput"]["permissionDecision"], "deny", cmd)
            m_run.assert_not_called()

    def test_missing_factory_home_dir_raises(self):
        with mock.patch.dict(os.environ, {"FACTORY_HOME": "/nonexistent/factory-home", "FACTORY_REVIEW_TRUSTED": "alice"}, clear=False):
            with self.assertRaises(RuntimeError):
                merge_gate.trusted_accounts()

    def test_trusted_config_json_list_and_failures(self):
        run = merge_gate.subprocess
        with mock.patch.dict(os.environ, {"FACTORY_REVIEW_TRUSTED": ""}, clear=False):
            with mock.patch.object(run, "run", return_value=mock.Mock(returncode=0, stdout='[\n  "bot"\n]\n', stderr="")):
                self.assertEqual(merge_gate.trusted_accounts(), {"bot"})
            # set but empty, or unreadable for another reason: never fall back to the gh user
            for res in (mock.Mock(returncode=0, stdout="[]\n", stderr=""),
                        mock.Mock(returncode=1, stdout="", stderr="this is a development checkout")):
                with mock.patch.object(run, "run", return_value=res) as m_run, self.assertRaises(RuntimeError):
                    merge_gate.trusted_accounts()
                self.assertEqual(m_run.call_count, 1)

    def test_unreadable_trust_config_denies_merge(self):
        res = mock.Mock(returncode=1, stdout="", stderr="this is a development checkout")
        with mock.patch.dict(os.environ, {"FACTORY_REVIEW_TRUSTED": ""}, clear=False), \
             mock.patch.object(merge_gate.subprocess, "run", return_value=res):
            out = self._run_main({"tool_name": "Bash", "tool_input": {"command": "gh pr merge 12 -R acme/app"}})
        self.assertEqual(json.loads(out)["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_script_fails_closed_on_error(self):
        import subprocess
        import sys
        r = subprocess.run([sys.executable, "-I", HOOK_PATH], input="not json", capture_output=True, text=True)
        self.assertEqual(r.returncode, 0)
        self.assertEqual(json.loads(r.stdout)["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_retargeted_base_denies_with_rerun_message(self):
        sha = "ab" * 20
        pr_view = mock.Mock(
            returncode=0,
            stdout=json.dumps({"headRefOid": sha, "url": "https://github.com/acme/app/pull/12", "baseRefName": "main"}),
            stderr="",
        )
        stale = mock.Mock(
            returncode=0,
            stdout=json.dumps([
                {"context": "factory/review", "state": "success", "creator": {"login": "alice"},
                 "description": "base:feat/stack; clean: 0 nits"},
            ]),
            stderr="",
        )
        with mock.patch.dict(os.environ, {"FACTORY_REVIEW_TRUSTED": "alice"}, clear=False), \
             mock.patch.object(merge_gate.subprocess, "run", side_effect=[pr_view, stale]):
            out = self._run_main({"tool_name": "Bash", "tool_input": {"command": "gh pr merge 12 -R acme/app"}})
        hook_out = json.loads(out)["hookSpecificOutput"]
        self.assertEqual(hook_out["permissionDecision"], "deny")
        self.assertIn("re-run the review", hook_out["permissionDecisionReason"].lower())

    def test_reviewed_base_matches_review_trust_and_skips_empty(self):
        hook = load_merge_gate()
        self.assertEqual(hook.BASE_RE.pattern, review_trust._BASE_DESC_RE.pattern)
        cases = [
            ("base:feat;part2; clean", "feat;part2"),
            ("base:main; x", "main"),
            ("clean (base=main)", "main"),
            ("rebase: done", None),
            ("base:; base:main", "main"),
            ("", None),
            (None, None),
        ]
        for desc, want in cases:
            with self.subTest(desc=desc):
                self.assertEqual(hook.reviewed_base(desc), want)
                self.assertEqual(review_trust.reviewed_base(desc), want)


if __name__ == "__main__":
    unittest.main()
