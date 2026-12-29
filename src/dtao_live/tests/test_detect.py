"""detect_live / detect_deep on small hand-made histories: each test is one sentence of RULES_FINAL section 10."""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import replace

import pytest
from scalecodec.utils.ss58 import ss58_encode

from dtao_live.detect import TAO_ONLY, OwnerChange, OwnerRead, Swap, apply, detect_live, is_open, owner_proxy_keys
from dtao_live.detect_signs import SignInputs, detect_deep
from dtao_live.former_owner import HOLDS
from dtao_live.model import RAO, Cls, Kind, Member, Move, SubnetId, TaoTransfer
from dtao_live.owner_links import Owners, Seen

SID = SubnetId(7, 100)
DAY = 7200
HI = 2_000_000


def key(n: int) -> str:
    return ss58_encode(bytes([n]) * 32, 42)


OWNER, A, B, C, D, NEW, ROUTER, OTHER = (key(n) for n in range(1, 9))


class Chain:
    def __init__(self) -> None:
        self.m: list[Move] = []
        self.t: list[TaoTransfer] = []
        self.reads: dict[str, bool] = {}

    def send(self, block: int, src: str, dst: str, alpha: float, miner: bool | None = False, sid: SubnetId = SID) -> Chain:
        i, a = len(self.m), int(alpha * RAO)
        self.m.append(Move(sid, block, i, src, "h", Kind.XFER_OUT, a, None, dst))
        self.m.append(Move(sid, block, i, dst, "h", Kind.XFER_IN, a, None, src))
        if miner is not None:
            self.reads[f"{sid.netuid}|{dst}|{block}"] = miner
        return self

    def trade(self, block: int, ck: str, kind: Kind, alpha: float, sid: SubnetId = SID) -> Chain:
        self.m.append(Move(sid, block, len(self.m), ck, "h", kind, int(alpha * RAO), int(alpha * RAO / 10)))
        return self

    def tao(self, block: int, src: str, dst: str, amount: float) -> Chain:
        self.t.append(TaoTransfer(block, 10_000 + len(self.t), src, dst, int(amount * RAO)))
        return self

    def moves(self, sid: SubnetId, cks: Iterable[str] | None, lo: int, hi: int) -> list[Move]:
        want = None if cks is None else set(cks)
        return [m for m in self.m if m.sid == sid and lo < m.block <= hi and (want is None or m.coldkey in want)]

    def alpha_from(self, cks: Iterable[str]) -> dict[str, list[tuple[int, int, str]]]:
        return {ck: [(m.sid.netuid, m.block, m.peer) for m in self.m if m.coldkey == ck and m.kind is Kind.XFER_IN and m.peer] for ck in cks}

    def acts_on(self, cks: Iterable[str]) -> dict[str, dict[int, int]]:
        own = (Kind.BUY, Kind.SELL, Kind.XFER_OUT)
        return {ck: {n: min(m.block for m in self.m if m.coldkey == ck and m.sid.netuid == n and m.kind in own)
                     for n in {m.sid.netuid for m in self.m if m.coldkey == ck and m.kind in own}} for ck in cks}

    def tao_of(self, cks: Iterable[str], lo: int, hi: int) -> list[TaoTransfer]:
        want = set(cks)
        return [t for t in self.t if lo < t.block <= hi and (t.src in want or t.dst in want)]


def seed(*extra: tuple[str, Cls, str]) -> list[Member]:
    return [Member(SID, OWNER, Cls.OWNER_KEY, 100, source="H0"), *(Member(SID, ck, cls, 100, None, sign, source="H0") for ck, cls, sign in extra)]


def owner(changes: tuple[OwnerChange, ...] | None = (), swaps: tuple[Swap, ...] | None = (), *keys: str) -> OwnerRead:
    return OwnerRead(frozenset(keys or (OWNER,)), changes, swaps)


def live(c: Chain, rows: list[Member], lo: int = 1000, hi: int = HI, own: OwnerRead | None = None, **kw):
    return detect_live(SID, lo, hi, rows, own or owner(), c.moves, miner_reads=c.reads, **kw)


def classes(rows: Iterable[Member]) -> dict[str, set[Cls]]:
    out: dict[str, set[Cls]] = {}
    for m in rows:
        if is_open(m):
            out.setdefault(m.coldkey, set()).add(m.cls)
    return out


# ---------------------------------------------------------------- detect_live
def test_a_direct_payment_is_paid_at_once_with_its_act():
    c = Chain().send(1500, OWNER, A, 5)
    d = live(c, seed())
    assert [(m.coldkey, m.cls, m.from_block, m.evidence, m.sign) for m in d.new] == [(A, Cls.PAID, 1500, ((1500, 0),), "direct_payment")]


def test_a_payout_to_a_registered_miner_is_no_payment():
    assert live(Chain().send(1500, OWNER, A, 5, miner=True), seed()).new == []


