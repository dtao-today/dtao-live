"""The control signs, one function each: (Subnet, wallet) -> Sign, or None = no. What cannot be decided goes to Subnet.unsettled. Pure.

  repeat_owner_transfers  alpha from the owner's own keys again and again                      owner_links.repeat_made
  first_tao               its first TAO came from one of them, and it got the owner side's alpha or registered on the subnet (as miner or validator) within 30 days
  payout_router           a large miner they paid again and again

A contract a payment router pays into needs no sign (contracts.py, detect_signs.contracts_of).

A coldkey swap carries a sign on (detect_signs._later_keys). These four are all there are: a link that was made under an earlier rule and shows none of them ends."""
from __future__ import annotations

from collections.abc import Callable, Collection, Sequence

from .model import RAO, Kind, Move, TaoTransfer
from .detect import Act, Need
from .miner_facts import WITHIN
from .owner_links import VALUE_MIN, Made, Unread, proof, repeat_made
from .sign_subnet import CS, OWN_ACTS, RULES, Sign, Subnet


def repeat_transfers(s: Subnet, w: str) -> Sign | None:
    nu, slow = s.sid.netuid, s.x.slow_price
    if slow is None:
        s.unsettled[w].add("repeat_owner_transfers")
        return None
    got = repeat_made(s.moves_of(w), s.keys, s.side, lambda m: s.reads.get(f"{nu}|{m.coldkey}|{m.block}"), lambda b: slow(nu, s.sid.reg_block, b))
    if isinstance(got, Unread):
        s.unsettled[w].add("repeat_owner_transfers" + (": no slow price" if got.prices and not got.miners else ""))
        s.needs |= {Need("miner_read", nu, ck, b) for ck, b in got.miners}
        return None
    return got and Sign("repeat_owner_transfers", got.at[0], got.evidence, "sent by the owner's own keys")


def _at(block: int, idx: int) -> float:
    """block and position in one number, so that the rule function orders the acts of one block as the chain did"""
    return block + idx * 1e-6


def in_use(s: Subnet, w: str) -> bool:
    """read, and in use: the wallet (or a key it was swapped from) had a balance or had signed before the first block of the TAO history"""
    return any((s.x.accounts or {}).get(k) is True for k in s.windows(w))


def tao_in(s: Subnet, w: str) -> tuple[list[TaoTransfer], bool | None]:
    """(TAO the wallet received under all its keys up to now, is the first of them really its first TAO?). False = no, its account was in use where the
    TAO history begins. None = the store cannot tell: the wallet acted before it, or an input is missing."""
    win = s.windows(w)
    s.load_tao(win, win)
    ins = sorted((t for k, end in win.items() for t in s.into[k] if (end is None or t.block <= end) and t.src not in win),
                 key=lambda t: (t.block, t.event_idx))
    if not ins:
        return ins, False
    if in_use(s, w):
        return ins, False
    if s.x.first_trade is None:
        return ins, None
    acts = [(k, (t.block, t.event_idx)) for k in win for t in s.sent[k]] + list(s.x.first_trade(win).items())
    if any(act < (ins[0].block, ins[0].event_idx) and act[0] <= (win[k] or s.hi) for k, act in acts):
        return ins, None
    if s.x.accounts is not None:
        used = [s.x.accounts.get(k) for k in win]
        s.needs |= {Need("account_read", s.sid.netuid, k, 0) for k, u in zip(win, used, strict=True) if u is None}
        if None in used:
            return ins, None
    return ins, True


def _first_tao_made(w: str, pays: Sequence[Move], side: Collection[str], keys: Collection[str], ins: Sequence[TaoTransfer], left: Sequence[Move], hi: int) -> Made | None:
    """first TAO with alpha of the owner side, at the first moment it is true; TAO or alpha that comes later cannot undo it. `left` = what the wallet sold or sent on"""
    if not pays or not ins or ins[0].src not in keys:
        return None
    first, pay = (ins[0].block, ins[0].event_idx), (pays[0].block, pays[0].event_idx)
    for at in sorted({max(first, pay), *((m.block, m.event_idx) for m in pays if (m.block, m.event_idx) > first and m.block - first[0] <= CS.FT_NEAR_BLOCKS)}):
        gone = [_at(m.block, m.event_idx) for m in left if (m.block, m.event_idx) <= at]
        if CS.first_tao(w, {w}, [(m.block, str(m.peer), (m.alpha or 0) / RAO) for m in pays if (m.block, m.event_idx) <= at], set(side), set(keys), [],
                        [(_at(t.block, t.event_idx), t.amount / RAO, t.src) for t in ins if (t.block, t.event_idx) <= at], True, min(gone, default=None), hi + 1)[0]:
            return Made(at, (first, pay))
    return None


