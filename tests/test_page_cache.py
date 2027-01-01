import gzip
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from factory import serve, store
from tests.test_page_gzip import PAGE, request_factory  # reuse the gated HTTP fixture


@pytest.mark.parametrize("path", ["/", "/office"])
def test_one_compression_per_file_version(request_factory, monkeypatch, path):
    filename = "office.html" if path == "/office" else "factory.html"
    target = Path(store.path("site", filename))
    target.write_bytes(PAGE)
    compressed = []
    original = gzip.compress

    def compress(body, **options):
        compressed.append(body)
        return original(body, **options)

    monkeypatch.setattr(serve.gzip, "compress", compress)

    def verify(expected):
        with ThreadPoolExecutor(max_workers=4) as pool:
            replies = list(pool.map(lambda enc: request_factory(path, enc), ["gzip", None] * 4))
        for index, (status, headers, body) in enumerate(replies):
            zipped = index % 2 == 0
            assert status == 200
            assert headers.get("Content-Encoding") == ("gzip" if zipped else None)
            assert (gzip.decompress(body) if zipped else body) == expected
            assert headers["Content-Security-Policy"] == serve.csp(expected)
            assert headers["Cache-Control"] == "no-store, no-transform"
            assert headers["Vary"] == "Accept-Encoding"

    verify(PAGE)
    assert compressed == [PAGE]
    replacement = PAGE.replace(b"Factory", b"Changed")
    pending = target.with_suffix(".new")
    pending.write_bytes(replacement)
    pending.replace(target)
    verify(replacement)
    assert compressed == [PAGE, replacement]


def test_alternating_instances_keep_distinct_page_snapshots(request_factory, monkeypatch):
    reg = {"main": {"dir": ".", "primary": True}, "other": {"dir": "instances/other"}}
    monkeypatch.setattr(store, "instances", lambda: reg)
    monkeypatch.setattr(store, "REQUIRE_BOUND", False)
    other = PAGE.replace(b"Factory", b"Another factory")
    with store.bind(store.instance_dir("other", reg), "other"):
        store.write_text("site/factory.html", other.decode())

    compressed = []
    original = gzip.compress

    def compress(body, **options):
        compressed.append(body)
        return original(body, **options)

    monkeypatch.setattr(serve.gzip, "compress", compress)
    for path, expected in [("/", PAGE), ("/i/other/", other)] * 3:
        status, headers, body = request_factory(path, "gzip")
        assert (status, gzip.decompress(body)) == (200, expected)
        assert headers["Content-Security-Policy"] == serve.csp(expected)
    assert compressed == [PAGE, other]