def test_a_missing_miner_read_is_pending_and_asked_for():
    d = live(Chain().send(1500, OWNER, A, 5, miner=None), seed())
    assert [m.cls for m in d.new] == [Cls.PENDING]
    assert [(n.kind, n.coldkey, n.block) for n in d.needs] == [("miner_read", A, 1500)]


def test_an_unread_act_of_a_wallet_that_is_paid_anyway_does_not_count_silently():
    c = Chain().send(1500, OWNER, A, 5).send(1600, OWNER, A, 1, miner=None)
    rows = apply(seed(), live(c, seed()))
    assert {(m.cls, m.evidence, m.sign) for m in rows if m.coldkey == A} == {
        (Cls.PAID, ((1500, 0),), "direct_payment"), (Cls.PENDING, ((1600, 2),), "unsettled_miner_read")}
    for miner, acts in ((True, {(1500, 0)}), (False, {(1500, 0), (1600, 2)})):                   # the read arrives: the open row goes
        c.reads[f"7|{A}|1600"] = miner
        after = apply(rows, live(c, rows, lo=HI, hi=HI + 100))
        assert classes(after)[A] == {Cls.PAID}
        assert {e for m in after if is_open(m) and m.coldkey == A for e in m.evidence} == acts


def test_an_unread_pass_on_that_could_free_the_cap_leaves_the_next_receiver_open():
    c = Chain().send(1500, OWNER, A, 5).send(1600, A, B, 5, miner=None).send(1700, A, C, 3)
    assert classes(live(c, seed()).new) == {A: {Cls.PAID}, B: {Cls.PENDING}, C: {Cls.PENDING}}


def test_a_payers_returns_come_off_what_it_can_pass_on():
    c = Chain().send(1500, OWNER, A, 5).send(1600, A, B, 2).send(1700, A, C, 2).send(1800, A, OWNER, 3)
    assert C not in classes(live(c, seed()).new)


def test_archive_index_counts_only_the_archive_names():
    from dtao_live.detect import archive_index
    names = ["System.ExtrinsicSuccess", "Balances.Transfer", "Balances.Withdraw", "SubtensorModule.StakeRemoved", "SubtensorModule.StakeTransferred"]
    assert archive_index(names) == [None, 0, None, 1, 2]


def test_a_pending_wallet_is_settled_when_the_read_arrives():
    c = Chain().send(1500, OWNER, A, 5, miner=None)
    rows = apply(seed(), live(c, seed()))
    c.reads[f"7|{A}|1500"] = False
    assert classes(apply(rows, live(c, rows, lo=HI, hi=HI + 100)))[A] == {Cls.PAID}


def test_a_wallet_that_returned_everything_is_not_paid():
    c = Chain().send(1500, OWNER, A, 5)
    rows = apply(seed(), live(c, seed(), hi=1700))
    c.send(1800, A, OWNER, 5)
    d = live(c, rows, lo=1700)
    assert [(m.coldkey, m.to_block) for m in d.closed] == [(A, 1800)]
    assert A not in classes(apply(rows, d))


def test_pass_on_is_one_step_and_capped_by_the_alpha_received():
    c = Chain().send(1500, OWNER, A, 5).send(1600, A, B, 5).send(1700, A, C, 3).send(1800, B, D, 5)
    got = classes(live(c, seed()).new)
    assert got == {A: {Cls.PAID}, B: {Cls.PASSED_ON}}                    # C: the cap was used up by B; D: a second step


def test_what_a_payer_sent_before_its_first_receipt_links_nothing():
    assert B not in classes(live(Chain().send(1400, A, B, 5).send(1500, OWNER, A, 5), seed()).new)


def test_a_router_payout_is_no_payment():
    c = Chain().send(1500, ROUTER, A, 5)
    assert live(c, seed((ROUTER, Cls.ROUTER, "payout_router"))).new == []


def test_an_owner_coldkey_swap_carries_the_history():
    c = Chain().send(500, OWNER, A, 5).send(1800, NEW, B, 5)
    rows = [*seed(), Member(SID, A, Cls.PAID, 500, None, "direct_payment", ((500, 0),), "H0")]
    own = owner((OwnerChange(1700, OWNER, NEW),), (Swap(1650, 3, OWNER, NEW),), NEW)
    d = live(c, rows, own=own)
    assert classes(apply(rows, d)) == {OWNER: {Cls.OWNER_KEY}, NEW: {Cls.OWNER_KEY}, A: {Cls.PAID}, B: {Cls.PAID}}
    assert [(m.from_block, m.evidence) for m in d.new if m.coldkey == NEW] == [(1650, ((1650, 3),))]


