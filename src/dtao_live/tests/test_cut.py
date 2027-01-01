"""Owner cut lock and Core flow on small hand-made subnets. Every expected number is worked out by hand from RULES_FINAL."""
from __future__ import annotations

import itertools
import math
from collections.abc import Sequence
from dataclasses import replace

import pytest

from dtao_live import cut as C
from dtao_live.contracts import PAYOUT
from dtao_live.events import address
from dtao_live.ledger import Account, Hop, Ledger, Term
from dtao_live.model import RAO, Act, Bundle, CheckValue, Cls, DayPart, Kind, LockLife, LockPoint, Member, Move, PoolPoint, Result, SubnetId, View, WalletPoint
from dtao_live.score import RULES, sets_of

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
                  wallets=wallets or {}, day_parts=list(days), moves={w: [] for w, _c in who}, lock_life=LockLife(), ledgers={False: Ledger(), True: Ledger()},
                  sides={True: {w: [Term(0)] for w, _c in who}, False: {KEY: [Term(0)]}})


def pay(block: int, src: str, alpha: float, dst: str = OUT, why: str = "miner", whole: float | None = None) -> Hop:
    """miner pay in the trail: `alpha` of it the owner's"""
    return Hop(block, 1, src, dst, int(alpha * RAO), 0, 1, int((whole or alpha) * RAO), int(alpha * RAO), why)


def paying(b: Bundle, *on: Hop, off: tuple[Hop, ...] = (), tao: float = 0.0) -> Bundle:
    """with this trail; every transfer of it was worth `tao`"""
    b.ledgers = {True: Ledger(trail=list(on)), False: Ledger(trail=list(off))}
    b.transfer_tao = {(h.block, h.idx): int(tao * RAO) for h in (*on, *off)}
    return b


def cut(b: Bundle, view: View = View.L30) -> CheckValue:
    if b.lock_life is not None and not b.lock_life.every:
        b.lock_life = replace(b.lock_life, every=acts_of(b.day_parts))
    return C.owner_cut_lock(b, view)


def acts_of(days: Sequence[DayPart]) -> tuple[Act, ...]:
    """the locks of the days as the chain's acts: what was there at the start, then the events. The service has them from the events themselves (lock_moves.py)"""
    if not days:
        return ()
    first, last, out = min(days, key=lambda d: d.from_block), max(days, key=lambda d: d.from_block), list[Act]()
    modes = {k.split(":")[1]: v for d, name in ((last, "lock_mode:"), (first, "lock_start_mode:")) for k, v in d.parts.items() if k.startswith(name) and v is not None}
    locks = [k.split(":")[4] for d in days for k in d.parts if k.startswith("lock_ev:") and k.split(":")[3] == "add"]
    out += [Act(first.from_block, 0, "mode", ck, float(v)) for ck, v in (dict.fromkeys(locks, 1.0) | modes).items()]
    for k, v in first.parts.items():
        kind, _, ck = k.partition(":")
        if kind in ("lock_start_perm", "lock_start_rel") and v:
            out += [Act(first.from_block, 0, "mode", ck, float(kind == "lock_start_perm")), Act(first.from_block, 1, "add", ck, v)]
    known = {e.who for e in out}
    for e in sorted((C.LockEvent.parse(k, v) for d in days for k, v in d.parts.items() if k.startswith("lock_ev:")), key=lambda e: (e.block, e.idx)):
        if e.kind == "move" and e.coldkey not in known and e.amount:                                    # it had it before
            out += [Act(first.from_block, 0, "mode", e.coldkey, 1.0), Act(first.from_block, 1, "add", e.coldkey, e.amount)]
        if e.amount is not None or e.kind == "swap":
            out.append(Act(e.block, e.idx, "mode" if e.kind == "carry" else e.kind, e.coldkey, e.amount or 0.0, e.to))
    return tuple(sorted(out, key=lambda a: (a.block, a.idx)))


def locked(ck: str, alpha: float, start: float = 0.0, end: float | None = None) -> dict:
    """a permanent lock of `start`, `alpha` added in the last block, `end` read at the end"""
    ev = dict([C.LockEvent(B2, next(IDX), "add", ck, alpha * RAO).part()]) if alpha else {}
    return ev | {f"lock_start_perm:{ck}": start * RAO, f"lock_start_mode:{ck}": 1, f"lock:{ck}": (start + alpha if end is None else end) * RAO}


IDX = itertools.count()
OWNER_SLOT = 2 * DAY * 0.18                    # alpha over the two days


def test_new_locks_over_the_net_cut() -> None:
    r = cut(bundle(day(B0, B1, locks=locked(KEY, 648)), day(B1, B2, locks=locked(KEY, 0, 648))))
    assert r.value == pytest.approx(100 * 648 / OWNER_SLOT)
    assert r.grade == 5 and r.rows == [{"coldkey": KEY, "group": "owner_key", "new_locks": 648.0}]
    assert r.parts["net_kept"] == pytest.approx(OWNER_SLOT)


def test_two_days_equal_one_long_day() -> None:
    a = cut(paying(bundle(day(B0, B1, locks=locked(KEY, 300)), day(B1, B2, locks=locked(KEY, 200, 300))), pay(B1 + 5, KEY, 50)))
    b = cut(paying(bundle(day(B0, B2, locks=locked(KEY, 500))), pay(B1 + 5, KEY, 50)))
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
    x = 500 - releasing(500, DAY)
    assert r.value == pytest.approx(100 * (500 - lost) / (OWNER_SLOT + x)), "the lock takes back what the old one lost that day; what it loses itself comes off that first (rules 8.1)"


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


def test_a_lock_from_outside_covers_nothing_the_owner_kept() -> None:
    """10.14, rules 8.1 (e): a lock that arrives locked is old stock"""
    locks = locked(KEY, 0, 0, 500) | dict([C.LockEvent(B1, 1, "move", OUT, 500 * RAO, KEY).part()])
    assert cut(bundle(day(B0, B2, locks=locks))).value == 0


def test_payouts_and_recycled_come_off() -> None:
    """miner pay comes from the trail alone: what the stored days say of it is for releases up to 0.2.15"""
    b = paying(bundle(day(B0, B2, locks=locked(KEY, 1000), payroll={CTRL: 999 * RAO}, recycled={KEY: 500 * RAO})), pay(B1, CTRL, 90), pay(B1 + 1, KEY, 2), pay(B0, KEY, 77),
               off=(pay(B1, CTRL, 30, whole=90), pay(B1 + 1, KEY, 2)))
    assert cut(b).parts["net_kept"] == pytest.approx(OWNER_SLOT - 592) and cut(b, View.K30).parts["net_kept"] == pytest.approx(OWNER_SLOT - 532)


