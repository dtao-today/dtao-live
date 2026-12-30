"""Raw archive events of one block -> Move / TaoTransfer. Pure: no file, network, clock or environment.

Input event: {"name": "SubtensorModule.StakeAdded", "args": [...] | {...}, "extrinsicIndex": int | None}, in chain order; `event_idx` is the
position in the list given (the archive keeps 26 event names, so it is the chain's own index only when the caller passes every event of
the block, or sets "eventIndex" on the event, which wins).

Pairing: inside one extrinsic a transfer event takes the StakeRemoved / StakeAdded just before it as its
two legs. A leg no transfer takes is a pool trade. In an extrinsic with OrderExecuted the order is the trade: it explains the signer's own
leg just before it and the pooled legs of the order pallet; anything else there is UNRESOLVED (never seen up to block 9,779,499)."""
from __future__ import annotations

import logging
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from functools import lru_cache
from typing import Any, NamedTuple

from scalecodec.utils.ss58 import ss58_encode

from .model import Kind, Move, SubnetId, TaoTransfer

log = logging.getLogger("dtao.events")
SidOf = Callable[[int, int], SubnetId | None]        # (netuid, block) -> the registration alive at the block; None = not wanted
Event = Mapping[str, Any]

TRANSFER_NAMES = frozenset({"StakeTransferred", "StakeMoved", "StakeSwapped", "StakeAndHotkeyTransferred"})
STAKE_NAMES = TRANSFER_NAMES | {"StakeAdded", "StakeRemoved", "OrderExecuted"}
GAMMA_NAMES = frozenset({"GammaMinted", "GammaEmissionMinted"})
GAMMA_SPENT = "GammaSpent"                             # no move: it only shows which mints are registration burns
SELL_ORDERS = frozenset({"TakeProfit", "StopLoss"})
GAMMA_KEY = ""       # gamma moves belong to the subnet, not to a wallet: Bundle.moves[GAMMA_KEY]


def _pallet(name: bytes) -> str:
    return ss58_encode("0x" + name.hex().ljust(64, "0"), 42)


ORDER_PALLET = _pallet(b"modlbt/limit")               # 5EYCAe5f...: holds the pooled stake legs of several orders
MINING = _pallet(b"modlsubtensrmining")               # 5EYCAe5j...: "paid" the burn of a registration or a commitment in runtime 605, which 606 took back. Nobody has its key


class Leg(NamedTuple):
    idx: int
    coldkey: str
    hotkey: str
    tao: int
    alpha: int
    netuid: int


class Xfer(NamedTuple):
    src: str
    dst: str
    src_net: int
    dst_net: int
    src_hot: str | None
    dst_hot: str | None
    amount: int | None


@lru_cache(maxsize=1 << 20)
def address(key: str) -> str:
    """0x-hex public key -> ss58 (prefix 42); an ss58 address passes unchanged"""
    return ss58_encode(key, 42) if key.startswith("0x") else key


def short_name(event: Event) -> str:
    return str(event["name"]).rsplit(".", 1)[-1]


def _opt_int(v: Any) -> int | None:
    return None if v is None else int(v)


def _leg(idx: int, a: Any) -> Leg | None:
    """StakeAdded / StakeRemoved; None for the 2-argument event of before dTAO"""
    if isinstance(a, Mapping):
        if "netuid" not in a:
            return None
        tao, alpha = a.get("tao", a.get("taoAmount")), a.get("alpha", a.get("alphaAmount"))
        if tao is None or alpha is None:
            raise ValueError(f"stake event without an amount: {sorted(a)}")
        return Leg(idx, address(a["coldkey"]), address(a["hotkey"]), int(tao), int(alpha), int(a["netuid"]))
    if len(a) < 5:
        return None
    return Leg(idx, address(a[0]), address(a[1]), int(a[2]), int(a[3]), int(a[4]))