def test_an_owner_change_without_a_swap_is_a_fresh_start():
    c = Chain().send(500, OWNER, A, 5)
    rows = [*seed((B, Cls.CONTROLLED, "first_tao")), Member(SID, A, Cls.PAID, 500, None, "direct_payment", ((500, 0),), "H0")]
    after = apply(rows, live(c, rows, own=owner((OwnerChange(1700, OWNER, NEW),), (), NEW)))
    assert classes(after) == {NEW: {Cls.OWNER_KEY}}
    assert {m.to_block for m in after if m.coldkey in (OWNER, B)} == {1700}


def test_an_owner_change_with_the_swap_list_unread_is_not_settled():
    rows = seed()
    d = live(Chain(), rows, own=owner((OwnerChange(1700, OWNER, NEW),), None, OWNER, NEW))
    assert classes(apply(rows, d)) == {OWNER: {Cls.OWNER_KEY}, NEW: {Cls.PENDING}}
    assert "coldkey_swaps" in d.not_evaluated


def test_a_swap_of_a_paid_wallet_carries_the_link():
    c = Chain().send(1500, OWNER, A, 5)
    assert classes(live(c, seed(), own=owner((), (Swap(1700, 1, A, B),))).new)[B] == {Cls.PAID}


def test_a_miner_paid_in_tao_only_is_listed_and_its_absence_of_input_is_named():
    c = Chain().tao(1500, OWNER, A, 1)
    d = live(c, seed(), tao_transfers=c.tao_of, mined=frozenset({A}))
    assert [(m.cls, m.sign) for m in d.new] == [(Cls.PAID, "owner_tao_payment")]
    assert "tao_paid_miners" in live(c, seed()).not_evaluated


def test_a_swap_carries_the_link_of_a_miner_paid_in_tao_only():
    """10.18 T-b: ANY linked wallet. The new key keeps the sign, so its cap stays 0; a swap before the payment carries nothing"""
    c = Chain().tao(1500, OWNER, A, 1).tao(1500, OWNER, D, 1)
    kw = dict(tao_transfers=c.tao_of, mined=frozenset({A, D}), own=owner((), (Swap(1200, 1, D, OTHER), Swap(1600, 1, A, B), Swap(2500, 1, B, C))))
    rows = apply(seed(), live(c, seed(), hi=2000, **kw))
    assert {m.coldkey: (m.cls, m.sign, m.from_block) for m in rows if m.coldkey != OWNER} == {
        A: (Cls.PAID, TAO_ONLY, 1500), D: (Cls.PAID, TAO_ONLY, 1500), B: (Cls.PAID, TAO_ONLY, 1600)}
    d = live(c, rows, lo=2000, hi=3000, **kw)                  # the next range adds the next key only, and closes nothing
    assert [(m.coldkey, m.sign, m.from_block) for m in d.new] == [(C, TAO_ONLY, 2500)] and d.closed == []


def test_a_new_key_with_its_own_alpha_link_keeps_that_one():
    c = Chain().tao(1500, OWNER, A, 1).send(1700, OWNER, B, 5)
    d = live(c, seed(), tao_transfers=c.tao_of, mined=frozenset({A}), own=owner((), (Swap(1600, 1, A, B),)))
    assert {m.coldkey: m.sign for m in d.new} == {A: TAO_ONLY, B: "direct_payment"}


def test_the_next_range_leaves_a_paid_miner_and_a_miner_that_returned_everything_as_they_are():
    c = Chain().send(1500, OWNER, A, 5).tao(1600, OWNER, A, 1).send(1500, OWNER, B, 5).send(1700, B, OWNER, 5).tao(1600, OWNER, B, 1)
    kw = dict(tao_transfers=c.tao_of, mined=frozenset({A, B}))
    rows = apply(seed(), live(c, seed(), hi=2000, **kw))
    d = live(c, rows, lo=2000, hi=3000, **kw)
    assert d.new == d.closed == []
    assert {k: v for k, v in classes(rows).items() if k != OWNER} == {A: {Cls.PAID}}


def test_what_a_new_key_returns_counts_for_the_old_key_in_a_later_range():
    c = Chain().send(1500, OWNER, A, 5).send(3500, B, OWNER, 5)
    rows, swap = seed(), Swap(1700, 1, A, B)
    for lo in (1000, 2000, 3000):
        rows = apply(rows, live(c, rows, lo=lo, hi=lo + 1000, own=owner((), (swap,))))
    assert classes(rows) == {OWNER: {Cls.OWNER_KEY}}


def test_a_transfer_out_before_the_payment_in_the_same_block_links_nothing():
    assert B not in classes(live(Chain().send(1500, A, B, 5).send(1500, OWNER, A, 5), seed()).new)


def test_each_key_of_a_swap_chain_starts_at_its_own_swap():
    c = Chain().send(1500, OWNER, A, 5)
    d = live(c, seed(), own=owner((), (Swap(1700, 1, A, B), Swap(1800, 1, B, C))))
    assert {m.coldkey: m.from_block for m in d.new} == {A: 1500, B: 1700, C: 1800}


