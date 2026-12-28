"""A made-up key goes through every path that makes text out of an error: it must come out nowhere."""
from __future__ import annotations

import http.client
import json
import logging
import subprocess
import sys
import urllib.request
from pathlib import Path

import pytest

from dtao_live import alerts as AL
from dtao_live import publish, status_page
from dtao_live import redact as RD
from dtao_live.model import CheckValue, SubnetId, View
from dtao_live.nodes import Node, Nodes, connector
from dtao_live.reads import Link, ReadError
from dtao_live.settings import Settings, make_nodes, secret
from dtao_live.tests.pgtest import BOTH, connect
from dtao_live.tests.test_service import REG, World

KEY = "abcd1234-zzSECRETzz-5678"
URL = f"wss://user:pw{KEY}@node.example/ws/{KEY}?apikey={KEY}"
BLOB, BOT, DEAD = "vercel_blob_rw_StoreId123_zzSECRETzzBlobPart", "123456789:AAzzSECRETzz_abcdefghijklmnopqrstu", "https://dead.example/ping/zzSECRETzz-dead"
SECRETS = (URL, BLOB, BOT, DEAD)


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    monkeypatch.setattr(RD, "_known", set())


def ok(text):
    assert "SECRET" not in text, text
    return text


@pytest.mark.parametrize("registered", [True, False])
def test_every_form_of_a_secret_is_hidden(registered):
    forms = [URL, f"cannot reach {URL}: refused", f"Invalid URL '{URL}'", json.dumps({"why": URL}), f"https://api.telegram.org/bot{BOT}/sendMessage", f"token {BLOB} refused",
             f"Bearer {BLOB}", DEAD, f"GET /ws?apikey={KEY} HTTP/1.1", f"failed: {URL[:60]}"]
    if registered:
        for s in SECRETS:
            RD.remember(s)
        forms += [f"path /ws/{KEY} not found", f"bad key {KEY}", BOT.split(":")[1], BLOB.rsplit("_", 1)[1], "GET /ping/zzSECRETzz-dead", KEY.replace("-", "%2D") if "%2D" in KEY else KEY]
    for text in forms:
        assert "<hidden>" in ok(RD.clean(text)), text


def test_the_bare_host_is_hidden_too():
    RD.remember("ws://10.11.12.13:9944")
    RD.remember("wss://node.example.org/ws/abcdefgh12345678")
    RD.remember("ws://localhost:9944")
    for text in ("ConnectionRefusedError: [Errno 111] Connect call failed ('10.11.12.13', 9944)", "certificate is not valid for 'node.example.org'", "path abcdefgh12345678"):
        assert not {"10.11.12.13", "node.example.org", "abcdefgh12345678"} & set(RD.clean(text).replace("'", " ").replace("(", " ").replace(",", " ").split()), text
    assert RD.clean("listens on localhost") == "listens on localhost"


def test_what_follows_a_known_host_is_hidden_too():
    """the host was remembered with one key; another key behind it was nobody's: "wss://<hidden>/other-key" stayed readable"""
    RD.remember("wss://node.example/one-key-1234567890")
    for text in ("wss://node.example/other-key", "https://node.example/other-key?x=1", "wss://node.example/one-key-1234567890/other-key", "https://user:pw@node.example/other-key",
                 "wss://node.example/a/one-key-1234567890/other-key"):
        once = RD.clean(f"connect to {text} failed")
        assert "other-key" not in once and RD.clean(once) == once and once.endswith(" failed"), once
    assert "other-key" not in RD.clean("see https://node.example/other-key", addresses=False)              # a published file keeps ordinary links only
    assert RD.clean("see https://dtao.today/x", addresses=False) == "see https://dtao.today/x" and RD.clean("api_key=one-key-1234567890-other-key") == "api_key=<hidden>"


def test_ordinary_text_stays():
    for text in ("SN2 has no score. wallet 5C4hrfjw9DjXZTzV3MwzrrAr9P1MJhSrvWGWqi1eSuyY3F9W holds 9774205:0:move:5C4hrfjw9DjXZTzV3MwzrrAr9P1MJhSrvWGWqi1eSuyY3F9W",
                 "9781409:5C4hrfjw9DjXZTzV3MwzrrAr9P1MJhSrvWGWqi1eSuyY3F9W", "own: block 9,774,205 failed", "wss://<hidden> is down"):
        assert RD.clean(text) == text
    assert RD.clean("see https://dtao.today/m3.html", addresses=False) == "see https://dtao.today/m3.html"


def test_reading_a_secret_or_a_node_address_registers_it(tmp_path):
    (tmp_path / "blob_token").write_text(BLOB + "\n")
    s = Settings(dsn="host=/x", secrets_dir=str(tmp_path), endpoints=({"name": "a", "url": URL},))
    assert secret(s, "blob_token") == BLOB
    make_nodes(s)
    assert "SECRET" not in RD.clean(f"{BLOB.rsplit('_', 1)[1]} {KEY}")


def broken_node(name="own"):
    """a node whose client puts its address into every error, as the library does"""
    class Sub:
        def rpc_request(self, *_a):
            raise ConnectionError(f"{URL} is down")

        def close(self):
            pass
    return Node(name, Sub)