def test_recycled_takes_off_at_most_the_gross_cut() -> None:
    """5,000 locked, 4,000 of it unlocked: the 4,000 stay in the net although far more than the cut was recycled"""
    ev = dict([C.LockEvent(B1, 0, "unlock", KEY, 4000 * RAO).part()])
    r = cut(bundle(day(B0, B2, locks=locked(KEY, 10, 5000, 1010) | ev, recycled={KEY: 1e6 * RAO})))
    assert r.parts["recycled"] == pytest.approx(OWNER_SLOT) and r.parts["net_kept"] == pytest.approx(4000) and r.parts["new_locks"] == pytest.approx(10)


def test_nothing_kept_is_the_best_grade_without_a_value() -> None:
    r = cut(paying(bundle(day(B0, B2)), pay(B1, KEY, OWNER_SLOT - 143)))          # 143 of 14,400 = 0.99%
    assert (r.value, r.grade, r.parts["nothing_kept"], r.why_null) == (None, 10, 1.0, RULES.NOTHING_KEPT_REASON)
    assert cut(paying(bundle(day(B0, B2)), pay(B1, KEY, OWNER_SLOT - 145))).grade == 4       # 1.01%: judged, nothing locked


def test_tracing_off_leaves_out_controlled_wallets() -> None:
    d = day(B0, B2, mined={"mined": 1.0, f"mined:{CTRL}": 100.0 * RAO}, locks=locked(CTRL, 50))
    assert cut(bundle(d)).parts["net_kept"] == pytest.approx(OWNER_SLOT + 100)
    off = cut(bundle(d), View.K30)
    assert off.parts["net_kept"] == pytest.approx(OWNER_SLOT) and off.value == 0


# ---------------------------------------------------------------- missing inputs
@pytest.mark.parametrize("group", ["mined", "router_paid", "recycled", "locks", "slots"])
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


def test_without_the_trail_there_is_no_value_and_never_zero_pay() -> None:
    b = bundle(day(B0, B2, core=CORE))
    b.ledgers = {}
    b.missing["ledger"] = "a reason"
    for view in (View.L30, View.K30):
        assert cut(b, view).value is None and cut(b, view).why_null == "a reason" and C.core_flow(b, view, FLOW).value is None


def test_a_hole_between_the_days_gives_no_value() -> None:
    assert "hole" in (cut(bundle(day(B0, B0 + 100), day(B1, B2))).why_null or "")
    assert "end at" in (cut(bundle(day(B0, B1))).why_null or "")


def test_without_the_validator_take_zero_new_locks_is_still_zero() -> None:
    r = cut(bundle(day(B0, B2, take={"take": None})))
    assert (r.value, r.grade) == (0.0, 4)


def test_without_the_validator_take_there_is_no_value() -> None:
    """800 locked: 31% of the owner slot alone, 9% of the owner and the whole validator slot"""
    r = cut(bundle(day(B0, B2, take={"take": None}, locks=locked(KEY, 800))))
    assert (r.value, r.grade) == (None, None) and r.why_null


def test_without_the_take_a_view_near_nothing_kept_stays_open() -> None:
    r = cut(paying(bundle(day(B0, B2, take={"take": None})), pay(B1, KEY, OWNER_SLOT - 10)))
    assert (r.value, r.grade) == (None, None) and r.why_null


# ---------------------------------------------------------------- validator take
def epoch(**kw) -> C.Epoch:
    d: dict = dict(hotkey="h", owner=KEY, dividends=820, take=11796, child_take=0, burn=0.0, pool=100.0, shares={KEY: 30.0, CTRL: 20.0, OUT: 50.0})
    return C.Epoch(**(d | kw))


def side_take(e: C.Epoch, *side: str) -> float:
    w = C.Window(bundle(day(B0, B2, take=C.take_parts([e]))), B0)
    return w.take(lambda _block: frozenset(side))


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


# ---------------------------------------------------------------- routers
def routed(*days: DayPart, alpha: float = 80, **more) -> Bundle:
    """a payment router that paid out `alpha` by the days"""
    return bundle(*(days or (day(B0, B2, router_paid={ROUTER: alpha * RAO}, core=CORE, **more),)), members=((ROUTER, Cls.ROUTER),))


def test_what_a_router_paid_out_counts_in_full_and_with_tracing_off_the_owners_part_by_its_account() -> None:
    """RULES 10.3.6, 10.25: 80 paid out, 20 of them the owner's. Core flow has the 2 TAO of all payouts in both views"""
    b = paying(routed(), pay(B1, ROUTER, 80, why="router"), off=(pay(B1, ROUTER, 20, why="router", whole=80),), tao=2)
    assert cut(b).parts["router_paid"] == pytest.approx(80) and cut(b, View.K30).parts["router_paid"] == pytest.approx(20)
    assert [C.core_flow(b, v, FLOW).parts["router_paid"] for v in (View.L30, View.K30)] == [-2, -2]


def test_what_a_router_sent_before_its_sign_was_complete_is_followed_and_no_pay() -> None:
    """MP-1. The days count all 80 by the class of now; 50 of them, in a transfer of 60 for 1.2 TAO, were the owner's then: they count when they are sold. The rest is its own, and pay"""
    early = Hop(B0 + 5, 1, ROUTER, AWAY, 40 * RAO, 10 * RAO, 2, 60 * RAO)
    b = paying(routed(), early, off=(early,), tao=1.2)
    assert cut(b).parts["router_paid"] == pytest.approx(30) and cut(b, View.K30).parts["router_paid"] == 0
    assert [C.core_flow(b, v, FLOW).parts["router_paid"] for v in (View.L30, View.K30)] == pytest.approx([-1, -1])


def test_what_a_router_sends_home_adds_nothing() -> None:
    """F3, MP-1: it was no payout in the days, so nothing is put back"""
    home = Hop(B1, 1, ROUTER, KEY, 40 * RAO, 0, 2, 40 * RAO)
    to_controlled = Hop(B1, 1, ROUTER, CTRL, 40 * RAO, 0, 2, 40 * RAO)
    burned = Hop(B1, 1, ROUTER, C.ZERO, 40 * RAO, 0, 2, 40 * RAO)
    for h in (home, to_controlled, burned):
        b = paying(routed(), h, off=(h,), tao=1)
        assert cut(b).parts["router_paid"] == pytest.approx(80) and C.core_flow(b, View.L30, FLOW).parts["router_paid"] == C.core_flow(b, View.K30, FLOW).parts["router_paid"] == -2