def _registered_made(s: Subnet, w: str, ins: Sequence[TaoTransfer]) -> Made | None:
    """first TAO, and one of its hotkeys was registered on this subnet, as miner or validator, within WITHIN blocks after it (miner_facts.py)"""
    if not ins or ins[0].src not in s.keys:
        return None
    at = min((b for k in s.windows(w) if (b := (s.x.registered or {}).get(k)) is not None and b > s.sid.reg_block and 0 <= b - ins[0].block <= WITHIN), default=None)
    return None if at is None else Made((at, 0), ((ins[0].block, ins[0].event_idx),))


def first_tao(s: Subnet, w: str) -> Sign | None:
    pays = s.owner_alpha(w)                       # payouts to a miner included: the sign is the TAO, not the alpha. What a payment router sent is not in it
    miner = any(k in (s.x.registered or {}) for k in s.windows(w))
    if not (pays or miner) or not any(t.src in s.keys for k in s.windows(w) for t in s.into.get(k, ())):
        return None
    ins, sure = tao_in(s, w)
    made = _first_tao_made(w, pays, s.side, s.keys, ins, [m for m in s.moves_of(w) if m.kind in OWN_ACTS], s.hi) or _registered_made(s, w, ins)
    if made is None or sure is False:
        return None
    if sure is None:
        s.unsettled[w].add("first_tao")
        return None
    return Sign("first_tao", made.at[0], made.evidence, f"first TAO from {ins[0].src[:8]}")


def _paid_by_keys(s: Subnet, w: str) -> list[tuple[Act, float | None]]:
    """alpha of this subnet and TAO the owner's own keys sent it under all its keys, in TAO (alpha at the slow price; None = no price), in chain order"""
    win = s.windows(w)
    s.load_tao((), win)
    tao = [((t.block, t.event_idx), t.amount / RAO) for k, end in win.items() for t in s.into[k] if t.src in s.keys and (end is None or t.block <= end)]
    alpha = [((m.block, m.event_idx), None if (p := s.x.slow_price(s.sid.netuid, s.sid.reg_block, m.block)) is None else (m.alpha or 0) / RAO * p)
             for m in s.moves_of(w) if m.kind is Kind.XFER_IN and m.peer in s.keys and (m.alpha or 0) > 0] if s.x.slow_price else []
    return sorted([*tao, *alpha])


def only_own_subnets(s: Subnet, w: str, block: int) -> bool:
    """up to the block it had bought, sold or sent alpha on no other subnet than those of this owner: a pool or a service that works for many is nobody's payment router"""
    assert s.x.owners is not None and s.x.acts_on is not None
    own = s.x.owners.related(s.sid.netuid, s.sid.reg_block)
    mine = {e.netuid for e, g in s.x.owners.group.items() if g in own} | {s.sid.netuid}
    return all(n in mine or b > block for on in s.x.acts_on(s.windows(w)).values() for n, b in on.items())


def payment_router(s: Subnet, w: str) -> Sign | None:
    """a miner with a large part of the subnet's rewards (miner_facts.py) that the owner's own keys paid at least twice, 30 days or more apart, 1 TAO or more in all"""
    if s.x.big_miners is None or s.x.owners is None or s.x.acts_on is None or s.x.slow_price is None:
        s.unsettled[w].add("payout_router")
        return None
    if w not in s.x.big_miners:
        return None
    paid = _paid_by_keys(s, w)
    for i, (at, _) in enumerate(paid, 1):
        acts = [(a, x or 0.0) for a, x in paid[:i]]
        if not RULES.repeat_qualifies([b for (b, _), _ in acts]) or not only_own_subnets(s, w, at[0]):
            continue
        if sum(x for _, x in acts) >= VALUE_MIN:
            return Sign("payout_router", at[0], proof(acts), "a large miner paid by the owner's own keys")
        if any(x is None for _, x in paid[:i]):
            s.unsettled[w].add("payout_router: no slow price")
            return None
    return None


TESTS: dict[str, Callable[[Subnet, str], Sign | None]] = {     # the first hit is shown. The payment routers are found before these (detect_signs.routers_of)
    "first_tao": first_tao, "repeat_owner_transfers": repeat_transfers}
