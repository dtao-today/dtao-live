"""`docker/dtao.sh check`: what is missing is said in words, and no key ever reaches the screen."""
from __future__ import annotations

import os
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from dtao_live import disks
from dtao_live import preflight as PF
from dtao_live.nodes import Node, Nodes
from dtao_live.settings import Settings

HEAD, NOW = 9_800_000, 1_800_000_000.0
TOKEN, URL = "vercel_blob_rw_AbCd1234_verysecretpart", "wss://api.example/ws?key=verysecretpart"
SECRETS = {"coingecko_key": "CG-verysecretpart", "paid_url": URL, "telegram_token": "12345678:verysecretpart", "blob_token": TOKEN, "deadman_url": "https://dead.example/verysecretpart"}


class Sub:
    """a node that keeps `keep` blocks of state"""

    def __init__(self, keep=10**9, head=HEAD, down=False):
        self.keep, self.head, self.down = keep, head, down

    def rpc_request(self, method, params):
        if self.down:
            raise RuntimeError(f"cannot reach {URL}")
        if method == "chain_getFinalizedHead":
            return {"result": "0x" + f"{self.head:064x}"}
        if method == "chain_getHeader":
            return {"result": {"number": hex(self.head), "parentHash": "0x" + "1" * 64, "stateRoot": "0x" + "1" * 64, "extrinsicsRoot": "0x" + "1" * 64, "digest": {"logs": []}}}
        if method == "chain_getBlockHash":
            return {"result": "0x" + f"{params[0]:064x}"}
        assert method == "state_getStorage" and params[0] == PF.NUMBER_KEY
        block = int(params[1], 16)
        return {"result": "0x" + block.to_bytes(4, "little").hex() if self.head - block <= self.keep else None}

    def close(self):
        pass


class Conn:
    def __init__(self, loaded=True, seeded=True, role="dtao_writer", checksums="on"):
        self.loaded, self.seeded, self.role, self.checksums = loaded, seeded, role, checksums

    def execute(self, sql):
        from dtao_live.db.migrate import files
        rows = {"SHOW data_checksums": [(self.checksums,)], "SHOW wal_level": [("replica",)], "SHOW listen_addresses": [("",)],
                "SELECT current_user": [(self.role, self.role == "postgres")], "SELECT number, sha256": [(n, sha) for n, _p, sha in files() if self.loaded or n <= 2],
                "SELECT count(*), coalesce": [(254, 143_000_000) if self.loaded else (0, 0)], "SELECT block FROM sync_cursor WHERE name = 'events'": [(9_781_409,)],
                "SELECT count(*) FROM member": [(5000 if self.seeded else 0,)], "SELECT block FROM sync_cursor WHERE name = 'cut'": [(9_781_409,)] if self.seeded else []}
        found = next(v for k, v in rows.items() if sql.startswith(k))
        return SimpleNamespace(fetchone=lambda: found[0] if found else None, fetchall=lambda: found)


@pytest.fixture
def s(tmp_path, monkeypatch):
    WATCHED = (("data", "heartbeat"), ("watch", "watch.json"))
    (tmp_path / ".dbtests").write_text("today\n")
    monkeypatch.setattr(PF, "RELEASE", tmp_path)
    for d in ("secrets", "data", "status", "out", "backup", "watch"):
        (tmp_path / d).mkdir()
    for k, v in SECRETS.items():
        (tmp_path / "secrets" / k).write_text(v + "\n")
    for f in ("LAST_OK", "RESTORE_OK"):
        (tmp_path / "backup" / f).write_text("")
        os.utime(tmp_path / "backup" / f, (NOW - 7200, NOW - 7200))
    for d, f in WATCHED:
        (tmp_path / d / f).write_text("")
        os.utime(tmp_path / d / f, (NOW - 60, NOW - 60))
    for d in ("data", "backup"):
        (tmp_path / d / disks.MARK).write_text("")
    monkeypatch.setattr(PF, "window_pools", lambda _conn: PF.Line(PF.OK, "own pools", "x"))           # its own test is in test_pool_grid.py
    return Settings(dsn="host=/x", secrets_dir=str(tmp_path / "secrets"), data_dir=str(tmp_path / "data"), status_dir=str(tmp_path / "status"), publish_dir=str(tmp_path / "out"),
                    backup_dir=str(tmp_path / "backup"), watch_dir=str(tmp_path / "watch"), telegram_token_file="telegram_token", telegram_chat="123", blob_token_file="blob_token", deadman_url_file="deadman_url",
                    endpoints=({"name": "own", "url": "ws://10.0.0.1:9944", "keep_blocks": 7000}, {"name": "paid", "url_file": "paid_url", "external": True}))