@pytest.mark.parametrize("to", ["exchange", address("0x" + (b"modl" + bytes(28)).hex())], ids=["listed exchange", "account without a key"])
def test_what_a_router_sends_to_an_exchange_is_no_miner_pay_also_what_it_mined_itself(to: str) -> None:
    """RULES 10.3.6, the receiver first. The days know no exchanges: 30 of the 80 went to one, for 0.6 TAO, whoever's alpha it was"""
    b = paying(routed(), tao=0)
    b.exchanges = frozenset({"exchange"})
    b.moves |= {ROUTER: [Move(SID, at, 1, ROUTER, None, Kind.XFER_OUT, 30 * RAO, None, to) for at in (B0, B1)]}
    b.transfer_tao = {(B1, 1): int(0.6 * RAO)}
    assert cut(b).parts["router_paid"] == pytest.approx(50) and cut(b, View.K30).parts["router_paid"] == 0
    assert [C.core_flow(b, v, FLOW).parts["router_paid"] for v in (View.L30, View.K30)] == pytest.approx([-1.4, -1.4])
    b.ledgers[True].trail.append(Hop(B1, 1, ROUTER, to, 30 * RAO, 0, 1, 30 * RAO))                # with Tracing on it is in the trail as well: once
    assert cut(b).parts["router_paid"] == pytest.approx(50)
    b.transfer_tao = {}
    assert C.core_flow(b, View.L30, FLOW).value is None


# ---------------------------------------------------------------- an owner change without a coldkey swap (RULES 10.17 of 7.4): by who was owner side at each block
FORMER = "former"


def sold_subnet(*days: DayPart, changed: int, acts: tuple[Act, ...], moved: bool = False) -> Bundle:
    """FORMER was the owner before block `changed`, KEY with CTRL since. moved: some lock of the subnet once moved with a transfer"""
    b = bundle(*days)
    b.changes = [changed]
    b.sides = {on: {KEY: [Term(changed)], FORMER: [Term(100, changed, True)]} | ({CTRL: [Term(changed)]} if on else {}) for on in (False, True)}
    b.lock_life = LockLife(acts if moved else (), every=acts)
    return b


def lock_acts(*acts: tuple[int, str, str, float]) -> tuple[Act, ...]:
    """every lock is permanent; (block, kind, wallet, alpha)"""
    return (*(Act(150, i, "mode", ck, 1) for i, ck in enumerate((KEY, CTRL, FORMER))), *(Act(block, 5, kind, ck, x * RAO) for block, kind, ck, x in acts))


def change_day(a: int, b: int, locks: dict[str, float], mined: dict[str, float] | None = None) -> DayPart:
    who = (KEY, CTRL, FORMER)
    return day(a, b, mined={"mined": 1.0} | {f"mined:{ck}": x * RAO for ck, x in (mined or {}).items()},
               locks={f"lock:{ck}": x * RAO for ck, x in locks.items()}, side=who, lock_wallets=who)


@pytest.mark.parametrize(("extra", "end", "new"), [((), 370, 500), (((B1 + 30, "unlock", FORMER, 120),), 250, 380)])
@pytest.mark.parametrize("view", [View.L30, View.K30])
def test_a_change_inside_the_window_counts_each_owner_in_his_own_time(extra: tuple, end: float, new: float, view: View) -> None:
    """The change is at the first block of the second day. Kept: 2,592 of both days, mined 40 by the former owner before and 30 by the new one after, paid to miners 96 before and 50
    after: 2,516. New locks: 300 the former owner made before and 200 the new one made after. The 100 the new one had locked before and the 70 the former one locks after are none.
    Unlocks the former owner 120 of his 370 then, the 300 leave first"""
    acts = lock_acts((B0 + 10, "add", FORMER, 300), (B0 + 20, "add", KEY, 100), (B1 + 10, "add", FORMER, 70), (B1 + 20, "add", KEY, 200), *extra)
    one = change_day(B0, B1, {KEY: 100, FORMER: 300}, {FORMER: 40, KEY: 500})
    two = change_day(B1, B2, {KEY: 300, FORMER: end}, {FORMER: 777, KEY: 30})
    paid = (pay(B0 + 50, FORMER, 96), pay(B1 + 50, KEY, 50))
    r = cut(paying(sold_subnet(one, two, changed=B1 + 1, acts=acts), *paid, off=paid), view)
    assert r.parts["net_kept"] == pytest.approx(2516) and r.parts["new_locks"] == pytest.approx(new) and r.value == pytest.approx(100 * new / 2516)
    assert {x["coldkey"]: (x["group"], x["new_locks"]) for x in r.rows if "new_locks" in x} == {FORMER: ("former_owner", new - 200), KEY: ("owner_key", 200)}


@pytest.mark.parametrize("view", [View.L30, View.K30])
def test_a_lock_event_of_the_former_owner_without_its_amount_in_the_day_takes_no_value_away(view: View) -> None:
    """SN24, where the former owner's key swap stands in the day without an amount: after the change his locks are read from the chain's acts, by who was owner side at each block (RULES 10.17)"""
    acts = lock_acts((B0 + 10, "add", FORMER, 300), (B1 + 20, "add", KEY, 200))
    one, two = change_day(B0, B1, {FORMER: 300}), change_day(B1, B2, {KEY: 200, FORMER: 300})
    unread = dict([C.LockEvent(B0 + 5, 1, "move", FORMER, None, OUT).part()])
    r = cut(sold_subnet(replace(one, parts=one.parts | unread), two, changed=B1 + 1, acts=acts), view)
    assert r.value == pytest.approx(100 * 500 / OWNER_SLOT) and r.parts["new_locks"] == pytest.approx(500)


@pytest.mark.parametrize("moved", [False, True])
@pytest.mark.parametrize("changed", [B0 - 100, B1 + 1], ids=["before the window", "inside"])
def test_what_the_locks_of_a_former_owner_release_counts_at_any_time(changed: int, moved: bool) -> None:
    """he had locked 1,000 as the owner, before the window, and unlocks 120 of it after the change: kept alpha again, 2,592 + 120"""
    acts = lock_acts((200, "add", FORMER, 1000), (B1 + 30, "unlock", FORMER, 120))
    b = sold_subnet(change_day(B0, B1, {FORMER: 1000}), change_day(B1, B2, {FORMER: 880}), changed=changed, acts=acts, moved=moved)
    for view in (View.L30, View.K30):
        r = cut(b, view)
        assert (r.value, r.parts["new_locks"]) == (0, 0) and r.parts["lock_release"] == pytest.approx(120) and r.parts["net_kept"] == pytest.approx(2712)