def _xfer(name: str, a: Any) -> Xfer:
    if isinstance(a, Mapping):
        oc = a.get("originColdkey") or a["coldkey"]
        dc = a.get("destinationColdkey") or oc
        oh = a.get("originHotkey") or a.get("hotkey")
        dh = a.get("destinationHotkey") or oh
        return Xfer(address(oc), address(dc), int(a["originNetuid"]), int(a["destinationNetuid"]), oh and address(oh), dh and address(dh),
                    _opt_int(a.get("amount")))
    last = {"StakeTransferred": 5, "StakeMoved": 5, "StakeSwapped": 4}[name]
    amount = int(a[last]) if len(a) > last else None
    if name == "StakeTransferred":
        return Xfer(address(a[0]), address(a[1]), int(a[3]), int(a[4]), address(a[2]), address(a[2]), amount)
    if name == "StakeMoved":
        return Xfer(address(a[0]), address(a[0]), int(a[2]), int(a[4]), address(a[1]), address(a[3]), amount)
    return Xfer(address(a[0]), address(a[0]), int(a[2]), int(a[3]), address(a[1]), address(a[1]), amount)


class _Out:
    """collects the moves of one block, dropping subnets the caller does not want"""

    def __init__(self, block: int, sid_of: SidOf, worth: dict[tuple[int, int], int] | None = None) -> None:
        self.block, self.sid_of, self.moves, self.worth = block, sid_of, list[Move](), worth

    def add(self, idx: int, netuid: int, coldkey: str, hotkey: str | None, kind: Kind, alpha: int | None, tao: int | None,
            peer: str | None, source: str) -> None:
        sid = self.sid_of(netuid, self.block)
        if sid is not None:
            self.moves.append(Move(sid, self.block, idx, coldkey, hotkey, kind, alpha, tao, peer, source))

    def trade(self, leg: Leg | None, kind: Kind, source: str) -> None:
        if leg is not None:
            self.add(leg.idx, leg.netuid, leg.coldkey, leg.hotkey, kind, leg.alpha, leg.tao, None, source)


def _order_type(a: Any) -> str:
    kind = a["orderType"]
    kind = kind["__kind"] if isinstance(kind, Mapping) else kind
    if kind != "LimitBuy" and kind not in SELL_ORDERS:
        raise ValueError(f"unknown order type {kind!r}")
    return kind


def _order(out: _Out, idx: int, a: Any) -> None:
    """a limit order: LimitBuy pays TAO for alpha, take profit and stop loss sell alpha"""
    kind = _order_type(a)
    amount_in, amount_out = int(a["amountIn"]), int(a["amountOut"])
    if kind == "LimitBuy":
        out.add(idx, int(a["netuid"]), address(a["signer"]), None, Kind.BUY, amount_out, amount_in, None, "OrderExecuted")
    else:
        out.add(idx, int(a["netuid"]), address(a["signer"]), None, Kind.SELL, amount_in, amount_out, None, "OrderExecuted")


def _transfer(out: _Out, idx: int, name: str, x: Xfer, rem: Leg | None, add: Leg | None) -> None:
    """both sides of a transfer / move / swap. Inside one subnet between two wallets = a transfer; to another subnet = the sender's sale
    there and the receiver's buy (RULES 10.15 T8); a wallet to itself inside one subnet = nothing."""
    same_net = x.src_net == x.dst_net
    if same_net and x.src == x.dst:
        return
    al_out, tao_out = (rem.alpha, rem.tao) if rem else (None, None)       # the event's own amount is TAO or alpha: no use without a leg
    al_in, tao_in = (add.alpha, add.tao) if add else (None, None)
    if same_net:                                       # no pool, no fee: both legs carry the same alpha
        al_out = al_in if al_out is None else al_out
        al_in = al_out if al_in is None else al_in
        ko, ki = (Kind.UNRESOLVED, Kind.UNRESOLVED) if al_out is None else (Kind.XFER_OUT, Kind.XFER_IN)
        if out.worth is not None and (tao := tao_in if tao_out is None else tao_out) is not None:
            out.worth[out.block, idx] = tao
        out.add(idx, x.src_net, x.src, x.src_hot, ko, al_out, None, x.dst, name)
        out.add(idx, x.dst_net, x.dst, x.dst_hot, ki, al_in, None, x.src, name)
        return
    if x.amount == 0:                                  # the chain names 0 TAO moved (a swap of dust) and may leave a leg out: 0 is read
        al_out, tao_out, al_in, tao_in = al_out or 0, tao_out or 0, al_in or 0, tao_in or 0
    peer_out, peer_in = (None, None) if x.src == x.dst else (x.dst, x.src)
    # a cross-subnet leg without its TAO amount is unresolved as well: a trade of unknown size is never a trade of 0
    ok_out, ok_in = al_out is not None and tao_out is not None, al_in is not None and tao_in is not None
    out.add(idx, x.src_net, x.src, x.src_hot, Kind.SELL if ok_out else Kind.UNRESOLVED, al_out if ok_out else None, tao_out, peer_out, name)
    out.add(idx, x.dst_net, x.dst, x.dst_hot, Kind.BUY if ok_in else Kind.UNRESOLVED, al_in if ok_in else None, tao_in, peer_in, name)


