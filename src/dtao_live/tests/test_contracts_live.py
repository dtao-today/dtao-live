"""Contracts a payment router pays into, in the service: the list of contracts from the chain, the rows after the update from 0.2.13, and the sales into a payout contract."""
from __future__ import annotations

import logging
from dataclasses import replace

import pytest
import xxhash

from dtao_live import contract_values as CV
from dtao_live import cycle as CY
from dtao_live.contracts import CONTRACT, PAYOUT
from dtao_live.detect import RULES, Swap, is_open
from dtao_live.model import RAO, Cls, Member, SubnetId, View
from dtao_live.owner_links import Era
from dtao_live.reads import Link, Pin, PinnedReader, ReadError, Subnet, prefix
from dtao_live.tests import test_db_reads as TR
from dtao_live.tests.pgtest import BOTH, connect
from dtao_live.tests.test_act_search import tao
from dtao_live.tests.test_rule_update import R, start_new
from dtao_live.tests.test_service import REG, World, acc, event, pay

BLACK = TR.ck(700)
SN1 = SubnetId(1, REG)
INFO, CODE = prefix("Contracts", "ContractInfoOf"), prefix("Contracts", "CodeInfoOf")


def info_key(who: int) -> str:
    return INFO + (xxhash.xxh64(TR.raw(who), seed=0).intdigest().to_bytes(8, "little") + TR.raw(who)).hex()


class Contracts:
    """the contracts of a fake node: account -> uploader of its code"""

    def __init__(self, state, monkeypatch, **who):
        self.who, self.down, self.asked = {int(k[1:]): v for k, v in who.items()}, False, 0
        keys, table = state.keys, state.table

        def listed(head):
            if head != INFO:
                return keys(head)
            self.asked += 1
            if self.down:
                raise ConnectionError("no answer")
            return sorted(map(info_key, self.who))

        def values(block):
            out = table(block)
            for c, up in self.who.items():
                h = bytes([c % 256]) * 32
                out |= {info_key(c): bytes([5 << 2]) + b"trie!" + h + b"rest", CODE + h.hex(): TR.raw(up) + b"deposit"}
            return out
        monkeypatch.setattr(state, "keys", listed)
        monkeypatch.setattr(state, "table", values)


# ---------------------------------------------------------------- the reads
def reader(state):
    from dtao_live.tests.test_db_reads import HEAD, Sub, h
    return PinnedReader(Link(lambda: Sub(state)), Pin(HEAD, h(HEAD)))


def test_the_list_of_contracts_and_the_uploader_of_a_code(monkeypatch):
    node = TR.Node()
    c = Contracts(node, monkeypatch, c700=42, c701=43)
    r = reader(node)
    assert CV.all_contracts(r) == {TR.ck(700), TR.ck(701)} and c.asked == 2, "two connections"
    assert CV.uploader(r, TR.ck(701)) == TR.ck(43) and CV.uploader(r, TR.ck(5)) is None
    asks = [(1, TR.ck(700), TR.HEAD), (1, TR.ck(5), TR.HEAD - 7)]
    assert CV.was_contract(r.link, asks) == dict(zip(asks, (True, False), strict=True))


def test_an_empty_list_and_two_answers_that_differ_are_no_list(monkeypatch):
    node = TR.Node()
    c = Contracts(node, monkeypatch, c700=42, c701=43)
    listed = node.keys
    monkeypatch.setattr(node, "keys", lambda head: listed(head)[: 1 if head == INFO and c.asked > 1 else None])
    with pytest.raises(ReadError, match="differ"):
        CV.all_contracts(reader(node))
    monkeypatch.setattr(node, "keys", lambda head: [INFO + "00" * 8] if head == INFO else listed(head))
    with pytest.raises(ReadError, match="another form"):
        CV.all_contracts(reader(node))
    monkeypatch.setattr(node, "keys", lambda head: [] if head == INFO else listed(head))
    with pytest.raises(ReadError, match="empty"):
        CV.all_contracts(reader(node))