def test_a_day_that_is_not_divided_at_the_owner_change_gives_no_value() -> None:
    whole = change_day(B0, B2, {})
    for changed, null in ((B0, False), (B0 + 1, False), (B0 + 2, True), (B2, True), (B2 + 1, False)):
        b = sold_subnet(whole, changed=changed, acts=lock_acts())
        for got in (cut(b), cut(b, View.K30)):
            assert ("owner changed" in (got.why_null or "")) is null, changed


# ---------------------------------------------------------------- locks of the owner side, by the days alone
def side_locks(start: float, end: float, mode: int | None, *events: C.LockEvent) -> Bundle:
    """a controlled wallet with a lock at both ends of the window and these events, beside the owner's slot"""
    p = {f"lock_start_{'perm' if mode else 'rel'}:{CTRL}": start * RAO, f"lock:{CTRL}": end * RAO} | dict(e.part() for e in events)
    if mode is not None:
        p[f"lock_start_mode:{CTRL}"] = mode
    return bundle(day(B0, B2, locks=p))


def lost(b: Bundle) -> tuple[float | None, float | None]:
    """(released, new locks)"""
    r = cut(b)
    return r.parts.get("lock_release"), r.parts.get("new_locks")


def carry(block: int, mode: int | None) -> C.LockEvent:
    return C.LockEvent(block, 1, "carry", CTRL, mode)


def mode_event(block: int, mode: int) -> C.LockEvent:
    return C.LockEvent(block, next(IDX), "mode", CTRL, mode)


def test_a_lock_the_chain_releases_is_released() -> None:
    left = C.RULES.lock_now(1000, False, B2 - B0)
    assert lost(side_locks(1000, left, 0)) == (pytest.approx(1000 - left), 0)


def test_a_lock_made_and_left_permanent_is_new_and_releases_nothing() -> None:
    assert lost(side_locks(0, 300, None, C.LockEvent(B1, next(IDX), "add", CTRL, 300 * RAO))) == (0, pytest.approx(300))


def test_a_swap_can_change_the_mode_of_a_lock() -> None:
    kept = C.RULES.lock_now(1000, False, B1 - B0)
    assert lost(side_locks(1000, kept, 0, carry(B1, 1)))[0] == pytest.approx(1000 - kept)
    left = C.RULES.lock_now(1000, False, B2 - B1)
    assert lost(side_locks(1000, left, 1, carry(B1, 0)))[0] == pytest.approx(1000 - left)


def test_a_change_of_the_mode_before_a_swap_counts_with_the_mode_the_new_key_had() -> None:
    left = C.RULES.lock_now(1000, False, B2 - B1)
    assert lost(side_locks(1000, left, 1, mode_event(B1, 0), carry(B1 + 50, 0)))[0] == pytest.approx(1000 - left)


def test_a_mode_that_does_not_fit_the_end_gives_no_value() -> None:
    b = bundle(day(B0, B2, locks=locked(KEY, 0, 1000) | {f"lock_mode:{KEY}": 0}))
    assert "mode" in (cut(b).why_null or "")


def test_two_modes_at_the_start_are_no_single_lock() -> None:
    b = side_locks(1000, 1000, 1)
    d = b.day_parts[0]
    b.day_parts = [DayPart(d.sid, d.from_block, d.to_block, dict(d.parts) | {f"lock_start_rel:{CTRL}": 5 * RAO})]
    assert "mode" in (cut(b).why_null or "")


def test_unlocked_alpha_is_released() -> None:
    assert lost(side_locks(1000, 700, 1, C.LockEvent(B1, next(IDX), "unlock", CTRL, 300 * RAO))) == (pytest.approx(300), 0)
    assert "not read" in (cut(side_locks(1000, 700, 1, C.LockEvent(B1, next(IDX), "unlock", CTRL, None))).why_null or "")


def test_a_mode_change_without_the_lock_at_the_change_gives_no_value() -> None:
    """a part left the wallet and nobody saw when: what was released before or since the change is not known"""
    left, kept = C.RULES.lock_now(1000, False, B2 - B1), C.RULES.lock_now(1000, False, B1 - B0)
    for b in (side_locks(1000, left / 2, 1, mode_event(B1, 0)), side_locks(1000, kept / 2, 0, mode_event(B1, 1))):
        assert CTRL in (cut(b).why_null or "")


@pytest.mark.parametrize("events", [locked(PAY, 300), locked(PAY, 0, 1000, 400) | dict([C.LockEvent(B1, 0, "unlock", PAY, 600 * RAO).part()])], ids=["locks 300", "unlocks 600"])
def test_a_lock_that_a_wallet_outside_the_owner_side_makes_itself_counts_in_no_check(events: dict) -> None:
    """RULES 10.10 of 7.4: also when it got alpha from the owner, neither as a new lock nor when it releases (case 10)"""
    b = bundle(day(B0, B2, locks=events), wallets={PAY: WalletPoint(SID, B2, PAY, 500 * RAO, (LockPoint(PAY, "h", 0, 0),))})
    b.members.append(Member(SID, PAY, Cls.PAID, 100, sign="direct_payment", evidence=((200, 1),)))
    for view in (View.L30, View.K30):
        r = cut(b, view)
        assert (r.value, r.parts["new_locks"], r.parts["lock_release"], r.parts["net_kept"]) == (0, 0, 0, pytest.approx(OWNER_SLOT)) and PAY not in {x["coldkey"] for x in r.rows}


def test_an_owner_lock_the_chain_took_from_a_failed_pledge_is_released() -> None:
    """1,000 locked at the start, 700 of it taken: the locks add up, and nothing of it is a new lock"""
    r = cut(bundle(day(B0, B2, locks=locked(KEY, 0, 1000, 300) | dict([C.LockEvent(B1, 0, "unlock", KEY, 700 * RAO).part()]))))
    assert r.value == 0 and r.parts["lock_release"] == pytest.approx(700)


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


def test_what_a_wallet_with_alpha_from_the_owner_mined_is_listed_and_not_counted() -> None:
    mined = {"mined": 1.0, "mined_linked": 1, f"mined:{CTRL}": 30.0 * RAO, f"mined:{PAY}": 9.0 * RAO, f"mined:{OUT}": 7.0 * RAO}
    trail = {False: Ledger(), True: Ledger(accounts={PAY: Account(got=5 * RAO), CTRL: Account(got=RAO)})}
    b = bundle(day(B0, B2, mined=mined))
    b.ledgers = trail
    r = cut(b)
    assert [x for x in r.rows if x.get("counts") is False] == [{"coldkey": PAY, "group": "from_owner", "mined": 9.0, "router": False, "counts": False}]
    assert sum(x.get("mined", 0) for x in r.rows if x.get("counts", True)) == pytest.approx(30) == pytest.approx(r.parts["self_mining"])
    assert not [x for x in cut(b, View.K30).rows if "mined" in x]
    unread = bundle(day(B0, B1, mined=mined), day(B1, B2, mined={k: v for k, v in mined.items() if k != "mined_linked"}))
    unread.ledgers = trail
    assert not [x for x in cut(unread).rows if x.get("counts") is False] and cut(unread).parts["self_mining"] == pytest.approx(60)


