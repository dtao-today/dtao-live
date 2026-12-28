"""A missing or stale input must never give a normal score. One test (or more) per finding, named by its number."""
from __future__ import annotations

import copy
import random

import pytest

from dtao_live import score as score_mod
from dtao_live.bundles import Reads, carry_swaps, rekey, score_all
from dtao_live.events import moves_of_block
from dtao_live.model import CheckValue, Cls, Kind, Member, Move, SubnetId, View
from dtao_live.score import RULES, flow_check, paid_ledger, score, sets_of
from dtao_live.tests.test_score import B, BIG, CTRL, HOP, HOT, KEY, OPEN, PAID, SID, START, bundle, key, move, paid, sent, wallet
from dtao_live.tests.test_score_bundles import DOC, NEW, OLD, OWNER, SD, SWAP, SWAPS, mv
from dtao_live.tests.test_score_bundles import KEY as K5
from dtao_live.tests.test_score_bundles import SID as S5


def doc(**over) -> dict:
    d = copy.deepcopy(DOC)

    return {**d, **over}


def one(d: dict, members: list[Member] | None = None, moves=lambda *_a: []) -> dict:
    return score_all(Reads(d), {5: [OWNER] if members is None else members}, [], moves)[5]


# ---------------------------------------------------------------- 1
@pytest.mark.parametrize("point", [None, "absent"])
def test_01_a_wallet_of_the_near_list_without_a_point_makes_the_holders_missing(point: str | None) -> None:
    wallets = dict(DOC["wallets"]) | ({f"5|{BIG}": None} if point is None else {})
    r = one(doc(near={"5": [BIG]}, wallets=wallets))
    assert r[View.L30].rug.value is None and BIG in (r[View.L30].rug.why_null or "")
    assert r[View.K30].rug.value is not None


# ---------------------------------------------------------------- 3
@pytest.mark.parametrize("field", ["owner_coldkey", "hotkey_coldkey"])
def test_03_an_owner_the_member_rows_do_not_know_nulls_every_check(field: str) -> None:
    d = doc()
    d["subnets"]["5"][field] = NEW
    cut = {5: dict.fromkeys(View, CheckValue(100.0, 5))}
    for r in score_all(Reads(d), {5: [OWNER]}, [], lambda *_a: [], cut, cut)[5].values():
        assert [c.value for c in (r.lock, r.rug, r.cut, r.flow, r.core_flow)] == [None] * 5
        assert r.grade is None and NEW in (r.lock.why_null or "")
    known = [OWNER, Member(S5, NEW, Cls.OWNER_KEY, 100)]
    d["wallets"][f"5|{NEW}"] = {"sid": SD, "block": d["block"], "coldkey": NEW, "alpha": 0, "locks": [], "collateral": 0}
    assert score_all(Reads(d), {5: known}, [], lambda *_a: [])[5][View.K30].rug.value is not None


def test_03_an_owner_of_the_hotkey_that_was_not_read_nulls_every_check() -> None:
    d = doc()
    d["subnets"]["5"]["hotkey_coldkey"] = None
    assert one(d)[View.K30].lock.value is None


def test_03_the_scorer_itself_checks_the_owner() -> None:
    b = bundle()
    b.owner_coldkey = PAID
    assert score(b, OPEN)[View.K30].flow.value is None and score(b, OPEN)[View.K30].cut.value is None


# ---------------------------------------------------------------- 4
A1, A2 = (B - 5000, 1), (B - 4000, 2)


def test_04_every_payment_of_the_evidence_must_be_in_the_moves() -> None:
    ms = [*sent(KEY, PAID, 100, *A1), move(PAID, Kind.SELL, 1000, 100, B - 50)]
    c = flow_check(bundle([key(), paid(PAID, A1, A2)], moves=ms), View.L30)
    assert c.value is None and str(A2[0]) in (c.why_null or "")
    assert flow_check(bundle([key(), paid(PAID, A1)], moves=ms), View.L30).value is not None