# ---------------------------------------------------------------- the service
@pytest.fixture(params=BOTH)
def w(request, tmp_path, monkeypatch):
    """a database of 0.2.13: SN1 has the payment router R and the contract it pays through, both with two rows. The owner put 100 alpha into the contract"""
    monkeypatch.setattr(RULES, "REPEAT_MIN_DAYS", 0.0001)
    x = World(connect(request.param), tmp_path)
    x.contracts = Contracts(x.state, monkeypatch, c700=42)
    at = x.chain.head
    for off in (3, 40):
        pay(x, 1, 1001, 600, 5_000, at + off)
    pay(x, 1, 600, 700, 9_000, at + 45)
    pay(x, 1, 1001, 700, 100, at + 46)
    for i in range(10):
        pay(x, 1, 700, 800 + i, 10, at + 50 + i)
    x.source.points.apply_detection([Member(SN1, ck, cls, REG, None, "payout_router", ev, "made") for ck, ev in ((R, ((at + 3, 2), (at + 40, 2))), (BLACK, ((at + 45, 2),)))
                                     for cls in (Cls.ROUTER, Cls.CONTROLLED)], [], x.source.points.detect_cursor())
    x.at = at
    x.chain.head += 80
    return x


def rows(w, ck=BLACK):
    return [(m.cls, m.sign, tuple(b - w.at for b, _i in m.evidence)) for m in w.source.points.members(SN1) if m.coldkey == ck and is_open(m)]


def test_the_first_pass_makes_the_old_contract_a_payout_contract_and_the_second_changes_nothing(w, monkeypatch):
    start_new(w, monkeypatch, n1=[R])
    monkeypatch.setattr(CY, "SEARCH_MOST", 0)                                # nothing is due by the clock: the old row alone asks for the search
    assert w.step() and w.states.not_ok() == {}
    assert rows(w) == [(Cls.CONTROLLED, PAYOUT, (45, 59))] and {c for c, *_ in rows(w, R)} == {Cls.ROUTER, Cls.CONTROLLED}
    assert not {m.coldkey for m in w.source.points.members(SN1) if is_open(m) and m.cls in (Cls.PAID, Cls.PENDING)}, "whom it paid is in no set"
    assert w.source.points.contracts() == {BLACK} and w.source.points.uploaders() == {BLACK: TR.ck(42)}
    before = [r for r in w.source.points.members(SN1)]
    asked = w.contracts.asked
    w.svc.cycle = w.cycle()
    w.svc.__post_init__()
    assert w.step() and w.source.points.members(SN1) == before and w.contracts.asked == asked


@pytest.mark.parametrize(("src", "used", "shown"), [(1001, False, True), (1002, False, False), (1001, True, False)], ids=["the owner's TAO", "somebody else's", "older than our history"])
def test_who_uploaded_the_code_is_shown_and_decides_nothing(w, monkeypatch, src, used, shown):
    monkeypatch.setattr(CY, "was_used", lambda _link, wallets: dict.fromkeys(wallets, used))
    start_new(w, monkeypatch, n1=[R])
    tao(w, src, 42, w.chain.head + 1)
    tao(w, 1001, 42, w.chain.head + 2)
    w.step(deep=True)
    got = CV.uploads(w.source, w.source.points.members(SN1), w.chain.head, {})
    assert got == ({BLACK: {"by": TR.ck(42), "from": TR.ck(1001), "block": w.chain.head - 9}} if shown else {}) and rows(w)[0][1] == PAYOUT


def test_what_the_owner_put_in_is_no_sale_yet_and_followed(w, monkeypatch):
    """rules 7.4: until 7.2 the entry counted as sold; now the alpha counts when somebody sells it"""
    start_new(w, monkeypatch, n1=[R])
    w.step(deep=True)
    b = w.source.bundle(SN1, w.chain.head)
    assert b.transfer_tao[w.at + 46, 2] == 5 and "ledger" not in b.missing                              # `pay` writes 5 rao as the value
    for view in (View.L30, View.K30):
        flow = next(r for r in w.svc.outcome.results if r.sid == SN1 and r.view is view).flow
        assert flow.value == 0 and flow.parts["tao_own_sold"] == flow.parts["tao_sold_by_others"] == 0
        assert b.ledgers[view is View.L30].totals.held >= 100 * RAO


def test_a_contract_that_is_gone_from_the_chain_stays_and_without_an_answer_nothing_changes(w, monkeypatch, caplog):
    start_new(w, monkeypatch, n1=[R])
    w.step(deep=True)
    kept = rows(w)
    w.contracts.who.clear()
    w.step(deep=True)
    assert rows(w) == kept and w.source.points.contracts() == {BLACK}
    w.contracts.down = True
    with caplog.at_level(logging.WARNING, "dtao.cycle"):
        w.step(deep=True)
    assert rows(w) == kept and any("the list of contracts was not read" in r.getMessage() for r in caplog.records)


def proxy(name, **who):
    more = {"disambiguation_index": 0} if name == "PureCreated" else {"delay": 0}
    return {"extrinsic_idx": 3, "event": {"module_id": "Proxy", "event_id": name, "attributes": who | {"proxy_type": {"Any": None}} | more}}