def test_a_swapped_owner_key_carries_its_lock_and_its_mode() -> None:
    """the owner key with a permanent 1,000 is swapped for CTRL after a day: nothing new, nothing released, the row names the old key"""
    ev = dict([C.LockEvent(B1, 0, "swap", KEY, None, CTRL).part()])
    r = cut(bundle(day(B0, B2, locks=ev | {f"lock_start_perm:{KEY}": 1000 * RAO, f"lock:{CTRL}": 1000 * RAO})))
    assert r.value == 0 and r.parts["lock_release"] == 0
    assert r.rows == [{"coldkey": CTRL, "group": "controlled", "new_locks": 0.0, "start_key": KEY}]


# ---------------------------------------------------------------- core flow
CORE = {"miner_tao": 100 * RAO, "withheld": 0.3, "inc_owner_hotkey": 0.1, f"inc:{CTRL}": 0.4, "router_paid_tao": 2 * RAO, "chain_buys_tao": 40 * RAO, "root_sells_tao": 5 * RAO}
FLOW = CheckValue(-1.0, 4, parts={"tao": -10.0, "days": 30.0, "pool_now": 1000.0})


def effect(net: float, tao: float = 1000) -> float:
    """% by hand: the net TAO as one trade in a pool of `tao` TAO"""
    return 100 * ((1 + net / tao) ** 2 - 1) if net > 0 else 100 * ((tao / (tao - net)) ** 2 - 1)


def core(*days: DayPart, paid: float = 3.0) -> Bundle:
    """CTRL paid a miner `paid` TAO"""
    return paying(bundle(*(days or (day(B0, B2, core=CORE),))), pay(B1 + 5, CTRL, 200), tao=paid)


def test_core_flow_without_the_worth_of_a_payment_has_no_value() -> None:
    b = core()
    b.transfer_tao = {}
    lost = C.core_flow(b, View.L30, FLOW)
    assert lost.value is None and str(B1 + 5) in (lost.why_null or "") and C.core_flow(b, View.K30, FLOW).value is not None


def test_core_flow_adds_the_legs() -> None:
    """outside miners: min(1 - 0.1 - 0.4, 1 - 0.3) = 50% of 100; total -10 - 50 - 2 - 3 + 40 - 5 = -30 on a pool of 1,000"""
    r = C.core_flow(core(), View.L30, FLOW)
    assert r.parts["total"] == pytest.approx(-30) and r.value == pytest.approx(effect(-30)) and r.grade is None
    off = C.core_flow(core(), View.K30, FLOW)
    assert off.parts["miner_emission"] == pytest.approx(-70) and off.parts["payroll"] == 0      # capped at what was not held back


def test_a_payment_to_a_miner_counts_in_one_leg_in_full_and_what_is_followed_in_none() -> None:
    """MP1, MP2, F1: CTRL paid a miner 200 alpha for 3 TAO. With Tracing off 50 of them are the owner's: a quarter. What another wallet sends a miner, what CTRL sends a wallet that mines
    nothing and what was paid before the window are in no leg here"""
    more = [Hop(B1 + 6, 1, CTRL, PAY, 70 * RAO, 0, 1, 70 * RAO), Hop(B1 + 7, 1, OUT, PAY, 30 * RAO, 0, 3, 30 * RAO), pay(B0, CTRL, 70)]
    b = paying(bundle(day(B0, B2, core=CORE)), pay(B1 + 5, CTRL, 200), *more, off=(pay(B1 + 5, CTRL, 50, whole=200), *more), tao=3)
    assert C.core_flow(b, View.L30, FLOW).parts["payroll"] == -3 and C.core_flow(b, View.K30, FLOW).parts["payroll"] == pytest.approx(-0.75)
    assert cut(b).parts["payroll"] == 200 and cut(b, View.K30).parts["payroll"] == 50, "the same transfers come off the kept alpha"


AWAY = address("0x" + "44" * 32)
TENTH = (B0 + 100, 7)                                        # behind it the contract is a payout contract


def contract_life(*acts: tuple[int, str, float], paid: float = 0.0, stock: float = 0.0, side: tuple[str, ...] = (KEY, CTRL, ROUTER, "con")) -> Bundle:
    """a payout contract with (block, peer, alpha: + in, - out). paid = what the days have as paid out by the router: all it put in less what came back to the owner side, up to that.
    stock = what lay in it behind the payout of 5 to its 10th wallet, with Tracing on. Alpha is worth 1/100 TAO"""
    b = bundle(day(B0, B2, core=CORE | {"router_paid_tao": paid * RAO / 100}, router_paid={ROUTER: paid * RAO}, side=side, lock_wallets=(*side, PAY)),
               members=((ROUTER, Cls.ROUTER),))
    b.members.append(Member(SID, "con", Cls.CONTROLLED, 100, sign=PAYOUT, evidence=((100, 1), TENTH)))
    b.sides[True] |= {"con": [Term(0)]}  # type: ignore[index, operator]
    b.moves |= {"con": [Move(SID, block, 1, "con", None, Kind.XFER_IN if x > 0 else Kind.XFER_OUT, int(abs(x) * RAO), None, peer) for block, peer, x in acts]}
    b.moves["con"] = sorted([*b.moves["con"], Move(SID, *TENTH, "con", None, Kind.XFER_OUT, 5 * RAO, None, AWAY)], key=lambda m: (m.block, m.event_idx))
    into = [pay(block, peer, x, "con", "contract") for block, peer, x in acts if x > 0 and (block, 1) > TENTH and peer in (KEY, CTRL, ROUTER)]
    lying = [Hop(*TENTH, "con", "con", int(stock * RAO), 0, 1, 5 * RAO, int(stock * RAO), "contract")] if stock else []
    b = paying(b, *into, *lying, off=tuple(h for h in into if h.src == KEY))
    b.transfer_tao = {(block, 1): int(abs(x) * RAO / 100) for block, _peer, x in acts} | {TENTH: int(5 * RAO / 100)}
    return b


