import importlib.util
import io
import json
import os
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
                          ("gh -Racme/app pr merge 5", [("acme/app", "5")]),
                          ("gh -R=acme/app pr merge 5", [("acme/app", "5")]),
                          ("gh pr merge 5 -Racme/app", [("acme/app", "5")]),
                          ("gh pr merge 5 -R=acme/app", [("acme/app", "5")]),
                          ("gh pr merge 5 --repo acme/app", [("acme/app", "5")]),
                          ("gh pr merge 5 -sR acme/app", [("acme/app", "5")]),
                          ("gh pr merge 5 -dRacme/app", [("acme/app", "5")]),
                          ("gh pr merge 5 -s -d", [(None, "5")]),
                          ("gh pr -R acme/app merge 5", [("acme/app", "5")]),
                          ("gh pr --repo=acme/app merge 5", [("acme/app", "5")]),
                          ("gh pr -R acme/app view 5", []),
                          ("gh pr merge 43 -R acme/app # -R acme/other",
                           [("acme/app", "43"), ("acme/other", "43")]),
                          ("gh -R acme/app pr merge 5 -R acme/app", [("acme/app", "5")]),
                          ("gh -R", [])]:
            self.assertEqual(list(merge_gate.targets(cmd)), want, cmd)

    def test_targets_read_the_command_like_the_shell(self):
        for cmd, want in [("gh pr -R acme/app \\\nmerge 5 --squash", [("acme/app", "5")]),
                          ("gh pr merge 5 \\\n  -R acme/other", [("acme/other", "5")]),
                          ('gh pr merge 5 --body "fix; done" -R acme/other', [("acme/other", "5")]),
                          ('gh pr merge 5 --body "a\nb" -R acme/other', [("acme/other", "5")]),
                          ("gh pr merge 5 -t a#b -R acme/other", [("acme/other", "5")]),
                          ("gh pr merge -F 7 12 -R acme/app", [("acme/app", "12")]),
                          ("gh pr merge -dF 7 12", [(None, "12")]),
                          ("gh pr merge --author-email 7 12", [(None, "12")]),
                          # a value flag the list misses: both numbers are checked
                          ("gh pr merge --future-flag 7 12", [(None, "7"), (None, "12")]),
                          ("gh pr merge 5 --squash 2>&1 -R acme/other", [("acme/other", "5")]),
                          ("gh pr merge 5 &>/dev/null -R acme/other", [("acme/other", "5")]),
                          ("gh pr merge 2>&1 12", [(None, "12")]),
                          ("gh pr merge 5 -b '' -R acme/other", [("acme/other", "5")]),
                          ('gh pr merge 5 -b "" -R acme/other', [("acme/other", "5")])]:
            self.assertEqual(list(merge_gate.targets(cmd)), want, cmd)

    def test_a_merge_next_to_other_commands_is_refused(self):
        # a scraper cannot follow how ; && | ( ) and substitutions regroup words: refuse, never guess
        for cmd in ("(gh pr merge 4)",
                    "gh pr view 3 && gh pr merge 3 --auto",
                    "gh pr view 3\ngh pr merge 4",
                    "echo `gh pr merge 5 -R acme/app`",
                    "echo $(gh pr merge 5 -R acme/app)",
                    "gh pr merge 5 &&\ngh pr merge 6 -R acme/other",
                    "gh pr merge 5\n\ngh pr merge 6 -R acme/other",
                    "(gh pr merge 5)&& gh pr view 1 -R acme/reviewed",
                    "gh pr merge 5 -b ';' -R acme/other",
                    "cd ../other && gh pr merge 5",
                    "gh api repos/acme/app/pulls/3/merge -X PUT | cat"):
            with self.assertRaises(merge_gate.Unparsed, msg=cmd):
                list(merge_gate.targets(cmd))

    def test_ordinary_commands_are_not_refused(self):
        # a fail-closed parser must not refuse commands that merge no PR
        for cmd in ("git merge origin/main # don't push",
                    "git commit -F - <<'EOF'\nDon't merge yet\nEOF",
                    "git log --merges 2>&1 | head -5",
                    "echo \"it's merged\" && git merge --ff-only x",
                    "gh pr view 5 --json mergeable"):
            self.assertEqual(list(merge_gate.targets(cmd)), [], cmd)

    def test_unbalanced_quote_in_a_merge_denies(self):
        with self.assertRaises(merge_gate.Unparsed):
            list(merge_gate.targets('gh pr merge 5 --body "open'))

    def test_targets_keeps_a_branch_name(self):
        for cmd, want in [("gh pr merge fix/login", [(None, "fix/login")]),
                          ("gh pr merge --squash fix/login -R acme/app", [("acme/app", "fix/login")]),
                          ("gh pr merge \\\n  -R acme/app \\\n  fix/login -d", [("acme/app", "fix/login")]),
                          ("gh pr merge someone:fix/login", [(None, "someone:fix/login")]),
                          ("gh pr merge -- fix-12", [(None, "fix-12")]),
                          ("gh pr merge release 12", [(None, "release"), (None, "12")]),
                          ('gh pr merge "$PR"', [(None, "$PR")]),
                          ("gh pr merge -bat fix/login", [(None, "fix/login")]),
                          ("gh pr merge -bat 43", [(None, "43")]),
                          ("gh pr merge -t 'Fix login' 5 2>&1", [(None, "5")]),
                          ("gh pr merge -t '>' 43", [(None, "43")]),
                          ("gh pr merge -b -t 43", [(None, "43")]),
                          ("gh pr merge -b https://github.com/acme/other/pull/7", [(None, None)]),
                          ("gh pr merge 43 --body '-Rother/repo'", [(None, "43")]),
                          ("gh pr merge 5 # note", [(None, "5")]),
                          # none of these words names a PR
                          ("gh pr merge", [(None, None)]),
                          ("gh pr merge -st 'Fix login' -b 12", [(None, None)]),
                          ("gh pr merge -F notes.md --match-head-commit abc123 -A a@example.com", [(None, None)]),
                          ("gh pr merge --body=done --squash 2>&1", [(None, None)]),
                          ("gh pr merge -sR acme/app", [("acme/app", None)]),
                          ("gh pr merge 5 -tRacme/other", [(None, "5")]),  # a title, not a repo
                          ("gh pr merge --squash > merge.log 2>/dev/null", [(None, None)]),
                          ("gh pr merge --squash &>merge.log", [(None, None)]),
                          ("gh pr merge --squash &>> merge.log", [(None, None)]),
                          ("gh pr merge --squash >&merge.log", [(None, None)]),
                          ("gh pr merge --squash> merge.log", [(None, None)]),
                          # >| is one redirection: the word after it is the file, not the PR
                          ("gh pr merge >|43", [(None, None)]),
                          ("gh pr merge -R acme/app >| 43", [("acme/app", None)]),
                          ("gh pr merge --squash 2>|43 -R acme/app", [("acme/app", None)]),
                          ("gh pr merge fix-43>|44", [(None, "fix-43")]),
                          ("gh pr merge fix-43>&2", [(None, "fix-43")]),
                          ("gh pr merge 2>& 1 43 2>&-", [(None, "43")]),
                          ("gh pr merge 43 &>-t -R acme/app", [("acme/app", "43")]),
                          ("gh pr merge --squash {log_fd}>merge.log", [(None, None)]),
                          ("gh pr merge --squash -t {fds[0]}>merge.log Release", [(None, None)]),
                          ("gh pr merge 43&>merge.log", [(None, "43")]),
                          ("# save the output >\\\ngh pr merge --squash 43", [(None, "43")]),
                          (">merge.log gh pr merge 43", [(None, "43")]),
                          ("gh pr merge -t >merge.log 'Release notes'", [(None, None)]),
                          ("gh pr merge -t >'-R' acme/other 43", [(None, "43")]),
                          ("gh pr merge -F - <<<https://github.com/acme/app/pull/43", [(None, None)]),
                          ("gh pr merge 43 -t 'a > b 2>&1' -b \"it's &>x\"", [(None, "43")])]:
            with self.subTest(cmd=cmd):
                self.assertEqual(list(merge_gate.targets(cmd)), want)

    def test_a_quoted_operator_as_redirected_text_hides_no_merge(self):
        self.assertEqual(list(merge_gate.targets("<<<';' gh pr merge 43")), [(None, "43")])
        self.assertEqual(list(merge_gate.targets("<<<';' gh api --method PUT repos/acme/app/pulls/43/merge")),
                         [("acme/app", "43")])
        for cmd in ("gh pr merge 43 > >(tee merge.log)", "gh pr merge 43 >(tee merge.log)"):
            with self.subTest(cmd=cmd), self.assertRaises(merge_gate.Unparsed):
                list(merge_gate.targets(cmd))

    def test_an_operator_in_place_of_a_redirected_file_is_refused(self):
        for cmd in ("gh pr merge > | 43", "gh pr merge >>|43", "gh pr merge &>|43", "gh pr merge >||43",
                    "gh pr merge >|;43", "gh pr merge < & 43", "gh pr merge 2>\n43", "gh pr merge >\r; 43",
                    "gh pr merge >(tee log)", "gh pr merge > >(tee log) 43"):
            with self.subTest(cmd=cmd), self.assertRaises(merge_gate.Unparsed):
                list(merge_gate.targets(cmd))
        self.assertEqual(list(merge_gate.targets("echo done > ; ls")), [])

    def test_targets_finds_gh_exe(self):
        for gh in ("gh.exe", "GH.EXE", "'/c/Program Files/GitHub CLI/gh.exe'"):
            with self.subTest(gh=gh):
                self.assertEqual(list(merge_gate.targets(f"{gh} pr merge 5 -R acme/app")), [("acme/app", "5")])
        with self.assertRaises(merge_gate.Unparsed):
            list(merge_gate.targets("GH.EXE pr merge 5 -t 'open"))

    def test_a_branch_name_is_looked_up_not_the_current_branch(self):
        pr_view = mock.Mock(returncode=1, stdout="", stderr="no pull requests found")
        with mock.patch.dict(os.environ, {"FACTORY_REVIEW_TRUSTED": "alice"}, clear=False), \
             mock.patch.object(merge_gate.subprocess, "run", side_effect=[pr_view]) as m_run:
            out = self._run_main({"tool_name": "Bash", "tool_input": {"command": "gh pr merge fix/login --squash"}})
        self.assertEqual(json.loads(out)["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertEqual(m_run.call_args.args[0][:4], ["gh", "pr", "view", "fix/login"])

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
