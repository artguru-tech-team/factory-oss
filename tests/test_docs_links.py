import glob
import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class DocLinks(unittest.TestCase):
    def test_every_relative_link_in_the_docs_resolves(self):
        broken = []
        for path in [os.path.join(ROOT, "README.md"), os.path.join(ROOT, "CONTRIBUTING.md")] + glob.glob(os.path.join(ROOT, "docs", "*.md")):
            text = open(path, encoding="utf-8").read()
            for target in re.findall(r"\]\(([^)\s]+)\)|(?:src|srcset|href)=\"([^\"]+)\"", text):
                target = next(t for t in target if t).split("#")[0]
                if not target or re.match(r"[a-z]+:", target) or target.startswith("../../"):  # URLs, anchors, GitHub routes
                    continue
                if not os.path.exists(os.path.join(os.path.dirname(path), target)):
                    broken.append(f"{os.path.relpath(path, ROOT)}: {target}")
        self.assertEqual(broken, [])
