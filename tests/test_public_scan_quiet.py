"""The Scan step of public-scan.yml on contrib/** mirrors: pass or fail only, PR title and body read."""
import os
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def scan_script():
    """The `run: |` block of the Scan step (no YAML parser in CI): its lines, dedented."""
    with open(os.path.join(ROOT, ".github", "workflows", "public-scan.yml")) as f:
        lines = f.read().splitlines()
    start = lines.index("      - name: Scan")
    i = next(j for j in range(start, len(lines)) if lines[j].strip() == "run: |") + 1
    indent = len(lines[i]) - len(lines[i].lstrip())
    body = []
    for line in lines[i:]:
        if line.strip() and len(line) - len(line.lstrip()) < indent:
            break
        body.append(line[indent:])
    return "\n".join(body) + "\n"


class QuietScan(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir, self.bin = os.path.join(tmp.name, "repo"), os.path.join(tmp.name, "bin")
        os.makedirs(self.bin)
        self.script = os.path.join(tmp.name, "scan.sh")
        with open(self.script, "w") as f:
            f.write(scan_script())
        git = ["git", "-c", "user.name=t", "-c", "user.email=t@users.noreply.github.com"]
        subprocess.run(["git", "init", "-q", "-b", "main", self.dir], check=True)
        with open(os.path.join(self.dir, "a.txt"), "w") as f:
            f.write("hello\nline with initech\n")
        subprocess.run(git + ["-C", self.dir, "add", "a.txt"], check=True)
        subprocess.run(git + ["-C", self.dir, "commit", "-qm", "init"], check=True)
        subprocess.run(["git", "-C", self.dir, "update-ref", "refs/remotes/origin/main", "HEAD"], check=True)

    def run_scan(self, terms, title="a title", ref="refs/heads/contrib/pr-12"):
        with open(os.path.join(self.bin, "gh"), "w") as f:  # stub: the PR's title, an empty body
            f.write(f'#!/bin/sh\ncase "$*" in *.title*) echo "{title}";; *) echo "";; esac\n')
        os.chmod(os.path.join(self.bin, "gh"), 0o755)
        env = dict(os.environ, PATH=f"{self.bin}:{os.environ['PATH']}", QUIET="true", TERMS=terms,
                   BASE="origin/main", GITHUB_REF=ref, GITHUB_REPOSITORY="acme/app", TITLE="", BODY="")
        return subprocess.run(["bash", "--noprofile", "--norc", "-eo", "pipefail", self.script], cwd=self.dir,
                              env=env, capture_output=True, text=True)

    def test_a_hit_prints_no_file_line_or_count(self):
        r = self.run_scan("initech")
        self.assertEqual(r.returncode, 1)
        self.assertNotIn("a.txt", r.stdout + r.stderr)
        self.assertNotIn("initech", r.stdout + r.stderr)
        self.assertTrue(r.stdout.startswith("failed:"), r.stdout)

    def test_clean_prints_clean(self):
        r = self.run_scan("zzz-none")
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "clean"))

    def test_the_pr_title_is_scanned(self):
        self.assertEqual(self.run_scan("hooli", title="adds hooli support").returncode, 1)
        self.assertEqual(self.run_scan("hooli", title="adds support").returncode, 0)

    def test_a_branch_that_is_not_contrib_pr_n_fails(self):
        for ref in ("refs/heads/contrib/evil", "refs/heads/contrib/pr-5/x", "refs/heads/contrib/pr-"):
            with self.subTest(ref=ref):
                self.assertEqual(self.run_scan("zzz-none", ref=ref).returncode, 1)


class MirrorWorkflows(unittest.TestCase):
    def test_only_the_scan_gets_a_secret_on_mirror_branches(self):
        """A contrib/** push runs an outsider's tree: any other workflow there must hold no secret."""
        folder = os.path.join(ROOT, ".github", "workflows")
        on_mirrors = []
        for name in sorted(os.listdir(folder)):
            with open(os.path.join(folder, name)) as f:
                text = f.read()
            if "contrib/**" in text:
                on_mirrors.append(name)
                if name != "public-scan.yml":
                    self.assertNotIn("secrets.", text, name)
        self.assertIn("public-scan.yml", on_mirrors)
        self.assertIn("tests.yml", on_mirrors)


if __name__ == "__main__":
    unittest.main()