def test_from_which_block_an_owner_key_was_one(w):
    """the owner account, the holder of an Any proxy on it when it is a pure proxy, and the coldkey of the owner hotkey"""
    at, src = w.chain.head, w.source
    hot, other = TR.ck(2001), TR.ck(2002)
    for block, e in ((at + 1, event("SubnetOwnerHotkeySet", 1, acc(2002))), (at + 5, event("SubnetOwnerHotkeySet", 1, acc(2001))), (at + 3, proxy("PureCreated", pure=acc(1001), who=acc(31))),
                     (at + 4, proxy("ProxyAdded", delegator=acc(1001), delegatee=acc(32))), (at + 9, proxy("ProxyRemoved", delegator=acc(1001), delegatee=acc(32)))):
        w.chain.events.setdefault(block, []).append(e)
    w.chain.head += 10
    w.step(deep=True)
    hi, swaps = w.chain.head, [Swap(at + 7, 1, TR.ck(32), TR.ck(33))]
    s, own = Subnet(SN1, TR.ck(1001), hot, REG, TR.ck(41)), [Era(1, REG, REG, None, frozenset({TR.ck(1001)}))]
    got = src.key_spans(s, swaps, hi, own)
    assert got == {TR.ck(31): [(at + 3, None)], TR.ck(32): [(at + 4, at + 9)], TR.ck(33): [(at + 7, at + 9)], TR.ck(41): [(at + 5, None)]}
    assert TR.ck(41) not in src.key_spans(replace(s, owner_hotkey=TR.ck(2009)), (), hi, own), "nothing says how it became the owner hotkey"
    assert src.key_spans(replace(s, owner_hotkey=other), (), at + 2, own)[TR.ck(41)] == [(at + 1, None)] and src.key_spans(s, (), at, own)[TR.ck(41)] == [(REG, None)]
    two = [replace(own[0], end=at + 6), Era(1, REG, at + 6, None, frozenset({TR.ck(50)}))]
    got = src.key_spans(replace(s, owner_coldkey=TR.ck(50)), (), hi, two)
    assert got[TR.ck(31)] == [(at + 3, at + 6)] and got[TR.ck(41)] == [(at + 5, None)], "the proxies of the owner before count up to the change; the owner hotkey stays what it is"


def test_from_which_block_an_owner_key_was_one_after_its_swaps(w):
    """a payee is named by its hotkey, then it swaps its hotkey twice and its coldkey: the block that named it is found all the same"""
    at, src = w.chain.head, w.source
    def swap(old, new, **more):
        """these events name their fields on the chain"""
        return {"extrinsic_idx": 2, "event": {"module_id": "SubtensorModule", "event_id": "HotkeySwappedOnSubnet" if more else "HotkeySwapped",
                                              "attributes": {"coldkey": acc(41), "old_hotkey": acc(old), "new_hotkey": acc(new)} | more}}
    for block, e in ((at + 1, event("SubnetOwnerHotkeySet", 1, acc(2009))), (at + 2, event("SubnetOwnerHotkeySet", 1, acc(2001))), (at + 4, swap(2001, 2002)),
                     (at + 5, swap(2002, 2003, netuid=1)), (at + 6, swap(2003, 2004, netuid=3)),
                     # named again, then another one, whose holder no event tells, then it again
                     *((at + b, event("SubnetOwnerHotkeySet", 1, acc(hot))) for b, hot in ((12, 2003), (14, 2009), (16, 2003)))):
        w.chain.events.setdefault(block, []).append(e)
    w.chain.head += 20
    w.step(deep=True)
    hi, s = at + 11, Subnet(SN1, TR.ck(1001), TR.ck(2003), REG, TR.ck(41))
    own = [Era(1, REG, REG, None, frozenset({TR.ck(1001)}))]
    assert src.key_spans(s, (), hi, own) == src.key_spans(replace(s, owner_hotkey=TR.ck(2002)), (), at + 4, own) == {TR.ck(41): [(at + 2, None)]}
    assert src.owner_hotkeys(s, hi) == {TR.ck(2009): [(at + 1, at + 2)], TR.ck(2001): [(at + 2, at + 4)], TR.ck(2002): [(at + 4, at + 5)], TR.ck(2003): [(at + 5, None)]}
    never = replace(s, sid=replace(SN1, reg_block=at + 3))
    assert src.owner_hotkeys(never, hi) == {TR.ck(2001): [(at + 3, at + 4)], TR.ck(2002): [(at + 4, at + 5)], TR.ck(2003): [(at + 5, None)]}, "never named: back through its names"
    assert src.key_spans(replace(s, owner_hotkey=TR.ck(2004)), (), hi, own)[TR.ck(41)] == [(at + 2, at + 2)], "that swap was on another subnet: nothing says how this one became the owner hotkey"
    got = src.key_spans(replace(s, hotkey_coldkey=TR.ck(42)), [Swap(at + 8, 1, TR.ck(41), TR.ck(42))], hi, own)
    assert got == {TR.ck(41): [(at + 2, None)], TR.ck(42): [(at + 8, None)]}, "the key it had when it was named, and the one it has now"
    assert src.key_spans(s, (), w.chain.head, own) == {TR.ck(41): [(at + 16, None), (at + 2, at + 14)]}
    assert src.key_spans(replace(s, owner_hotkey=TR.ck(2009), hotkey_coldkey=TR.ck(43)), (), at + 15, own) == {TR.ck(43): [(at + 14, None), (at + 1, at + 2)], TR.ck(41): [(at + 2, at + 14)]}


