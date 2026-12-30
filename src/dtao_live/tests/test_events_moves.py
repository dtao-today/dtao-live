"""events.py: every pairing rule has a case that fails when the rule is broken."""
from __future__ import annotations

import pytest

from dtao_live import events
from dtao_live.events import GAMMA_KEY, MINING, address, moves_of_block, tao_transfers_of_block
from dtao_live.model import Kind, SubnetId

A, B, H1, H2 = ("0x" + c * 64 for c in "1234")
SA, SB = address(A), address(B)
B0 = 9_000_000


def sid_of(netuid: int, block: int) -> SubnetId | None:
    return SubnetId(netuid, 100) if block > 100 and netuid in (5, 6) else None


def ev(name: str, args: object, x: int | None = 1, pallet: str = "SubtensorModule") -> dict:
    return {"name": f"{pallet}.{name}", "args": args, "extrinsicIndex": x}


def run(*events: dict, block: int = B0) -> list[tuple]:
    return [(m.sid.netuid, m.event_idx, m.coldkey, m.kind, m.alpha, m.tao, m.peer) for m in moves_of_block(block, events, sid_of)]


def removed(ck: str, tao: int, alpha: int, net: int, x: int | None = 1) -> dict:
    return ev("StakeRemoved", [ck, H1, str(tao), str(alpha), net], x)


def added(ck: str, tao: int, alpha: int, net: int, x: int | None = 1) -> dict:
    return ev("StakeAdded", [ck, H1, str(tao), str(alpha), net], x)


def test_plain_trades() -> None:
    assert run(added(A, 10, 100, 5), removed(B, 7, 70, 5, x=2)) == [
        (5, 0, SA, Kind.BUY, 100, 10, None), (5, 1, SB, Kind.SELL, 70, 7, None)]


def test_two_removals_in_one_extrinsic_are_two_sales() -> None:
    assert [m[3:6] for m in run(removed(A, 1, 10, 5), removed(A, 2, 20, 5))] == [(Kind.SELL, 10, 1), (Kind.SELL, 20, 2)]


def test_same_subnet_transfer_is_no_trade() -> None:
    got = run(removed(A, 9, 90, 5), added(B, 9, 90, 5), ev("StakeTransferred", [A, B, H1, 5, 5, "9"]))
    assert sorted(got) == sorted([(5, 2, SA, Kind.XFER_OUT, 90, None, SB), (5, 2, SB, Kind.XFER_IN, 90, None, SA)])


def test_transfer_takes_only_its_own_extrinsic_legs() -> None:
    got = run(removed(A, 9, 90, 5, x=1), ev("StakeTransferred", [A, B, H1, 5, 5, "9"], x=2))
    assert (5, 0, SA, Kind.SELL, 90, 9, None) in got
    assert [m[3:5] for m in got if m[1] == 1] == [(Kind.UNRESOLVED, None)] * 2


def test_leg_of_another_wallet_stays_its_trade() -> None:
    got = run(removed(B, 3, 30, 5), added(B, 9, 90, 5), ev("StakeTransferred", [A, B, H1, 5, 5, "9"]))
    assert (5, 0, SB, Kind.SELL, 30, 3, None) in got
    assert (5, 2, SA, Kind.XFER_OUT, 90, None, SB) in got          # alpha from the receiver's leg: same amount, no fee


def test_cross_subnet_transfer_is_a_sale_and_a_buy() -> None:
    got = run(removed(A, 9, 90, 5), added(B, 8, 40, 6), ev("StakeTransferred", [A, B, H1, 5, 6, "9"]))
    assert sorted(got) == sorted([(5, 2, SA, Kind.SELL, 90, 9, SB), (6, 2, SB, Kind.BUY, 40, 8, SA)])