def check(s, conn=None, own=None, paid=None, gb=200):
    subs = {"own": own or Sub(keep=7000), "paid": paid or Sub()}

    def make(x):
        return Nodes([Node(e["name"], lambda e=e: subs[e["name"]], e.get("keep_blocks", 0), e.get("external", False)) for e in x.endpoints])
    out = PF.run(s, lambda _s: conn or Conn(), make, NOW, lambda _d: SimpleNamespace(free=gb * 1e9))
    return {x.name: x for x in out}, PF.verdict(out)


def write(s, name, text):
    Path(s.secrets_dir, name).write_text(text)


def test_all_there_and_no_key_on_the_screen(s, capsys):
    got, end = check(s)
    assert {x.mark for x in got.values()} == {PF.OK}, got
    assert end == "ALL THERE." and "7,000" not in end and "9,793,000" in got["node 'own'"].text
    assert PF.show(list(got.values())) == 0
    assert "verysecretpart" not in capsys.readouterr().out
    assert "https://abcd1234.public.blob.vercel-storage.com/live.json" in got["Blob store"].text and "PRIVATE" in got["publishing"].text


def test_right_after_the_install_every_gap_is_named(s, capsys):
    for k in SECRETS:
        write(s, k, "")
    for f in ("LAST_OK", "RESTORE_OK"):
        os.unlink(f"{s.backup_dir}/{f}")
    os.unlink(f"{s.data_dir}/heartbeat")
    fresh = replace(s, telegram_chat="", deadman_url_file="", endpoints=({"name": "own", "url": "ws://OWN_NODE_IP:9944", "keep_blocks": 7000}, s.endpoints[1]))
    got, end = check(fresh, Conn(loaded=False, seeded=False))
    assert {k for k, x in got.items() if x.mark == PF.MISSING} == {"node 'own'", "node 'paid'", "alerts"}
    assert {k for k, x in got.items() if x.mark == PF.LATER} == {"event history", "start values", "Blob store", "backup", "watcher", "dollar price"}
    assert "Put the address" in got["node 'own'"].text and "secrets_dir/paid_url" in got["node 'paid'"].text and end.startswith("NOT READY: 3 item(s)")
    assert PF.show(list(got.values())) == 1 and "Traceback" not in capsys.readouterr().out


def test_the_next_step_is_named(s):
    assert check(s, Conn(loaded=False, seeded=False))[1] == "Ready up to the start values. Before the start values: event history."
    assert check(s, Conn(seeded=False))[1] == "Ready up to the private run. Before the private run: start values."
    write(s, "deadman_url", "")
    assert check(s)[1] == "Ready up to the private run. Before the private run: dead-man check."
    write(s, "deadman_url", SECRETS["deadman_url"])
    write(s, "blob_token", "")
    assert check(s)[1] == "Ready up to going public. Before going public: Blob store."
    os.unlink(f"{s.watch_dir}/watch.json")
    assert "dtao_live.watch" in check(s)[0]["watcher"].text and check(s)[0]["watcher"].mark == PF.MISSING