def test_a_late_settled_link_starts_at_its_act():
    c = Chain().send(1500, OWNER, A, 5, miner=None)
    rows = apply(seed(), live(c, seed()))
    c.reads[f"7|{A}|1500"] = False
    assert [(m.cls, m.from_block) for m in live(c, rows, lo=HI, hi=HI + 100).new] == [(Cls.PAID, 1500)]


def _former_owner_stays(c: Chain) -> list[Member]:
    """OWNER -> NEW at 1700 without a swap, and OWNER still holds today's owner hotkey; the rows after that range"""
    return apply(seed(), live(c, seed(), hi=1900, own=owner((OwnerChange(1700, OWNER, NEW),), (), NEW, OWNER)))


def test_a_former_owner_that_holds_the_owner_hotkey_is_an_owner_key_from_the_change_on_only():
    c = Chain().send(500, OWNER, A, 5).send(1800, OWNER, D, 5).send(1850, A, OWNER, 1)
    rows = _former_owner_stays(c)
    assert classes(rows) == {NEW: {Cls.OWNER_KEY}, OWNER: {Cls.OWNER_KEY}, D: {Cls.PAID}}       # what it paid before links nobody
    assert [(m.from_block, m.to_block, m.sign) for m in rows if m.coldkey == OWNER] == [(100, 1700, ""), (1700, None, HOLDS)]
    later = apply(rows, live(c, rows, lo=1900, own=owner((), (), NEW, OWNER), rebuild=True))
    assert classes(later) == classes(rows)                     # and later ranges know it from the row


@pytest.mark.parametrize("nobody", [ss58_encode(bytes(32), 42), ss58_encode(b"modl" + bytes(28), 42)])
def test_an_account_without_a_key_is_never_an_owner_key(nobody: str):
    """10.13: nobody controls it. A row that says so ends, what came from it links nobody, and a caller that still names it opens nothing"""
    c = Chain().send(500, nobody, A, 5).send(600, OWNER, D, 5).tao(400, nobody, B, 1).send(700, nobody, B, 5)
    rows = seed((nobody, Cls.OWNER_KEY, ""))
    assert "first_tao" not in [m.sign for m in deep(c, rows).new]
    d = live(c, rows, own=owner((), (), OWNER, nobody))
    rows = apply(rows, d)
    assert classes(rows) == {OWNER: {Cls.OWNER_KEY}, D: {Cls.PAID}} and d.side_changed
    again = live(c, rows, lo=HI, hi=HI + 100, own=owner((), (), OWNER, nobody))
    assert again.new == again.closed == [] and not again.side_changed


def test_a_second_change_starts_the_former_owner_that_still_holds_the_hotkey_again():
    c = Chain().send(1800, OWNER, D, 5)
    rows = _former_owner_stays(c)
    rows = apply(rows, live(c, rows, lo=1900, own=owner((OwnerChange(2500, NEW, B),), (), B, OWNER)))
    assert classes(rows) == {B: {Cls.OWNER_KEY}, OWNER: {Cls.OWNER_KEY}}
    assert [m.from_block for m in rows if m.coldkey == OWNER and is_open(m)] == [2500]


def test_a_repeated_range_over_the_change_opens_nothing_twice():
    c = Chain().send(500, OWNER, A, 5).send(1800, OWNER, D, 5)
    rows = _former_owner_stays(c)
    d = live(c, rows, hi=1900, own=owner((OwnerChange(1700, OWNER, NEW),), (), NEW, OWNER))
    assert not d.new and not d.closed


def test_control_signs_do_not_use_what_a_former_owner_did_before_the_change():
    after = Chain().send(1800, OWNER, A, 5).send(1800 + 30 * DAY, OWNER, A, 5)
    assert [m.sign for m in deep(after, _former_owner_stays(after)).new] == ["repeat_owner_transfers"]
    before = Chain().send(500, OWNER, A, 5).send(1800, OWNER, A, 5).send(1800 + 30 * DAY, OWNER, A, 5)
    assert not deep(before, _former_owner_stays(before)).new   # the alpha of 500 is alpha from somebody else
    tao = Chain().tao(1750, OWNER, B, 1).send(1800, OWNER, B, 5)
    assert [m.sign for m in deep(tao, _former_owner_stays(tao)).new] == ["first_tao"]
    old_tao = Chain().tao(500, OWNER, B, 1).send(1800, OWNER, B, 5)
    assert not deep(old_tao, _former_owner_stays(old_tao)).new


