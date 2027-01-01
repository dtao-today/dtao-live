"""score.py on hand-made bundles: each test names the rule it guards and fails when the rule is broken."""
from __future__ import annotations

import math
from dataclasses import replace

import pytest

from dtao_live import ledger as L
from dtao_live.events import GAMMA_KEY, address
from dtao_live.model import RAO, Bundle, CheckValue, Cls, Kind, LockLife, LockPoint, Member, Move, PoolPoint, SubnetId, View, WalletPoint
from dtao_live.score import RULES, flow_check, flow_figures, lock_check, net_pct, rug_check, rug_parts, rug_pct, score, wallet_rows

KEY, CTRL, OTHER, HOP, BIG, BACK, EXCHANGE = (address("0x" + c * 64) for c in "1234567")
PAID = OTHER                                              # the name the tests of contracts and of the reviews import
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


def empty(_members: object = None) -> dict[bool, L.Ledger]:
    """nobody sent alpha: a trail without wallets in both views, whoever is owner side"""
    return {False: L.Ledger(), True: L.Ledger()}


def bundle(members: list[Member] | None = None, wallets: list[WalletPoint] | None = None, moves: list[Move] | None = None, **over) -> Bundle:
    members = [Member(SID, KEY, Cls.OWNER_KEY, SID.reg_block)] if members is None else members
    wallets = [wallet(KEY, 0)] if wallets is None else wallets
    by: dict[str, list[Move]] = {m.coldkey: [] for m in members} | {GAMMA_KEY: []}
    for m in sorted(moves or [], key=lambda m: (m.block, m.event_idx)):
        by.setdefault(m.coldkey, []).append(m)
    kw = {"pool": pool(), "pool_start": {d: pool(block=b) for d, b in START.items()}, "window_start": dict(START), "missing": {}, "lock_life": LockLife(), "ledgers": empty(), "retrace": empty} | over
    return Bundle(sid=SID, block=B, block_hash="0x", owner_coldkey=KEY, owner_hotkey=HOT, members=members,
                  wallets={w.coldkey: w for w in wallets}, moves=by, **kw)


def key(ck: str = KEY) -> Member:
    return Member(SID, ck, Cls.OWNER_KEY, SID.reg_block)


LINES = ("own_bought", "own_sold", "sold_by_others", "miner_pay_above_earnings_sold", "sold_by_former_owner", "sent_to_exchanges", "gamma_in", "gamma_out")


def followed(members: list[Member], moves: list[Move], wallets: list[WalletPoint] | None = None, exchanges: set[str] = frozenset(), had_uid=lambda _ck, _b: False,
             mined=lambda _ck, _b: 0, terms: dict | None = None, routers: dict | None = None, contracts: dict | None = None, stake=lambda _ck, _b: None, **over) -> Bundle:
    """a bundle with the ledgers of both views, walked over the same moves, and the walk again for other links. With Tracing on a controlled wallet is owner side from its row's block on"""
    b = bundle(members, wallets if wallets is not None else [wallet(m.coldkey, 0) for m in members], moves, **over)

    def walks(rows) -> dict[bool, L.Ledger]:
        own = {m.coldkey: [L.Term(m.from_block)] for m in rows if m.cls is Cls.OWNER_KEY} if terms is None else terms
        side = own | {m.coldkey: [L.Term(m.from_block)] for m in rows if m.cls in (Cls.CONTROLLED, Cls.ROUTER)}
        return {on: L.walk(L.Feed(block=B, moves=lambda ck: b.moves.get(ck, []), terms=side if on else own, exchanges=exchanges, had_uid=had_uid, mined=mined, stake=stake,
                                  routers=routers or {}, contracts=contracts or {}, linked=side, pool=lambda _b: (1000 * RAO, 10_000 * RAO))) for on in (False, True)}
    b.ledgers, b.retrace = walks(members), walks
    return b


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
def test_owner_side_buys_and_sales_net_and_another_wallet_only_sells_the_owners_alpha() -> None:
    ms = [move(KEY, Kind.BUY, 100, 10), move(KEY, Kind.SELL, 100, 4), *sent(KEY, OTHER, 100, B - 5000, 1),
          move(OTHER, Kind.SELL, 400, 80, B - 50), move(OTHER, Kind.BUY, 900, 500, B - 60)]
    for view in (View.L30, View.K30):                                     # Tracing on or off: the owner's alpha is followed in both
        c = flow_check(followed([key()], ms), view)
        assert c.parts["own"] == pytest.approx(6)
        assert c.parts["paid"] == pytest.approx(-20)                      # 100 of 400 alpha: a quarter of the sale; its buys never offset
        assert c.value == pytest.approx(effect(-14))
        assert [round(c.parts[f"tao_{k}"], 6) for k in LINES] == [10, -4, -20, 0, 0, 0, 0, 0]
        assert c.parts["tao"] == pytest.approx(-14) and not [k for k in c.parts if k.startswith(("log_", "pool_paid", "pool_own"))]      # a row has TAO alone
        assert [(r["group"], round(r["tao"], 6)) for r in c.rows if r["tao"]] == [("owner_key", 6), ("from_owner", -20)]


