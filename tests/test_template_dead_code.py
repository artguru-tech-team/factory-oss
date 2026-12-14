"""A screen that is replaced leaves no code behind in template/: no view function nobody calls and no CSS class
nothing uses. The check is textual: a name counts as used when it appears anywhere else in the template, its scripts
or the Python that writes markup."""
import glob
import os
import re
import unittest

ROOT = os.path.join(os.path.dirname(__file__), "..")


def read(*parts):
    with open(os.path.join(ROOT, *parts), encoding="utf-8") as f:
        return f.read()


HTML = read("template", "factory.html")
SCRIPTS = "".join(read("template", "ui", os.path.basename(p)) for p in glob.glob(os.path.join(ROOT, "template", "ui", "*.js")))
PYTHON = "".join(read("factory", os.path.basename(p)) for p in glob.glob(os.path.join(ROOT, "factory", "*.py")))
STYLE = re.search(r"<style[^>]*>(.*?)</style>", HTML, re.S).group(1)


class DeadCodeTest(unittest.TestCase):
    def test_every_view_function_is_called_somewhere(self):
        source = HTML + SCRIPTS
        views = set(re.findall(r"\bfunction\s+(view[A-Za-z0-9_]*)\s*\(", source))
        self.assertGreater(len(views), 20)  # the pattern still finds them
        dead = sorted(v for v in views if len(re.findall(rf"\b{v}\b", source)) < 2)
        self.assertEqual(dead, [], "defined and never used: delete them")

    def test_every_css_class_is_used_somewhere(self):
        css = re.sub(r"/\*.*?\*/", "", STYLE, flags=re.S)
        classes = {c for block in re.finditer(r"([^{}]+)\{[^{}]*\}", css)
                   for c in re.findall(r"\.([A-Za-z_][\w-]*)", block.group(1))}
        self.assertGreater(len(classes), 500)
        used = (HTML.replace(STYLE, "") + SCRIPTS + PYTHON)

        def is_used(c):
            if c in used:
                return True
            head = c.rsplit("-", 1)[0] + "-" if "-" in c else None  # a class built as `mk-${kind}`
            return bool(head and re.search(re.escape(head) + r"(\$\{|[\"']\s*\+)", used))
        self.assertEqual(sorted(c for c in classes if not is_used(c)), [], "styled and never used: delete the rules")


if __name__ == "__main__":
    unittest.main()