def test_04_also_for_a_passed_on_wallet() -> None:
    ms = [*sent(KEY, PAID, 100, *A1), *sent(PAID, HOP, 50, *A2), move(HOP, Kind.SELL, 1000, 100, B - 50)]
    lost = (B - 3000, 3)
    assert flow_check(bundle([key(), paid(PAID, A1), paid(HOP, A2, lost, cls=Cls.PASSED_ON)], moves=ms), View.L30).value is None
    assert flow_check(bundle([key(), paid(PAID, A1), paid(HOP, A2, cls=Cls.PASSED_ON)], moves=ms), View.L30).value is not None


def test_04_index_convention_members_and_moves_use_the_same_numbering() -> None:
    """event_idx is the number events.py gives the move: the position in the stored list, or the chain's own index when the event carries it.
    Either works when members and moves come from the same store; a mix is found out, never skipped."""
    raw = [("Balances.Transfer", ["0x" + "1" * 64, "0x" + "3" * 64, "5"]),
           ("SubtensorModule.StakeRemoved", ["0x" + "1" * 64, "0x" + "9" * 64, "9", "90", 5, "0"]),
           ("SubtensorModule.StakeAdded", ["0x" + "3" * 64, "0x" + "9" * 64, "9", "90", 5, "0"]),
           ("SubtensorModule.StakeTransferred", ["0x" + "1" * 64, "0x" + "3" * 64, "0x" + "9" * 64, 5, 5, "9"])]
    listed = [{"name": n, "args": a, "extrinsicIndex": 1} for n, a in raw]
    chain = [e | {"eventIndex": i + 40} for i, e in enumerate(listed)]
    at = B - 5000
    for events, idx, ok in ((listed, 3, True), (chain, 43, True), (chain, 3, False), (listed, 43, False)):
        ms = moves_of_block(at, events, lambda _n, _b: SID)
        c = flow_check(bundle([key(), paid(PAID, (at, idx))], moves=ms), View.L30)
        assert (c.value is not None) is ok


# ---------------------------------------------------------------- 5
def test_05_swaps_are_followed_per_wallet_not_per_row() -> None:
    def row(ck: str, block: int, sign: str = "") -> Member:
        return Member(S5, ck, Cls.PAID, block, sign=sign, evidence=((block, 1),))
    want = {NEW: {OLD: (0, SWAP), NEW: (SWAP, None)}}
    for rows in ([row(OLD, 1000), row(NEW, 6000)],                                  # paid on both keys
                 [row(OLD, 1000), row(OLD, 6000)],                                  # the old key paid again after its swap
                 [row(NEW, 1000, "coldkey_swap"), row(NEW, 6000, "coldkey_swap")]):
        got, keys = carry_swaps(rows, SWAPS)
        assert {m.coldkey for m in got} == {NEW} and keys == want
        out = rekey([mv(NEW, Kind.XFER_OUT, 3000, K5)], keys)                       # before the swap the new key was somebody else
        assert out == {}
    assert carry_swaps([row(OLD, 1000), row(NEW, 2000)], SWAPS)[1][NEW][NEW] == (2000, None)      # the new key was paid before the swap itself


# ---------------------------------------------------------------- 6
WHO = Member(SID, CTRL, Cls.PENDING, B - 5000)


def test_06_a_pending_link_blocks_the_grade_because_it_can_change_the_cut_lock() -> None:
    b = bundle([key(), WHO], [wallet(KEY, 20_000, 20_000), wallet(CTRL, 0)])
    assert score(b, OPEN)[View.L30].grade is None
    assert score(b, OPEN)[View.K30].grade == 5
    asked = []

    def cut_of(x, view):
        asked.append((view, CTRL in sets_of(x).side))
        return CheckValue(100.0, 5)
    assert score(b, OPEN, cut_of=cut_of)[View.L30].grade == 5
    assert {side for v, side in asked if v is View.L30} == {True, False}
    assert score(b, OPEN, cut_of=lambda x, v: CheckValue(100.0 if CTRL in sets_of(x).side else 0.0, None))[View.L30].grade is None