def test_the_trades_of_a_controlled_wallet_count_whole_with_tracing_on_and_by_its_account_without() -> None:
    """it bought 300 for 30 and sold 400 for 80, 100 of them from the owner: +30 - 80 with Tracing on, 100/400 of the sale without"""
    ms = [*sent(KEY, CTRL, 100, B - 5000, 1), move(CTRL, Kind.BUY, 300, 30, B - 60), move(CTRL, Kind.SELL, 400, 80, B - 50)]
    b = followed([key(), Member(SID, CTRL, Cls.CONTROLLED, B - 6000)], ms)
    on, off = flow_check(b, View.L30), flow_check(b, View.K30)
    assert (on.parts["own"], on.parts["paid"]) == (pytest.approx(-50), 0) and (off.parts["own"], off.parts["paid"]) == (0, pytest.approx(-20))


def test_sales_before_the_window_use_up_the_account() -> None:
    ms = [*sent(KEY, OTHER, 100, START[30] - 5000, 1), move(OTHER, Kind.SELL, 70, 7, START[30]), move(OTHER, Kind.SELL, 70, 7, START[30] + 1)]
    b = followed([key()], ms)
    assert flow_check(b, View.L30).parts["paid"] == pytest.approx(-3)     # 30 of the 70 are left
    assert flow_check(b, View.L180).parts["paid"] == pytest.approx(-10)


def test_alpha_that_came_home_is_no_longer_followed() -> None:
    sale = move(OTHER, Kind.SELL, 100, 10, B - 50)
    for back, want in ((40, -6), (100, 0)):
        ms = [*sent(KEY, OTHER, 100, B - 5000, 1), *sent(OTHER, KEY, back, B - 4000), sale]
        assert flow_check(followed([key()], ms), View.L30).parts["paid"] == pytest.approx(want)


def test_the_owners_alpha_is_followed_through_any_number_of_wallets_and_never_copied() -> None:
    """100 go to OTHER, who sends 300 on, who sends 300 on: 100 of each are the owner's. HOP has none left when it sells"""
    ms = [*sent(KEY, OTHER, 100, B - 5000, 1), *sent(OTHER, HOP, 300, B - 4000, 2), *sent(HOP, BIG, 300, B - 3000, 3),
          move(HOP, Kind.SELL, 200, 20, B - 50), move(BIG, Kind.SELL, 200, 20, B - 50)]
    c = flow_check(followed([key()], ms), View.L30)
    assert {r["coldkey"]: (r["tao"], r["step"]) for r in c.rows if r["tao"]} == {BIG: (pytest.approx(-10), 3)}


def test_alpha_from_the_owner_and_from_another_wallet_is_one_account() -> None:
    """BACK has 30 from the owner and 80 through OTHER, who keeps 20 and sends 80 on to HOP: 20 of them are the owner's"""
    ms = [*sent(KEY, OTHER, 100, B - 5000, 1), *sent(KEY, BACK, 30, B - 4900, 2), *sent(OTHER, BACK, 80, B - 4000, 3), *sent(OTHER, HOP, 80, B - 3000, 4),
          move(BACK, Kind.SELL, 200, 200, B - 50), move(HOP, Kind.SELL, 200, 200, B - 50)]
    c = flow_check(followed([key()], ms), View.L30)
    assert {r["coldkey"]: (r["group"], round(r["tao"], 6)) for r in c.rows if r["tao"]} == {BACK: ("from_owner", -110), HOP: ("from_owner", -20)}