def test_an_ordinary_wallet_the_router_pays_is_none(w, monkeypatch):
    w.contracts.who.clear()
    w.contracts.who[701] = 42
    start_new(w, monkeypatch, n1=[R])
    w.step(deep=True)
    assert not [r for r in rows(w) if r[0] in (Cls.CONTROLLED, Cls.ROUTER)] and w.source.points.contracts() == {TR.ck(701)}


def test_an_empty_first_list_is_no_answer_and_ends_no_link(w, monkeypatch):
    who = dict(w.contracts.who)
    w.contracts.who.clear()
    start_new(w, monkeypatch, n1=[R])
    w.step(deep=True)
    assert rows(w)[0][:2] == (Cls.CONTROLLED, PAYOUT) and w.svc.cycle.contracts is None and w.states.not_ok() == {}
    w.contracts.who.update(who)
    w.step(deep=True)
    assert rows(w)[0][:2] == (Cls.CONTROLLED, PAYOUT) and w.svc.cycle.contracts == {BLACK}


def test_a_silent_archive_is_asked_once_an_hour_and_holds_up_no_score(w, monkeypatch):
    asked = []
    for name in ("was_contract", "who_uploaded"):
        monkeypatch.setattr(CY, name, lambda _link, asks, name=name: asked.append(name) or (_ for _ in ()).throw(ReadError("the archive does not answer")))
    start_new(w, monkeypatch, n1=[R])
    assert w.step(deep=True) and w.states.not_ok() == {} and asked == ["was_contract", "who_uploaded"]
    assert rows(w)[0][:2] == (Cls.CONTROLLED, PAYOUT) and w.svc.cycle.open_contracts == {1: [(BLACK, w.at + 45)]}, "it was one by its old row"
    for _ in range(4):
        assert w.step(blocks=5, seconds=60)
    assert len(asked) == 2, "the other scores of the hour ask nothing"
    monkeypatch.undo()
    monkeypatch.setattr(RULES, "REPEAT_MIN_DAYS", 0.0001)
    w.contracts = Contracts(w.state, monkeypatch, c700=42)
    w.now += 3700
    for _ in range(3):
        w.step(deep=True)
    assert w.svc.cycle.open_contracts == {} and w.source.points.contract_reads() == {f"{BLACK}|{w.at + 45}": True} and w.source.points.uploaders() == {BLACK: TR.ck(42)}


def test_the_contract_of_a_new_router_with_few_payees_is_an_ordinary_wallet_of_the_owner_side(w, monkeypatch):
    monkeypatch.setattr("dtao_live.payout_status.WALLETS", 11)
    start_new(w, monkeypatch, n1=[R])
    w.step(deep=True)
    assert rows(w) == [(Cls.CONTROLLED, CONTRACT, (45,))]
    paid = {m.coldkey for m in w.source.points.members(SN1) if is_open(m) and m.cls in (Cls.PAID, Cls.PENDING)}
    assert paid == {TR.ck(800 + i) for i in range(10)}
    pay(w, 1, 700, 850, 10, w.chain.head + 3)
    w.step(deep=True)
    assert rows(w) == [(Cls.CONTROLLED, PAYOUT, (45, w.chain.head - 7 - w.at))]
    assert not {m.coldkey for m in w.source.points.members(SN1) if is_open(m) and m.cls in (Cls.PAID, Cls.PENDING)}
