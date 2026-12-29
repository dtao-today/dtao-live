"""owner_trail.py: the data of the time before our events, that the release brings along"""
from __future__ import annotations

import json
import lzma

import pytest

from dtao_live import owner_trail as OT
from dtao_live.model import SubnetId
from dtao_live.tests import test_db_reads as TR

A, B, C = TR.ck(1), TR.ck(2), TR.ck(3)
DOC = {"schema": 1, "full_from": 100, "facts_to": 400, "rewards": [200, 300], "accounts": [TR.raw(1).hex(), TR.raw(2).hex(), TR.raw(3).hex()],
       "miner_fact": [[7, 0, 120, 9, 0], [7, 0, 180, 5, 1], [8, 1, 180, 0, 1]], "reward": [[7, 300, [1, 0, 2]], [7, 200, [4]], [6, 250, [3]]],
       "holder": [[7, 0, 90, 260, 2], [7, 0, 260, None, 1]], "stake": [[7, 0, 150, 77]], "pool": [[7, 199, 10, 20]], "linked": [[7, 50, 0, 60, 151, 0], [7, 50, 1, 50, 151, 1]],
       "former": [[7, 50, 14_400, 21_600, {"covers:x": 1}], [7, 50, 7_200, 14_400, {}]]}


def test_what_the_file_says():
    t, sid = OT.parse(DOC), SubnetId(7, 50)
    assert t.facts == {(7, A, 120): (9, False), (7, A, 180): (5, True), (8, B, 180): (0, True)}
    assert [(b, list(x)) for b, x in t.rewards[7]] == [(200, [4]), (300, [1, 0, 2])] and list(t.rewards) == [7, 6]
    assert t.holders == {(7, C): [(0, 90, 260)], (7, B): [(0, 260, None)]} and t.stakes == {(7, A, 150): 77} and t.pools == {(7, 199): (10, 20)}
    assert t.linked[sid] == [(A, 60, 151, False), (B, 50, 151, True)] and [p.from_block for p in t.former[sid]] == [7_200, 14_400]
    assert (t.full_from, t.facts_to, t.rewards_from, t.rewards_to) == (100, 400, 200, 300)


@pytest.mark.parametrize("change", [
    {"schema": 2}, {"reward": [[7, 301, [1]]]}, {"reward": [[7, 199, [1]]]}, {"miner_fact": [[7, 0, 5, 1, 0], [7, 0, 5, 2, 0]]}, {"miner_fact": [[7, 0, 5, None, 0]]},
    {"miner_fact": [[7, 0, 5, -1, 0]]}, {"miner_fact": [[7, 0, 5, True, 0]]}, {"stake": [[7, 0, 5, 1.5]]}, {"pool": [[7, 5, 1, 2], [7, 5, 1, 2]]}])
def test_a_file_that_cannot_be_right_is_refused(change):
    with pytest.raises(ValueError, match="owner_trail"):
        OT.parse(DOC | change)


@pytest.mark.parametrize("change", [{"reward": [[7, 250, [-1]]]}, {"reward": [[7, 250, [1.5]]]}, {"accounts": []}, None, "no json", "no file"])
def test_a_missing_or_broken_file_stops_and_is_never_nothing(tmp_path, change):
    p = tmp_path / "owner_trail.json.xz"
    if change != "no file":
        p.write_bytes(b"x" if change == "no json" else lzma.compress(json.dumps({} if change is None else DOC | change).encode()))
    OT.load.cache_clear()
    with pytest.raises(ValueError, match="cannot be used"):
        OT.load(p)
    OT.load.cache_clear()
    p.write_bytes(lzma.compress(json.dumps(DOC).encode()))
    assert OT.load(p) is OT.load(p)
    OT.load.cache_clear()


def test_the_file_of_this_release_is_whole():
    t = OT.load()
    assert t.full_from <= t.rewards_from <= t.rewards_to <= t.facts_to and len(t.rewards) > 100 and t.holders and t.facts
    assert {s.netuid for s in t.former} == {3, 18, 20, 24, 39, 72, 74, 81} == {s.netuid for s in t.linked} | {39}
    for sid, days in t.former.items():
        assert all(a.to_block == b.from_block for a, b in zip(days, days[1:], strict=False)) and all(any(k.startswith("covers:") for k in d.parts) for d in days)
        change = {x[2] for x in t.linked.get(sid, ())}
        assert not change or change == {days[-1].to_block + 1}
