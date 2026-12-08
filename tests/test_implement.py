import contextlib
import io
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from factory import cli, implement  # noqa: E402
from factory.store import FactoryError  # noqa: E402

BODY = "## What\nAdd the acme widget.\n\n## Done when\n- `acme check` prints ok.\n"
# Dependencies that give 4 waves: [1, 2], [3, 4], [5, 6, 7], [8].
DEPS = [[], [], [1], [2], [3], [3, 4], [4], [5, 6, 7]]


def ticket(pos, deps=(), **overrides):
    t = {"position": pos, "title": f"Ticket {pos}", "body": BODY, "shape": "cli", "depends_on": list(deps)}
    t.update(overrides)
    return t


def decompose(deps=DEPS):
    return {"spec": "specs/acme.md", "tickets": [ticket(i + 1, d) for i, d in enumerate(deps)]}


def cli_run(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(list(argv))
    return code, out.getvalue(), err.getvalue()


class ImplementTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        os.environ["FACTORY_HOME"] = self.tmp.name
        self.addCleanup(os.environ.pop, "FACTORY_HOME", None)

    def write(self, name, text):
        path = os.path.join(self.tmp.name, name)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        return path

    def test_decompose_accepts_valid(self):
        data = decompose()
        self.assertEqual(implement.validate_decompose(data), data)
        code, out, err = cli_run("implement", "check", self.write("good.json", json.dumps(data)))
        self.assertEqual((code, out, err), (0, "ok: 8 tickets in 4 waves\n", ""))
        # 9 tickets pass with a warning
        code, out, _ = cli_run("implement", "check", self.write("nine.json", json.dumps(decompose(DEPS + [[8]]))))
        self.assertEqual(code, 0)
        self.assertEqual(out.splitlines(), ["ok: 9 tickets in 5 waves", "warning: decompose: 9 tickets, aim for 8 or fewer"])

    def test_decompose_rejects_13_tickets(self):
        data = decompose([[]] * 13)
        with self.assertRaisesRegex(FactoryError, r"^decompose: 13 tickets, the most is 12$"):
            implement.validate_decompose(data)
        code, out, err = cli_run("implement", "check", self.write("too-many.json", json.dumps(data)))
        self.assertEqual((code, out), (1, ""))
        self.assertEqual(err, "factory: error: decompose: 13 tickets, the most is 12\n")

    def test_decompose_rejects_forward_dependency(self):
        for deps in ([[], [3], []], [[], [2]]):  # forward, then self reference
            with self.assertRaisesRegex(FactoryError, r"tickets\[1\]\.depends_on\[0\]: must name an earlier position"):
                implement.validate_decompose(decompose(deps))

    def test_decompose_rejects_missing_done_when(self):
        for body in ("## What\nAdd it.\n", "## What\nAdd it.\n## Done when\n  \n", "## What\n## Done when\nok\n"):
            data = decompose([[]])
            data["tickets"][0]["body"] = body
            with self.assertRaisesRegex(FactoryError, r"tickets\[0\]\.body: needs a '## (Done when|What)' heading"):
                implement.validate_decompose(data)

    def test_decompose_edges(self):
        self.assertEqual(len(implement.validate_decompose(decompose([[]] * 12))["tickets"]), 12)  # 12 is allowed
        for deps, msg in (([[], [True]], r"depends_on\[0\]: must name an earlier position"),
                          ([[], [1, 1]], r"depends_on: lists a position twice"),
                          ([[1]], r"\(none, the first ticket has no earlier one\)")):
            with self.assertRaisesRegex(FactoryError, msg):
                implement.validate_decompose(decompose(deps))
        crlf = decompose([[]])
        crlf["tickets"][0]["body"] = "## What\r\nx\r\n## Done when\r\ny\r\n"
        implement.validate_decompose(crlf)
        fenced = decompose([[]])
        fenced["tickets"][0]["body"] = "## What\nx\n```\n## Done when\ny\n```\n"
        with self.assertRaisesRegex(FactoryError, r"needs a '## Done when' heading"):
            implement.validate_decompose(fenced)

    def test_decompose_rejects_duplicate_keys(self):
        path = self.write("dup.json", '{"spec": "a.md", "spec": "b.md", "tickets": []}')
        code, out, err = cli_run("implement", "check", path)
        self.assertEqual((code, out), (1, ""))
        self.assertIn("duplicate key 'spec'", err)

    def test_waves_groups_by_dependency(self):
        tickets = decompose()["tickets"]
        self.assertEqual(implement.waves(tickets), [[1, 2], [3, 4], [5, 6, 7], [8]])
        self.assertEqual(implement.waves([ticket(1), ticket(2), ticket(3)]), [[1, 2, 3]])
        self.assertEqual(implement.waves([]), [])
        # a ticket waits for its latest dependency, not its earliest: [1] is wave 1, [3] wave 2, so 4 is wave 3
        self.assertEqual(implement.waves([ticket(1), ticket(2), ticket(3, [2]), ticket(4, [1, 3])]), [[1, 2], [3], [4]])


if __name__ == "__main__":
    unittest.main()