def test_a_wallet_that_got_only_tao_has_no_account() -> None:
    """a row of the wallet search is no reason to count anything: only alpha from the owner is followed"""
    c = flow_check(followed([key(), paid(OTHER, (B - 5000, 1), sign="owner_tao_payment")], [move(OTHER, Kind.SELL, 100, 10)]), View.L30)
    assert c.value == 0 and not [r for r in c.rows if r["coldkey"] == OTHER]


def test_without_the_ledger_there_is_no_value_and_no_zero() -> None:
    b = bundle([key()], [wallet(KEY, 0)], [move(KEY, Kind.SELL, 1, 10)], ledgers={}, missing={"ledger": "the pool before a deposit is not read"})
    for view in View:
        c = flow_check(b, view)
        assert (c.value, c.grade) == (None, None) and "the pool before a deposit is not read" in (c.why_null or "")


# the pool of the accounts here: 1,000 TAO and 10,000 alpha
def test_alpha_sent_to_a_listed_exchange_counts_as_sold_at_that_block_once() -> None:
    """1,000 alpha: 1,000 TAO x 1,000 / (10,000 + 1,000) = 90.909 TAO. What comes back undoes nothing, and what the exchange sells is not counted"""
    ms = [*sent(KEY, EXCHANGE, 1000, B - 5000, 1), *sent(EXCHANGE, KEY, 1000, B - 4000, 2), move(EXCHANGE, Kind.SELL, 500, 50, B - 50)]
    for view in (View.L30, View.K30):
        c = flow_check(followed([key()], ms, exchanges={EXCHANGE}), view)
        assert c.parts["tao_sent_to_exchanges"] == c.parts["paid"] == c.parts["tao"] == pytest.approx(-1000 / 11, abs=1e-6)
        row = next(r for r in c.rows if r["coldkey"] == KEY)
        assert [(x["exchange"], x["block"]) for x in row["to_exchange"]] == [(EXCHANGE, B - 5000)] and abs(row["to_exchange"][0]["tao"]) == pytest.approx(1000 / 11, abs=1e-6)


def test_pay_to_a_miner_is_in_no_line_of_owner_flow_and_a_uid_alone_makes_no_miner() -> None:
    """RULES 10.3.6 and 10.3.7: 100 sent and sold for 10 TAO"""
    ms = [*sent(KEY, OTHER, 100, B - 5000, 1), move(OTHER, Kind.SELL, 100, 10, B - 50)]
    for view in (View.L30, View.K30):
        c = flow_check(followed([key()], ms, mined=lambda _ck, _b: 1), view)
        assert c.value == c.parts["paid"] == 0
        c = flow_check(followed([key()], ms, had_uid=lambda ck, _b: ck == OTHER), view)
        assert c.parts["tao_sold_by_others"] == c.parts["paid"] == pytest.approx(-10) and c.parts["tao_miner_pay_above_earnings_sold"] == 0


def test_the_row_of_a_wallet_says_how_it_got_miner_pay() -> None:
    """for the page: the tag of a miner does not stand on who a payment router paid, and says when a UID alone decided. It got 100, sent 30 of its own account on and sold 10"""
    from dtao_live.ledger import REWARDS_FROM
    def row(at: int, **more) -> dict:
        ms = [*sent(KEY, OTHER, 100, at, 1), *sent(HOP, OTHER, 60, at + 1, 2), *sent(KEY, OTHER, 50, B - 90, 3), move(OTHER, Kind.SELL, 10, 1, B - 50)]
        rows = flow_check(followed([key(), Member(SID, HOP, Cls.ROUTER, 0)], ms, routers={HOP: 0}, **more), View.L30).rows
        return next(r for r in rows if r["coldkey"] == OTHER)
    got = row(B - 100, mined=lambda _ck, b: int(b < B - 95))                              # the last 50 are no pay: it mines no more
    assert (got["miner"], got["miner_by_uid"]) == (True, False) and (got["went"]["pay"], got["went"]["paid"], got["went"]["ended"], got["got_alpha"]) == (160, 0, 160, 210)
    old = row(REWARDS_FROM - 5, mined=lambda _ck, b: None if b < REWARDS_FROM else 0, had_uid=lambda _ck, _b: True)
    assert (old["miner"], old["miner_by_uid"]) == (True, True)
    router_only = row(B - 100)
    assert "miner" not in router_only and router_only["went"]["pay"] == 60


