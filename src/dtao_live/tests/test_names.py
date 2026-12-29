"""names.py: the chain's name of each subnet in live.json"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from dtao_live import names as N
from dtao_live.model import SubnetId
from dtao_live.reads import ReadError
from dtao_live.tests.pgtest import connect
from dtao_live.tests.test_service import REG, World

A, B = SubnetId(1, 50), SubnetId(2, 60)


def vec(text):
    raw = text if isinstance(text, bytes) else text.encode()
    return (len(raw) << 2).to_bytes(1, "little") + raw if len(raw) < 64 else (len(raw) << 2 | 1).to_bytes(2, "little") + raw


@pytest.mark.parametrize("raw, name", [
    (vec("Apex") + vec("https://x"), "Apex"), (vec("  two \n words "), "two words"), (vec("a\u202eb\u200bc\x00"), "abc"), (vec("<b>x</b>"), "bx/b"), (vec("Ünïcode ∑"), "Ünïcode ∑"),
    (vec("x" * 41), "x" * 39 + "…"), (vec("x" * 40), "x" * 40), (vec(""), None), (None, None), (vec(b"\xff\xfe"), None), (b"\x10ab", None), (vec("\u200b"), None)])
def test_what_the_site_may_show_of_a_name(raw, name):
    assert (N.label(raw) or None) == name


@pytest.mark.parametrize("name, shown", json.loads(Path(__file__).with_name("names_cases.json").read_text())["cases"])
def test_the_service_and_the_page_clean_a_name_the_same_way(name, shown):
    assert N.label(vec(name)) == shown


def world(tmp_path, chain, monkeypatch):
    now, asked = [1000.0], []

    def aside(block, _what, fn):
        asked.append(block)
        if chain.get("down"):
            raise ReadError("no answer")
        return fn(NS(link=lambda: None))
    monkeypatch.setattr(N, "PinnedReader", lambda *_a: NS(storage=lambda keys: {k: next((v for n, v in chain.items() if n != "down" and k == N.key(n)), None)
                                                                              for k in keys}))
    return N.Names(NS(aside=aside), tmp_path, lambda: now[0]), now, asked


def test_names_are_read_every_ten_minutes_and_at_once_for_a_new_subnet(tmp_path, monkeypatch):
    chain = {1: vec("One"), 2: vec("Two")}
    x, now, asked = world(tmp_path, chain, monkeypatch)
    x.step(5, "0x", [A])
    assert x.of([A, B]) == {1: "One"} and asked == [5]
    now[0] += 200
    x.step(6, "0x", [A, B])
    assert asked == [5], "not twice within five minutes"
    now[0] += 200
    x.step(7, "0x", [A, B])
    assert x.of([A, B]) == {1: "One", 2: "Two"} and asked == [5, 7]
    chain[1] = vec("Uno")
    now[0] += 500
    x.step(8, "0x", [A, B])
    assert asked == [5, 7]
    now[0] += 200
    x.step(9, "0x", [A, B])
    assert x.of([A, B])[1] == "Uno" and N.Names(NS(), tmp_path).of([A, B]) == {1: "Uno", 2: "Two"}, "after a restart they are there"


def test_the_name_of_the_subnet_before_is_never_shown_for_the_next_one(tmp_path, monkeypatch):
    chain = {1: vec("Old")}
    x, now, _asked = world(tmp_path, chain, monkeypatch)
    x.step(5, "0x", [A])
    again = SubnetId(1, 900)
    assert x.of([again]) == {}
    chain["down"] = True
    now[0] += 400
    x.step(901, "0x", [again])
    assert x.of([again]) == {} and x.of([A]) == {1: "Old"}, "a read that failed takes no name away"
    del chain["down"], chain[1]
    chain[2] = vec("Two")
    now[0] += 400
    x.step(902, "0x", [again, B])
    assert x.of([again, B]) == {1: None, 2: "Two"}, "read now, and it has none"


def test_a_broken_file_or_an_empty_answer_is_no_reason_to_stop(tmp_path, monkeypatch):
    (tmp_path / N.FILE).write_text("[1]")
    x, now, _asked = world(tmp_path, {}, monkeypatch)
    x.known = {A: "One"}
    x.step(5, "0x", [A])
    assert x.of([A]) == {1: "One"}


def test_live_json_has_the_names_only_when_switched_on(tmp_path):
    w = World(connect("duck"), tmp_path)
    assert w.step(deep=True) and "name" not in w.live()["subnets"]["1"]
    w.svc.names = N.Names(w.nodes, tmp_path, lambda: w.now)
    w.svc.names.known = {SubnetId(1, REG): "One", SubnetId(2, REG): None, SubnetId(3, REG + 1): "Another"}
    assert w.step()
    s = w.live()["subnets"]
    assert s["1"]["name"] == "One" and s["2"]["name"] is None and "name" not in s["3"], "a name, read and none, not read yet"
