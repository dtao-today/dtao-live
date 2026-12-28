"""A lock under an old key after a coldkey swap (RULES 10.17 / 10.18 T-b). Run: python -m pytest dtao_live/tests/test_old_keys.py -q"""
from __future__ import annotations

import pytest

from dtao_live.cut import LockEvent
from dtao_live.old_keys import former_keys, held_at, lock_acts

SWAPS = [(100, "a", "b"), (200, "b", "c"), (150, "x", "y"), (300, "c", "d")]


def test_every_step_of_a_chain_belongs_to_the_last_key():
    assert former_keys(["c"], SWAPS) == {"c": {"b": (200, "c"), "a": (100, "b")}}
    assert former_keys(["d", "y"], SWAPS) == {"d": {"c": (300, "d"), "b": (200, "c"), "a": (100, "b")}, "y": {"x": (150, "y")}}
    assert former_keys(["c"], SWAPS, since=100) == {"c": {"b": (200, "c")}} and former_keys(["a"], SWAPS) == {}


def test_an_old_key_that_is_linked_itself_keeps_its_own_rows():
    assert former_keys(["b", "c"], SWAPS) == {"b": {"a": (100, "b")}}


def test_a_key_that_came_in_after_its_successor_left_is_not_taken():
    """z became b at 250, but b had already become c at 200"""
    assert "z" not in former_keys(["c"], [*SWAPS, (250, "z", "b")])["c"]


@pytest.mark.parametrize(("block", "keys"), [(99, {"c", "a", "b"}), (100, {"c", "b"}), (199, {"c", "b"}), (200, {"c"})])
def test_who_holds_at_the_edges_of_a_window(block: int, keys: set[str]):
    assert set(held_at(block, "c", former_keys(["c"], SWAPS))) == keys


def acts(lo: int, hi: int, mode=lambda _ck, _b, _end: True, **ev: list[LockEvent]):
    got = lock_acts("c", former_keys(["c"], SWAPS), lambda k: ev.get(k, []), mode, lo, hi)
    return [(e.block, e.kind, e.coldkey, e.to, e.amount) for e in sorted(got, key=lambda e: (e.block, e.idx))]


def test_acts_of_old_keys_count_up_to_their_swap():
    a = [LockEvent(50, 3, "add", "a", 5.0), LockEvent(100, 0, "swap", "a", None, "b"), LockEvent(130, 4, "add", "a", 9.0)]
    b = [LockEvent(100, 0, "swap", "a", None, "b"), LockEvent(120, 5, "move", "b", 2.0, "out"), LockEvent(121, 6, "move", "b", 0, "b")]
    c = [LockEvent(210, 7, "add", "c", 1.0)]
    assert acts(0, 400, a=a, b=b, c=c) == [(50, "add", "c", None, 5.0), (100, "carry", "c", None, 1), (120, "move", "c", "out", 2.0), (121, "move", "c", "c", 0),
                                           (200, "carry", "c", None, 1), (210, "add", "c", None, 1.0)]
    assert acts(100, 200, a=a, b=b, c=c) == [(120, "move", "c", "out", 2.0), (121, "move", "c", "c", 0), (200, "carry", "c", None, 1)]
    assert acts(200, 400, a=a, b=b, c=c) == [(210, "add", "c", None, 1.0)]


def test_the_mode_after_a_swap_is_read_on_the_key_it_went_to():
    """SN6: 5GH2aUTM became 5DXHmhES, which became 5HMtFEQ9 before anybody read it: a later read of 5DXHmhES says "no entry", not "releasing\""""
    asked = []
    got = acts(0, 400, mode=lambda ck, b, end: asked.append((ck, b, end)))
    assert sorted(asked) == [("b", 100, 200), ("c", 200, None)] and [x[-1] for x in got] == [None, None]