def test_a_key_of_the_former_owner_that_acts_for_the_new_one_is_an_owner_key_and_the_former_side_is_in_no_set():
    """10.17 + T-a: OWNER -> NEW without a swap; B, a key of both, counts for its whole life; what only the former owner linked is gone"""
    c = Chain().send(500, OWNER, A, 5).send(600, B, D, 5)
    rows = [*seed((B, Cls.OWNER_KEY, ""), (C, Cls.CONTROLLED, "first_tao")), Member(SID, A, Cls.PAID, 500, None, "direct_payment", ((500, 0),), "H0")]
    d = live(c, rows, own=owner((OwnerChange(1700, OWNER, NEW),), (), NEW, B))
    assert classes(apply(rows, d)) == {NEW: {Cls.OWNER_KEY}, B: {Cls.OWNER_KEY}, D: {Cls.PAID}}
    assert {m.coldkey: m.to_block for m in d.closed} == {OWNER: 1700, C: 1700, A: 1700}


def test_every_any_proxy_of_a_pure_owner_account_is_an_owner_key():
    """a pure proxy account has no key: who holds an Any proxy on it controls it. On an ordinary account no proxy is one"""
    standing = [(A, "Any"), (B, "Staking"), (C, "Owner"), (D, "Any"), (D, "Staking")]
    assert owner_proxy_keys(standing, pure=True) == {A, D}
    assert owner_proxy_keys(standing, pure=False) == set() == owner_proxy_keys([], pure=True)


def test_a_new_controller_of_the_owner_account_counts_for_its_whole_life_after_a_swap_too():
    """10.17 + T-a: OWNER is swapped to NEW, B controls NEW: the history carries on, and what B paid before is a payment by the owner side"""
    c = Chain().send(500, OWNER, A, 5).send(600, B, D, 5)
    rows = [*seed(), Member(SID, A, Cls.PAID, 500, None, "direct_payment", ((500, 0),), "H0")]
    d = live(c, rows, own=owner((OwnerChange(1700, OWNER, NEW),), (Swap(1700, 1, OWNER, NEW),), NEW, B))
    assert classes(apply(rows, d)) == {OWNER: {Cls.OWNER_KEY}, NEW: {Cls.OWNER_KEY}, B: {Cls.OWNER_KEY}, A: {Cls.PAID}, D: {Cls.PAID}}


def test_an_old_swap_of_the_same_pair_is_not_this_owner_change():
    own = owner((OwnerChange(60_000, OWNER, NEW, still_old=50_000),), (Swap(200, 1, OWNER, NEW),), NEW)
    assert classes(apply(seed(), live(Chain(), seed(), lo=50_000, own=own))) == {NEW: {Cls.OWNER_KEY}}


def test_a_row_is_closed_on_its_own_subnet_only():
    c = Chain().send(1500, OWNER, A, 5)
    rows = apply(seed(), live(c, seed(), hi=1700))
    other = [Member(SubnetId(8, 100), m.coldkey, m.cls, m.from_block, None, m.sign, m.evidence, m.source) for m in rows]
    c.send(1800, A, OWNER, 5)
    assert [m for m in apply(rows + other, live(c, rows + other, lo=1700)) if m.sid.netuid == 8] == other


def test_short_ranges_equal_one_long_range_with_miners_and_swaps():
    c = (Chain().send(1500, OWNER, A, 5).tao(1550, OWNER, A, 1).send(1600, A, B, 2).tao(1700, OWNER, C, 1).send(2500, OWNER, D, 4).tao(2550, OWNER, D, 1)
         .send(2700, D, OWNER, 4).send(3500, NEW, OWNER, 3).tao(4100, A, OTHER, 1).send(5200, NEW, OTHER, 1))
    swaps = (Swap(3000, 1, A, NEW),)
    kw = dict(tao_transfers=c.tao_of, mined=frozenset({A, C, D, OTHER}))
    one = apply(seed(), live(c, seed(), hi=6000, own=owner((), swaps), **kw))
    rows = seed()
    for lo in range(1000, 6000, 250):
        rows = apply(rows, live(c, rows, lo=lo, hi=lo + 250, own=owner((), tuple(x for x in swaps if x.block <= lo + 250)), **kw))
    assert classes(rows) == classes(one)


def test_many_short_ranges_end_with_the_same_open_rows_as_one():
    c = (Chain().send(1500, OWNER, A, 5).send(1600, A, B, 2).send(2500, OWNER, A, 4).send(2600, A, OWNER, 3).send(3500, A, C, 9).send(4500, OWNER, B, 1)
         .send(5500, B, OWNER, 1).send(5600, C, A, 1))
    one = apply(seed(), live(c, seed(), hi=6000))
    rows = seed()
    for lo in range(1000, 6000, 500):
        rows = apply(rows, live(c, rows, lo=lo, hi=lo + 500))

    def view(ms):
        return {(ck, frozenset(cls), frozenset(e for m in ms if is_open(m) and m.coldkey == ck for e in m.evidence)) for ck, cls in classes(ms).items()}
    assert view(rows) == view(one)