@pytest.mark.parametrize(("acts", "paid", "stock", "on", "off"), [
    ([(B1, ROUTER, 100), (B1 + 1, KEY, 30), (B1 + 2, KEY, -50)], 50, 0, 80, 30 - 30),                    # 130 in, 50 back. Tracing off: the owner's 30 in, and all of it back
    ([(B1, ROUTER, 20), (B1 + 1, KEY, 8), (B1 + 2, KEY, -25)], 0, 0, 3, 0),                              # the days take off no more than the router put in
    ([(B1, ROUTER, 20), (B1 + 1, "stranger", 90), (B1 + 2, KEY, -70)], 0, 0, 0, 0),                      # at most what counted when it went in: 20
    ([(B1, KEY, 30), (B1 + 1, AWAY, -30), (B1 + 2, KEY, -10)], 0, 0, 20, 20),                             # what it paid out meanwhile changes nothing
    ([(B1, KEY, 30), (B1 - 1, KEY, -10)], 0, 0, 30, 30),                                                 # nothing had gone in yet
    ([(B0 + 5, ROUTER, 100), (B0 + 6, AWAY, -40)], 100, 55, 55, 0),                                       # before its 10th wallet: what still lay in it then
    ([(B0 + 5, ROUTER, 100), (B0 + 6, KEY, -40)], 60, 55, 55, 0),                                        # and what it sent home before was no return of pay
])
def test_what_went_into_a_payout_contract_is_pay_and_what_it_sent_back_comes_off(acts: list, paid: float, stock: float, on: float, off: float) -> None:
    """RULES 10.8, in both views and in Core flow"""
    b = contract_life(*acts, paid=paid, stock=stock)
    for view, want in ((View.L30, on), (View.K30, off)):
        p = cut(b, view).parts
        assert p["router_paid"] + p["payroll"] == pytest.approx(want), view
    p = C.core_flow(b, View.L30, FLOW).parts
    assert p["router_paid"] + p["payroll"] == pytest.approx(-on / 100, abs=1e-9)


def test_what_a_router_put_into_a_contract_before_its_own_sign_is_pay_at_the_tenth_payout() -> None:
    """RULES 10.8, the router by its final class: 100 in, 40 and 5 out, so 55 behind the 10th payout, worth 0.55 TAO. The trail has 10 of them as the owner's, with Tracing off 4. The kept alpha of
    Tracing off takes the owner's part alone; Core flow has all of it in both views"""
    b = contract_life((B0 + 5, ROUTER, 100), (B0 + 6, AWAY, -40), paid=100)
    lying = lambda x: Hop(*TENTH, "con", "con", int(x * RAO), 0, 1, 5 * RAO, int(x * RAO), "contract")  # noqa: E731
    b.ledgers = {True: Ledger(trail=[lying(10)]), False: Ledger(trail=[lying(4)])}
    on, off = cut(b).parts, cut(b, View.K30).parts
    assert on["router_paid"] + on["payroll"] == pytest.approx(55) and off["router_paid"] + off["payroll"] == pytest.approx(4)
    for v in (View.L30, View.K30):
        p = C.core_flow(b, v, FLOW).parts
        assert p["router_paid"] + p["payroll"] == pytest.approx(-0.55), v
    b.moves["con"] = [m for m in b.moves["con"] if (m.block, m.event_idx) != TENTH]
    assert "10th wallet is without an amount" in (C.core_flow(b, View.L30, FLOW).why_null or "")


def test_a_key_the_owner_swaps_to_later_is_a_strangers_until_then() -> None:
    b = bundle(day(B0, B2))
    b.sides, b.last_key = {True: {KEY: [Term(0)], "new": [Term(B1)]}}, {KEY: "newest", "new": "newest", "newest": "newest"}
    b.swaps = [(B1, KEY, "new"), (B1 + 50, "new", "newest")]
    at = C.linked_at(b)
    assert [at("new", x) for x in (B1 - 1, B1)] == [False, True] and [at("newest", x) for x in (B1, B1 + 49, B1 + 50)] == [False, False, True]
    assert all(at(KEY, x) for x in (B0, B1, B1 + 50)) and not at("stranger", B1)
    b.sides = {True: {"newest": [Term(0)]}}                                 # a wallet that swapped its key into one of the owner side is the owner's from then on, under its old key too
    assert [at2("new", x) for at2 in [C.linked_at(b)] for x in (B1 + 49, B1 + 50)] == [False, True]


def test_a_payout_to_a_key_the_owner_swaps_to_later_stays_a_payout() -> None:
    """the days have the owner under his last key and leave out both transfers; only the one behind the swap was home"""
    b = paying(routed(), tao=0)
    b.members[0], b.sides = Member(SID, NEXT, Cls.OWNER_KEY, B1 + 10), {True: {KEY: [Term(0)], NEXT: [Term(B1 + 10)], CTRL: [Term(0)], ROUTER: [Term(0)]}, False: {}}
    b.last_key, b.swaps = {KEY: NEXT, NEXT: NEXT}, [(B1 + 10, KEY, NEXT)]
    b.moves[ROUTER] = [Move(SID, at, 1, ROUTER, None, Kind.XFER_OUT, 20 * RAO, None, NEXT) for at in (B1, B1 + 20)]
    assert C._sum(C._routers_change(b, True, C.sets_of(b), B0, lambda _at, x, _whole: x)) == 20 * RAO


NEXT = address("0x" + "7" * 64)
LATER = address("0x" + "6" * 64)                                # its link came at some block of the window
LINKED = (KEY, CTRL, ROUTER, "con", LATER)


def test_a_payout_to_a_wallet_that_is_linked_later_stays_a_payout() -> None:
    """RULES 10.3.6: nothing later changes the answer. The days count by today's class and have the 20 not among the 80"""
    b = paying(routed(side=LINKED, lock_wallets=LINKED), tao=0)
    b.members.append(Member(SID, LATER, Cls.CONTROLLED, B1 + 10))
    b.sides[True] |= {LATER: [Term(B1 + 10)]}  # type: ignore[index, operator]
    b.moves |= {LATER: [], ROUTER: [Move(SID, at, 1, ROUTER, None, Kind.XFER_OUT, 20 * RAO, None, LATER) for at in (B1, B1 + 20)]}
    b.transfer_tao = {(B1, 1): int(0.4 * RAO)}
    assert cut(b).parts["router_paid"] == pytest.approx(100) and [C.core_flow(b, v, FLOW).parts["router_paid"] for v in (View.L30, View.K30)] == pytest.approx([-2.4, -2.4])
    b.last_key, b.swaps, b.moves[ROUTER] = {"was key": KEY}, [(B0, "was key", KEY)], [Move(SID, B1, 1, ROUTER, None, Kind.XFER_OUT, 20 * RAO, None, "was key")]                 # an old key of the owner: home, for the days as well
    assert cut(b).parts["router_paid"] == pytest.approx(80)