def _with_orders(out: _Out, events: Sequence[tuple[int, str, Any]]) -> None:
    """an extrinsic of the order relayer: the orders are the trades"""
    sides = {(int(a["netuid"]), _order_type(a) == "LimitBuy") for _, name, a in events if name == "OrderExecuted"}
    waiting: list[tuple[str, Leg]] = []                # legs no order has explained yet
    left: list[tuple[str, Leg]] = []
    for idx, name, a in events:
        if name == "OrderExecuted":
            _order(out, idx, a)
            key = (address(a["signer"]), int(a["netuid"]), "StakeAdded" if _order_type(a) == "LimitBuy" else "StakeRemoved")
            hit = [i for i, (n, g) in enumerate(waiting) if (g.coldkey, g.netuid, n) == key]
            left += [w for i, w in enumerate(waiting) if i not in hit[-1:]]
            waiting = []
        elif name in ("StakeAdded", "StakeRemoved"):
            leg = _leg(idx, a)
            if leg and not (leg.coldkey == ORDER_PALLET and (leg.netuid, name == "StakeAdded") in sides):
                waiting.append((name, leg))
        else:
            _transfer(out, idx, name, _xfer(name, a), None, None)
    for name, g in left + waiting:
        out.add(g.idx, g.netuid, g.coldkey, g.hotkey, Kind.UNRESOLVED, None, None, None, name)


def _carries(leg: Leg, x: Xfer, name: str) -> bool:
    """StakeAndHotkeyTransferred: its amount is the TAO value of its legs (46,937 events to block 9,779,499, no exception) or their alpha; a
    leg with neither is another trade"""
    return name != "StakeAndHotkeyTransferred" or x.amount in (leg.tao, leg.alpha)


def _extrinsic(out: _Out, events: Sequence[tuple[int, str, Any]]) -> None:
    if any(name == "OrderExecuted" for _, name, _ in events):
        _with_orders(out, events)
        return
    rem: Leg | None = None
    add: Leg | None = None
    for idx, name, a in events:
        if name == "StakeRemoved":
            out.trade(rem, Kind.SELL, "StakeRemoved")
            rem = _leg(idx, a)
        elif name == "StakeAdded":
            out.trade(add, Kind.BUY, "StakeAdded")
            add = _leg(idx, a)
        else:
            x = _xfer(name, a)
            own_rem = rem if rem and (rem.coldkey, rem.netuid) == (x.src, x.src_net) and _carries(rem, x, name) else None
            own_add = add if add and (add.coldkey, add.netuid) == (x.dst, x.dst_net) and _carries(add, x, name) else None
            if own_rem is None:                        # a leg of somebody else is his own trade, never dropped
                out.trade(rem, Kind.SELL, "StakeRemoved")
            if own_add is None:
                out.trade(add, Kind.BUY, "StakeAdded")
            _transfer(out, idx, name, x, own_rem, own_add)
            rem = add = None
    out.trade(rem, Kind.SELL, "StakeRemoved")
    out.trade(add, Kind.BUY, "StakeAdded")


@lru_cache(maxsize=8)
def _new_form(what: str) -> None:
    """once in a process for each form: this event is stored as it comes, so nothing else would tell"""
    log.warning("GammaSpent has other fields than we know: %s. The burn of a registration or a commitment beside it counts as gamma that came in", what)


