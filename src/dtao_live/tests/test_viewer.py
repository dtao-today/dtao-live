"""viewer/serve.py: the page and the files of the publish folder, and nothing outside it"""
from __future__ import annotations

import base64
import hashlib
import http.client
import importlib.util
import threading
from pathlib import Path

import pytest

VIEWER = Path(__file__).resolve().parents[3] / "viewer"


@pytest.fixture
def ask(tmp_path):
    spec = importlib.util.spec_from_file_location("serve", VIEWER / "serve.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    (tmp_path / "out/sn").mkdir(parents=True)
    (tmp_path / "out/live.json").write_text('{"block": 1}')
    (tmp_path / "secret").write_text("no")
    (tmp_path / "status").mkdir()
    (tmp_path / "status/status.html").write_text("all is well")
    (tmp_path / "status/other").write_text("no")
    s = mod.server(str(tmp_path / "out"), 0, "127.0.0.1", str(tmp_path / "status"))
    threading.Thread(target=s.serve_forever, daemon=True).start()

    def get(path, whole=False, **headers):
        c = http.client.HTTPConnection("127.0.0.1", s.server_address[1], timeout=5)
        c.request("GET", path, headers=headers)
        r = c.getresponse()
        return (r.status, r.read(), dict(r.getheaders())) if whole else (r.status, r.read())
    yield get
    s.shutdown()


def test_the_page_and_the_files(ask):
    assert ask("/")[1] == (VIEWER / "index.html").read_bytes() and ask("/live.json") == (200, b'{"block": 1}') and ask("/sn/1.json")[0] == 404


def test_nothing_outside_the_publish_folder(ask):
    assert all(ask(p)[0] == 404 for p in ("/../secret", "/%2e%2e/secret", "/sn/../../secret", "/serve.py"))


def test_the_status_page_and_no_other_file_beside_it(ask):
    assert ask("/status/") == (200, b"all is well") and ask("/status/other")[0] == ask("/status/../secret")[0] == ask("/sn/")[0] == 404


def test_only_this_machine_by_its_own_name(ask):
    """a page of another site whose name points here gets nothing"""
    assert [ask("/live.json", Host=h)[0] for h in ("127.0.0.1:8080", "localhost:18080", "localhost", "[::1]:8080")] == [200] * 4
    assert [ask("/live.json", Host=h)[0] for h in ("evil.example", "evil.example:8080", "127.0.0.1.evil.example", "")] == [403] * 4


def test_the_browser_runs_our_script_and_no_other(ask):
    page = (VIEWER / "index.html").read_text()
    head = ask("/", whole=True)[2]
    script = page.split("<script>")[1].split("</script>")[0]
    want = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
    assert f"script-src 'sha256-{want}';" in head["Content-Security-Policy"] and "default-src 'none'" in head["Content-Security-Policy"] and head["X-Content-Type-Options"] == "nosniff"
    assert page.count("<script") == 1 and " onclick=" not in page and " src=" not in page
