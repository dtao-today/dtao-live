"""recompute.py: the stored score once more from a fresh read, two checks without a database, and the comparison of two live.json"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from dtao_live import recompute as RC
from dtao_live.model import SubnetId, View
from dtao_live.reads import Link, ReadError, read_state
from dtao_live.tests import test_db_reads as TR
from dtao_live.tests.test_service import RAO, REG, w  # noqa: F401 - the fixture


def ask(w):  # noqa: F811
    return SimpleNamespace(ask=lambda _block, _what, fn: fn(w.node.link()))


def test_the_last_score_block_afresh(w):  # noqa: F811
    w.step(deep=True)
    out = RC.shown(ask(w), w.svc, SubnetId(1, REG), w.chain.head)
    assert "DIFFERS" not in "\n".join(out) and out[0].startswith(f"SN1 at block {w.chain.head}") and sum(x.startswith(tuple(v.value for v in View)) for x in out) == 4
    assert any("Owner alpha lock" in x and "5.0000" in x for x in out)


def test_a_chain_that_says_something_else_is_shown(w):  # noqa: F811
    w.step(deep=True)
    w.state.pool[1]["a_out"] *= 2
    assert "DIFFERS from the stored value" in "\n".join(RC.shown(ask(w), w.svc, SubnetId(1, REG), w.chain.head))
    st = read_state(Link(w.node.connect), w.chain.head, [], near="off")
    st.block_hash = "0x1"
    with pytest.raises(ReadError, match="another hash"):
        RC.fresh(w.source.bundle(SubnetId(1, REG), w.chain.head), st)


def test_two_checks_without_a_database():
    node = TR.Node((1, 2))
    node.stake[555] = {1: 40_000 * RAO}
    st = read_state(Link(node.connect), TR.HEAD, [(1, TR.ck(555))], near="off")
    out = RC.of_block(st, 1, [(TR.ck(555), "controlled")])
    assert "2 linked wallets" in out[0] and [x.split()[3] for x in out if "Owner alpha lock" in x] == ["5.0000", "5.0000"]
    linked, alone = (float(x.split()[2]) for x in out if "Rug risk" in x and "grade" in x)
    assert linked > alone > 0
    with pytest.raises(SystemExit, match="no SN9"):
        RC.of_block(st, 9, [])


def test_a_node_that_refuses_for_a_while():
    said, answers = [], [ReadError("429"), ReadError("429"), "state"]

    def read():
        a = answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a
    assert RC.patient(read, said.append) == "state" and said == [20, 60]


def live(block, **subnets):
    return {"block": block, "rules": "7.0", "subnets": {n[2:]: {"show": {"s": s and {"30": s[1]}, "v": s and {"L": {"al": [s[0], "x"]}}}} for n, s in subnets.items()}}


def test_two_files_are_compared_value_by_value(tmp_path, capsys):
    row = 3, [17, 0.05, -0.2, 7.0, 1000.0, 0.5, None, 0.1]
    mine = live(5, sn1=row, sn2=row, sn3=None, sn4=row)
    theirs = json.loads(json.dumps(live(6, sn1=row, sn2=row, sn3=row)))
    theirs["subnets"]["1"]["show"]["s"]["30"][4] = 1004.0                        # the price moved a little
    theirs["subnets"]["2"]["show"]["s"]["30"][0:2] = [90, 0.09]                      # another place in the list alone is no difference
    theirs["subnets"]["2"]["show"]["v"]["L"]["al"][0] = 2
    for name, d in (("a", mine), ("b", theirs)):
        (tmp_path / name).write_text(json.dumps(d))
    assert RC.main(["--compare", str(tmp_path / "a"), str(tmp_path / "b")]) == 0
    out = capsys.readouterr().out
    assert "SN2 30 score: 3 / 2\nSN2 30 Owner flow: 0.05 / 0.09\n" in out and "SN4: only in mine" in out and "SN3: no values in mine" in out and "1 of 3 subnets equal" in out
    assert RC.main(["--compare", str(tmp_path / "a"), str(tmp_path / "none")]) == 1
