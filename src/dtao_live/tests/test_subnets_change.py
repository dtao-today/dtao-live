"""A subnet that is registered, removed or registered again under the same number while the service runs. Nobody starts anything again and no list of a release helps:
its first values appear by themselves, a removed one leaves the files, and what the old subnet had is never shown for the new one"""
from __future__ import annotations

import json

import pytest

from dtao_live import reads
from dtao_live.model import RAO, SubnetId
from dtao_live.tests import test_db_reads as TR
from dtao_live.tests.pgtest import BOTH, connect
from dtao_live.tests.test_price_step import PriceWorld
from dtao_live.tests.test_service import REG, event


@pytest.fixture(params=BOTH)
def w(request, tmp_path):
    x = PriceWorld(connect(request.param), tmp_path)
    x.reg |= dict.fromkeys(x.state.netuids[1:], REG)
    table = x.state.table

    def with_its_block(b):
        out = table(b)
        for n, reg in x.reg.items():
            if n in x.state.netuids:
                out[reads.key_netuid("SubtensorModule", "NetworkRegisteredAt", n)] = TR.u64(reg)
                for u in (0, 1):
                    out[reads.key_netuid("SubtensorModule", "BlockAtRegistration", n) + u.to_bytes(2, "little").hex()] = TR.u64(reg)
        return out
    x.state.table = with_its_block
    x.step(deep=True)
    x.step(deep=True)
    return x


def register(w, n, owner, trades=True):
    """the chain gives number n to a new owner, in the next block"""
    s, at = w.state, w.chain.head + 1
    if n not in s.netuids:
        s.netuids.append(n)
    w.reg[n], s.owner[n], s.hot[n], s.big[n], s.big_owner[n] = at, owner, owner + 10_000, owner + 20_000, owner + 30_000
    for per in s.stake.values():
        per.pop(n, None)
    s.act[n] = at + 1 if trades else None
    s.pool[n] = {"tao": 700 * RAO, "a_in": 50_000 * RAO, "a_out": 60_000 * RAO, "burned": None, "protocol": None}
    s.stake[owner], s.stake[owner + 30_000] = {n: 20_000 * RAO}, {n: 40_000 * RAO}
    s.locks = [x for x in s.locks if x[1] != n]
    s.modes = {k: v for k, v in s.modes.items() if k[1] != n}
    w.chain.events.setdefault(at, []).append(event("NetworkAdded", n, 0))
    return at


def remove(w, n):
    s = w.state
    s.netuids.remove(n)
    for per in s.stake.values():
        per.pop(n, None)
    s.locks = [x for x in s.locks if x[1] != n]
    s.modes = {k: v for k, v in s.modes.items() if k[1] != n}
    w.chain.events.setdefault(w.chain.head + 1, []).append(event("NetworkRemoved", n))


def rounds(w, k=2):
    for _ in range(k):
        w.step(deep=True)


def test_a_new_subnet_has_its_first_values_without_a_new_start(w):
    before = set(w.live()["subnets"])
    at = register(w, 7, 1_070)
    assert w.step(deep=True)
    x = w.live()["subnets"]["7"]
    assert "7" not in before and x["reg"] == at and set(w.live()["subnets"]) == before | {"7"}
    assert x["show"]["v"] is not None and all(v["al"][0] is None and v["al"][1] for v in x["show"]["v"].values()), "a new subnet has no grade, and says so"
    r = {r.view.value: r for r in w.svc.outcome.results if r.sid == SubnetId(7, at)}
    assert len(r) == 4 and all(q.why_unrated == "new" for q in r.values()) and r["L30"].rug.value is not None
    assert w.minute() and w.prices()["subnets"]["7"]["reg"] == at


def test_a_new_subnet_without_trading_has_no_price_and_gets_one_when_it_begins(w):
    register(w, 7, 1_070, trades=False)
    rounds(w)
    assert w.show(7)["v"] is None or all(v["al"][0] is None for v in w.show(7)["v"].values())
    w.state.act[7] = w.chain.head + 1
    rounds(w)
    assert w.show(7)["pr"] == "0.0500" and w.show(7)["v"] is not None, w.show(7)


def test_a_removed_subnet_leaves_the_files_and_nobody_is_called(w):
    said = len(w.sent)
    remove(w, 3)
    rounds(w)
    assert "3" not in w.live()["subnets"] and len(w.live()["subnets"]) == 5
    assert w.minute() and "3" not in w.prices()["subnets"]
    assert not [x for x in w.sent[said:] if "SN3" in str(x)]


@pytest.mark.parametrize("gone_first", [False, True])
def test_a_number_that_is_given_again_shows_nothing_of_the_old_subnet(w, gone_first):
    old = w.show(2)
    old_wallets = {TR.ck(w.state.owner[2]), TR.ck(w.state.big_owner[2])}
    assert old["v"]["L"]["al"][0] is not None, "the old one had a score"
    if gone_first:
        remove(w, 2)
        rounds(w)
        assert "2" not in w.live()["subnets"]
    at = register(w, 2, 1_990)
    rounds(w, 3)
    x = w.live()["subnets"]["2"]
    assert x["reg"] == at and "held" not in x, "the last score of the old subnet is no last score of the new one"
    assert all(v["al"][0] is None for v in x["show"]["v"].values())
    mine = [r for r in w.svc.outcome.results if r.sid.netuid == 2]
    assert {r.sid for r in mine} == {SubnetId(2, at)} and all(r.why_unrated == "new" for r in mine)
    text = json.dumps([r.rug.rows for r in mine], default=str) + json.dumps([r.lock.rows for r in mine], default=str) + json.dumps([r.flow.rows for r in mine], default=str)
    assert not [a for a in old_wallets if a in text] and TR.ck(1_990) in text
    assert w.minute() and w.prices()["subnets"]["2"]["reg"] == at
    page = json.loads((w.out / "sn/2.json").read_text())
    if page["reg"] == at:
        assert not [a for a in old_wallets if a in json.dumps(page)]
    else:                                                        # its own page file is not due yet: nobody names the old one, and the page takes no file of another registration (pages/sub.js)
        assert "file" not in x and page["reg"] == REG
