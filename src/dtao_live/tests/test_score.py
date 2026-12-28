"""score.py on hand-made bundles: each test names the rule it guards and fails when the rule is broken."""
from __future__ import annotations

from dataclasses import replace

import pytest

from dtao_live.events import GAMMA_KEY, address
from dtao_live.model import RAO, Bundle, CheckValue, Cls, Kind, LockLife, LockPoint, Member, Move, PoolPoint, SubnetId, View, WalletPoint
from dtao_live.score import flow_check, lock_check, net_pct, rug_check, rug_parts, rug_pct, score, wallet_rows

KEY, CTRL, PAID, HOP, BIG, BACK = (address("0x" + c * 64) for c in "123456")
PALLET = address("0x" + b"modl".hex() + "00" * 28)
HOT = "owner-hotkey"
SID = SubnetId(5, 1_000_000)
B = 9_000_000
START = {30: B - 30 * 7200, 180: B - 180 * 7200}
OPEN = {v: CheckValue(100.0, 5) for v in View}          # an Owner cut lock that decides nothing


def effect(net: float, tao: float = 1000) -> float:
    """% by hand: the net TAO as one trade in a pool of `tao` TAO; what is sold is alpha worth that much at the price of now"""
    return 100 * ((1 + net / tao) ** 2 - 1) if net > 0 else 100 * ((tao / (tao - net)) ** 2 - 1)