def test_own_move_inside_a_subnet_is_nothing_and_across_is_two_trades() -> None:
    assert run(removed(A, 9, 90, 5), added(A, 9, 90, 5), ev("StakeMoved", [A, H1, 5, H2, 5, "9"])) == []
    got = run(removed(A, 9, 90, 5), added(A, 8, 40, 6), ev("StakeSwapped", [A, H1, 5, 6, "9"]))
    assert sorted((m[0], m[3], m[4], m[5]) for m in got) == [(5, Kind.SELL, 90, 9), (6, Kind.BUY, 40, 8)]


def test_cross_subnet_leg_without_tao_is_unresolved_never_zero() -> None:
    a = {"originColdkey": A, "destinationColdkey": B, "originHotkey": H1, "destinationHotkey": H2, "originNetuid": 5, "destinationNetuid": 6,
         "amount": "90"}
    assert {(m[3], m[4]) for m in run(ev("StakeAndHotkeyTransferred", a))} == {(Kind.UNRESOLVED, None)}
    same = run(ev("StakeAndHotkeyTransferred", a | {"destinationNetuid": 5}))          # its amount is the TAO value: never taken for alpha
    assert {(m[3], m[4]) for m in same} == {(Kind.UNRESOLVED, None)}


def test_swap_of_nothing_is_a_zero_not_a_gap() -> None:
    """SN28 -> SN90 at block 8,908,072: one leg, 0 alpha, 0 TAO"""
    got = run(removed(A, 0, 0, 5), ev("StakeSwapped", [A, H1, 5, 6, "0"]))
    assert sorted((m[0], m[3], m[4], m[5]) for m in got) == [(5, Kind.SELL, 0, 0), (6, Kind.BUY, 0, 0)]
    gap = run(removed(A, 9, 90, 5), ev("StakeSwapped", [A, H1, 5, 6, "9"]))
    assert (6, 1, SA, Kind.UNRESOLVED, None, None, None) in gap


@pytest.mark.parametrize(("kind", "want"), [("LimitBuy", (Kind.BUY, 500, 50)), ("StopLoss", (Kind.SELL, 50, 500)), ("TakeProfit", (Kind.SELL, 50, 500))])
def test_order_counts_once_for_its_signer(kind: str, want: tuple) -> None:
    order = ev("OrderExecuted", {"signer": A, "netuid": 5, "orderType": {"__kind": kind}, "amountIn": "50", "amountOut": "500"}, pallet="LimitOrders")
    for who in (A, "0x" + b"modlbt/limit".hex() + "0" * 40):                           # the signer's own leg, or the order pallet's
        leg = added(who, 50, 500, 5) if kind == "LimitBuy" else removed(who, 500, 50, 5)
        assert [(m[2], *m[3:6]) for m in run(leg, order)] == [(SA, *want)]


def test_gamma_emission_leaves_its_source_and_reaches_its_target() -> None:
    got = run(ev("GammaMinted", {"netuid": 5, "coldkey": A, "hotkey": H1, "tao": "3", "alpha": "30"}, None),
              ev("GammaEmissionMinted", {"netuid": 5, "target": 6, "coldkey": A, "hotkey": H1, "alphaSold": "1", "tao": "4"}, None))
    assert sorted((m[0], m[2], m[3], m[5]) for m in got) == sorted(
        [(5, GAMMA_KEY, Kind.GAMMA_IN, 3), (5, GAMMA_KEY, Kind.GAMMA_OUT, 4), (6, GAMMA_KEY, Kind.GAMMA_IN, 4)])


def mint(tao: int, gamma: int, hk: str = H1, ck: str = A, x: int | None = 1) -> dict:
    return ev("GammaMinted", {"netuid": 5, "coldkey": ck, "hotkey": hk, "tao": str(tao), "alpha": "30", "value": "2", "gamma": str(gamma)}, x)


def spent(gamma: int, hk: str = H1, service: str = MINING, x: int | None = 1, net: int = 5) -> dict:
    return ev("GammaSpent", {"netuid": net, "hotkey": address(hk), "service": service, "amount": gamma}, x)


def minted(*events: dict) -> list[int]:
    return [m[5] for m in run(*events) if m[2:4] == (GAMMA_KEY, Kind.GAMMA_IN)]


