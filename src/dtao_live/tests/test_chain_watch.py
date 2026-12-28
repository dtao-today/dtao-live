"""chain_watch.py: what the code takes for granted about the chain, looked at once a day and at every new chain version"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from dtao_live import chain_watch as CW
from dtao_live import positions
from dtao_live.alert_texts import DAILY, rule
from dtao_live.reads import Link, ReadError, rules


class V:
    def __init__(self, value):
        self.value = value


class Sub:
    """a chain that is as we know it, until a test changes it"""

    def __init__(self):
        self.lending, self.tau, self.usual, self.fees, self.asked, self.maps = sorted(CW.LENDING), rules().LOCK_TAU, CW.FEE, {1: CW.FEE, 64: CW.FEE}, 0, list(CW.MAPS)

    def get_chain_finalised_head(self):
        return "0x" + "1" * 64

    def rpc_request(self, *_a):
        raise AssertionError("not asked in this test")

    def init_runtime(self, block_hash=None):
        self.asked += 0.5                                                       # a look asks twice: events, maps
        stores = {p: [SimpleNamespace(name=n.split(".")[1]) for n in self.maps if n.startswith(p + ".")] for p in ("SubtensorModule", "Lending")}
        events = lambda names: [SimpleNamespace(name=n, value={"fields": []}) for n in names]  # noqa: E731
        return SimpleNamespace(metadata=SimpleNamespace(pallets=[SimpleNamespace(name="System", events=events(["Remarked"]), storage=None), SimpleNamespace(name="SubtensorModule", events=None, storage=stores["SubtensorModule"]), SimpleNamespace(name="Lending", events=events(self.lending), storage=stores["Lending"]),
                                                                 SimpleNamespace(name="Aura", events=None, storage=None)]))

    def query(self, _pallet, item, _args=None, block_hash=None):
        return V({"UnlockRate": self.tau, "DefaultFeeRateStore": self.usual}[item])


@pytest.fixture
def chain(monkeypatch):
    sub = Sub()
    monkeypatch.setattr(CW, "pin", lambda _link, _block: SimpleNamespace(block=9, hash="0x" + "1" * 64))
    monkeypatch.setattr(CW.PinnedReader, "map", lambda _self, pallet, item: [(V(n), V(x)) for n, x in sub.fees.items()] if (pallet, item) == ("Swap", "FeeRate") else [])
    return sub


def test_the_chain_as_we_know_it_says_nothing(chain):
    assert CW.look(Link(lambda: chain)) == {"chain:lending": None, "chain:maps": None, "chain:unlock": None, "chain:fee": None}
    assert len(CW.LENDING) == 36 and CW.FEE / 65535 == positions.FEE


def test_each_difference_is_named(chain):
    chain.lending += ["CashLongOpened"]
    chain.tau, chain.fees[64] = 500_000, 196
    got = CW.look(Link(lambda: chain))
    assert "1 new kind(s) of lending events: CashLongOpened" in got["chain:lending"] and "UnlockRate is 500,000" in got["chain:unlock"] and "SN64 196" in got["chain:fee"] and "SN1 " not in got["chain:fee"]
    chain.fees[64], chain.usual = CW.FEE, 50
    assert "50 of 65,535 for new subnets" in CW.look(Link(lambda: chain))["chain:fee"]


def test_it_looks_once_a_day_at_once_after_an_upgrade_and_again_an_hour_after_a_failure(chain):
    now, said, link = [0.0], [], [None]
    w = CW.ChainWatch(lambda: link[0], lambda: now[0])
    step = lambda spec: w.step(spec, lambda k, t: said.append((k, t)))  # noqa: E731
    step(None)                                                                  # no block stored yet
    step(602)                                                                   # no node
    assert chain.asked == 0 and not said
    link[0], now[0] = Link(lambda: chain), CW.RETRY_S - 1
    step(602)
    assert chain.asked == 0
    now[0] = CW.RETRY_S
    step(602)
    assert chain.asked == 1 and [t for _k, t in said] == [None] * 4 and "as we know it, chain version 602" in w.note
    chain.lending += ["New"]
    step(602)
    assert chain.asked == 1
    step(603)
    assert chain.asked == 2 and said[-4][0] == "chain:lending" and "New" in said[-4][1] and "New" in w.note
    link[0], now[0] = Link(lambda: (_ for _ in ()).throw(OSError("down"))), now[0] + CW.EVERY_S
    before = len(said)
    step(603)
    assert len(said) == before and "could not be looked at" in w.note                 # an open message stays open
    link[0] = Link(lambda: chain)
    step(603)
    assert chain.asked == 2
    now[0] += CW.RETRY_S
    step(603)
    assert chain.asked == 3


def test_a_look_that_fails_after_an_upgrade_is_not_tried_in_every_round(chain):
    now, link = [0.0], [Link(lambda: chain)]
    w = CW.ChainWatch(lambda: link[0], lambda: now[0])
    w.step(602, lambda *_a: None)
    calls = []
    link[0] = Link(lambda: calls.append(1) or (_ for _ in ()).throw(OSError("down")))
    for _ in range(300):
        now[0] += 5
        w.step(603, lambda *_a: None)
    assert len(calls) == 2                                                       # one look, asked twice on a fresh connection; the next after an hour
    now[0] += CW.RETRY_S
    w.step(603, lambda *_a: None)
    assert len(calls) == 4


def test_a_map_under_another_name_is_said(chain):
    chain.maps.remove("SubtensorModule.ColdkeyMinerCollateral")
    assert "has no SubtensorModule.ColdkeyMinerCollateral any more" in CW.look(Link(lambda: chain))["chain:maps"]


def test_the_message_is_a_reminder_a_day_and_says_what_to_do():
    assert rule("chain:fee").how == DAILY and "please open an issue" in rule("chain:fee").title


def test_an_empty_answer_is_no_new_chain(chain):
    chain.tau = 0
    with pytest.raises(ReadError):
        CW.look(Link(lambda: chain))
