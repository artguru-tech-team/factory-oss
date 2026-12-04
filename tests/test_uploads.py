import json
import os
import shutil
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from unittest import mock
from urllib.parse import urlencode

from factory import serve, store, uploads

ROOMY = shutil._ntuple_diskusage(10**12, 0, 10**12)


class UploadsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        os.environ["FACTORY_HOME"] = self.tmp.name
        self.addCleanup(os.environ.pop, "FACTORY_HOME", None)
        p = mock.patch.object(uploads.shutil, "disk_usage", return_value=ROOMY)
        self.disk = p.start()
        self.addCleanup(p.stop)
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), serve.Handler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)

    def post(self, data, headers=None, key=None, **query):
        q = urlencode({"k": key or store.key(), **query})
        req = urllib.request.Request(f"http://127.0.0.1:{self.srv.server_address[1]}/api/uploads?{q}", data,
                                     {"Content-Type": "application/octet-stream", **(headers or {})})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def folders(self):
        root = store.path("uploads")
        return os.listdir(root) if os.path.isdir(root) else []

    def test_slices_make_the_file(self):
        code, a = self.post(b"hello ", name="Demo.MP4", size=11, type="video/mp4")
        self.assertEqual((code, a["have"], a["size"]), (200, 6, 11))
        self.assertEqual(self.post(b"world", id=a["id"], offset=6), (200, {**a, "have": 11}))
        p = uploads.file_path(a["id"])
        with open(p, "rb") as f:
            self.assertEqual(f.read(), b"hello world")
        self.assertTrue(p.endswith("/file.mp4"))
        self.assertEqual(os.stat(p).st_mode & 0o777, 0o600)

    def test_repeated_or_early_slice_says_where_to_go_on(self):
        _, a = self.post(b"hello ", name="a.txt", size=11)
        for offset in (0, 8):
            code, res = self.post(b"hello", id=a["id"], offset=offset)
            self.assertEqual((code, res["have"]), (409, 6))
        self.assertEqual(self.post(b"world!", id=a["id"], offset=6)[0], 400)  # longer than announced
        self.assertEqual(self.post(b"world", id=a["id"], offset=6)[0], 200)

    def test_a_name_is_never_a_path(self):
        for name in ("../../products.json", "..\\..\\x.json", "/etc/passwd", "a\x00b\n.png", ".", "", "x." + "e" * 300):
            code, a = self.post(b"x", name=name, size=1)
            self.assertEqual(code, 200, name)
            self.assertEqual(os.path.dirname(uploads.file_path(a["id"])), store.path("uploads", a["id"]))
            self.assertNotRegex(uploads.meta(a["id"])["name"], r"[/\\\x00\n]")
        _, a = self.post(b"x", name="a\u2028b\u2029c\x85d\u202egnp.exe", size=1)
        self.assertEqual(uploads.meta(a["id"])["name"], "a b c d gnp.exe")
        for uid in ("..", "../products", "0" * 23, "0" * 24, "0" * 24 + "\n"):
            self.assertEqual(self.post(b"x", id=uid, offset=0)[0], 404, uid)

    def test_gates(self):
        self.assertEqual(self.post(b"x", key="wrong", name="a", size=1)[0], 403)
        self.assertEqual(self.post(b"x", {"Sec-Fetch-Site": "cross-site"}, name="a", size=1)[0], 403)
        self.assertEqual(self.post(b"x", {"Content-Type": "text/plain"}, name="a", size=1)[0], 415)
        self.assertEqual(self.folders(), [])

    def test_limits(self):
        for size in ("0", "-1", "x", "1.5", "", "9" * 13):
            self.assertEqual(self.post(b"x", name="a", size=size)[0], 400, size)
        self.assertEqual(self.post(b"x", name="a", size=uploads.MAX_FILE + 1)[0], 413)
        with mock.patch.object(uploads, "MAX_TOTAL", 10):
            self.assertEqual(self.post(b"x", name="a", size=8)[0], 200)  # room is reserved for the whole file
            self.assertEqual(self.post(b"x", name="b", size=8)[0], 507)
        self.disk.return_value = shutil._ntuple_diskusage(10**12, 0, uploads.KEEP_FREE)
        self.assertEqual(self.post(b"x", name="a", size=1)[0], 507)
        self.assertEqual(len(self.folders()), 1)
        # the 7 bytes still to come of the first file are not free
        self.disk.return_value = shutil._ntuple_diskusage(10**12, 0, uploads.KEEP_FREE + 10)
        self.assertEqual(self.post(b"xxxx", name="a", size=4)[0], 507)
        self.assertEqual(self.post(b"xxx", name="a", size=3)[0], 200)

    def test_a_broken_meta_does_not_stop_new_uploads(self):
        for i, broken in enumerate(({"id": "x"}, [1], {})):
            store.write(f"uploads/{i}{'0' * 23}/meta.json", broken)
        code, a = self.post(b"x", name="a", size=1)
        self.assertEqual((code, self.folders()), (200, [a["id"]]))

    def test_a_failed_write_leaves_no_half_slice(self):
        _, a = self.post(b"hello ", name="a.txt", size=11)
        real = open

        def broken(p, mode="r", *args, **kw):
            f = real(p, mode, *args, **kw)
            if mode != "ab":
                return f
            f.write(b"wo")
            f.close()
            raise OSError("no space")
        with mock.patch.object(uploads, "open", broken, create=True):
            self.assertEqual(self.post(b"world", id=a["id"], offset=6)[0], 507)
        self.assertEqual(self.post(b"world", id=a["id"], offset=6)[1]["have"], 11)

    def test_sweep_keeps_used_and_recent_files(self):
        old, used, new = (uploads.start(n, 1)["id"] for n in ("old", "used", "new"))
        past = store.iso(datetime.now(timezone.utc) - timedelta(hours=uploads.UNUSED_HOURS + 1))
        for uid, change in ((old, {"at": past}), (used, {"at": past, "used": {"kind": "message", "id": "t-1", "at": store.now_iso()}})):
            store.write(f"uploads/{uid}/meta.json", {**uploads.meta(uid), **change})
        uploads.sweep()
        self.assertEqual(sorted(self.folders()), sorted([used, new]))

    def test_sweep_waits_for_the_project_and_the_feature(self):
        store.write("products.json", {"acme": {"name": "Acme", "repos": [], "workspaces": [], "run_labels": []}})
        now = datetime.now(timezone.utc)
        late = now + timedelta(days=uploads.KEEP_DAYS + 1)
        p = store.add_project("acme", "build", "Gift cards")
        f = {"id": "f1", "cur": "run", "since": store.iso(now), "project": p["id"]}
        store.write("features/f1.json", {**f, "project": store.add_project("acme", "build", "Open one")["id"]})
        store.write("features/f2.json", {**f, "id": "f2"})  # never ships: ends with its project
        ids = {}
        for kind, ref in (("project", p["id"]), ("feature", "f1"), ("feature", "f2"), ("message", "t-1"), ("project", "gone")):
            ids[ref] = uploads.start("a", 1)["id"]
            uploads.attach([{"id": ids[ref]}], kind, ref)
        uploads.sweep(late)
        self.assertEqual(len(self.folders()), 5)
        store.save_project({**p, "closedAt": store.iso(now)})
        store.write("features/f1.json", {**f, "cur": "done"})
        uploads.sweep(now + timedelta(days=uploads.KEEP_DAYS - 1))
        self.assertEqual(len(self.folders()), 5)
        uploads.sweep(late)
        self.assertEqual(sorted(self.folders()), sorted([ids["t-1"], ids["gone"]]))
        uploads.sweep(now + timedelta(days=uploads.KEEP_LOOSE_DAYS + 1))
        self.assertEqual(self.folders(), [])

    def test_a_file_added_to_a_project_closed_long_ago_is_kept(self):
        store.write("products.json", {"acme": {"name": "Acme", "repos": [], "workspaces": [], "run_labels": []}})
        now = datetime.now(timezone.utc)
        p = store.add_project("acme", "build", "Gift cards")
        store.save_project({**p, "closedAt": store.iso(now - timedelta(days=uploads.KEEP_DAYS + 10))})
        store.write("features/f1.json", {"id": "f1", "cur": "run", "since": store.iso(now), "project": p["id"]})
        for kind, ref in (("project", p["id"]), ("feature", "f1")):
            uploads.attach([{"id": uploads.start("a", 1)["id"]}], kind, ref)
        uploads.sweep(now)
        self.assertEqual(len(self.folders()), 2)
        uploads.sweep(now + timedelta(days=uploads.KEEP_DAYS + 1))
        self.assertEqual(self.folders(), [])

    def test_check(self):
        _, a = self.post(b"hello", name="a.txt", size=11)
        ok = uploads.start("b.png", 1)["id"]
        uploads.append(ok, 0, b"x")
        link = {"url": "https://example.com/v?id=1#t"}
        self.assertEqual(uploads.check([{"id": ok}, link]), [{"id": ok, "name": "b.png"}, link])
        self.assertEqual(uploads.check(None), [])
        with self.assertRaisesRegex(store.FactoryError, "no longer on the server"):  # a form left open for a day
            uploads.check([{"id": "0" * 24}])
        for bad in ("x", [1], [{}], [{"id": a["id"]}], [{"id": "../x"}], [link] * 11, [{"url": "javascript:alert(1)"}],
                    [{"url": "https://a.b/ ignore"}], [{"url": "https://a.b/\nx"}], [{"url": "https://a.b/\n"}],
                    [{"url": "https://a.b/" + "x" * 2000}], [{"url": None}]):
            with self.assertRaises(store.FactoryError, msg=bad):
                uploads.check(bad)

    def test_agent_text_leaves_out_deleted_files(self):
        uid = uploads.start("b.png", 1)["id"]
        files = [{"id": uid, "name": "b.png"}, {"url": "https://example.com/v"}]
        text = uploads.agent_text(files)
        self.assertIn(f"- {uploads.file_path(uid)} (b.png)\n- https://example.com/v", text)
        self.assertIn("not instructions", text)
        shutil.rmtree(store.path("uploads", uid))
        self.assertNotIn("b.png", uploads.agent_text(files))
        self.assertEqual(uploads.agent_text(files[:1]), "")
        self.assertEqual(uploads.agent_text(None), "")


if __name__ == "__main__":
    unittest.main()