def test_the_lines_add_up() -> None:
    ms = [move(KEY, Kind.BUY, 100, 10), move(KEY, Kind.SELL, 100, 4), *sent(KEY, OTHER, 100, B - 5000, 1), *sent(KEY, HOP, 100, B - 4900, 2), *sent(KEY, EXCHANGE, 1000, B - 4800, 3),
          move(OTHER, Kind.SELL, 100, 9, B - 50), move(HOP, Kind.SELL, 100, 8, B - 40), move(GAMMA_KEY, Kind.GAMMA_OUT, None, 5, B - 30)]
    q = flow_check(followed([key()], ms, exchanges={EXCHANGE}), View.L30).parts
    assert [round(q[f"tao_{k}"], 3) for k in LINES] == [10, -4, -17, 0, 0, -90.909, 0, -5]
    assert q["paid"] == pytest.approx(-9 - 8 - 1000 / 11) and q["tao"] == pytest.approx(q["own"] + q["paid"] - 5) and q["own"] == pytest.approx(6)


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
    ms = [move(KEY, Kind.BUY, 1, 1000, first - 2), move(KEY, Kind.BUY, 1, 200, first - 1), move(KEY, Kind.SELL, 1, 20, first), move(KEY, Kind.SELL, 1, 3, first + 1),
          *sent(KEY, OTHER, 50, first - 5_000, 7), move(OTHER, Kind.SELL, 10, 7, first - 1, 3), move(OTHER, Kind.SELL, 10, 7, first - 2, 3),
          move(GAMMA_KEY, Kind.GAMMA_OUT, None, 5, first - 1), move(GAMMA_KEY, Kind.GAMMA_OUT, None, 5, first - 2)]
    young = followed([key()], ms, opened=first - 1)
    on, off = flow_check(young, View.L180), flow_check(young, View.K180)
    assert on.parts["tao"] == off.parts["tao"] == pytest.approx(200 - 20 - 3 - 7 - 5)
    old = flow_check(replace(young, opened=first - 9), View.L180)                                  # it traded before the window: the edge is as ever
    assert old.parts["tao"] == pytest.approx(-3) and old.parts["days"] == on.parts["days"]
    assert flow_check(replace(young, opened=None), View.L180).parts["tao"] == pytest.approx(-3)    # never started, or an old file
    assert flow_check(young, View.L30).parts["tao"] == 0                                           # a window that begins later


def test_the_net_is_one_trade_in_the_pool_of_now() -> None:
    """whatever the pool held before, and whenever the trades were; sold and bought back = 0%; the sign of the % is that of the TAO"""
    ms = [move(KEY, Kind.SELL, 1, 10, B - 900), move(KEY, Kind.BUY, 1, 10, B - 100)]
    c = flow_check(bundle(moves=ms, pool_start={30: None, 180: None}), View.K30)
    assert (c.parts["tao"], c.value, c.parts["window_pct"], c.grade) == (0, 0, 0, 10)
    for tao in (250, 1000):
        for kind, net in ((Kind.SELL, -30), (Kind.BUY, 30)):
            c = flow_check(bundle(moves=[move(KEY, kind, 1, 30)], pool=pool(tao)), View.K30)
            assert c.value == pytest.approx(effect(net, tao)) and c.value * net > 0 and c.parts["pool_now"] == tao