# ---------------------------------------------------------------- detect_deep
FULL = SignInputs(registered={}, big_miners=frozenset(), exchanges=frozenset(),
                  first_trade=lambda ks: {}, slow_price=lambda n, reg, b: 0.5)


def given(**kw) -> SignInputs:
    return SignInputs(**{f: getattr(FULL, f) for f in FULL.__slots__} | kw)


def side_rows(d) -> list[Member]:
    return [m for m in d.new if m.cls is Cls.CONTROLLED]


def owners_of(rows: Iterable[Member], swaps: tuple[Swap, ...] = (), hi: int = HI) -> Owners:
    """the first owner key of each subnet is its owner account"""
    own = {m.sid: m.coldkey for m in reversed(list(rows)) if m.cls is Cls.OWNER_KEY and is_open(m)}
    return Owners([Seen(s.netuid, s.reg_block, hi, ck) for s, ck in own.items()], (), swaps, hi)


def deep(c: Chain, rows: list[Member], x: SignInputs = FULL, swaps: tuple[Swap, ...] = ()):
    if x.slow_price:
        x = replace(x, owners=x.owners or owners_of(rows), alpha_from=c.alpha_from, acts_on=c.acts_on)
    return detect_deep(SID, HI, rows, swaps, c.moves, c.tao_of, miner_reads=c.reads, inputs=x)


def test_owner_alpha_sent_twice_a_month_apart_and_nothing_else_is_control():
    c = Chain().send(2000, OWNER, A, 5).send(2000 + 30 * DAY, OWNER, A, 5)
    d = deep(c, seed())
    assert [(m.coldkey, m.cls, m.sign, m.from_block) for m in d.new] == [(A, Cls.CONTROLLED, "repeat_owner_transfers", 2000 + 30 * DAY)]
    assert d.side_changed


def test_less_than_a_month_or_other_alpha_is_no_control():
    assert deep(Chain().send(2000, OWNER, A, 5).send(1999 + 30 * DAY, OWNER, A, 5), seed()).new == []
    assert deep(Chain().send(2000, OWNER, A, 5).send(2000 + 30 * DAY, OWNER, A, 5).trade(3000, A, Kind.BUY, 1), seed()).new == []


def test_miner_payouts_make_no_repeat_sign():
    assert deep(Chain().send(2000, OWNER, A, 5, miner=True).send(2000 + 30 * DAY, OWNER, A, 5), seed()).new == []


@pytest.mark.parametrize("sign", ["repeat_owner_transfers", "first_tao"])
def test_an_exchange_wallet_is_never_controlled(sign):
    c = Chain().tao(1900, OWNER, A, 1).send(2000, OWNER, A, 5).send(2000 + 30 * DAY, OWNER, A, 5)
    assert side_rows(deep(c, seed())) != [] and side_rows(deep(c, seed(), given(exchanges=frozenset({A})))) == []
    assert [m.coldkey for m in deep(c, seed((A, Cls.CONTROLLED, sign)), given(exchanges=frozenset({A}))).closed] == [A]


def test_an_undecided_repeat_sign_is_asked_for_and_never_guessed():
    d = deep(Chain().send(2000, OWNER, A, 5, miner=None).send(2000 + 30 * DAY, OWNER, A, 5), seed())
    assert side_rows(d) == [] and {n.block for n in d.needs} == {2000} and "repeat_owner_transfers" in d.not_evaluated[f"wallet:{A}"]


def test_first_tao_from_the_owner_key_with_a_payment_is_control():
    c = Chain().tao(1900, OWNER, A, 1).send(2000, OWNER, A, 5).trade(3000, A, Kind.SELL, 1)
    assert [m.sign for m in deep(c, seed()).new] == ["first_tao"]
    late = Chain().tao(1800, OTHER, A, 1).tao(1900, OWNER, A, 1).send(2000, OWNER, A, 5).trade(3000, A, Kind.SELL, 1)
    assert deep(late, seed()).new == []


def test_the_order_inside_one_block_is_the_chains_not_the_amount():
    c = Chain().tao(1900, OTHER, A, 50).tao(1900, OWNER, A, 0.1).send(2000, OWNER, A, 5).trade(3000, A, Kind.SELL, 1)
    assert deep(c, seed()).new == []


def test_first_tao_is_undecided_when_the_wallet_acted_before_it():
    c = Chain().tao(1900, OWNER, A, 1).send(2000, OWNER, A, 5)
    sent = Chain().tao(1800, A, OTHER, 1).tao(1900, OWNER, A, 1).send(2000, OWNER, A, 5)
    for chain, x in ((sent, FULL), (c, given(first_trade=lambda ks: {A: (1700, 3)})), (c, given(accounts={}))):
        d = deep(chain, seed(), x)
        assert [(m.coldkey, m.cls, m.sign) for m in d.new] == [(A, Cls.PENDING, "undecided_control")] and not d.side_changed
    assert [(n.kind, n.coldkey) for n in deep(c, seed(), given(accounts={})).needs] == [("account_read", A)]
    assert [m.sign for m in deep(c, seed(), given(accounts={A: False})).new] == ["first_tao"]