def test_wrong_things_are_missing_now(s):
    assert "keep_blocks" in check(s, own=Sub(keep=256))[0]["node 'own'"].text
    down = check(s, paid=Sub(down=True))[0]["node 'paid'"]
    assert down.mark == PF.WARNING and "verysecretpart" not in down.text and "go on without it" in down.text                  # an archive that is down stops nothing
    assert check(s, paid=Sub(down=True))[1].startswith("ALL THERE, with 1 warning")
    assert check(s, own=Sub(down=True), paid=Sub(down=True))[0]["node 'paid'"].mark == PF.MISSING                        # nobody answers
    assert "user=dtao_writer" in check(s, Conn(role="postgres"))[0]["database"].text
    assert "data_checksums is 'off'" in check(s, Conn(checksums="off"))[0]["database"].text
    assert check(s, gb=30)[0]["disk"].mark == PF.MISSING
    write(s, "blob_token", "wrong_verysecretpart")
    bad = check(s)[0]["Blob store"]
    assert bad.mark == PF.MISSING and "verysecretpart" not in bad.text
    assert check(replace(s, publish_prices=True))[0]["publishing"].mark == PF.MISSING
    assert "add an archive node" in check(replace(s, endpoints=s.endpoints[:1]))[0]["nodes"].text


def test_a_node_on_this_machine_is_fine_and_untested_databases_are_named(s, tmp_path):
    here = replace(s, endpoints=({"name": "own", "url": "ws://127.0.0.1:9944", "keep_blocks": 7000}, s.endpoints[1]))
    (tmp_path / ".dbtests").unlink()
    got = check(here)[0]
    assert got["node 'own'"].mark == PF.OK and "not run" in got["database tests"].text and got["database tests"].mark == PF.OK


def test_each_disk_is_a_line_of_its_own(s, monkeypatch):
    monkeypatch.setattr(disks, "places", lambda x: {"database": x.data_dir, "backups": x.backup_dir})
    free = {s.data_dir: 44, s.backup_dir: 9}

    def look(loaded):
        out = PF.run(s, lambda _s: Conn(loaded=loaded, seeded=loaded), lambda x: Nodes([Node(e["name"], Sub, 0, True) for e in x.endpoints]), NOW,
                     lambda d: SimpleNamespace(free=free[d] * 1e9))
        return {x.name: x for x in out if x.name.startswith("disk")}
    got = look(False)
    assert "44 GB are free, 45 GB" in got["disk of the database"].text and "9 GB are free, 10 GB" in got["disk of the backups"].text
    free |= {s.data_dir: 69, s.backup_dir: 54}
    assert {x.mark for x in look(True).values()} == {PF.OK}
    free[s.backup_dir] = 49
    got = look(True)
    assert got["disk of the database"].mark == PF.OK and got["disk of the backups"].mark == PF.MISSING


@pytest.mark.parametrize(("name", "says"), [("data", "database"), ("backup", "backups")])
def test_a_folder_without_our_mark_is_named(s, tmp_path, name, says):
    (tmp_path / name / disks.MARK).unlink()
    got = check(s)[0]["folders"]
    assert got.mark == PF.MISSING and f"folder of the {says}" in got.text and "not mounted" in got.text


def test_a_stuck_node_is_a_warning_and_no_stop(s):
    got, end = check(s, own=Sub(keep=7000, head=HEAD - 40_626))
    x = got["node 'own'"]
    assert x.mark == PF.WARNING and "40,626 blocks behind" in x.text and "The service uses the next node" in x.text and end.startswith("ALL THERE") and "1 warning" in end
    assert PF.show(list(got.values())) == 0
    got, end = check(s, own=Sub(keep=7000, head=HEAD), paid=Sub(head=HEAD - 40_626))
    assert got["node 'paid'"].mark == PF.WARNING


@pytest.mark.parametrize("url", ["ws://REMOTE-NODE:9944", "ws://OWN_NODE_IP:9944"])
def test_a_placeholder_is_no_address(s, url):
    got, _end = check(replace(s, endpoints=({"name": "own", "url": url, "keep_blocks": 7000}, s.endpoints[1])))
    assert got["node 'own'"].mark == PF.MISSING and "Put the address" in got["node 'own'"].text


def test_no_database_is_one_line(s):
    def refuse(_s):
        raise OSError("connection to server on socket failed")
    out = PF.run(s, refuse, lambda x: Nodes([Node(e["name"], Sub, 0, True) for e in x.endpoints]), NOW)
    assert [x.name for x in out if x.mark == PF.MISSING][0] == "database" and "the dsn in config.toml" in out[2].text