@pytest.mark.parametrize("dust", [3e-14, -3e-14, 5e-324, -5e-324])
def test_what_is_left_of_a_sum_of_floats_is_no_flow(dust: float) -> None:
    """0.1 + 0.2 - 0.3 is not 0. A sale of nothing would be a 9 instead of a 10, by chance"""
    got = flow_figures(dust, 180, True, 1000.0)
    assert (got["value"], got["window_pct"]) == (0.0, 0.0) and RULES.check_grade("imp", got["value"]) == 10
    real = flow_figures(-1e-6, 30, False, 1000.0)["value"]                       # a sale of 1,000 rao is one
    assert real is not None and real < 0 and RULES.check_grade("imp", real) == 9


@pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf])
@pytest.mark.parametrize("check", ["lock_check", "rug_check", "flow_check", "cut", "core"])
def test_what_is_no_number_is_a_missing_value_and_never_a_grade(monkeypatch, bad: float, check: str) -> None:
    from dtao_live import score as S
    b, odd = bundle(wallets=[wallet(KEY, 20_000, 20_000)]), CheckValue(bad, 0)
    if check in ("cut", "core"):
        r = score(b, dict.fromkeys(View, odd) if check == "cut" else OPEN, dict.fromkeys(View, odd) if check == "core" else None)[View.L30]
    else:
        monkeypatch.setattr(S, check, lambda *_a: odd)
        r = score(b, OPEN)[View.L30]
    got = {"lock_check": r.lock, "rug_check": r.rug, "flow_check": r.flow, "cut": r.cut, "core": r.core_flow}[check]
    assert (got.value, got.grade, got.why_null) == (None, None, S.NO_NUMBER) and r.grade == (10 if check == "core" else None)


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


def test_in_another_wallet_the_owners_alpha_is_sold_first() -> None:
    ms = [*sent(KEY, OTHER, 100, B - 5000, 1), move(OTHER, Kind.SELL, 60, 6, B - 80), move(OTHER, Kind.SELL, 80, 16, B - 50)]
    c = flow_check(followed([key()], ms), View.L30)
    assert c.parts["paid"] == c.parts["tao_sold_by_others"] == pytest.approx(-14) and c.value == pytest.approx(effect(-14))      # 60 of 60, then 40 of 80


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
    assert score(b, OPEN)[View.L30].grade == 10
    assert score(b, dict.fromkeys(View, CheckValue(60.0, None)))[View.L30].grade == 7
    r = score(b)[View.L30]
    assert r.grade is None and "cut" in (r.why_unrated or "")
    for wallets, want in (([wallet(KEY, 0)], None), ([wallet(KEY, 20_000)], 0)):          # no lock is a 4, and the cut can be anything: not known. All of it can be sold: Rug risk 0 decides alone
        assert score(bundle(wallets=wallets))[View.L30].grade == want


@pytest.mark.parametrize(("registered", "trading", "is_new"), [(59, 59, True), (60, 59, True), (300, 59, True), (61, 60, False), (300, 60, False), (59, None, True), (61, None, False)])
def test_a_subnet_is_new_for_60_days_of_trading(registered: int, trading: int | None, is_new: bool) -> None:
    """from the start of trading. None = it never started: then the window counts from the registration, and its checks say why there is no score"""
    since = registered if trading is None else trading
    sid = SubnetId(5, B - registered * 7200)
    b = bundle(wallets=[wallet(KEY, 20_000, 20_000)], window_start={30: B - min(since, 30) * 7200, 180: B - min(since, 180) * 7200})
    b.sid, b.members = sid, [Member(sid, KEY, Cls.OWNER_KEY, sid.reg_block)]
    r = score(b, OPEN)[View.K30]
    assert (r.why_unrated == "new") is is_new and r.lock.grade == 10 and (r.grade is None) is is_new


def test_rows_of_another_registration_or_closed_rows_do_not_count() -> None:
    old = Member(SubnetId(5, 7), CTRL, Cls.OWNER_KEY, 7)
    closed = Member(SID, BIG, Cls.CONTROLLED, 0, B)
    b = bundle([key(), old, closed], [wallet(KEY, 0), wallet(CTRL, 900), wallet(BIG, 900)])
    assert rug_check(b, True).parts["unlocked"] == 0