@pytest.mark.parametrize(("since", "want"), [(B1 + 50, 30), (100, 10)], ids=["linked later", "linked then"])
def test_what_a_payout_contract_sends_a_wallet_that_is_linked_later_is_no_return(since: int, want: float) -> None:
    b = contract_life((B1, KEY, 30), (B1 + 1, LATER, -20), side=LINKED)
    b.members.append(Member(SID, LATER, Cls.CONTROLLED, since))
    b.moves[LATER] = []
    b.sides[True] |= {LATER: [Term(since)]}  # type: ignore[index, operator]
    p = cut(b).parts
    assert p["router_paid"] + p["payroll"] == pytest.approx(want)


def test_the_owners_alpha_a_router_put_into_a_payout_contract_before_its_sign_is_followed_and_no_pay() -> None:
    """RULES 10.8: 40 went in, 10 of them the owner's. 30 are pay, and no more than 30 can come back"""
    b = contract_life((B1, ROUTER, 40), (B1 + 1, KEY, -35), paid=5)
    for on, x in ((True, 10), (False, 10)):
        b.ledgers[on] = Ledger(trail=[Hop(B1, 1, ROUTER, "con", x * RAO, 0, 1, 40 * RAO)])
    for v in (View.L30, View.K30):
        p, c = cut(b, v).parts, C.core_flow(b, v, FLOW).parts
        assert p["router_paid"] + p["payroll"] == pytest.approx(0) and c["router_paid"] + c["payroll"] == pytest.approx(0, abs=1e-9), v
    b = contract_life((B1, ROUTER, 40), paid=40)
    b.ledgers[True] = Ledger(trail=[Hop(B1, 1, ROUTER, "con", 10 * RAO, 0, 1, 40 * RAO)])
    assert cut(b).parts["router_paid"] == pytest.approx(30) and C.core_flow(b, View.L30, FLOW).parts["router_paid"] == pytest.approx(-0.3)


def test_a_contract_whose_moves_are_not_there_gives_no_value() -> None:
    b = contract_life((B1, ROUTER, 100), (B1 + 1, KEY, -50), paid=50)
    del b.moves["con"]
    assert cut(b).value is None and "moves of con not read" in (cut(b).why_null or "") and "moves of con" in (C.core_flow(b, View.L30, FLOW).why_null or "")


def test_the_returns_of_a_former_owners_contract_count_with_him() -> None:
    """B1: the owner changed. His contract sent him 50 back before; what it sends after the change is a stranger's"""
    b = contract_life((B0 + 200, ROUTER, 100), (B0 + 201, FORMER, 30), (B0 + 209, FORMER, -50), (B1 + 5, FORMER, -20), paid=50)
    b.changes, b.members = [B1], [Member(SID, KEY, Cls.OWNER_KEY, B1)]
    b.left = [Member(SID, "con", Cls.CONTROLLED, 100, B1, PAYOUT, ((100, 1), TENTH)), Member(SID, ROUTER, Cls.ROUTER, 100, B1), Member(SID, FORMER, Cls.OWNER_KEY, 100, B1)]
    b.sides = {on: {KEY: [Term(B1)]} | {ck: [Term(100, B1, True)] for ck in (FORMER, ROUTER, "con")} for on in (False, True)}
    s = C.sets_of(b)
    b.ledgers[True].trail.append(pay(B0 + 201, FORMER, 30, "con", "contract"))
    assert C._sum(C._routers_change(b, True, s, B0, lambda _at, x, _whole: x)) == pytest.approx((50 - 50) * RAO)          # the days had taken 50 off the router's 100, and 50 come off
    del b.moves["con"]
    with pytest.raises(C.Missing, match="moves of con"):
        C._sum(C._routers_change(b, True, s, B0, lambda _at, x, _whole: x))


def test_under_a_former_owner_a_payout_to_a_wallet_he_linked_later_stays_a_payout() -> None:
    """the days up to an owner change have his wallets by their final class of his time, so this payout is not among them"""
    b = paying(routed(), tao=0)
    b.changes, b.members = [B1 + 90], [Member(SID, KEY, Cls.OWNER_KEY, B1 + 90)]
    b.left = [Member(SID, FORMER, Cls.OWNER_KEY, 100, B1 + 90), Member(SID, ROUTER, Cls.ROUTER, 100, B1 + 90), Member(SID, LATER, Cls.CONTROLLED, B1 + 10, B1 + 90)]
    b.sides = {True: {KEY: [Term(B1 + 90)], LATER: [Term(B1 + 10, B1 + 90, True)]} | {ck: [Term(100, B1 + 90, True)] for ck in (FORMER, ROUTER)}, False: {}}
    b.moves = {ROUTER: [Move(SID, at, 1, ROUTER, None, Kind.XFER_OUT, 20 * RAO, None, LATER) for at in (B1, B1 + 20)]}
    assert C._sum(C._routers_change(b, True, C.sets_of(b), B0, lambda _at, x, _whole: x)) == 20 * RAO