def _burns(events: Iterable[tuple[int, str, int | None, Any]]) -> set[int]:
    """the GammaMinted events that only record the burn of a registration or a commitment (runtime 605; 606 took it back, and it may return): a GammaSpent of the same subnet, hotkey and amount at the mining account in the same
    extrinsic. No gamma can be spent there: the chain lets nobody list an account of its own as a service. Such a burn is in no flow, whether the chain writes it down so or not. One spend takes one mint.
    The stored rows do not say which event came next, so of mints that are alike in one extrinsic it takes the one with the most TAO: a mint paid with stake has none"""
    mints, spent = defaultdict[tuple[Any, ...], list[tuple[int, int]]](list), defaultdict[tuple[Any, ...], int](int)
    for idx, name, xt, a in events:
        if name == "GammaMinted" and a.get("gamma") is not None:
            mints[xt, int(a["netuid"]), address(a["hotkey"]), int(a["gamma"])].append((int(a["tao"]), idx))
        elif name == GAMMA_SPENT:
            if not isinstance(a, Mapping):                   # no values in the text: each event would be a new form
                _new_form(f"{type(a).__name__} of {len(a) if isinstance(a, Sequence) else 0}")
                continue
            try:
                if not isinstance(a["service"], str):
                    raise TypeError("no address")
                if address(a["service"]) == MINING:
                    spent[xt, int(a["netuid"]), address(str(a["hotkey"])), int(a["amount"])] += 1
            except (KeyError, TypeError, ValueError):
                _new_form(str({k: type(v).__name__ for k, v in sorted(a.items())})[:200])
    return {idx for key, n in spent.items() for _tao, idx in sorted(mints.get(key, ()), reverse=True)[:n]}


def _gamma(out: _Out, idx: int, name: str, a: Mapping[str, Any]) -> None:
    """gamma TAO legs of the subnet: a mint adds TAO; an emission mint takes TAO out of its source subnet and adds it to its target"""
    tao = int(a["tao"])
    if name == "GammaMinted":
        out.add(idx, int(a["netuid"]), GAMMA_KEY, None, Kind.GAMMA_IN, 0, tao, None, name)
        return
    out.add(idx, int(a["netuid"]), GAMMA_KEY, None, Kind.GAMMA_OUT, 0, tao, None, name)
    if a.get("target") is not None:
        out.add(idx, int(a["target"]), GAMMA_KEY, None, Kind.GAMMA_IN, 0, tao, None, name)


def _indexed(events: Iterable[Event]) -> Iterator[tuple[int, str, Event]]:
    for i, e in enumerate(events):
        given = e.get("eventIndex")
        yield (i if given is None else int(given)), short_name(e), e


def moves_of_block(block: int, events: Iterable[Event], sid_of: SidOf, worth: dict[tuple[int, int], int] | None = None) -> list[Move]:
    """every stake, order and gamma Move of the block, sorted by (event_idx, coldkey, kind). worth: gets the TAO value (rao) the chain wrote for each transfer inside one
    subnet, by (block, event_idx)"""
    out = _Out(block, sid_of, worth)
    groups: dict[int | None, list[tuple[int, str, Any]]] = {}
    gamma: list[tuple[int, str, int | None, Any]] = []
    for idx, name, e in _indexed(events):
        if name in STAKE_NAMES:
            groups.setdefault(e.get("extrinsicIndex"), []).append((idx, name, e["args"]))
        elif name in GAMMA_NAMES or name == GAMMA_SPENT:
            gamma.append((idx, name, e.get("extrinsicIndex"), e["args"]))
    burns = _burns(gamma) if gamma else ()
    for idx, name, _xt, a in gamma:
        if name in GAMMA_NAMES and idx not in burns:
            _gamma(out, idx, name, a)
    for group in groups.values():
        _extrinsic(out, group)
    return sorted(out.moves, key=lambda m: (m.event_idx, m.coldkey, m.kind))


def coldkey_swaps_of_block(block: int, events: Iterable[Event]) -> list[tuple[int, int, str, str]]:
    """(block, event_idx, old, new) of every ColdkeySwapped event (RULES 10.17 / 10.18)"""
    out = []
    for idx, name, e in _indexed(events):
        if name == "ColdkeySwapped":
            a = e["args"]
            old, new = (a["oldColdkey"], a["newColdkey"]) if isinstance(a, Mapping) else (a[0], a[1])
            out.append((block, idx, address(old), address(new)))
    return out


def tao_transfers_of_block(block: int, events: Iterable[Event]) -> list[TaoTransfer]:
    out: list[TaoTransfer] = []
    for idx, name, e in _indexed(events):
        if name == "Transfer" and str(e["name"]).startswith("Balances."):
            a = e["args"]
            src, dst, amount = (a["from"], a["to"], a["amount"]) if isinstance(a, Mapping) else a[:3]
            out.append(TaoTransfer(block, idx, address(src), address(dst), int(amount)))
    return out