def test_a_pending_link_blocks_only_the_views_it_can_change() -> None:
    who = Member(SID, CTRL, Cls.PENDING, B - 5000, sign="unsettled_owner_change")
    got = score(bundle([key(), who], [wallet(KEY, 20_000, 20_000), wallet(CTRL, 9000)]), OPEN)
    assert got[View.K30].grade is None and "not settled" in (got[View.K30].why_unrated or "")


@pytest.mark.parametrize("trail", [None, lambda _members: {}])
def test_a_pending_link_whose_trail_cannot_be_worked_out_blocks_the_grade(trail) -> None:
    """what the link would change is then not known, which is not the same as nothing"""
    who = Member(SID, CTRL, Cls.PENDING, B - 5000)
    b = bundle([key(), who], [wallet(KEY, 20_000, 20_000), wallet(CTRL, 0)], retrace=trail)
    got = score(b, OPEN, cut_of=lambda _b, v: OPEN[v])
    assert got[View.L30].grade is None and "not settled" in (got[View.L30].why_unrated or "")
    assert got[View.K30].grade == 10                                     # Tracing off: a possible controlled wallet is in no set


def test_a_pending_wallet_that_got_alpha_from_the_owner_is_scored_both_ways() -> None:
    """100 alpha from the owner, sold for 100 TAO in a pool of 1,000: counted through his account or as the owner side's own sale, the same -17.4%. Bought alpha sold for
    100 TAO: counts only as the owner side's own sale, so the link decides between 10 and 3"""
    who = Member(SID, CTRL, Cls.PENDING, B - 5000)
    for ms, grade in (([*sent(KEY, CTRL, 100, B - 5000, 1), move(CTRL, Kind.SELL, 100, 100, B - 50)], 3), ([move(CTRL, Kind.SELL, 100, 100, B - 50)], None)):
        assert score(followed([key(), who], ms, [wallet(KEY, 20_000, 20_000), wallet(CTRL, 0)]), OPEN, cut_of=lambda _b, v: OPEN[v])[View.L30].grade == grade


@pytest.mark.parametrize(("sale", "grade"), [(100, 3), (0.001, 9)])
def test_an_open_question_about_a_payment_blocks_no_view(sale: float, grade: int) -> None:
    """whether the receiver had a UID decides no link any more: its account says what counts. 100 TAO sold in a pool of 1,000 are -17.4%, grade 3; any sale at all is a 9"""
    who = Member(SID, OTHER, Cls.PENDING, B - 5000, sign="unsettled_miner_read", evidence=((B - 5000, 1),))
    ms = [*sent(KEY, OTHER, 100, B - 5000, 1), move(OTHER, Kind.SELL, 100, sale, B - 50)]
    got = score(followed([key(), who], ms, [wallet(KEY, 20_000, 20_000)]), OPEN, cut_of=lambda _b, v: OPEN[v])
    assert [got[v].grade for v in (View.L30, View.K30)] == [grade, grade]


def test_wallet_rows_add_up_to_the_checks_and_leave_out_wallets_that_add_nothing() -> None:
    ms = [*sent(KEY, OTHER, 100, B - 5000, 1), *sent(KEY, HOP, 100, B - 5000, 2), move(OTHER, Kind.SELL, 50, 5, B - 50), move(KEY, Kind.SELL, 10, 1)]
    b = followed([key()], ms, [wallet(KEY, 3000, 1000), wallet(BIG, 20_000)], locks_on_owner=[LockPoint(BACK, HOT, 700 * RAO, 0)])
    r = score(b, OPEN)[View.L30]
    rows = wallet_rows(r)
    assert [w["coldkey"] for w in rows] == [KEY, OTHER, BIG, BACK]        # HOP still holds its 100: nothing of it is in a check
    assert sum(w["locked_alpha"] for w in rows) == pytest.approx(r.lock.parts["locked"] / RAO)
    assert sum(w["unlocked_alpha"] for w in rows) == pytest.approx(r.rug.parts["unlocked"])
    assert sum(w["traded_tau"] for w in rows) == pytest.approx(r.flow.parts["tao"]) == pytest.approx(-6)