def test_a_held_first_tao_that_the_store_cannot_prove_stays_and_is_named():
    c = Chain().tao(1800, A, OTHER, 1).tao(1900, OWNER, A, 1).send(2000, OWNER, A, 5)
    d = deep(c, seed((A, Cls.CONTROLLED, "first_tao")))
    assert d.closed == d.new == [] and "first TAO" in d.not_evaluated[f"wallet:{A}"]


def test_an_account_in_use_before_the_history_disproves_first_tao_also_for_a_held_row():
    c = Chain().tao(1900, OWNER, A, 1).send(2000, OWNER, A, 5)
    x, held = given(accounts={A: True}), seed((A, Cls.CONTROLLED, "first_tao"))
    assert deep(c, seed(), x).new == []
    assert [m.coldkey for m in deep(c, held, x).closed] == [A]
    assert deep(c, held, x, swaps=(Swap(1000, 0, B, A),)).closed and [m.coldkey for m in side_rows(deep(c, held, given(accounts={A: False})))] == [A]
    c.send(2000 + 31 * DAY, OWNER, A, 5)                                 # another sign holds: it stays controlled, with that sign as the reason
    d = deep(c, held, x)
    rows = apply(held, d)
    assert [(m.cls, m.sign) for m in rows if m.coldkey == A and is_open(m)] == [(Cls.CONTROLLED, "repeat_owner_transfers")]


def test_an_undecided_row_goes_when_the_sign_is_decided_and_live_leaves_it_alone():
    c = Chain().tao(1900, OWNER, A, 1).send(2000, OWNER, A, 5)
    rows = apply(seed(), live(c, seed()))
    rows = apply(rows, deep(c, rows, given(accounts={})))
    assert classes(rows)[A] == {Cls.PAID, Cls.PENDING}
    again = apply(rows, live(c, rows, lo=HI, hi=HI, rebuild=True))
    assert classes(again)[A] == {Cls.PAID, Cls.PENDING}
    after = apply(again, deep(c, again, given(accounts={A: False})))
    assert classes(apply(after, live(c, after, lo=HI, hi=HI, rebuild=True)))[A] == {Cls.CONTROLLED}


def test_alpha_an_earlier_key_bought_is_other_alpha_of_the_new_key():
    c = Chain().trade(1200, A, Kind.BUY, 1000).send(3000, OWNER, B, 5).send(3000 + 31 * DAY, OWNER, B, 5)
    assert [m.coldkey for m in deep(c, seed()).new] == [B]
    assert deep(c, seed(), swaps=(Swap(2500, 1, A, B),)).new == []


def test_what_a_key_bought_between_two_swaps_to_the_same_wallet_counts_too():
    c = Chain().trade(1200, A, Kind.BUY, 1000).send(3000, OWNER, B, 5).send(3000 + 31 * DAY, OWNER, B, 5)
    assert deep(c, seed(), swaps=(Swap(1000, 1, A, B), Swap(2500, 1, A, B))).new == []
    assert [m.coldkey for m in deep(c, seed(), swaps=(Swap(1000, 1, A, B),)).new] == [B]           # bought after its only swap: somebody else's by then


def test_a_wallet_swapped_away_and_back_stands_under_its_first_key_again():
    """the chain of keys ended at the second one, because the first had been there before"""
    from dtao_live.detect import RULES
    there, back, again, on = (1000, A, B), (1100, B, A), (1200, A, B), (1300, A, C)
    key, tenures = RULES.swap_final_key, RULES.returns_key_windows
    assert key([there, back], A, 0) == (A, [(B, 1000), (A, 1100)]) and key([there, back], A, 1050) == (A, [])
    assert key([there, back, again], A, 0) == (B, [(B, 1000), (A, 1100), (B, 1200)])
    assert key([there, back, on], A, 0) == (C, [(B, 1000), (A, 1100), (C, 1300)])
    assert key([(1000, A, B), (1000, B, A)], A, 0)[0] == A and key([(1000, B, A), (1000, A, B)], A, 0)[0] == B       # in one block: in the order of the list, and it ends
    assert key([(1000, A, A)], A, 0) == (A, [])
    assert list(tenures([there, back], A, 900).items()) == [(B, (1000, 1100)), (A, (900, None))]                    # the key of today stands last
    assert list(tenures([there, back, again], A, 900).items()) == [(A, (900, 1200)), (B, (1000, None))]
    assert tenures([there, again], A, 900) == {A: (900, 1200), B: (1000, None)}                                     # used again, and swapped into the same wallet once more