def test_the_burn_of_a_registration_is_no_gamma_that_came_in() -> None:
    """chain source of runtime 605, gamma.rs record_mining_gamma_burn"""
    assert MINING == "5EYCAe5jLQhn6ofDSwLwSeAX3k5o9VbsWMrFWFPQ5zXrbXYK"
    assert run(mint(500, 9), spent(9), ev("NeuronRegistered", [5, 7, H1])) == []
    assert run(mint(500, 9, x=None), spent(9, x=None)) == []
    assert run(mint(200, 4), spent(4), added(A, 300, 60, 5), ev("CollateralLocked", {"netuid": 5, "hotkey": H1, "locked": "60", "totalLocked": "60"})) == [
        (5, 2, SA, Kind.BUY, 60, 300, None)]                                                      # the part that is staked as collateral stays a buy of the miner
    assert minted(mint(500, 9), spent(9), mint(501, 9, x=2), spent(9, x=2)) == []


@pytest.mark.parametrize("others", [(), (spent(9, service=B),), (spent(8),), (spent(9, hk=H2),), (spent(9, net=6),), (spent(9, x=2),), (spent(9, x=None),)])
def test_a_mint_of_a_customer_always_counts(others: tuple) -> None:
    """alone, or beside a spend at a real service, or beside the burn of another registration: also of the same hotkey in another transaction"""
    assert minted(mint(500, 9), *others) == [500]


@pytest.mark.parametrize("args", [{"netuid": 5, "hotkey": H1, "service": MINING, "gamma": 9}, {"netuid": 5, "miner": H1, "service": MINING, "amount": 9}, {"net": 5, "hotkey": H1, "service": MINING, "amount": 9},
                                  {"netuid": 5, "hotkey": H1, "at": MINING, "amount": 9}, {"netuid": 5, "hotkey": H1, "service": MINING, "amount": {"x": 1}},
                                  {"netuid": 5, "hotkey": H1, "service": MINING, "amount": None}, {"netuid": 5, "hotkey": H1, "service": MINING, "amount": "0x09"}, {"netuid": 5, "hotkey": H1, "service": {"Id": MINING}, "amount": 9}, [5, H1, MINING, 9], None])
def test_a_spend_of_another_form_stops_nothing_and_is_logged_once(args: object, caplog: pytest.LogCaptureFixture) -> None:
    events._new_form.cache_clear()
    for n in range(3):
        other = {**args, "netuid": 5 + n} if isinstance(args, dict) and "netuid" in args else [*args[:3], 9 + n] if isinstance(args, list) else args         # the same form with other values
        assert minted(mint(500, 9), ev("GammaSpent", other)) == [500]
    assert [r.getMessage().split(":")[0] for r in caplog.records] == ["GammaSpent has other fields than we know"]


def test_one_burn_takes_one_mint() -> None:
    """a customer mints for the hotkey he registers, in one batch"""
    assert minted(mint(700, 12), mint(500, 9), spent(9)) == [700]
    assert sorted(minted(mint(500, 9), mint(500, 9), spent(9))) == [500]
    assert minted(mint(0, 9), mint(500, 9), spent(9)) == [0]                                       # the first is paid with stake: no TAO came in with it


def test_old_life_and_pre_dtao_events_are_left_out() -> None:
    assert run(added(A, 10, 100, 5), block=100) == []
    assert run(ev("StakeAdded", [H1, "10"])) == []
    assert run(added(A, 10, 100, 7)) == []


def test_event_index_of_the_chain_wins() -> None:
    assert run(added(A, 10, 100, 5) | {"eventIndex": 41})[0][1] == 41


def test_tao_transfers() -> None:
    got = tao_transfers_of_block(7, [ev("Transfer", {"from": A, "to": B, "amount": "12"}, pallet="Balances"), ev("StakeTransferred", [A, B, H1, 5, 5, "9"])])
    assert [(t.block, t.event_idx, t.src, t.dst, t.amount) for t in got] == [(7, 0, SA, SB, 12)]