def test_node_errors(monkeypatch, caplog):
    import async_substrate_interface.sync_substrate as lib

    caplog.set_level(logging.DEBUG)
    with pytest.raises(ReadError) as e:
        broken_node().finalized()
    ok(str(e.value))
    said = []
    with pytest.raises(ReadError):
        Nodes([broken_node()], lambda k, t: said.append(str(t))).poll()
    ok(" ".join(said))
    with pytest.raises(ReadError) as e:
        Nodes([broken_node("a"), broken_node("b")]).try_each(5, "block 5", lambda n: n.hash_of(5))
    ok(str(e.value))

    def refuse(**_k):
        raise OSError(f"cannot reach {URL}")
    monkeypatch.setattr(lib, "SubstrateInterface", refuse)
    with pytest.raises(ReadError) as e:
        Link(connector(URL)).rpc("x", "y", [])
    assert "node.example" not in ok(str(e.value))
    ok(caplog.text)


@pytest.fixture(params=BOTH)
def w(request, tmp_path):
    return World(connect(request.param), tmp_path)


def test_messages_status_page_database_and_public_files(w, tmp_path, caplog):
    w.step(deep=True)
    p, conn = w.source.points, w.source.store.conn
    w.alerts("nodes:none", f"no node answers: own: {URL} is down")
    w.now += 700
    w.alerts.tick()
    w.alerts("audit", f"SQD {URL}")
    w.states.problem(SubnetId(5, REG), "reconcile", f"read failed at {URL}")
    p.hold("operator", f"{DEAD} {BOT}", 5)
    p.log_audit(5, False, {"failed": {"reads": URL, URL: "x"}})
    p.keep_check(SubnetId(1, REG), View.L30, "cut", 5, CheckValue(None, None, why_null=f"not read: {URL}"), "daily")
    w.source.store.log_repair(1, 2, reason=URL, source_a="own", source_b=None)
    status_page.write(w.svc)
    assert w.sent
    ok(" ".join(w.sent) + caplog.text)
    ok((tmp_path / "status.json").read_text() + (tmp_path / "status.html").read_text())
    for table in ("alert", "hold", "audit_run", "subnet_status", "status_log", "repair", "kept_check", "score", "score_read"):
        ok(str(conn.execute(f"SELECT * FROM {table}").fetchall()))

    out = publish.Report()
    w.svc.publisher._send({"live.json": {"block": 10**7, "x": f"pending: {URL}", "link": "https://dtao.today/x"}}, 120, out)
    assert "https://dtao.today/x" in ok((tmp_path / "out/live.json").read_text()) and out.sent == ["live.json"]

    RD.remember(DEAD)                                         # settings.secret() does it when the address is read; until then it is a link like any other
    page = {"block": 10**7, "netuid": 7, "html": f'<p>{DEAD} {BOT} <a href="https://dtao.today/x">x</a></p>', "views": {"L30": {"why": f"not read: {URL}"}}}      # a subnet file
    out = w.svc.publisher.publish_files({7: page})
    sent = ok((tmp_path / "out/sn/7.json").read_text())
    assert out.sent == ["sn/7.json"] and "https://dtao.today/x" in sent and "not read: " in sent
    assert json.loads(sent)["v"] == w.svc.publisher.pointers()[7].v                   # live.json names the file that is online, or the page would refuse it


def test_telegram_dead_man_and_blob(monkeypatch, caplog):
    def raises(e):
        def call(*_a, **_k):
            raise e
        return call
    for e in (OSError(f"https://api.telegram.org/bot{BOT}/x {DEAD}"), http.client.InvalidURL(f"{DEAD} bot{BOT}")):
        monkeypatch.setattr(urllib.request, "urlopen", raises(e))
        with pytest.raises(RuntimeError) as x:
            AL.Telegram(BOT, "5").send("hello", True)
        ok(str(x.value))
        assert AL.ping(DEAD) is False
        with pytest.raises(publish.PublishError) as x:
            publish.BlobSink(BLOB, "https://blob.example", raises(e)).put("live.json", b"{}", 60)
        ok(str(x.value))
    with pytest.raises(publish.PublishError) as x:
        publish.BlobSink(BLOB, "https://blob.example", lambda _r: (403, f"token {BLOB} is not valid".encode())).put("live.json", b"{}", 60)
    assert "403" in ok(str(x.value))
    ok(caplog.text)


CHILD = """
import logging, sys
sys.path.insert(0, sys.argv[1])
from dtao_live.redact import safe_output
safe_output()
logging.basicConfig(level=logging.INFO)
url = sys.argv[2]
print("printed", url, end="")
print()
logging.info("logged %s", url)
try:
    raise RuntimeError(url)
except RuntimeError:
    logging.exception("with traceback")
if sys.argv[3] == "exit":
    raise SystemExit("STOP: " + url)
raise ValueError("not caught: " + url)
"""


@pytest.mark.parametrize("end", ["exit", "crash"])
def test_the_journal_gets_no_key_even_from_a_crash(end):
    r = subprocess.run([sys.executable, "-c", CHILD, str(Path(RD.__file__).resolve().parents[1]), URL, end], capture_output=True, text=True, timeout=60, check=False)
    assert r.returncode == 1 and "printed" in ok(r.stdout) and "with traceback" in ok(r.stderr) and ("STOP: " if end == "exit" else "not caught") in r.stderr


def test_every_command_filters_its_output():
    pack = Path(RD.__file__).parent
    for name in ("service.py", "follower.py", "seed.py", "watch.py", "db/load_archive.py", "db/migrate.py"):
        assert "    safe_output()\n" in (pack / name).read_text().split('if __name__ == "__main__":')[1], name