def test_control_goes_on_behind_a_swap_away_and_back():
    c = Chain().send(1500, OWNER, A, 5).send(1500 + 31 * DAY, OWNER, A, 5)
    at = 1600 + 31 * DAY
    there, back, on = Swap(at, 1, A, B), Swap(at + 50, 1, B, A), Swap(at + 90, 1, A, C)
    linked = lambda *swaps: {m.coldkey: m.sign for m in deep(c, seed(), swaps=swaps).new if m.cls is Cls.CONTROLLED}  # noqa: E731
    assert linked(there, back) == {A: "repeat_owner_transfers", B: "coldkey_swap"}
    assert linked(there, back, on) == {A: "repeat_owner_transfers", B: "coldkey_swap", C: "coldkey_swap"}            # C was missing
    twice = deep(c, seed(), swaps=(there, back, Swap(at + 90, 1, A, B))).new
    assert [(m.from_block, m.evidence) for m in twice if m.coldkey == B] == [(at, ((at, 1),))]                       # from its first swap, not from the second


def test_a_paid_wallet_swapped_away_and_back_counts_under_its_key_of_today():
    from dtao_live.bundles import carry_swaps
    row = Member(SID, A, Cls.PAID, 900, sign="direct_payment", evidence=((900, 1),))
    rows, keys = carry_swaps([row], [(1000, A, B), (1100, B, A)])
    assert [m.coldkey for m in rows] == [A] and keys == {A: {A: (0, None), B: (1000, 1100)}}


def test_control_found_after_a_swap_is_carried_to_every_later_key():
    c = Chain().send(1500, OWNER, A, 5).send(1500 + 31 * DAY, OWNER, A, 5)
    at = 1600 + 31 * DAY
    swaps = (Swap(at, 1, A, B), Swap(at + 50, 2, B, C))
    rows = apply(seed(), live(c, seed(), own=owner((), swaps)))
    rows = apply(rows, deep(c, rows, swaps=swaps))
    rows = apply(rows, live(c, rows, lo=HI, hi=HI, own=owner((), swaps), rebuild=True))
    assert {k: v for k, v in classes(rows).items() if k != OWNER} == {A: {Cls.CONTROLLED}, B: {Cls.CONTROLLED}, C: {Cls.CONTROLLED}}
    assert [(m.from_block, m.evidence) for m in rows if m.coldkey == C and is_open(m) and m.sign == "coldkey_swap"] == [(at + 50, ((at + 50, 2),))]


def test_an_input_not_read_is_named_and_decides_nothing():
    c = Chain().tao(1900, OWNER, A, 1).send(2000, OWNER, A, 5)
    d = deep(c, seed(), SignInputs())
    assert side_rows(d) == []
    assert {"input:owners", "input:registered", "input:big_miners", "input:exchanges", f"wallet:{A}"} <= d.not_evaluated.keys()
    assert "owners of the other subnets" in d.not_evaluated[f"wallet:{A}"]


def _every_sign() -> Chain:
    """A carries every sign there is"""
    return Chain().tao(1000, OWNER, A, 1).send(2000, OWNER, A, 5).send(2000 + 30 * DAY, OWNER, A, 5)


@pytest.mark.parametrize("sign", ["first_tao", "payout_router", "repeat_owner_transfers"])
def test_an_exchange_carries_no_sign(sign: str):
    def signs(**kw) -> list[tuple[str, str]]:
        x = given(tests=frozenset({sign}), big_miners=frozenset({A} if sign == "payout_router" else ()), **kw)
        return [(m.coldkey, m.sign) for m in deep(_every_sign(), seed(), x).new if m.coldkey == A and m.cls is Cls.CONTROLLED]
    assert signs() == [(A, sign)]                                        # the sign does fire without it
    assert signs(exchanges=frozenset({A})) == []


def test_an_exchange_is_left_out_under_its_swapped_keys_and_a_held_row_ends():
    c = Chain().send(2000, OWNER, A, 5).send(2000 + 30 * DAY, OWNER, A, 5)
    x = given(exchanges=frozenset({C}))
    swaps = (Swap(5000, 0, A, B), Swap(6000, 0, B, C))
    assert side_rows(deep(c, seed(), x, swaps)) == []
    held = seed((A, Cls.CONTROLLED, "first_tao"))
    assert [m.coldkey for m in deep(c, held, x, swaps).closed] == [A]


@pytest.mark.parametrize("sign", ["payout_router", "owner_side_service"])
def test_a_held_sign_that_cannot_be_tested_stays_and_is_named(sign: str):
    d = deep(Chain().trade(2000, A, Kind.BUY, 1), seed((A, Cls.CONTROLLED, sign)), SignInputs())
    assert d.closed == [] and f"wallet:{A}" in d.not_evaluated