def test_06_a_check_at_zero_in_every_combination_decides_without_the_cut() -> None:
    b = bundle([key(), WHO], [wallet(KEY, 20_000), wallet(CTRL, 0)])           # Rug risk 0 either way
    assert score(b, OPEN)[View.L30].grade == 0


# ---------------------------------------------------------------- 7
def test_07_large_receipts_do_not_trip_the_float_check_and_small_ones_are_bit_equal() -> None:
    rnd, tripped = random.Random(1), 0
    for _ in range(3000):
        size = rnd.choice((10, 1e4, 1e6, 1e6, 5e6))
        receipts = [(rnd.randrange(500), round(rnd.uniform(0, size), 9)) for _ in range(rnd.randrange(1, 40))]
        sales = [(rnd.randrange(400, 1000), round(rnd.uniform(0, 500), 9), round(rnd.uniform(0, 2 * size), 9)) for _ in range(rnd.randrange(1, 40))]
        returned = rnd.choice((0.0, round(rnd.uniform(0, size), 9)))
        got = score_mod.paid_sales(receipts, returned, sales, 300)
        try:
            assert got == RULES.paid_sales_counted(receipts, returned, sales, 300)
        except AssertionError as e:
            assert e.args and isinstance(e.args[0], tuple), "the wrapper differs from the rule"
            tripped += 1
    assert tripped > 50                                  # the original does fail on these: otherwise this test shows nothing


def test_07_the_whole_return_in_other_pieces_is_not_paid() -> None:
    ms = [*sent(KEY, PAID, 0.1, B - 5000, 1), *sent(KEY, PAID, 0.2, B - 4999, 2), *sent(PAID, KEY, 0.3, B - 4000, 3)]
    b = bundle([key(), paid(PAID, (B - 5000, 1), (B - 4999, 2))], moves=ms)
    assert not paid_ledger(b, sets_of(b))[PAID].paid


def test_07_one_broken_subnet_gets_nulls_with_the_reason_and_the_others_their_score() -> None:
    d = doc()
    for part in ("subnets", "pools", "locks_on_owner", "near"):
        d[part]["6"] = copy.deepcopy(d[part]["5"])
    d["subnets"]["6"]["sid"] = {"netuid": 6, "reg_block": 100}
    for per in (*d["starts"].values(), *d["pool_starts"].values()):
        per["6"] = copy.deepcopy(per["5"])

    def moves(sid: SubnetId, *_a) -> list[Move]:
        if sid.netuid == 6:
            raise AssertionError("boom")
        return []
    got = score_all(Reads(d), {5: [OWNER], 6: [Member(SubnetId(6, 100), K5, Cls.OWNER_KEY, 100)]}, [], moves)
    assert set(got) == {5, 6} and got[5][View.L30].lock.value is not None
    for v in View:
        r = got[6][v]
        assert r.grade is None and "boom" in (r.why_unrated or "")
        assert all(c.value is None and "boom" in (c.why_null or "") for c in (r.lock, r.rug, r.cut, r.flow, r.core_flow))


# ---------------------------------------------------------------- 8
def test_08_a_window_without_a_block_has_no_flow_value() -> None:
    c = score(bundle(window_start={30: B, 180: B}), OPEN)[View.K180].flow
    assert c.value is None and "no blocks yet" in (c.why_null or "")


# ---------------------------------------------------------------- 9
# ---------------------------------------------------------------- 10, 11, 12
W1, W2, W3, HK = ("0x" + c * 64 for c in "1239")
RELAY = "0x" + b"modlbt/limit".hex() + "0" * 40


def ev(name: str, args: object) -> dict:
    return {"name": "SubtensorModule." + name, "args": args, "extrinsicIndex": 1}


def leg(name: str, ck: str, tao: int, alpha: int, net: int = 5) -> dict:
    return ev(name, [ck, HK, str(tao), str(alpha), net, "0"])


def order(kind: str, ck: str, a_in: int, a_out: int) -> dict:
    return ev("OrderExecuted", {"orderType": {"__kind": kind}, "netuid": 5, "signer": ck, "amountIn": str(a_in), "amountOut": str(a_out)})


