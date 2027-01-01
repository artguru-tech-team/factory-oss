import gzip
import http.client
import json
import threading
from http.server import ThreadingHTTPServer

import pytest

from factory import serve, store, uploads


PAGE = b"<script>document.title = 'Factory';</script>" + b"<p>Dashboard</p>" * 100


@pytest.fixture
def request_factory(tmp_path, monkeypatch):
    monkeypatch.setenv("FACTORY_HOME", str(tmp_path))
    monkeypatch.setattr(uploads, "KEEP_FREE", 0)
    store.write_text("site/factory.html", PAGE.decode())
    key = store.key()
    with ThreadingHTTPServer(("127.0.0.1", 0), serve.Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        def request(path, enc=None, *, body=None, headers=None):
            conn = http.client.HTTPConnection(*server.server_address, timeout=5)
            sep = "&" if "?" in path else "?"
            try:
                # HTTPConnection.request() would add Accept-Encoding: identity.
                conn.putrequest("POST" if body else "GET", f"{path}{sep}k={key}", skip_accept_encoding=True)
                if enc is not None:
                    conn.putheader("Accept-Encoding", enc)
                if body:
                    conn.putheader("Content-Length", str(len(body)))
                for name, value in (headers or {}).items():
                    conn.putheader(name, value)
                conn.endheaders(body)
                response = conn.getresponse()
                return response.status, response.headers, response.read()
            finally:
                conn.close()

        try:
            yield request
        finally:
            server.shutdown()
            thread.join()


@pytest.mark.parametrize("path", ["/", "/factory.html"])
@pytest.mark.parametrize("encoding", ["gzip", "br, GZIP;Q=0.5", "br, *;q=0.6"])
def test_page_encodings(request_factory, path, encoding):
    plain_code, plain, raw = request_factory(path)
    zipped_code, zipped, compressed = request_factory(path, encoding)
    assert zipped_code == plain_code == 200
    assert (zipped.get("Content-Encoding"), plain.get("Content-Encoding")) == ("gzip", None)
    assert gzip.decompress(compressed) == raw == PAGE
    for headers, body in [(plain, raw), (zipped, compressed)]:
        assert headers["Vary"] == "Accept-Encoding"
        assert int(headers["Content-Length"]) == len(body)
        assert headers["Cache-Control"] == "no-store, no-transform"
        assert headers["Content-Type"] == "text/html; charset=utf-8"
        assert headers["X-Content-Type-Options"] == "nosniff"
        assert headers["Referrer-Policy"] == "no-referrer"
        assert headers["Content-Security-Policy"] == serve.csp(PAGE)


@pytest.mark.parametrize("encoding", [None, "", "br", "gzip;q=0, *", "*;q=0", "gzip;q=bogus", "gzip;q=2"])
def test_page_without_gzip(request_factory, encoding):
    status, headers, body = request_factory("/", encoding)
    assert (status, headers.get("Content-Encoding"), body) == (200, None, PAGE)
    assert headers["Vary"] == "Accept-Encoding"


def test_api_and_upload_stay_plain(request_factory):
    status, headers, body = request_factory("/api/answers", "gzip")
    assert (status, headers.get("Content-Encoding"), json.loads(body)) == (200, None, {})
    status, headers, body = request_factory("/api/uploads?name=clip.mp4&size=4&type=video/mp4", "gzip",
                                            body=b"clip", headers={"Content-Type": "application/octet-stream"})
    assert (status, headers.get("Content-Encoding"), json.loads(body)["have"]) == (200, None, 4)
    path = "/api/uploads/" + json.loads(body)["id"]
    for extra, code, payload in [({}, 200, b"clip"), ({"Range": "bytes=1-2"}, 206, b"li")]:
        status, headers, body = request_factory(path, "gzip", headers=extra)
        assert (status, body, headers.get("Content-Encoding")) == (code, payload, None)