def test_a_new_lock_of_a_wallet_no_day_names_is_a_former_owners(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(C, "side_locks", lambda *_a: C.Locks({"gone": 5 * RAO}, 0.0, {}, None))
    assert [(r["coldkey"], r["group"]) for r in cut(bundle(day(B0, B2))).rows] == [("gone", "former_owner")]


def test_a_day_in_two_pieces_is_judged_piece_by_piece() -> None:
    """100 at 50% outside (0.3 held back) and 100 with everything outside but 0.9 held back: 50 + 10, not the 80 of the two means"""
    more = {"pieces": 2, "miner_tao@1": 100 * RAO, "withheld@1": 0.9, "inc_owner_hotkey@1": 0.0}
    r = C.core_flow(core(day(B0, B2, core=CORE | more)), View.L30, FLOW)
    assert r.parts["miner_emission"] == pytest.approx(-60)
    lost = C.core_flow(bundle(day(B0, B2, core=CORE | more | {"withheld@1": None})), View.L30, FLOW)
    assert lost.value is None and "not read" in (lost.why_null or "")


def test_core_flow_is_the_plain_window_under_30_days_and_the_average_month_above() -> None:
    r = C.core_flow(core(), View.L180, FLOW)
    assert r.value == r.parts["window_pct"] == pytest.approx(effect(-30))
    legs = dict.fromkeys(C.CORE_LEGS, 0.0) | {"owner": -300.0}
    got = [C.core_value(legs, v, days * 7200, 1000) for v, days in ((View.L180, 60), (View.L180, 29), (View.L30, 30))]
    assert [x.value for x in got] == pytest.approx([effect(-150), effect(-300), effect(-300)]) and all(x.parts["window_pct"] == pytest.approx(effect(-300)) for x in got)


def test_core_flow_needs_the_pool_of_now_alone() -> None:
    b = core(day(B0, B1, core=CORE), day(B1, B2, core=CORE), paid=6)
    b.pool_start = {30: None, 180: None}
    assert C.core_flow(b, View.L30, FLOW).value == pytest.approx(effect(-50))
    b.pool = None
    r = C.core_flow(b, View.L30, FLOW)
    assert r.value is None and "the pool at the score block" in (r.why_null or "") and r.parts["total"] == pytest.approx(-50)
    b.missing["pool_start:30"] = "trading never started"
    assert "never started" in (C.core_flow(b, View.L30, FLOW).why_null or "")


def test_a_kept_core_flow_takes_owner_flow_and_pool_of_the_score() -> None:
    """also one of 0.2.8, which has no length of its window"""
    kept = C.core_flow(core(), View.L30, FLOW)
    now = CheckValue(-3.0, 3, parts={"tao": -40.0, "days": 30.0, "pool_now": 500.0})
    old = replace(kept, value=-9.0, parts={k: kept.parts[k] for k in (*C.CORE_LEGS, "total", "window_pct")})
    for was in (kept, old):
        got = C.one_owner_flow(result(now, was)).core_flow
        assert got.parts["owner"] == -40 and got.parts["total"] == pytest.approx(-60) and got.value == pytest.approx(effect(-60, 500)) and got.parts["days"] == pytest.approx(was.parts.get("days", 30))
    lost = C.one_owner_flow(result(CheckValue(None, None, why_null="no answer"), kept)).core_flow
    assert lost.value is None and lost.why_null == "Owner flow: no answer" and lost.parts["owner"] is None and lost.parts["chain_buys"] == 40


def result(flow: CheckValue, core: CheckValue) -> Result:
    none = CheckValue(None, None)
    return Result(SID, View.L30, B2, None, None, none, none, none, flow, core)


@pytest.mark.parametrize("leg", ["miner_tao", "router_paid_tao", "chain_buys_tao", "root_sells_tao"])
def test_core_flow_without_a_leg_has_no_value(leg: str) -> None:
    r = C.core_flow(bundle(day(B0, B2, core=CORE | {leg: None})), View.L30, FLOW)
    assert r.value is None and "not read" in (r.why_null or "")


def test_sets_are_those_of_the_scorer() -> None:
    assert sets_of(bundle(day(B0, B2))).side == {KEY, CTRL}


# ---------------------------------------------------------------- locked alpha that is paid out: off the kept alpha and off the new locks
A_KEY, A_ROUTER, A_CONTRACT, A_OUT, A_MINER = (address("0x" + c * 64) for c in "12345")
FULL = OWNER_SLOT


def locked_and_sent(to: str, sender: str = A_KEY, *, old: float = 0.0, new: float = 0.0, sent: float = 0.0, miner: bool = False, back: bool = False, router_paid: float = 0.0, on: str = "",
                    view: View = View.L30, unlocked: bool = False, tenth: tuple[int, int] = (200, 1)) -> CheckValue:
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
    d = day(B0, B2, router_paid={A_ROUTER: router_paid * RAO} if router_paid else {}, locks=locks | dict(e.part() for e in ev),
            side=who, lock_wallets=who)
    b = bundle(d)
    b.members = [Member(SID, A_KEY, Cls.OWNER_KEY, 100), Member(SID, A_ROUTER, Cls.ROUTER, 100), Member(SID, A_CONTRACT, Cls.CONTROLLED, 100, None, PAYOUT, ((100, 1), tenth))]
    b.lock_life = LockLife(tuple(acts), every=tuple(acts))
    b.moves = {A_CONTRACT: [], A_ROUTER: []}
    if miner and sender == A_KEY:
        paying(b, pay(B1 + 10, sender, sent, to))
    return cut(b, view)


def test_the_payouts_of_a_stored_day() -> None:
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
    assert back.value == 0 and back.parts["router_paid"] == pytest.approx(half), "a payout that comes back is not undone: a lock made by others"


def test_a_lock_that_goes_into_a_payout_contract_comes_off_on_both_sides() -> None:
    half = FULL / 2
    for on in ("", A_OUT):                                                   # the contract keeps it, or pays a miner with it: that is not counted again
        paid = locked_and_sent(A_CONTRACT, A_ROUTER, new=FULL, sent=half, router_paid=half, on=on)
        assert paid.parts["new_locks"] == pytest.approx(half) and paid.parts["net_kept"] == pytest.approx(half), on
    back = locked_and_sent(A_CONTRACT, A_ROUTER, new=half, sent=half, back=True)             # what comes back is off the router's payouts already, the lock is one made by others
    assert back.value == 0 and back.parts["net_kept"] == pytest.approx(FULL)
    owner = locked_and_sent(A_CONTRACT, A_KEY, new=half, sent=half, miner=True)
    assert owner.value == 0 and owner.parts["new_locks"] == pytest.approx(0) and owner.parts["net_kept"] == pytest.approx(half)


@pytest.mark.parametrize("on", ["", A_OUT])
def test_a_lock_that_lies_in_a_contract_ends_with_the_payout_to_its_tenth_wallet(on: str) -> None:
    """until then it is the owner side's lock in a wallet of the owner side"""
    half = FULL / 2
    early = locked_and_sent(A_CONTRACT, A_KEY, new=half, sent=half, on=on, tenth=(B2 + 1, 1))
    assert early.parts["new_locks"] == pytest.approx(half)
    late = locked_and_sent(A_CONTRACT, A_KEY, new=half, sent=half, on=on, tenth=(B1 + 15, 1))
    assert late.parts["new_locks"] == pytest.approx(0) and late.parts["lock_release"] == 0


@pytest.mark.parametrize("miner", [True, False])
def test_an_old_lock_sent_to_a_wallet_with_a_uid_gains_no_more_than_free_alpha_does(miner: bool) -> None:
    """an owner locks a part of his cut and sends an old lock to a wallet of his own that is a registered miner: the kept alpha falls as with free alpha, no more"""
    for new in (0.25 * FULL, 0.5 * FULL, 0.9 * FULL):
        for sent in (0.1 * FULL, 0.4 * FULL):
            old = locked_and_sent(A_MINER, old=FULL, new=new, sent=sent, miner=miner)
            free = locked_and_sent(A_MINER, old=FULL, new=new, sent=sent, miner=miner, unlocked=True)
            assert old.value is not None and free.value is not None
            assert old.value <= free.value + 1e-9
            assert old.value == pytest.approx(min(100 * new / (FULL - sent), 100) if miner else 100 * new / FULL), "known (RULES 10.14 (f)): pay out of old stock lowers the kept alpha like any miner pay, and the cover stays"