def pool(tao: float = 1000, alpha: float = 10_000, block: int = B) -> PoolPoint:
    return PoolPoint(SID, block, round(tao * RAO), round(alpha * RAO), 130_000 * RAO, 10_000 * RAO, 20_000 * RAO, RAO // 10)      # circulating 100,000


def wallet(ck: str, alpha: float, locked: float = 0, hotkey: str = HOT, releasing: float = 0, collateral: float = 0) -> WalletPoint:
    locks = (LockPoint(ck, hotkey, round(locked * RAO), round(releasing * RAO)),) if locked else ()
    return WalletPoint(SID, B, ck, round(alpha * RAO), locks, round(collateral * RAO))


def move(ck: str, kind: Kind, alpha: float | None, tao: float | None = None, block: int = B - 100, idx: int = 0, peer: str | None = None) -> Move:
    return Move(SID, block, idx, ck, HOT, kind, None if alpha is None else round(alpha * RAO), None if tao is None else round(tao * RAO), peer, "test")


def sent(src: str, dst: str, alpha: float, block: int, idx: int = 0) -> list[Move]:
    return [move(src, Kind.XFER_OUT, alpha, block=block, idx=idx, peer=dst), move(dst, Kind.XFER_IN, alpha, block=block, idx=idx, peer=src)]


def bundle(members: list[Member] | None = None, wallets: list[WalletPoint] | None = None, moves: list[Move] | None = None, **over) -> Bundle:
    members = [Member(SID, KEY, Cls.OWNER_KEY, SID.reg_block)] if members is None else members
    wallets = [wallet(KEY, 0)] if wallets is None else wallets
    by: dict[str, list[Move]] = {m.coldkey: [] for m in members} | {GAMMA_KEY: []}
    for m in sorted(moves or [], key=lambda m: (m.block, m.event_idx)):
        by.setdefault(m.coldkey, []).append(m)
    kw = {"pool": pool(), "pool_start": {d: pool(block=b) for d, b in START.items()}, "window_start": dict(START), "missing": {}, "lock_life": LockLife()} | over
    return Bundle(sid=SID, block=B, block_hash="0x", owner_coldkey=KEY, owner_hotkey=HOT, members=members,
                  wallets={w.coldkey: w for w in wallets}, moves=by, **kw)


def key(ck: str = KEY) -> Member:
    return Member(SID, ck, Cls.OWNER_KEY, SID.reg_block)


def paid(ck: str, *acts: tuple[int, int], cls: Cls = Cls.PAID, sign: str = "") -> Member:
    return Member(SID, ck, cls, acts[0][0] if acts else B - 10, sign=sign, evidence=acts)


# ---------------------------------------------------------------- lock and rug
def test_lock_counts_the_owner_side_on_any_hotkey_and_backers_on_the_owner_hotkey() -> None:
    b = bundle([key(), Member(SID, CTRL, Cls.CONTROLLED, 0)], [wallet(KEY, 5000, 3000, "other"), wallet(CTRL, 2000, 1000)],
               locks_on_owner=[LockPoint(BACK, HOT, 500 * RAO, 200 * RAO), LockPoint(CTRL, HOT, 1000 * RAO, 0)])
    on, off = lock_check(b, True), lock_check(b, False)
    assert on.value == off.value == pytest.approx(4.5)                    # the controlled wallet's lock is backing when tracing is off
    assert [r["group"] for r in on.rows] == ["owner_key", "controlled", "backer"]
    assert [r["group"] for r in off.rows] == ["owner_key", "backer", "backer"]
    assert sum(r["locked"] for r in on.rows) == on.parts["locked"]


def test_rug_counts_unlocked_alpha_of_the_side_and_of_holders_above_ten_percent() -> None:
    b = bundle([key(), Member(SID, CTRL, Cls.CONTROLLED, 0)],
               [wallet(KEY, 4000, 1000), wallet(CTRL, 500), wallet(BIG, 10_001, 5001), wallet(BACK, 10_000), wallet(PALLET, 50_000)])
    on, off = rug_check(b, True), rug_check(b, False)
    assert on.parts["unlocked"] == pytest.approx(3000 + 500 + 5000)       # exactly 10% is not above it; a pallet account is nobody
    assert on.value == pytest.approx(100 * (1 - (10_000 / 18_500) ** 2))
    assert off.parts["unlocked"] == pytest.approx(3000)


def test_alpha_bought_on_loan_is_no_holding_for_the_line_of_large_holders() -> None:
    """only spot alpha counts, own alpha pledged in the long included. Who is over 10% counts with all he can sell, as before"""
    long = {"borrowed_tao": 200 * RAO, "lent_alpha": 1_000 * RAO}                                  # a pool of 1,000 TAO and 10,000 alpha: 2,500 alpha pay it back
    for spot, over in ((7_000, False), (7_500, False), (7_600, True)):                             # with 5,000 of collateral: 12,000, 12,500, 12,600
        big = replace(wallet(BIG, spot, 500, collateral=5_000), **long)
        c = rug_check(bundle([key()], [wallet(KEY, 5_000, 4_000), big]), True)
        assert [r["coldkey"] for r in c.rows] == ([KEY, BIG] if over else [KEY]), spot
    row = c.rows[1]
    assert row["unlocked"] == pytest.approx(7_600 - 500 + 5_000) and row["alpha"] == 12_600 * RAO and row["line_alpha"] == 10_100 * RAO
    assert row["borrowed_tao"] == 200 * RAO and row["repay_alpha"] == 2_500 * RAO and c.parts["borrowed_tao"] == 200 and "line_alpha" not in c.rows[0]


def test_alpha_to_be_sold_for_open_loans_does_not_circulate() -> None:
    """alpha that a buy-long must sell to pay its loan back is nobody's"""
    b = bundle([key()], [wallet(KEY, 5_000, 4_000), wallet(BIG, 9_900)], pool=replace(pool(), repay_alpha=2_500 * RAO))
    assert lock_check(b, True).value == pytest.approx(100 * 4_000 / 97_500) and len(rug_check(b, True).rows) == 2                    # 9,900 are 10.2% of it
    b.pool = replace(pool(), repay_alpha=None)
    assert rug_check(b, True).value is None and lock_check(b, True).value is None                          # not known is never "nothing to sell"


def test_rug_counts_collateral_as_unlocked() -> None:
    assert rug_check(bundle(wallets=[wallet(KEY, 100, 100, collateral=50)]), False).parts["unlocked"] == pytest.approx(50)


def test_a_linked_router_is_owner_side_without_a_second_row() -> None:
    b = bundle([key(), Member(SID, CTRL, Cls.ROUTER, 0)], [wallet(KEY, 0), wallet(CTRL, 700)])
    assert rug_check(b, True).parts["controlled"] == pytest.approx(700)


@pytest.mark.parametrize(("change", "check"), [
    ({"wallets": []}, "lock"), ({"wallets": []}, "rug"), ({"pool": None}, "lock"), ({"pool": None}, "rug"),
    ({"missing": {"holders": "x"}}, "rug"), ({"missing": {"locks_on_owner": "x"}}, "lock"), ({"missing": {"gamma": "x"}}, "flow"),
    ({"missing": {f"moves:{KEY}": "x"}}, "flow"), ({"members": []}, "flow")])
def test_missing_input_is_none_with_a_reason_never_zero(change: dict, check: str) -> None:
    c = getattr(score(bundle(**change), OPEN)[View.L30], check)
    assert (c.value, c.grade) == (None, None) and c.why_null


# ---------------------------------------------------------------- owner flow
def test_owner_side_buys_and_sales_net_paid_wallets_only_sell() -> None:
    act = (B - 5000, 1)
    ms = [move(KEY, Kind.BUY, 100, 10), move(KEY, Kind.SELL, 100, 4), *sent(KEY, PAID, 100, *act),
          move(PAID, Kind.SELL, 400, 80, B - 50), move(PAID, Kind.BUY, 900, 500, B - 60)]
    on = flow_check(bundle([key(), paid(PAID, act)], moves=ms), View.L30)
    assert on.parts["own"] == pytest.approx(6)
    assert on.parts["paid"] == pytest.approx(-20)                         # 100 of 400 alpha: a quarter of the sale; its buys never offset
    assert on.value == pytest.approx(effect(-14))
    assert [round(on.parts[f"tao_{k}"], 6) for k in ("own_bought", "own_sold", "paid_sold", "gamma_in", "gamma_out")] == [10, -4, -20, 0, 0]
    assert on.parts["tao"] == pytest.approx(-14) and not [k for k in on.parts if k.startswith(("log_", "pool_paid", "pool_own"))]      # a row has TAO alone
    assert flow_check(bundle([key(), paid(PAID, act)], moves=ms), View.K30).parts["tao"] == pytest.approx(6)


def test_sales_before_the_window_use_up_the_amount_paid() -> None:
    act = (START[30] - 5000, 1)
    ms = [*sent(KEY, PAID, 100, *act), move(PAID, Kind.SELL, 70, 7, START[30]), move(PAID, Kind.SELL, 70, 7, START[30] + 1)]
    assert flow_check(bundle([key(), paid(PAID, act)], moves=ms), View.L30).parts["paid"] == pytest.approx(-3)


def test_returns_come_off_and_a_full_return_is_no_payment() -> None:
    act = (B - 5000, 1)
    sale = move(PAID, Kind.SELL, 100, 10, B - 50)
    for back, want in ((40, -6), (100, 0)):
        ms = [*sent(KEY, PAID, 100, *act), *sent(PAID, KEY, back, B - 4000), sale]
        assert flow_check(bundle([key(), paid(PAID, act)], moves=ms), View.L30).parts["paid"] == pytest.approx(want)


def test_pass_on_is_capped_by_what_the_payer_got_and_goes_one_step() -> None:
    a, h, far = (B - 5000, 1), (B - 4000, 2), (B - 3000, 3)
    ms = [*sent(KEY, PAID, 100, *a), *sent(PAID, HOP, 300, *h), *sent(HOP, BIG, 300, *far),
          move(HOP, Kind.SELL, 200, 20, B - 50), move(BIG, Kind.SELL, 200, 20, B - 50)]
    c = flow_check(bundle([key(), paid(PAID, a), paid(HOP, h, cls=Cls.PASSED_ON)], moves=ms), View.L30)
    assert {r["coldkey"]: r["tao"] for r in c.rows if r["group"] == "passed_on"} == {HOP: pytest.approx(-10)}


def test_alpha_from_another_paid_wallet_only_uses_up_the_payers_cap_when_the_receiver_is_paid_directly() -> None:
    a, d, x, h = (B - 5000, 1), (B - 4900, 2), (B - 4000, 3), (B - 3000, 4)
    ms = [*sent(KEY, PAID, 100, *a), *sent(KEY, BACK, 30, *d), *sent(PAID, BACK, 80, *x), *sent(PAID, HOP, 80, *h),
          move(BACK, Kind.SELL, 200, 200, B - 50), move(HOP, Kind.SELL, 200, 200, B - 50)]
    c = flow_check(bundle([key(), paid(PAID, a), paid(BACK, d, x), paid(HOP, h, cls=Cls.PASSED_ON)], moves=ms), View.L30)
    got = {r["coldkey"]: (r["group"], round(r["tao"], 6)) for r in c.rows if r["tao"]}
    assert got == {BACK: ("paid", -30), HOP: ("passed_on", -20)}


def test_a_wallet_paid_in_tao_alone_counts_nothing_and_blocks_nothing() -> None:
    b = bundle([key(), paid(PAID, (B - 5000, 1), sign="owner_tao_payment")], moves=[move(PAID, Kind.SELL, 100, 10)])
    c = flow_check(b, View.L30)
    assert c.value == 0 and not [r for r in c.rows if r["coldkey"] == PAID]


def test_a_paid_row_whose_act_is_not_in_the_moves_is_missing() -> None:
    assert "no payment act" in (flow_check(bundle([key(), paid(PAID, (B - 5000, 1))]), View.L30).why_null or "")


def test_unresolved_leg_in_the_window_is_missing() -> None:
    assert flow_check(bundle(moves=[move(KEY, Kind.UNRESOLVED, None)]), View.L30).value is None
    assert flow_check(bundle(moves=[move(KEY, Kind.UNRESOLVED, None, block=START[30])]), View.L30).value == 0


def test_window_edges_and_the_monthly_figure() -> None:
    ms = [move(KEY, Kind.SELL, 1, 10, START[180]), move(KEY, Kind.SELL, 1, 20, START[180] + 1), move(KEY, Kind.SELL, 1, 40, B)]
    c = flow_check(bundle(moves=ms), View.K180)
    assert c.parts["tao"] == pytest.approx(-60)
    assert c.parts["window_pct"] == pytest.approx(effect(-60)) and c.value == pytest.approx(effect(-10))        # an average month: 60 x 30 / 180


def test_a_window_that_begins_with_trading_has_the_trades_of_the_start_call() -> None:
    """the chain opens trading in the block of the call and names the next one as the first with emission; the owner often buys in the call's own block"""
    first = START[180]                                                                              # the first block with emission, where the window begins
    act = (first - 5_000, 7)
    ms = [move(KEY, Kind.BUY, 1, 1000, first - 2), move(KEY, Kind.BUY, 1, 200, first - 1), move(KEY, Kind.SELL, 1, 20, first), move(KEY, Kind.SELL, 1, 3, first + 1),
          *sent(KEY, PAID, 50, *act), move(PAID, Kind.SELL, 10, 7, first - 1, 3), move(PAID, Kind.SELL, 10, 7, first - 2, 3),
          move(GAMMA_KEY, Kind.GAMMA_OUT, None, 5, first - 1), move(GAMMA_KEY, Kind.GAMMA_OUT, None, 5, first - 2)]
    young = bundle([key(), paid(PAID, act)], [wallet(KEY, 0), wallet(PAID, 0)], ms, opened=first - 1)
    on, off = flow_check(young, View.L180), flow_check(young, View.K180)
    assert on.parts["tao"] == pytest.approx(200 - 20 - 3 - 7 - 5) and off.parts["tao"] == pytest.approx(200 - 20 - 3 - 5)
    old = flow_check(replace(young, opened=first - 9), View.L180)                                  # it traded before the window: the edge is as ever
    assert old.parts["tao"] == pytest.approx(-3) and old.parts["days"] == on.parts["days"]
    assert flow_check(replace(young, opened=None), View.L180).parts["tao"] == pytest.approx(-3)    # never started, or an old file
    assert flow_check(young, View.L30).parts["tao"] == 0                                           # a window that begins later


def test_the_net_is_one_trade_in_the_pool_of_now() -> None:
    """whatever the pool held before, and whenever the trades were; sold and bought back = 0%; the sign of the % is that of the TAO"""
    ms = [move(KEY, Kind.SELL, 1, 10, B - 900), move(KEY, Kind.BUY, 1, 10, B - 100)]
    c = flow_check(bundle(moves=ms, pool_start={30: None, 180: None}), View.K30)
    assert (c.parts["tao"], c.value, c.parts["window_pct"], c.grade) == (0, 0, 0, 5)
    for tao in (250, 1000):
        for kind, net in ((Kind.SELL, -30), (Kind.BUY, 30)):
            c = flow_check(bundle(moves=[move(KEY, kind, 1, 30)], pool=pool(tao)), View.K30)
            assert c.value == pytest.approx(effect(net, tao)) and c.value * net > 0 and c.parts["pool_now"] == tao


# (netuid, TAO in the pool, net TAO, % the price moved): what the chain's own sim_swap answered at block 9,799,102; it takes its fee of 0.05%
CHAIN = [(51, 186540, 4291, 4.651), (51, 186540, -4291, -4.444), (51, 186540, -300000, -85.291), (64, 181027, -544, -0.598), (49, 1891, -1422, -67.413),
         (49, 1891, -1891, -74.993), (49, 1891, -5000, -92.467), (47, 93, -46.5, -55.541), (47, 93, -93, -74.987), (47, 93, -247, -92.488),
         (47, 93, -930, -99.173), (35, 1454, -727, -55.541), (35, 1454, -1454, -74.987), (35, 1454, -3854, -92.488), (35, 1454, -14544, -99.173),
         (119, 2558, -154, -11.028), (120, 72096, -1083, -2.937), (120, 72096, -100000, -82.44)]


@pytest.mark.parametrize(("sn", "tao", "net", "said"), CHAIN)
def test_the_chain_s_own_simulation_says_the_same(sn: int, tao: int, net: float, said: float) -> None:
    assert net_pct(net, tao) == pytest.approx(said, abs=.02 if tao > 1000 else .3), sn          # pool and trade are rounded to whole TAO here


def test_the_figure_is_rug_risk_for_a_sale_and_a_purchase_undoes_it() -> None:
    for net, tao in ((1, 1000), (700, 1000), (1000, 1000), (25_000, 1000)):
        down, up = net_pct(-net, tao), net_pct(net, tao)
        assert -100 < down < 0 < up and (1 + down / 100) * (1 + up / 100) == pytest.approx(1)
        assert down == pytest.approx(-rug_pct(50_000, 50_000 * net / tao))              # alpha worth `net` TAO at the price of now


def test_under_30_trading_days_the_180_day_figure_is_that_of_the_window() -> None:
    ms = [move(KEY, Kind.SELL, 1, 100)]
    for days, net in ((29.9, -100), (30, -100), (60, -50)):
        c = flow_check(bundle(moves=ms, window_start={30: START[30], 180: B - round(days * 7200)}), View.K180)
        assert c.value == pytest.approx(effect(net)) and c.parts["window_pct"] == pytest.approx(effect(-100))


def test_a_paid_wallets_sales_take_the_owner_alpha_in_order() -> None:
    act = (B - 5000, 1)
    ms = [*sent(KEY, PAID, 100, *act), move(PAID, Kind.SELL, 60, 6, B - 80), move(PAID, Kind.SELL, 80, 16, B - 50)]
    c = flow_check(bundle([key(), paid(PAID, act)], moves=ms), View.L30)
    assert c.parts["paid"] == c.parts["tao_paid_sold"] == pytest.approx(-14) and c.value == pytest.approx(effect(-14))


def test_a_bigger_net_sale_never_scores_better() -> None:
    for view in (View.K30, View.K180):
        got = [flow_check(bundle(moves=[move(KEY, Kind.SELL, 1, t)]), view) for t in (0, 5, 10, 500, 999, 1000, 90_000)]
        assert [c.value for c in got] == sorted((c.value for c in got), reverse=True) and got[-1].value > -100
        assert [c.grade for c in got] == sorted((c.grade for c in got), reverse=True)


def test_without_the_pool_of_now_there_is_no_value_and_without_a_trade_it_is_0() -> None:
    for over in ({"pool": None}, {"pool": pool(0)}, {"pool": None, "missing": {"pool": "no node answers"}}):
        assert flow_check(bundle(**over), View.K30).value == 0
        c = flow_check(bundle(moves=[move(KEY, Kind.SELL, 1, 5)], **over), View.K30)
        assert c.value is None and c.grade is None and "the pool at the score block" in (c.why_null or "") and ("missing" not in over or "no node answers" in (c.why_null or ""))


def test_the_pool_at_the_window_start_is_not_needed() -> None:
    """it is read from an archive node, and that one can be down"""
    ms = [move(KEY, Kind.SELL, 1, 20)]
    b = bundle(moves=ms, pool_start={30: None, 180: None}, missing={"pool_start:30": "no node answers", "pool_start:180": "no node answers"})
    for view in View:
        got = score(b, OPEN)[view]
        assert got.flow.value == flow_check(bundle(moves=ms), view).value is not None and got.grade is not None


# ---------------------------------------------------------------- longs
def test_longs_are_closed_before_the_alpha_is_sold() -> None:
    """step by step in the pool: sell just enough to pay the TAO back, the TAO and the lent alpha go into the pool, then sell the rest"""
    tao, alpha, free, owed, lent = 5_000.0, 100_000.0, 30_000.0, 400.0, 7_000.0
    k = tao * alpha
    a = alpha * owed / (tao - owed)
    x, y = alpha + a, k / (alpha + a)
    assert tao - y == pytest.approx(owed)                                         # what the sale brings is what is owed
    x, y = x + lent, y + owed
    alone = 100 * (1 - (y / x) / (tao / alpha))
    end = x + free - a
    fall = 100 * (1 - (x * y / end / end) / (tao / alpha))
    q = rug_parts(alpha, tao, free, owed, lent)
    assert rug_pct(alpha, free, tao, owed, lent) == pytest.approx(fall) and q["closing_pct"] == pytest.approx(alone) and q["closing_alpha"] == pytest.approx(a)
    assert q["tao"] == pytest.approx(y - x * y / end)


def test_without_longs_rug_risk_is_what_it_was() -> None:
    q = rug_parts(100.0, 50.0, 25.0, 0.0, 0.0)
    assert rug_pct(100.0, 25.0, 50.0) == rug_pct(100.0, 25.0) == 100 * (1 - 0.8 ** 2) and q["tao"] == 10.0
    assert [q[k] for k in ("borrowed_tao", "lent_alpha", "closing_alpha", "closing_pct")] == [0.0] * 4


@pytest.mark.parametrize("owed", [49.0, 50.0, 51.0, 1e9])
def test_a_debt_the_pool_or_the_wallet_cannot_pay_stays_between_0_and_100(owed: float) -> None:
    """they can never sell more than they have: then all of it goes into the closing"""
    value, q = rug_pct(100.0, 25.0, 50.0, owed, 10.0), rug_parts(100.0, 50.0, 25.0, owed, 10.0)
    assert value == pytest.approx(100 * (1 - 100 / 135)) == q["closing_pct"] and q["closing_alpha"] == 25.0 and q["tao"] == 0.0


def test_only_the_longs_of_counted_wallets_are_closed() -> None:
    owner = replace(wallet(KEY, 20_000), borrowed_tao=300 * RAO, lent_alpha=5_000 * RAO)
    b = bundle(wallets=[owner, replace(wallet(BIG, 900), borrowed_tao=100 * RAO, lent_alpha=1_000 * RAO)])
    c = rug_check(b, True)
    assert c.parts["borrowed_tao"] == 300 and c.parts["lent_alpha"] == 5_000 and c.rows[0]["borrowed_tao"] == 300 * RAO
    assert c.value == pytest.approx(rug_pct(b.pool.alpha_in / RAO, 20_000, b.pool.tao_in / RAO, 300, 5_000))
    plain = rug_check(bundle(wallets=[wallet(KEY, 20_000)]), True)
    assert "borrowed_tao" not in plain.rows[0] and plain.parts["closing_pct"] == 0


# ---------------------------------------------------------------- the grade
def test_final_grade_is_the_weakest_check_and_needs_every_check() -> None:
    b = bundle(wallets=[wallet(KEY, 20_000, 20_000)])
    assert score(b, OPEN)[View.L30].grade == 5
    assert score(b, dict.fromkeys(View, CheckValue(60.0, 3)))[View.L30].grade == 3
    r = score(b)[View.L30]
    assert r.grade is None and "cut" in (r.why_unrated or "")


@pytest.mark.parametrize(("registered", "trading", "is_new"), [(59, 59, True), (60, 59, True), (300, 59, True), (61, 60, False), (300, 60, False), (59, None, True), (61, None, False)])
def test_a_subnet_is_new_for_60_days_of_trading(registered: int, trading: int | None, is_new: bool) -> None:
    """from the start of trading. None = it never started: then the window counts from the registration, and its checks say why there is no score"""
    since = registered if trading is None else trading
    sid = SubnetId(5, B - registered * 7200)
    b = bundle(wallets=[wallet(KEY, 20_000, 20_000)], window_start={30: B - min(since, 30) * 7200, 180: B - min(since, 180) * 7200})
    b.sid, b.members = sid, [Member(sid, KEY, Cls.OWNER_KEY, sid.reg_block)]
    r = score(b, OPEN)[View.K30]
    assert (r.why_unrated == "new") is is_new and r.lock.grade == 5 and (r.grade is None) is is_new


def test_rows_of_another_registration_or_closed_rows_do_not_count() -> None:
    old = Member(SubnetId(5, 7), CTRL, Cls.OWNER_KEY, 7)
    closed = Member(SID, BIG, Cls.CONTROLLED, 0, B)
    b = bundle([key(), old, closed], [wallet(KEY, 0), wallet(CTRL, 900), wallet(BIG, 900)])
    assert rug_check(b, True).parts["unlocked"] == 0


def test_a_pending_link_blocks_only_the_views_it_can_change() -> None:
    who = Member(SID, PAID, Cls.PENDING, B - 5000, sign="unsettled_miner_read", evidence=((B - 5000, 1),))
    for sale, blocked in ((100, True), (0.001, False)):
        ms = [*sent(KEY, PAID, 100, B - 5000, 1), move(PAID, Kind.SELL, 100, sale, B - 50)]
        got = score(bundle([key(), who], [wallet(KEY, 20_000, 20_000)], ms), OPEN, cut_of=lambda _b, v: OPEN[v])
        assert (got[View.L30].grade is None) is blocked
        assert got[View.K30].grade == 5
    who = Member(SID, CTRL, Cls.PENDING, B - 5000, sign="unsettled_owner_change")
    got = score(bundle([key(), who], [wallet(KEY, 20_000, 20_000), wallet(CTRL, 9000)]), OPEN)
    assert got[View.K30].grade is None and "not settled" in (got[View.K30].why_unrated or "")


def test_wallet_rows_add_up_to_the_checks_and_leave_out_paid_wallets_that_add_nothing() -> None:
    a, idle = (B - 5000, 1), (B - 5000, 2)
    ms = [*sent(KEY, PAID, 100, *a), *sent(KEY, HOP, 100, *idle), move(PAID, Kind.SELL, 50, 5, B - 50), move(KEY, Kind.SELL, 10, 1)]
    b = bundle([key(), paid(PAID, a), paid(HOP, idle)], [wallet(KEY, 3000, 1000), wallet(BIG, 20_000)], ms,
               locks_on_owner=[LockPoint(BACK, HOT, 700 * RAO, 0)])
    r = score(b, OPEN)[View.L30]
    rows = wallet_rows(r)
    assert [w["coldkey"] for w in rows] == [KEY, PAID, BIG, BACK]
    assert sum(w["locked_alpha"] for w in rows) == pytest.approx(r.lock.parts["locked"] / RAO)
    assert sum(w["unlocked_alpha"] for w in rows) == pytest.approx(r.rug.parts["unlocked"])
    assert sum(w["traded_tau"] for w in rows) == pytest.approx(r.flow.parts["tao"])
