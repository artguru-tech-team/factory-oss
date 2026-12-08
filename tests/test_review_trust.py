import os
import re
import tempfile
import unittest

from factory import config, review_trust
from factory.store import FactoryError

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WORKFLOW_FILE = os.path.join(REPO_ROOT, ".github", "workflows", "review.yml")


def _strip_yaml_comment(line):
    in_single = False
    in_double = False
    for i, ch in enumerate(line):
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "#" and not in_single and not in_double and (i == 0 or line[i - 1].isspace()):
            return line[:i].rstrip()
    return line


def _parse_scalar(val):
    if val in ("true", "True"):
        return True
    if val in ("false", "False"):
        return False
    if val.startswith("[") and val.endswith("]"):
        inner = val[1:-1].strip()
        return [_parse_scalar(part.strip()) for part in inner.split(",") if part.strip()] if inner else []
    if len(val) >= 2 and ((val[0] == '"' and val[-1] == '"') or (val[0] == "'" and val[-1] == "'")):
        return val[1:-1]
    if re.fullmatch(r"[0-9]+", val):
        return int(val)
    return val


def _parse_simple_yaml(text):
    """Minimal indentation-aware YAML parser for GitHub Actions workflows (stdlib-only)."""
    raw_lines = text.splitlines()
    tokens = []
    i = 0
    while i < len(raw_lines):
        raw = raw_lines[i]
        stripped = _strip_yaml_comment(raw).strip()
        if not stripped:
            i += 1
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        tokens.append((indent, raw, stripped))
        i += 1

    def parse_block(idx, min_indent):
        if idx >= len(tokens):
            return None, idx
        if tokens[idx][2].startswith("- ") or tokens[idx][2] == "-":
            return parse_seq(idx, tokens[idx][0])
        return parse_map(idx, tokens[idx][0])

    def read_block_scalar(idx, parent_indent):
        # Collect raw lines from the original text matching or exceeding block indent
        block_lines = []
        base_indent = None
        while idx < len(tokens):
            t_indent, t_raw, _ = tokens[idx]
            if t_indent <= parent_indent:
                break
            if base_indent is None:
                base_indent = t_indent
            block_lines.append(t_raw[base_indent:])
            idx += 1
        return "\n".join(block_lines), idx

    def parse_map(idx, map_indent):
        out = {}
        while idx < len(tokens):
            indent, _, text = tokens[idx]
            if indent < map_indent or (indent == map_indent and (text.startswith("- ") or text == "-")):
                break
            if indent > map_indent:
                break
            key, _, rest = text.partition(":")
            key = key.strip()
            rest = rest.strip()
            idx += 1
            if rest in ("|", "|-", ">", ">-"):
                val, idx = read_block_scalar(idx, indent)
                out[key] = val
            elif rest == "":
                if idx < len(tokens) and (
                    tokens[idx][0] > indent
                    or (tokens[idx][0] == indent and (tokens[idx][2].startswith("- ") or tokens[idx][2] == "-"))
                ):
                    val, idx = parse_block(idx, indent)
                    out[key] = val
                else:
                    out[key] = None
            else:
                out[key] = _parse_scalar(rest)
        return out, idx

    def parse_seq(idx, seq_indent):
        items = []
        while idx < len(tokens):
            indent, _, text = tokens[idx]
            if indent != seq_indent or not (text.startswith("- ") or text == "-"):
                break
            after = text[2:].strip() if text.startswith("- ") else ""
            idx += 1
            if after == "":
                val, idx = parse_block(idx, seq_indent)
                items.append(val)
            elif ":" in after and not after.startswith(("'", '"', "${{")):
                k, _, v = after.partition(":")
                item = {}
                k = k.strip()
                v = v.strip()
                if v in ("|", "|-", ">", ">-"):
                    item[k], idx = read_block_scalar(idx, seq_indent)
                elif v == "":
                    if idx < len(tokens) and tokens[idx][0] > seq_indent + 1:
                        item[k], idx = parse_block(idx, seq_indent + 1)
                    else:
                        item[k] = None
                else:
                    item[k] = _parse_scalar(v)
                if idx < len(tokens) and tokens[idx][0] > seq_indent:
                    more, idx = parse_map(idx, tokens[idx][0])
                    item.update(more)
                items.append(item)
            else:
                items.append(_parse_scalar(after))
        return items, idx

    parsed, _ = parse_block(0, 0)
    return parsed


class ReviewTrustTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        os.environ["FACTORY_HOME"] = self.tmp.name
        self.addCleanup(os.environ.pop, "FACTORY_HOME", None)
        config.set_value("review.ci_creators", '{"acme/app": ["github-actions[bot]"]}', as_json=True)

    def _run_payload(
        self,
        event="pull_request_target",
        path=".github/workflows/review.yml",
        pr_number=42,
        head_sha="deadbeef1234",
        status="completed",
        conclusion="success",
    ):
        return {
            "status": status,
            "conclusion": conclusion,
            "event": event,
            "path": path,
            "pull_requests": [{"number": pr_number, "head": {"sha": head_sha}}],
        }

    def test_ci_review_ok_all_cases(self):
        ok_url = "https://github.com/acme/app/actions/runs/987654"

        def stub_ok(*args):
            self.assertEqual(args, ("api", "repos/acme/app/actions/runs/987654"))
            return self._run_payload()

        self.assertTrue(review_trust.ci_review_ok(
            "acme/app", 42, "deadbeef1234", "github-actions[bot]", ok_url, gh_json=stub_ok,
        ))
        # Path with @ref suffix is stripped and accepted
        self.assertTrue(review_trust.ci_review_ok(
            "acme/app", 42, "deadbeef1234", "github-actions[bot]", ok_url,
            gh_json=lambda *a: self._run_payload(path=".github/workflows/review.yml@refs/heads/main"),
        ))

        # The review run failed (not-clean verdict) or has not finished: a success status pointing at it is refused
        for st, concl in (("completed", "failure"), ("in_progress", None), ("completed", "cancelled")):
            self.assertFalse(review_trust.ci_review_ok(
                "acme/app", 42, "deadbeef1234", "github-actions[bot]", ok_url,
                gh_json=lambda *a, st=st, c=concl: self._run_payload(status=st, conclusion=c),
            ))

        # Wrong event
        self.assertFalse(review_trust.ci_review_ok(
            "acme/app", 42, "deadbeef1234", "github-actions[bot]", ok_url,
            gh_json=lambda *a: self._run_payload(event="pull_request"),
        ))

        # Wrong path
        for bad_path in (".github/workflows/other.yml", ".github/workflows/other.yml@refs/heads/main", "", None):
            self.assertFalse(review_trust.ci_review_ok(
                "acme/app", 42, "deadbeef1234", "github-actions[bot]", ok_url,
                gh_json=lambda *a, p=bad_path: self._run_payload(path=p),
            ))

        # PR number mismatch
        self.assertFalse(review_trust.ci_review_ok(
            "acme/app", 42, "deadbeef1234", "github-actions[bot]", ok_url,
            gh_json=lambda *a: self._run_payload(pr_number=99),
        ))

        # Head SHA mismatch
        self.assertFalse(review_trust.ci_review_ok(
            "acme/app", 42, "deadbeef1234", "github-actions[bot]", ok_url,
            gh_json=lambda *a: self._run_payload(head_sha="other-sha"),
        ))

        # target_url of another repo
        self.assertFalse(review_trust.ci_review_ok(
            "acme/app", 42, "deadbeef1234", "github-actions[bot]",
            "https://github.com/other/app/actions/runs/987654", gh_json=stub_ok,
        ))

        # Malformed target_urls
        bad_urls = [
            None,
            "",
            "http://github.com/acme/app/actions/runs/987654",
            "https://evil.com/acme/app/actions/runs/987654",
            "https://github.com/acme/app/actions/runs/987654/jobs/1",
            "https://github.com/acme/app/actions/runs/987654?x=1",
            "https://github.com/acme/app/actions/runs/987654#frag",
            "https://github.com/acme/app/actions/runs/987654/",
            "https://github.com/acme/app/actions/runs/0",
            "https://github.com/acme/app/actions/runs/abc",
            "https://github.com/acme/app/actions/runs/987654\n",
        ]
        for bad_url in bad_urls:
            self.assertFalse(review_trust.ci_review_ok(
                "acme/app", 42, "deadbeef1234", "github-actions[bot]", bad_url, gh_json=stub_ok,
            ), f"expected refusal for {bad_url!r}")

        # API error -> fail closed
        def stub_err(*_args):
            raise FactoryError("gh api failed: 500")

        self.assertFalse(review_trust.ci_review_ok(
            "acme/app", 42, "deadbeef1234", "github-actions[bot]", ok_url, gh_json=stub_err,
        ))
        self.assertFalse(review_trust.ci_review_ok(
            "acme/app", 42, "deadbeef1234", "github-actions[bot]", ok_url, gh_json=lambda *a: None,
        ))

        # Wrong creator
        for bad_creator in ("alice", None, ""):
            self.assertFalse(review_trust.ci_review_ok(
                "acme/app", 42, "deadbeef1234", bad_creator, ok_url, gh_json=stub_ok,
            ))

        # Unconfigured repo returns False from ci_review_ok directly
        self.assertFalse(review_trust.ci_review_ok(
            "acme/unconfigured", 42, "deadbeef1234", "github-actions[bot]",
            "https://github.com/acme/unconfigured/actions/runs/987654", gh_json=stub_ok,
        ))

    def test_workflow_yaml_triggers_and_isolation(self):
        with open(WORKFLOW_FILE, encoding="utf-8") as f:
            wf = _parse_simple_yaml(f.read())

        self.assertEqual(set(wf["on"].keys()), {"pull_request_target"})
        prt = wf["on"]["pull_request_target"]
        self.assertEqual(prt["branches"], ["main"])
        self.assertEqual(prt["types"], ["opened", "synchronize", "reopened", "ready_for_review"])

        steps = wf["jobs"]["review"]["steps"]
        checkouts = [s for s in steps if isinstance(s.get("uses"), str) and s["uses"].startswith("actions/checkout@")]
        self.assertEqual(len(checkouts), 2)
        for co in checkouts:
            self.assertIs(co["with"]["persist-credentials"], False)
        paths = {co["with"]["path"]: co["with"] for co in checkouts}
        self.assertEqual(set(paths.keys()), {"base", "pr"})
        self.assertEqual(paths["pr"]["fetch-depth"], 0)

        claude_steps = [
            s for s in steps
            if isinstance(s.get("uses"), str) and s["uses"].startswith("anthropics/claude-code-action@")
        ]
        self.assertEqual(len(claude_steps), 2)
        for cs in claude_steps:
            # The job token, never a personal one; strict mode so the tool list is a hard limit.
            self.assertEqual(cs["with"]["github_token"], "${{ secrets.GITHUB_TOKEN }}")
            args = cs["with"]["claude_args"]
            self.assertIn("--permission-mode default", args)
            # The CLI matches only Edit(path) rules for file writes; a Write(path) rule would grant nothing.
            self.assertIn("Edit(/${{ env.REVIEW_JSON }})", args)
            allowed = re.search(r'--allowedTools "([^"]*)"', args).group(1).split(",")
            self.assertEqual(allowed, ["Read", "Grep", "Glob", "Edit(/${{ env.REVIEW_JSON }})"])
            # No shell (git diff/log accept --output, and a written .git/config runs programs). Denied outright:
            # the CLI runs read-only shell commands (ls) unasked even in default mode.
            # The action writes the job token into the root .git/config as origin.
            self.assertIn('--disallowedTools "Bash,WebFetch,WebSearch,Read(//proc/**),Read(/${{ github.workspace }}/.git/**)"', args)

        run_scripts = [s["run"] for s in steps if "run" in s]
        self.assertGreater(len(run_scripts), 0)
        # The action runs git in the workspace root; without a repo there it fails before the session starts.
        root = [s["run"] for s in steps if s.get("name") == "Empty git repo at the workspace root"]
        self.assertEqual(len(root), 1)
        self.assertIn("git init -q .", root[0])
        self.assertIn("--allow-empty", root[0])
        # Without origin the action's fetch of the base branch throws: the original failure again.
        self.assertIn("git remote add origin", root[0])
        self.assertLess(steps.index(next(s for s in steps if s.get("name") == "Empty git repo at the workspace root")),
                        steps.index(claude_steps[0]))
        for script in run_scripts:
            self.assertNotIn("cd pr", script)
            self.assertNotIn("pip install", script)
            self.assertNotIn("npm", script)
            self.assertNotIn("python3 pr/", script)
            self.assertNotRegex(script, r"pr/[A-Za-z0-9_./-]+")
            self.assertNotIn("${{ github.event.", script)

    def test_reviewed_base_and_mismatch_reason(self):
        self.assertIsNone(review_trust.reviewed_base(None))
        self.assertIsNone(review_trust.reviewed_base("rebase: done"))
        self.assertEqual(review_trust.reviewed_base("base:feat/stack; clean: 0 nits"), "feat/stack")
        self.assertEqual(review_trust.reviewed_base("clean (base=main)"), "main")
        # git allows ; , | in a ref: only the writer's trailing separator is dropped
        self.assertEqual(review_trust.reviewed_base("base:feat;part2; clean: 0 nits"), "feat;part2")
        self.assertIsNotNone(review_trust.base_mismatch_reason("base:feat;part2; clean", "feat"))
        self.assertIsNone(review_trust.base_mismatch_reason("base:feat;part2; clean", "feat;part2"))
        self.assertIsNone(review_trust.base_mismatch_reason("base:main; clean: 0 nits", "main"))
        self.assertIn(
            "re-run the review",
            review_trust.base_mismatch_reason("base:feat/stack; clean: 0 nits", "main"),
        )


if __name__ == "__main__":
    unittest.main()
