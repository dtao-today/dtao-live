"""Owner cut lock and Core flow on small hand-made subnets. Every expected number is worked out by hand from RULES_FINAL."""
from __future__ import annotations

import itertools
import math
from dataclasses import replace

import pytest

from dtao_live import cut as C
from dtao_live.contracts import PAYOUT
from dtao_live.events import address
from dtao_live.former_owner import HOLDS
from dtao_live.model import RAO, Act, Bundle, CheckValue, Cls, DayPart, LockLife, LockPoint, Member, PoolPoint, Result, SubnetId, View, WalletPoint
from dtao_live.score import RULES, Paid, final_grade, sets_of

SID = SubnetId(7, 100)
B0, B1, B2 = 9_000_000, 9_007_200, 9_014_400
DAY = 7_200                                    # alpha issued per day (1 per block)
SLOTS = [0, 0, C.U64 * 18 // 100, C.U64 * 41 // 100, C.U64 * 41 // 100]
KEY, CTRL, PAY, ROUTER, OUT = "key", "ctrl", "pay", "router", "outside"


def day(a: int, b: int, take: dict | None = None, **kw) -> DayPart:
    base: dict = dict(issued=(b - a) * RAO, slots=SLOTS, mined={"mined": 0.0}, take={"take": 0.0} if take is None else take, router_paid={},
                      payroll={}, recycled={}, gamma_out=0, locks={},
                      side=(KEY, CTRL, ROUTER), lock_wallets=(KEY, CTRL, ROUTER, PAY))
    return C.day_parts(SID, a, b, **(base | kw))


def bundle(*days: DayPart, members: tuple = (), wallets: dict | None = None) -> Bundle:
    who = [(KEY, Cls.OWNER_KEY), (CTRL, Cls.CONTROLLED), *members]
    pool = PoolPoint(SID, B0, 1000 * RAO, 1, 1, 0, 0, 1)
    return Bundle(SID, B2, "0x", {30: B0, 180: B0}, KEY, "hot", pool, {30: pool, 180: pool}, members=[Member(SID, w, c, 100) for w, c in who],
                  wallets=wallets or {}, day_parts=list(days), lock_life=LockLife())


def cut(b: Bundle, view: View = View.L30, ledger: dict | None = None) -> CheckValue:
    return C.owner_cut_lock(b, view, ledger=ledger or {})


def locked(ck: str, alpha: float, start: float = 0.0, end: float | None = None) -> dict:
    """a permanent lock of `start`, `alpha` added in the last block, `end` read at the end"""
    ev = dict([C.LockEvent(B2, next(IDX), "add", ck, alpha * RAO).part()]) if alpha else {}
    return ev | {f"lock_start_perm:{ck}": start * RAO, f"lock_start_mode:{ck}": 1, f"lock:{ck}": (start + alpha if end is None else end) * RAO}


IDX = itertools.count()
OWNER_SLOT = 2 * DAY * 0.18                    # alpha over the two days


def test_new_locks_over_the_net_cut() -> None:
    r = cut(bundle(day(B0, B1, locks=locked(KEY, 648)), day(B1, B2, locks=locked(KEY, 0, 648))))
    assert r.value == pytest.approx(100 * 648 / OWNER_SLOT)
    assert r.grade == 2 and r.rows == [{"coldkey": KEY, "group": "owner_key", "new_locks": 648.0}]
    assert r.parts["net_kept"] == pytest.approx(OWNER_SLOT)


def test_two_days_equal_one_long_day() -> None:
    a = cut(bundle(day(B0, B1, locks=locked(KEY, 300)), day(B1, B2, locks=locked(KEY, 200, 300), payroll={KEY: 50 * RAO})))
    b = cut(bundle(day(B0, B2, locks=locked(KEY, 500), payroll={KEY: 50 * RAO})))
    assert a.value == pytest.approx(b.value) and a.value == pytest.approx(100 * 500 / (OWNER_SLOT - 50))


def releasing(alpha: float, blocks: int) -> float:
    return alpha * math.exp(-blocks / RULES.LOCK_TAU)


def test_only_the_lock_of_the_window_start_counts_as_released() -> None:
    """1,000 releasing at the start, 500 added after a day. What the 1,000 lost is kept again; what the 500 lost is only less new lock
    (new locks = lock at the end - lock at the start + released)"""
    end = releasing(1000, 2 * DAY) + releasing(500, DAY)
    ev = dict([C.LockEvent(B1, 0, "add", KEY, 500 * RAO).part()])
    r = cut(bundle(day(B0, B2, locks=ev | {f"lock_start_rel:{KEY}": 1000 * RAO, f"lock:{KEY}": end * RAO})))
    lost = 1000 - releasing(1000, 2 * DAY)
    assert r.parts["lock_release"] == pytest.approx(lost) and r.parts["new_locks"] == pytest.approx(releasing(500, DAY))
    assert r.value == pytest.approx(100 * releasing(500, DAY) / (OWNER_SLOT + lost))


def test_a_permanent_lock_releases_from_the_block_it_is_turned_off() -> None:
    ev = dict([C.LockEvent(B1, 0, "mode", KEY, 0).part()])
    r = cut(bundle(day(B0, B2, locks=ev | {f"lock_start_perm:{KEY}": 1000 * RAO, f"lock:{KEY}": releasing(1000, DAY) * RAO})))
    assert r.parts["lock_release"] == pytest.approx(1000 - releasing(1000, DAY)) and r.parts["new_locks"] == 0


def test_a_moved_lock_goes_on_releasing_as_the_same_lock() -> None:
    """half of a releasing 1,000 moves to a wallet of the owner side after a day: the release is that of the whole 1,000. For the owner
    keys alone the half that left is a loss of lock, not a release."""
    half = releasing(1000, DAY) / 2
    ev = dict([C.LockEvent(B1, 0, "move", KEY, half * RAO, CTRL).part()])
    end = releasing(half, DAY) * RAO
    b = bundle(day(B0, B2, locks=ev | {f"lock_start_rel:{KEY}": 1000 * RAO, f"lock:{KEY}": end, f"lock:{CTRL}": end}))
    on, off = cut(b), cut(b, View.K30)
    assert on.parts["lock_release"] == pytest.approx(1000 - releasing(1000, 2 * DAY)) and on.parts["new_locks"] == pytest.approx(0, abs=1e-6)
    assert off.parts["new_locks"] == pytest.approx(-half) and off.value == 0


def test_an_event_without_an_amount_gives_no_value() -> None:
    ev = dict([C.LockEvent(B1, 0, "move", OUT, None, KEY).part()])
    assert "not read" in (cut(bundle(day(B0, B2, locks=ev))).why_null or "")
    other = dict([C.LockEvent(B1, 0, "move", OUT, None, PAY).part()])
    assert cut(bundle(day(B0, B2, locks=other))).value == 0


def test_a_lock_that_grew_without_an_event_gives_no_value() -> None:
    r = cut(bundle(day(B0, B2, locks=locked(KEY, 100, 1000, 1200))))
    assert r.value is None and "do not add up" in (r.why_null or "")


def test_a_lock_moved_inside_the_owner_side_is_neither_new_nor_released() -> None:
    locks = locked(KEY, 0, 500, 0) | locked(CTRL, 0, 0, 500) | dict([C.LockEvent(B1, 1, "move", KEY, 500 * RAO, CTRL).part()])
    on, off = cut(bundle(day(B0, B2, locks=locks))), cut(bundle(day(B0, B2, locks=locks)), View.K30)
    assert on.value == 0 and on.parts["lock_release"] == 0
    assert off.value == 0 and off.parts["lock_release"] == 0         # it left the owner keys: not released, not a new lock either


def test_a_lock_from_outside_is_new() -> None:
    locks = locked(KEY, 0, 0, 500) | dict([C.LockEvent(B1, 1, "move", OUT, 500 * RAO, KEY).part()])
    assert cut(bundle(day(B0, B2, locks=locks))).value == pytest.approx(100 * 500 / OWNER_SLOT)


def test_payouts_and_recycled_come_off() -> None:
    r = cut(bundle(day(B0, B2, locks=locked(KEY, 1000), payroll={CTRL: 92 * RAO, OUT: 999 * RAO}, recycled={KEY: 500 * RAO})))
    assert r.parts["net_kept"] == pytest.approx(OWNER_SLOT - 592)     # a wallet outside the owner side changes nothing


def test_recycled_takes_off_at_most_the_gross_cut() -> None:
    """5,000 locked, 4,000 of it unlocked: the 4,000 stay in the net although far more than the cut was recycled"""
    ev = dict([C.LockEvent(B1, 0, "unlock", KEY, 4000 * RAO).part()])
    r = cut(bundle(day(B0, B2, locks=locked(KEY, 10, 5000, 1010) | ev, recycled={KEY: 1e6 * RAO})))
    assert r.parts["recycled"] == pytest.approx(OWNER_SLOT) and r.parts["net_kept"] == pytest.approx(4000) and r.parts["new_locks"] == pytest.approx(10)


def test_nothing_kept_is_grade_five_without_a_value() -> None:
    r = cut(bundle(day(B0, B2, payroll={KEY: (OWNER_SLOT - 143) * RAO})))          # 143 of 14,400 = 0.99%
    assert (r.value, r.grade, r.parts["nothing_kept"], r.why_null) == (None, 5, 1.0, RULES.NOTHING_KEPT_REASON)
    assert cut(bundle(day(B0, B2, payroll={KEY: (OWNER_SLOT - 145) * RAO}))).grade == 1       # 1.01%: judged, nothing locked


def test_tracing_off_leaves_out_controlled_wallets() -> None:
    d = day(B0, B2, mined={"mined": 1.0, f"mined:{CTRL}": 100.0 * RAO}, locks=locked(CTRL, 50))
    assert cut(bundle(d)).parts["net_kept"] == pytest.approx(OWNER_SLOT + 100)
    off = cut(bundle(d), View.K30)
    assert off.parts["net_kept"] == pytest.approx(OWNER_SLOT) and off.value == 0


# ---------------------------------------------------------------- missing inputs
@pytest.mark.parametrize("group", ["mined", "router_paid", "payroll", "recycled", "locks", "slots"])
def test_a_part_that_was_not_read_gives_no_value(group: str) -> None:
    days = day(B0, B1), day(B1, B2, **{group: None})
    r = cut(bundle(*days, members=((ROUTER, Cls.ROUTER),)))
    assert r.value is None and r.grade is None and "not read" in (r.why_null or "")
    if group == "router_paid":                 # a subnet without a router has no router payouts to read
        assert cut(bundle(*days)).value == 0


def test_a_wallet_the_stored_days_do_not_cover_gives_no_value() -> None:
    """a wallet linked after the days were stored had 500 locked all along; read as '0 at the start' they would all be new"""
    late = "late"
    member = Member(SID, late, Cls.CONTROLLED, 100)
    b = bundle(day(B0, B1), day(B1, B2, locks={f"lock:{late}": 500 * RAO}))
    b.members.append(member)
    r = cut(b)
    assert r.value is None and r.grade is None and late in (r.why_null or "")
    assert cut(b, View.K30).value == 0                                        # the owner keys are covered
    assert C.core_flow(b, View.L30, FLOW).value is None and late in (C.core_flow(b, View.L30, FLOW).why_null or "")
    known = dict(side=(KEY, CTRL, late), lock_wallets=(KEY, CTRL, late))
    full = {f"lock_start_perm:{late}": 500 * RAO, f"lock:{late}": 500 * RAO}
    b = bundle(day(B0, B2, locks=full, **known))
    b.members.append(member)
    assert cut(b).value == 0
    half = bundle(day(B0, B1, locks=full, **known), day(B1, B2, locks=full))
    half.members.append(member)
    assert cut(half).value is None                                            # every day must cover it


def test_a_paid_wallet_whose_lock_was_not_covered_gives_no_value() -> None:
    b, ledger = paid_world(150, 300)
    b.day_parts = [day(B0, B2, locks=locked(PAY, 300), lock_wallets=(KEY, CTRL))]
    assert cut(b, ledger=ledger).value is None and PAY in (cut(b, ledger=ledger).why_null or "")


def test_a_payer_whose_receiver_was_not_read_gives_no_value() -> None:
    """whether an alpha transfer is a miner payout needs an exact read; without it the payer's amount is None, not 0"""
    b = bundle(day(B0, B2, payroll={CTRL: None}))
    assert "payroll" in (cut(b).why_null or "") and cut(b).value is None and cut(b, View.K30).value == 0


def test_a_hole_between_the_days_gives_no_value() -> None:
    assert "hole" in (cut(bundle(day(B0, B0 + 100), day(B1, B2))).why_null or "")
    assert "end at" in (cut(bundle(day(B0, B1))).why_null or "")


def test_without_the_validator_take_zero_new_locks_is_still_zero() -> None:
    r = cut(bundle(day(B0, B2, take={"take": None})))
    assert (r.value, r.grade) == (0.0, 1)


def test_without_the_validator_take_the_grade_range_is_given() -> None:
    """800 locked: 31% of the owner slot alone, 9% of the owner and the whole validator slot"""
    r = cut(bundle(day(B0, B2, take={"take": None}, locks=locked(KEY, 800))))
    assert r.value is None and (r.parts["grade_lo"], r.parts["grade_hi"]) == (1, 2)


def test_without_the_take_a_view_near_nothing_kept_stays_open() -> None:
    r = cut(bundle(day(B0, B2, take={"take": None}, payroll={KEY: (OWNER_SLOT - 10) * RAO})))
    assert r.value is None and (r.parts["grade_lo"], r.parts["grade_hi"]) == (1, 5)


# ---------------------------------------------------------------- when the cut lock cannot matter
def fixed(size: float, rug: float, imp: float, cv: CheckValue | None = None) -> tuple[bool, int | None]:
    return C.grade_without_cut(CheckValue(size, None), CheckValue(rug, None), CheckValue(imp, None), cv)


def test_the_cut_lock_cannot_matter_when_another_check_is_at_one_or_zero() -> None:
    assert fixed(2.0, 1.0, 0.0) == (True, 1) and fixed(0.5, 1.0, 0.0) == (True, 0) and fixed(99.0, 60.0, 0.0) == (True, 0)
    assert fixed(4.0, 1.0, 0.0) == (False, None)
    assert fixed(4.0, 1.0, 0.0, CheckValue(None, None, parts={"grade_lo": 2, "grade_hi": 5})) == (True, 2)


def test_the_claim_holds_for_every_combination() -> None:
    """brute force: whenever the function says fixed, every cut lock from 0 to 100 (and nothing kept) gives that grade; whenever it says
    open, two of them differ"""
    cuts = [CheckValue(v, None) for v in (0.0, 24.9, 25.0, 50.0, 75.0, 90.0, 100.0)] + [CheckValue(None, 5, parts={"nothing_kept": 1.0})]
    for size, rug, imp in itertools.product((None, 0.5, 2.0, 4.0, 7.0, 12.0, 20.0), (None, 1.0, 12.0, 20.0, 40.0, 60.0), (None, 0.0, -2.0, -4.0, -8.0, -20.0)):
        checks = [CheckValue(x, None) for x in (size, rug, imp)]
        got = {final_grade(checks[0], checks[1], c, checks[2]) for c in cuts}
        ok, g = C.grade_without_cut(*checks)
        assert ok == (len(got) == 1) and (not ok or got == {g})


# ---------------------------------------------------------------- validator take
def epoch(**kw) -> C.Epoch:
    d: dict = dict(hotkey="h", owner=KEY, dividends=820, take=11796, child_take=0, burn=0.0, pool=100.0, shares={KEY: 30.0, CTRL: 20.0, OUT: 50.0})
    return C.Epoch(**(d | kw))


def side_take(e: C.Epoch, *side: str) -> float:
    w = C.Window(bundle(day(B0, B2, take=C.take_parts([e]))), B0)
    return C.validator_take(w, side)


def test_validator_take_is_the_fee_on_other_peoples_stake() -> None:
    t = 11796 / 65535
    assert side_take(epoch(), KEY) == pytest.approx(t * 820 / (1 - t) * 0.7)
    assert side_take(epoch(), KEY, CTRL) == pytest.approx(t * 820 / (1 - t) * 0.5)       # a later owner-side wallet lowers it
    assert side_take(epoch(), CTRL) == 0                                                # not its hotkey


def test_validator_take_with_a_childkey_parent() -> None:
    """child take c on a pure parent; the owner side gets its share g of it. A parent with two children or the same owner gives nothing."""
    t, c = 11796 / 65535, 6553 / 65535
    parents = (C.Parent(900, 0, ("h",), OUT), C.Parent(900, 0, ("h", "h2"), OUT), C.Parent(900, 0, ("h",), KEY))
    want = t * 820 / (1 - t) * 0.7 + 0.3 * 900 * c / (1 - c)
    assert side_take(epoch(child_take=6553, parents=parents), KEY) == pytest.approx(want)


def test_a_hotkey_without_a_stake_pool_belongs_to_its_owner() -> None:
    assert side_take(epoch(pool=0.0, shares={}), KEY) == 0


def test_own_mining_leaves_out_the_owner_hotkeys() -> None:
    m = C.Mechanism(0.5, [0, 10, 30, 60], {1: ("o", KEY), 2: ("a", CTRL), 3: ("b", OUT)})
    n = C.Mechanism(0.5, [100], {0: (None, None)})
    p = C.mined_parts([m, n], 1000.0, "o", KEY)
    assert p == {"mined": 1000.0, "mined_unknown": 500.0, f"mined:{CTRL}": 150.0, f"mined:{OUT}": 300.0}


# ---------------------------------------------------------------- routers and paid wallets
def test_router_payouts_with_tracing_off_count_the_part_the_owner_keys_funded() -> None:
    """balance 100 -> 300, 400 left it: it had 600 to spend, 150 of them from the owner keys = 25%; of the 80 paid out 20 count"""
    paid = {ROUTER: 80 * RAO}
    d = day(B0, B2, router_paid=paid)
    extra = {f"router_out:{ROUTER}": 400 * RAO, f"router_in_keys:{ROUTER}": 150 * RAO, f"router_balance_start:{ROUTER}": 100 * RAO,
             f"router_balance:{ROUTER}": 300 * RAO}
    b = bundle(DayPart(SID, B0, B2, dict(d.parts) | extra), members=((ROUTER, Cls.ROUTER),))
    assert cut(b).parts["router_paid"] == pytest.approx(80) and cut(b, View.K30).parts["router_paid"] == pytest.approx(20)
    no_topup = bundle(d, members=((ROUTER, Cls.ROUTER),))
    assert cut(no_topup, View.K30).parts["router_paid"] == 0                 # the owner keys put nothing in: its balance does not matter
    no_balance = bundle(DayPart(SID, B0, B2, dict(d.parts) | {f"router_in_keys:{ROUTER}": 1}), members=((ROUTER, Cls.ROUTER),))
    assert "stake of router" in (cut(no_balance, View.K30).why_null or "")


def paid_world(unlocked: float, added: float, start: float = 0.0, changed: bool = False) -> tuple[Bundle, dict]:
    p = locked(PAY, added, start)
    if changed:
        p |= dict([C.LockEvent(B2, next(IDX), "mode", PAY, 1).part()])
    w = WalletPoint(SID, B2, PAY, round((unlocked + start + added) * RAO), (LockPoint(PAY, "h", 0, 0),))
    return bundle(day(B0, B2, locks=p), wallets={PAY: w}), {PAY: Paid(Cls.PAID, [(200, 500.0)], returned=100.0)}


def test_a_paid_wallet_gets_credit_up_to_what_it_got_and_does_not_hold_unlocked() -> None:
    """got 400 net, holds 150 unlocked: cap 250; 300 locked, so 250 count"""
    b, ledger = paid_world(150, 300)
    r = cut(b, ledger=ledger)
    assert r.parts["new_locks"] == pytest.approx(250) and r.rows[0]["cap"] == pytest.approx(250)
    assert cut(b, View.K30, ledger).parts["new_locks"] == 0


def test_a_paid_wallet_with_a_loan_needs_the_pool() -> None:
    """what it bought on loan is not its own: how much that is depends on the pool, and "not read" is not "nothing" """
    b, ledger = paid_world(150, 300)
    b.pool, b.missing["pool"] = None, "pool not read today"
    assert cut(b, ledger=ledger).parts["new_locks"] == pytest.approx(250)                                                        # no loan: the pool says nothing here
    b.wallets[PAY] = replace(b.wallets[PAY], collateral=1_000 * RAO, borrowed_tao=500 * RAO)
    r = cut(b, ledger=ledger)
    assert (r.value, r.grade) == (None, None) and "pay back its loan" in r.why_null and "pool not read today" in r.why_null
    b.pool = PoolPoint(SID, B2, 1_000 * RAO, 2_000 * RAO, 10**6 * RAO, 0, 0, RAO // 2)                                             # all 1,000 pay back the loan
    assert cut(b, ledger=ledger).parts["new_locks"] == pytest.approx(250)


def test_a_paid_wallets_miner_deposit_is_not_held_unlocked() -> None:
    """got 400 net, holds 150 unlocked, 60 of it as a miner deposit: 90 can be sold, so the cap is 310"""
    b, ledger = paid_world(150, 300)
    b.wallets[PAY] = replace(b.wallets[PAY], miner_deposit=60 * RAO)
    assert cut(b, ledger=ledger).rows[0]["cap"] == pytest.approx(310) and cut(b, ledger=ledger).parts["new_locks"] == pytest.approx(300)
    b.wallets[PAY] = replace(b.wallets[PAY], miner_deposit=None)
    assert "miner deposit" in cut(b, ledger=ledger).why_null                                                     # 250 or 300: it matters
    b, ledger = paid_world(0, 300)
    b.wallets[PAY] = replace(b.wallets[PAY], miner_deposit=None)
    assert cut(b, ledger=ledger).parts["new_locks"] == pytest.approx(300)                                        # nothing unlocked: it cannot matter


def test_a_paid_wallet_gets_no_credit_for_a_lock_it_had_before() -> None:
    b, ledger = paid_world(0, 300, 200)
    assert cut(b, ledger=ledger).parts["new_locks"] == pytest.approx(200)         # cap 400, 200 of it already used at the start


def test_a_paid_lock_that_changed_mode_gets_no_credit() -> None:
    b, ledger = paid_world(0, 300, changed=True)
    assert cut(b, ledger=ledger).value == 0


def paid_locks(start: float, end: float, mode: int | None, *events: C.LockEvent) -> tuple[Bundle, dict]:
    """a paid wallet with a lock at both ends of the window and these events, beside the owner's slot"""
    p = {f"lock_start_{'perm' if mode else 'rel'}:{PAY}": start * RAO, f"lock:{PAY}": end * RAO} | dict(e.part() for e in events)
    if mode is not None:
        p[f"lock_start_mode:{PAY}"] = mode
    w = WalletPoint(SID, B2, PAY, round(end * RAO), (LockPoint(PAY, "h", 0, 0),))
    return bundle(day(B0, B2, locks=p), wallets={PAY: w}), {PAY: Paid(Cls.PAID, [(200, 500.0)])}


def paid_row(world: tuple[Bundle, dict]) -> tuple[float | None, dict]:
    r = cut(world[0], ledger=world[1])
    return r.parts["lock_release"], next(x for x in r.rows if x["coldkey"] == PAY)


def test_a_paid_lock_that_left_with_a_transfer_is_not_released() -> None:
    """SN74 5GE1WGR1: 82,010 permanent at the start went whole to 5GeqQa2G with a stake transfer, which makes no lock event"""
    release, row = paid_row(paid_locks(82_010, 0, 1))
    assert release == 0 and row["release"] == row["new_locks"] == 0


def test_a_paid_lock_that_left_keeps_its_credit_and_what_was_released_before() -> None:
    """SN35: 300 locked in the window (credit stays, RULES 10.15 T9 looks at events only), then all of it left with a transfer"""
    now = C.RULES.lock_now(300, False, 100)
    add, at = C.LockEvent(B1, next(IDX), "add", PAY, 300 * RAO), B1 + 100
    release, row = paid_row(paid_locks(0, 0, 0, add, C.LockEvent(at, 0, "move", PAY, now * RAO)))
    assert row["new_locks"] == pytest.approx(300) and release == pytest.approx(300 - now)
    assert paid_row(paid_locks(0, 0, 0, add, C.LockEvent(at, 0, "swap", PAY, None)))[0] == pytest.approx(300 - now)
    half = paid_locks(0, C.RULES.lock_now(now / 2, False, B2 - at), 0, add, C.LockEvent(at, 0, "move", PAY, now / 2 * RAO))
    assert paid_row(half)[0] == pytest.approx(300 - now + now / 2 - C.RULES.lock_now(now / 2, False, B2 - at))


def test_a_releasing_paid_lock_that_left_unseen_gives_no_value() -> None:
    for more in ((), (C.LockEvent(B1, 0, "move", PAY, None),)):
        b, ledger = paid_locks(1000, 0, 0, *more)
        assert PAY in (cut(b, ledger=ledger).why_null or "") and cut(b, View.K30, ledger).value is not None


def test_a_lock_that_came_to_a_paid_wallet_changes_neither_its_credit_nor_its_release() -> None:
    """100 of its own locked, 5,000 more came with somebody's stake transfer"""
    own = C.RULES.lock_now(100, False, B2 - B1)
    release, row = paid_row(paid_locks(0, own + 5000, 0, C.LockEvent(B1, next(IDX), "add", PAY, 100 * RAO)))
    assert row["new_locks"] == pytest.approx(100) and release == pytest.approx(100 - own)


def carry(block: int, mode: int | None, ck: str = PAY) -> C.LockEvent:
    return C.LockEvent(block, 1, "carry", ck, mode)


def test_the_lock_of_a_swapped_paid_wallet_counts_from_the_window_start() -> None:
    """SN28 5CedZqnM: its old key held 238,513 releasing; SN9 5Hqad96w: 60,110 permanent uses up the cap, so 9,385 newly locked get no credit"""
    left = C.RULES.lock_now(1000, False, B2 - B0)
    release, row = paid_row(paid_locks(1000, left, 0, carry(B1, 0)))
    assert release == pytest.approx(1000 - left) and row["new_locks"] == 0
    release, row = paid_row(paid_locks(60_110, 69_495, 1, carry(B1, 1), C.LockEvent(B2, next(IDX), "add", PAY, 9_385 * RAO)))
    assert release == 0 and row["new_locks"] == 0 and "note" not in row


def test_a_swap_can_change_the_mode_of_a_paid_lock() -> None:
    kept = C.RULES.lock_now(1000, False, B1 - B0)
    assert paid_row(paid_locks(1000, kept, 0, carry(B1, 1)))[0] == pytest.approx(1000 - kept)
    left = C.RULES.lock_now(1000, False, B2 - B1)
    assert paid_row(paid_locks(1000, left, 1, carry(B1, 0)))[0] == pytest.approx(1000 - left)


def test_a_mode_nobody_read_is_proven_by_the_exact_lock_at_the_end() -> None:
    """SN6 5HMtFEQ9: two swaps between two reads; its 529,880 alpha are all there at the end, so the lock was permanent all the time"""
    assert paid_row(paid_locks(1000, 1000, 1, carry(B1, None), carry(B1 + 50, 1)))[0] == 0
    left = C.RULES.lock_now(1000, False, B2 - B1)
    assert paid_row(paid_locks(1000, left, 1, carry(B1, None)))[0] == pytest.approx(1000 - left)


def with_mode(world: tuple[Bundle, dict], ck: str, mode: int) -> tuple[Bundle, dict]:
    d = world[0].day_parts[-1]
    world[0].day_parts[-1] = DayPart(d.sid, d.from_block, d.to_block, dict(d.parts) | {f"lock_mode:{ck}": mode})
    return world


def test_a_mode_that_is_not_read_or_does_not_fit_the_end_gives_no_value() -> None:
    """never assumed: 9,385 permanent alpha were once taken for releasing"""
    b, ledger = paid_locks(1000, 900, 1, carry(B1, None))
    assert "mode" in (cut(b, ledger=ledger).why_null or "")
    left = C.RULES.lock_now(1000, False, B2 - B0)
    b, ledger = with_mode(paid_locks(1000, left, 0), PAY, 1)
    assert "mode" in (cut(b, ledger=ledger).why_null or "")
    assert paid_row(with_mode(paid_locks(1000, left, 0), PAY, 0))[0] == pytest.approx(1000 - left)
    owner = with_mode((bundle(day(B0, B2, locks=locked(KEY, 0, 1000))), {}), KEY, 0)[0]
    assert "mode" in (cut(owner).why_null or "")


def test_a_mode_not_known_at_the_start_is_the_one_read_at_the_end() -> None:
    """SN9 5EHNApmi at H0: 33,119 of its own locked after more had come with a swap; nothing fits the end exactly, but the lock there is permanent"""
    world = paid_locks(0, 5000, None, C.LockEvent(B1, next(IDX), "add", PAY, 300 * RAO))
    assert paid_row(with_mode(world, PAY, 1))[0] == 0
    world = paid_locks(0, 5000, None, C.LockEvent(B1, next(IDX), "add", PAY, 300 * RAO))
    assert paid_row(with_mode(world, PAY, 0))[0] == pytest.approx(300 - C.RULES.lock_now(300, False, B2 - B1))


def test_two_modes_at_the_start_are_no_single_lock() -> None:
    b, ledger = paid_locks(1000, 1000, 1)
    d = b.day_parts[0]
    b.day_parts = [DayPart(d.sid, d.from_block, d.to_block, dict(d.parts) | {f"lock_start_rel:{PAY}": 5 * RAO})]
    assert "mode" in (cut(b, ledger=ledger).why_null or "")


@pytest.mark.parametrize(("start", "null"), [(B0, False), (B0 + 1, False), (B0 + 2, True), (B2, True)])
def test_a_former_owner_that_became_a_key_inside_the_window_gives_no_value(start: int, null: bool) -> None:
    """what it did before the owner change does not count (RULES 10.17) and its days cannot be split"""
    b = bundle(day(B0, B2, locks={}), members=((OUT, Cls.OWNER_KEY),))
    b.day_parts = [day(B0, B2, locks={}, side=(KEY, CTRL, OUT), lock_wallets=(KEY, CTRL, OUT))]
    b.members[-1] = Member(SID, OUT, Cls.OWNER_KEY, start, sign=HOLDS)
    for got in (cut(b), cut(b, View.K30), C.core_flow(b, View.L30, CheckValue(0.0, 5, parts={"tao": 0.0}))):
        assert ("former owner" in (got.why_null or "")) is null


def test_a_paid_lock_the_chain_releases_is_still_released() -> None:
    left = C.RULES.lock_now(1000, False, B2 - B0)
    release, row = paid_row(paid_locks(1000, left, 0))
    assert release == pytest.approx(1000 - left) and "note" not in row


@pytest.mark.parametrize("permanent", [True, False])
def test_a_paid_lock_made_in_the_window_is_followed_in_its_own_mode(permanent: bool) -> None:
    """no lock at the start and the mode not read: both ways a lock can go are its own"""
    end = C.RULES.lock_now(300, permanent, B2 - B1)
    release, row = paid_row(paid_locks(0, end, None, C.LockEvent(B1, next(IDX), "add", PAY, 300 * RAO)))
    assert row["new_locks"] == pytest.approx(300) and release == pytest.approx(300 - end) and "note" not in row


def test_a_paid_lock_the_chain_took_from_a_failed_pledge_gets_no_credit() -> None:
    """300 locked in the window and pledged; the buy-long expired at a loss and the chain kept 210 of it (LendingBuyLongLockReduced = unlock)"""
    b, ledger = paid_world(0, 300)
    assert cut(b, ledger=ledger).parts["new_locks"] == pytest.approx(300)
    d = b.day_parts[0]
    b.day_parts = [DayPart(d.sid, d.from_block, d.to_block, dict(d.parts) | dict([C.LockEvent(B2, next(IDX), "unlock", PAY, 210 * RAO).part()]))]
    assert cut(b, ledger=ledger).parts["new_locks"] == 0


def mode_event(block: int, mode: int) -> C.LockEvent:
    return C.LockEvent(block, next(IDX), "mode", PAY, mode)


def test_what_a_paid_lock_released_after_its_mode_changed_counts_and_earns_no_credit() -> None:
    """SN28 5CedZqnM: 419,152 permanent at the window start went releasing at block 9,038,322; what the chain freed from there on is kept alpha
    (RULES 10.10), the change bars the credit only (10.15 T9)"""
    left = C.RULES.lock_now(1000, False, B2 - B1)
    release, row = paid_row(paid_locks(1000, left, 1, mode_event(B1, 0)))
    assert release == pytest.approx(1000 - left) and row["release"] == pytest.approx(1000 - left)
    assert row["new_locks"] == 0 and "no credit" in row["note"]
    kept = C.RULES.lock_now(1000, False, B1 - B0)                                 # the other way: released up to the change
    assert paid_row(paid_locks(1000, kept, 0, mode_event(B1, 1)))[0] == pytest.approx(1000 - kept)


def test_a_change_of_the_mode_before_a_swap_counts_with_the_mode_the_new_key_had() -> None:
    left = C.RULES.lock_now(1000, False, B2 - B1)
    assert paid_row(paid_locks(1000, left, 1, mode_event(B1, 0), carry(B1 + 50, 0)))[0] == pytest.approx(1000 - left)


def test_a_lock_made_in_the_window_that_changed_mode_releases_from_the_change_on() -> None:
    """set to permanent, 300 locked, set to releasing 100 blocks later: no credit"""
    at = B1 + 100
    left = C.RULES.lock_now(300, False, B2 - at)
    add = C.LockEvent(B1, next(IDX), "add", PAY, 300 * RAO)
    release, row = paid_row(paid_locks(0, left, None, mode_event(B1 - 1, 1), add, mode_event(at, 0)))
    assert row["new_locks"] == 0 and release == pytest.approx(300 - left)


def test_unlocked_alpha_of_a_paid_wallet_is_released() -> None:
    release, row = paid_row(paid_locks(1000, 700, 1, C.LockEvent(B1, next(IDX), "unlock", PAY, 300 * RAO)))
    assert release == pytest.approx(300) and row["new_locks"] == 0
    b, ledger = paid_locks(1000, 700, 1, C.LockEvent(B1, next(IDX), "unlock", PAY, None))
    assert "not read" in (cut(b, ledger=ledger).why_null or "")


def test_a_lock_moved_to_another_hotkey_of_the_same_paid_wallet_stays_a_lock() -> None:
    release, row = paid_row(paid_locks(1000, 1000, 1, C.LockEvent(B1, next(IDX), "move", PAY, 0, PAY)))
    assert release == 0 and row["new_locks"] == 0 and "note" in row


def test_a_mode_change_without_the_lock_at_the_change_gives_no_value() -> None:
    """a part left the wallet and nobody saw when: what was released before or since the change is not known"""
    left = C.RULES.lock_now(1000, False, B2 - B1)
    kept = C.RULES.lock_now(1000, False, B1 - B0)
    for world in (paid_locks(1000, left / 2, 1, mode_event(B1, 0)), paid_locks(1000, kept / 2, 0, mode_event(B1, 1))):
        assert PAY in (cut(world[0], ledger=world[1]).why_null or "")


def test_a_start_mode_that_decides_the_release_and_is_not_known_gives_no_value() -> None:
    """locked, then set to permanent, then all of it left: released before the change if it was releasing, nothing if not"""
    add = C.LockEvent(B1, next(IDX), "add", PAY, 300_000 * RAO)
    b, ledger = paid_locks(0, 0, None, add, mode_event(B1 + 100, 1), C.LockEvent(B1 + 200, 0, "swap", PAY, None))
    assert "mode" in (cut(b, ledger=ledger).why_null or "")


def test_a_mode_change_whose_new_mode_was_not_read_is_never_assumed() -> None:
    unread = C.LockEvent(B1, next(IDX), "mode", PAY, None)
    left = C.RULES.lock_now(1000, False, B2 - B1)
    assert paid_row(paid_locks(1000, left, 1, unread))[0] == pytest.approx(1000 - left)      # the exact lock at the end tells
    b, ledger = paid_locks(1000, 900, 1, unread)
    assert "mode" in (cut(b, ledger=ledger).why_null or "")


def test_an_owner_lock_the_chain_took_from_a_failed_pledge_is_released() -> None:
    """1,000 locked at the start, 700 of it taken: the locks add up, and nothing of it is a new lock"""
    r = cut(bundle(day(B0, B2, locks=locked(KEY, 0, 1000, 300) | dict([C.LockEvent(B1, 0, "unlock", KEY, 700 * RAO).part()]))))
    assert r.value == 0 and r.parts["lock_release"] == pytest.approx(700)


def test_a_paid_lock_without_an_exact_holding_gives_no_value() -> None:
    b, ledger = paid_world(0, 300)
    b.wallets.clear()
    assert "not read" in (cut(b, ledger=ledger).why_null or "")


def test_rows_of_mining_and_recycling_add_up_to_their_parts() -> None:
    mined = {"mined": 1.0} | {f"mined:{ck}": x * RAO for ck, x in ((CTRL, 30.0), (ROUTER, 50.0), (OUT, 9.0))}
    b = bundle(day(B0, B1, mined=mined, recycled={KEY: 5 * RAO, OUT: 7 * RAO}), day(B1, B2, mined=mined), members=((ROUTER, Cls.ROUTER),))
    r = cut(b)
    assert [x for x in r.rows if "mined" in x] == [{"coldkey": CTRL, "group": "controlled", "mined": 60.0, "router": False},
                                                   {"coldkey": ROUTER, "group": "controlled", "mined": 100.0, "router": True}]
    assert [x for x in r.rows if "recycled" in x] == [{"coldkey": KEY, "group": "owner_key", "recycled": 5.0}]
    for view in (View.L30, View.K30):
        r = cut(b, view)
        assert sum(x.get("mined", 0) for x in r.rows) == pytest.approx((r.parts["self_mining"] or 0) + (r.parts["router_mining"] or 0))
        assert sum(x.get("recycled", 0) for x in r.rows) == pytest.approx(r.parts["recycled_events"])


def test_what_a_paid_wallet_mined_is_listed_and_not_counted() -> None:
    mined = {"mined": 1.0, "mined_linked": 1, f"mined:{CTRL}": 30.0 * RAO, f"mined:{PAY}": 9.0 * RAO, f"mined:{OUT}": 7.0 * RAO}
    who = (Member(SID, PAY, Cls.PAID, 100, sign="owner_tao_payment"),)
    b = bundle(day(B0, B2, mined=mined))
    b.members.extend(who)
    r = cut(b)
    assert [x for x in r.rows if x.get("counts") is False] == [{"coldkey": PAY, "group": "paid", "mined": 9.0, "router": False, "counts": False}]
    assert sum(x.get("mined", 0) for x in r.rows if x.get("counts", True)) == pytest.approx(30) == pytest.approx(r.parts["self_mining"])
    assert not [x for x in cut(b, View.K30).rows if "mined" in x]
    unread = bundle(day(B0, B1, mined=mined), day(B1, B2, mined={k: v for k, v in mined.items() if k != "mined_linked"}))
    unread.members.extend(who)
    assert not [x for x in cut(unread).rows if x.get("counts") is False] and cut(unread).parts["self_mining"] == pytest.approx(60)


def test_a_swapped_owner_key_carries_its_lock_and_its_mode() -> None:
    """the owner key with a permanent 1,000 is swapped for CTRL after a day: nothing new, nothing released, the row names the old key"""
    ev = dict([C.LockEvent(B1, 0, "swap", KEY, None, CTRL).part()])
    r = cut(bundle(day(B0, B2, locks=ev | {f"lock_start_perm:{KEY}": 1000 * RAO, f"lock:{CTRL}": 1000 * RAO})))
    assert r.value == 0 and r.parts["lock_release"] == 0
    assert r.rows == [{"coldkey": CTRL, "group": "controlled", "new_locks": 0.0, "start_key": KEY}]


# ---------------------------------------------------------------- core flow
CORE = {"miner_tao": 100 * RAO, "withheld": 0.3, "inc_owner_hotkey": 0.1, f"inc:{CTRL}": 0.4, "router_paid_tao": 2 * RAO, "payroll_tao": 3 * RAO,
        f"payroll_tao:{CTRL}": 3 * RAO, "chain_buys_tao": 40 * RAO, "root_sells_tao": 5 * RAO}
FLOW = CheckValue(-1.0, 4, parts={"tao": -10.0, "days": 30.0, "pool_now": 1000.0})


def effect(net: float, tao: float = 1000) -> float:
    """% by hand: the net TAO as one trade in a pool of `tao` TAO"""
    return 100 * ((1 + net / tao) ** 2 - 1) if net > 0 else 100 * ((tao / (tao - net)) ** 2 - 1)


def test_core_flow_knows_an_unread_payer() -> None:
    parts = {k: v for k, v in CORE.items() if not k.startswith("payroll")} | {"payroll_tao": 0.0, f"payroll_tao:{CTRL}": None}
    b = bundle(day(B0, B2, core=parts))
    assert C.core_flow(b, View.L30, FLOW).value is None and C.core_flow(b, View.K30, FLOW).value is not None


def test_core_flow_adds_the_legs() -> None:
    """outside miners: min(1 - 0.1 - 0.4, 1 - 0.3) = 50% of 100; total -10 - 50 - 2 - 3 + 40 - 5 = -30 on a pool of 1,000"""
    r = C.core_flow(bundle(day(B0, B2, core=CORE)), View.L30, FLOW)
    assert r.parts["total"] == pytest.approx(-30) and r.value == pytest.approx(effect(-30)) and r.grade is None
    off = C.core_flow(bundle(day(B0, B2, core=CORE)), View.K30, FLOW)
    assert off.parts["miner_emission"] == pytest.approx(-70) and off.parts["payroll"] == 0      # capped at what was not held back


def test_a_day_in_two_pieces_is_judged_piece_by_piece() -> None:
    """100 at 50% outside (0.3 held back) and 100 with everything outside but 0.9 held back: 50 + 10, not the 80 of the two means"""
    more = {"pieces": 2, "miner_tao@1": 100 * RAO, "withheld@1": 0.9, "inc_owner_hotkey@1": 0.0}
    r = C.core_flow(bundle(day(B0, B2, core=CORE | more)), View.L30, FLOW)
    assert r.parts["miner_emission"] == pytest.approx(-60)
    lost = C.core_flow(bundle(day(B0, B2, core=CORE | more | {"withheld@1": None})), View.L30, FLOW)
    assert lost.value is None and "not read" in (lost.why_null or "")


def test_core_flow_is_the_plain_window_under_30_days_and_the_average_month_above() -> None:
    r = C.core_flow(bundle(day(B0, B2, core=CORE)), View.L180, FLOW)
    assert r.value == r.parts["window_pct"] == pytest.approx(effect(-30))
    legs = dict.fromkeys(C.CORE_LEGS, 0.0) | {"owner": -300.0}
    got = [C.core_value(legs, v, days * 7200, 1000) for v, days in ((View.L180, 60), (View.L180, 29), (View.L30, 30))]
    assert [x.value for x in got] == pytest.approx([effect(-150), effect(-300), effect(-300)]) and all(x.parts["window_pct"] == pytest.approx(effect(-300)) for x in got)


def test_core_flow_needs_the_pool_of_now_alone() -> None:
    b = bundle(day(B0, B1, core=CORE), day(B1, B2, core=CORE))
    b.pool_start = {30: None, 180: None}
    assert C.core_flow(b, View.L30, FLOW).value == pytest.approx(effect(-50))
    b.pool = None
    r = C.core_flow(b, View.L30, FLOW)
    assert r.value is None and "the pool at the score block" in (r.why_null or "") and r.parts["total"] == pytest.approx(-50)
    b.missing["pool_start:30"] = "trading never started"
    assert "never started" in (C.core_flow(b, View.L30, FLOW).why_null or "")


def test_a_kept_core_flow_takes_owner_flow_and_pool_of_the_score() -> None:
    """also one of 0.2.8, which has no length of its window"""
    kept = C.core_flow(bundle(day(B0, B2, core=CORE)), View.L30, FLOW)
    now = CheckValue(-3.0, 3, parts={"tao": -40.0, "days": 30.0, "pool_now": 500.0})
    old = replace(kept, value=-9.0, parts={k: kept.parts[k] for k in (*C.CORE_LEGS, "total", "window_pct")})
    for core in (kept, old):
        got = C.one_owner_flow(result(now, core)).core_flow
        assert got.parts["owner"] == -40 and got.parts["total"] == pytest.approx(-60) and got.value == pytest.approx(effect(-60, 500)) and got.parts["days"] == pytest.approx(core.parts.get("days", 30))
    lost = C.one_owner_flow(result(CheckValue(None, None, why_null="no answer"), kept)).core_flow
    assert lost.value is None and lost.why_null == "Owner flow: no answer" and lost.parts["owner"] is None and lost.parts["chain_buys"] == 40


def result(flow: CheckValue, core: CheckValue) -> Result:
    none = CheckValue(None, None)
    return Result(SID, View.L30, B2, None, None, none, none, none, flow, core)


@pytest.mark.parametrize("leg", ["miner_tao", "router_paid_tao", "payroll_tao", "chain_buys_tao", "root_sells_tao"])
def test_core_flow_without_a_leg_has_no_value(leg: str) -> None:
    r = C.core_flow(bundle(day(B0, B2, core=CORE | {leg: None})), View.L30, FLOW)
    assert r.value is None and "not read" in (r.why_null or "")


def test_sets_are_those_of_the_scorer() -> None:
    assert sets_of(bundle(day(B0, B2))).side == {KEY, CTRL}


# ---------------------------------------------------------------- locked alpha that is paid out: off the kept alpha and off the new locks, by one definition (is_payout)
A_KEY, A_ROUTER, A_CONTRACT, A_OUT, A_MINER = (address("0x" + c * 64) for c in "12345")
FULL = OWNER_SLOT


def locked_and_sent(to: str, sender: str = A_KEY, *, old: float = 0.0, new: float = 0.0, sent: float = 0.0, miner: bool = False, back: bool = False, router_paid: float = 0.0, payroll: float = 0.0, on: str = "",
                    view: View = View.L30, unlocked: bool = False) -> CheckValue:
    """`sender` holds a permanent lock of `old`, locks `new` on the first day and sends `sent` of its lock (or of free alpha) to `to` on the second one"""
    acts = [Act(B0 - 9, 0, "mode", ck, 1) for ck in (A_KEY, A_ROUTER, A_CONTRACT, A_OUT, A_MINER)] + [Act(B0 - 5, 1, "add", sender, old * RAO), Act(B0 + 10, 1, "add", sender, new * RAO)]
    if sent and not unlocked:
        acts.append(Act(B1 + 10, 1, "move", sender, sent * RAO, to, True, miner))
        if back:
            acts.append(Act(B1 + 20, 1, "move", to, sent * RAO, sender, True, False))
    if on:
        acts.append(Act(B1 + 20, 1, "move", to, sent * RAO, on, True, True))
    left = old + new - (0 if back or unlocked else sent)
    who = (A_KEY, A_ROUTER, A_CONTRACT)
    held = {f"lock:{A_CONTRACT}": sent * RAO} if to == A_CONTRACT and sent and not back and not unlocked and not on else {}
    locks = held | {f"lock_start_{k}:{ck}": 0.0 for ck in who for k in ("perm", "rel")} | {f"lock_start_mode:{ck}": 1 for ck in who} | {f"lock_start_perm:{sender}": old * RAO, f"lock:{sender}": left * RAO}
    ev = [C.LockEvent(e.block, e.idx, e.kind, e.who, e.amount, e.to) for e in acts if e.block > B0 and e.who in who and e.amount]
    d = day(B0, B2, router_paid={A_ROUTER: router_paid * RAO} if router_paid else {}, payroll={sender: payroll * RAO} if payroll else {}, locks=locks | dict(e.part() for e in ev),
            side=who, lock_wallets=who)
    b = bundle(d)
    b.members = [Member(SID, A_KEY, Cls.OWNER_KEY, 100), Member(SID, A_ROUTER, Cls.ROUTER, 100), Member(SID, A_CONTRACT, Cls.CONTROLLED, 100, None, PAYOUT)]
    b.lock_life = LockLife(tuple(acts))
    return cut(b, view)


def test_the_payouts_of_a_day_and_of_a_lock_have_one_definition() -> None:
    own, contracts, hubs = {A_KEY, A_ROUTER}, {A_CONTRACT}, {"hub"}

    def ask() -> bool:
        raise AssertionError("a router's payout asks for no miner")
    assert [C.is_payout(True, to, own, contracts, hubs, ask) for to in (A_OUT, A_CONTRACT, A_KEY, "hub", C.ZERO)] == [True, True, False, False, False]
    assert [C.is_payout(False, A_OUT, own, contracts, hubs, lambda was=was: was) for was in (True, False, None)] == [True, False, None]
    assert [C.is_payout(False, to, own, contracts, hubs, lambda: True) for to in (A_KEY, C.ZERO)] == [False, False]
    for in_own, in_con, in_hub, router, was in itertools.product((False, True), (False, True), (False, True), (False, True), (None, True, False)):          # as the two sides of the sum had it before
        for to in (A_OUT, C.ZERO):
            o, c, h = ({to} if x else set[str]() for x in (in_own or in_con, in_con, in_hub))
            before = (to in c or to not in o | h | {C.ZERO}) if router else False if to in o or to == C.ZERO else was
            assert C.is_payout(router, to, o, c, h, lambda was=was: was) == before, (to, in_own, in_con, in_hub, router, was)


@pytest.mark.parametrize(("to", "miner"), [(A_OUT, False), (A_OUT, True)])
def test_a_lock_that_a_router_pays_out_comes_off_on_both_sides(to: str, miner: bool) -> None:
    """half of what the router locked goes to a wallet outside: 50 of 100 is not 50 of 50"""
    half = FULL / 2
    kept = locked_and_sent(to, A_ROUTER, new=FULL)
    paid = locked_and_sent(to, A_ROUTER, new=FULL, sent=half, miner=miner, router_paid=half)
    assert kept.value == pytest.approx(100) and paid.parts["new_locks"] == pytest.approx(half) and paid.parts["net_kept"] == pytest.approx(half)
    less = locked_and_sent(to, A_ROUTER, new=half, sent=half, miner=miner, router_paid=half)
    assert less.value == 0 and less.parts["net_kept"] == pytest.approx(half), "50 locked and all of it paid out: nothing is locked"
    back = locked_and_sent(to, A_ROUTER, new=half, sent=half, miner=miner, router_paid=half, back=True)
    assert back.value == pytest.approx(50) and back.parts["router_paid"] == pytest.approx(0), "it came back: as if it had never left"


def test_a_lock_that_goes_into_a_payout_contract_comes_off_on_both_sides() -> None:
    half = FULL / 2
    for on in ("", A_OUT):                                                   # the contract keeps it, or pays a miner with it: that is not counted again
        paid = locked_and_sent(A_CONTRACT, A_ROUTER, new=FULL, sent=half, router_paid=half, on=on)
        assert paid.parts["new_locks"] == pytest.approx(half) and paid.parts["net_kept"] == pytest.approx(half), on
    back = locked_and_sent(A_CONTRACT, A_ROUTER, new=half, sent=half, back=True)             # what comes back is off the router's payouts already (contracts.py)
    assert back.value == pytest.approx(50) and back.parts["net_kept"] == pytest.approx(FULL)
    owner = locked_and_sent(A_CONTRACT, A_KEY, new=half, sent=half)
    assert owner.value == 0 and owner.parts["new_locks"] == pytest.approx(0)


@pytest.mark.parametrize("miner", [True, False])
def test_an_old_lock_sent_to_a_wallet_with_a_uid_gains_no_more_than_free_alpha_does(miner: bool) -> None:
    """an owner locks a part of his cut and sends an old lock to a wallet of his own that is a registered miner: the kept alpha falls, and so do the new locks"""
    for new in (0.25 * FULL, 0.5 * FULL, 0.9 * FULL):
        for sent in (0.1 * FULL, 0.4 * FULL):
            stays = locked_and_sent(A_MINER, old=FULL, new=new)
            old = locked_and_sent(A_MINER, old=FULL, new=new, sent=sent, miner=miner, payroll=sent if miner else 0)
            free = locked_and_sent(A_MINER, old=FULL, new=new, sent=sent, miner=miner, payroll=sent if miner else 0, unlocked=True)
            assert old.value is not None and stays.value is not None and free.value is not None
            assert old.value <= stays.value + 1e-9 and old.value <= free.value + 1e-9 and (old.grade or 0) <= (stays.grade or 0)