def got(*events: dict) -> list[tuple]:
    from dtao_live.events import address
    names = {address(w): w[2] for w in (W1, W2, W3)} | {address(RELAY): "relay"}
    return sorted(((names[m.coldkey], m.kind.value, m.alpha, m.tao) for m in moves_of_block(B, events, lambda n, _b: SubnetId(n, 1))), key=str)


def test_10_an_order_explains_its_own_leg_and_the_relayers_legs() -> None:
    assert got(leg("StakeAdded", W1, 10, 100), order("LimitBuy", W1, 10, 100)) == [("1", "buy", 100, 10)]
    assert got(leg("StakeRemoved", RELAY, 20, 200), order("StopLoss", W1, 100, 9), order("TakeProfit", W2, 101, 10)) == [
        ("1", "sell", 100, 9), ("2", "sell", 101, 10)]


def test_10_what_no_order_explains_is_unresolved_never_dropped() -> None:
    buy = order("LimitBuy", W1, 10, 100)
    assert ("3", "unresolved", None, None) in got(leg("StakeAdded", W1, 10, 100), buy, leg("StakeRemoved", W3, 7, 70))
    assert ("1", "unresolved", None, None) in got(leg("StakeAdded", W1, 10, 100), buy, leg("StakeAdded", W1, 5, 50))
    assert ("relay", "unresolved", None, None) in got(leg("StakeRemoved", RELAY, 7, 70), leg("StakeAdded", W1, 10, 100), buy)      # no sell order
    sent_too = got(leg("StakeAdded", W1, 10, 100), buy, leg("StakeRemoved", W2, 9, 90), leg("StakeAdded", W3, 9, 90),
                   ev("StakeTransferred", [W2, W3, HK, 5, 5, "9"]))
    assert ("2", "unresolved", None, None) in sent_too and ("3", "unresolved", None, None) in sent_too


SHT = {"coldkey": W1, "destinationColdkey": W2, "originHotkey": HK, "destinationHotkey": HK, "originNetuid": 5, "destinationNetuid": 5}


def test_11_a_sale_before_a_transfer_without_legs_stays_a_sale() -> None:
    out = got(leg("StakeRemoved", W1, 7, 70), ev("StakeAndHotkeyTransferred", SHT | {"amount": "30"}))
    assert ("1", "sell", 70, 7) in out and ("1", "unresolved", None, None) in out and ("2", "unresolved", None, None) in out


@pytest.mark.parametrize("amount", ["9", "90"])
def test_11_the_event_carries_the_legs_tao_or_its_alpha(amount: str) -> None:
    out = got(leg("StakeRemoved", W1, 9, 90), leg("StakeAdded", W2, 9, 90), ev("StakeAndHotkeyTransferred", SHT | {"amount": amount}))
    assert out == [("1", "xfer_out", 90, None), ("2", "xfer_in", 90, None)]


def test_12_an_unknown_order_type_is_an_error() -> None:
    with pytest.raises(ValueError, match="Iceberg"):
        got(order("Iceberg", W1, 1, 1))


# ---------------------------------------------------------------- 14, 15
def test_14_the_options_of_several_pending_rows_are_joined() -> None:
    a, h = (B - 5000, 1), (B - 4000, 2)
    rows = [key(), paid(PAID, a), Member(SID, HOP, Cls.PENDING, h[0], sign="unsettled_pass_on", evidence=(h,)),
            Member(SID, HOP, Cls.PENDING, h[0], sign="")]
    b = bundle(rows, [wallet(KEY, 20_000, 20_000), wallet(HOP, 9_000)], [*sent(KEY, PAID, 100, *a), *sent(PAID, HOP, 100, *h)])
    seen = set()

    def cut_of(x, _view):
        s = sets_of(x)
        seen.add("side" if HOP in s.side else "passed" if HOP in s.evidence else "none")
        return CheckValue(100.0, 5)
    for r in (rows, rows[:2] + rows[:1:-1]):
        seen.clear()
        b.members = r
        assert score(b, OPEN, cut_of=cut_of)[View.L30].grade is None               # controlled: Rug risk changes
        assert seen == {"side", "passed", "none"}


assert HOT and START
