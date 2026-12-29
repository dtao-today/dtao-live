"""detect_deep: the control signs on whole wallet histories of one subnet -> new and closed CONTROLLED and ROUTER rows. Pure.

Every sign is an act of the owner's own keys or of a wallet already controlled: the owner side grows from the owner keys until nothing is added. The signs:
signs.py; the numbers of the older ones are imported from rules/dc_rules.py and rules/control_signs.py. The payment routers come first: their sign rests on
the owner's own keys alone, and what a router pays out is never the owner's own alpha for the other signs.

One rule set for every wallet, old and new, without exceptions by name (owner_links.py, signs.py):
  1. repeated owner alpha is made as owner_links.repeat_made says, first TAO and the payment router at the first moment they are true. A sign that is made stays made
  2. a wallet that other, unrelated owners pay as well is paid and not controlled, whatever sign it carries (owner_links.second_owner)
  3. a link from before the rule is tested once: the chain shows its sign, then the row gets its transactions and the source MADE, or the link ends. A link whose sign
     is no rule any more is tested on the signs of now in every search; it ends unless the chain shows one of them, or one cannot be decided
  4. a link that rests on another wallet (its TAO, its alpha, its key swap) ends in the same pass as that wallet's link
  5. exchange wallets carry no sign, under any key they were swapped from or to
An input that is None is not evaluated: named in the result, and a wallet that may still carry that sign is kept, never closed. One exception to 'stays
made': first_tao falls when the account was already in use where the TAO history begins, because then the owner's transfer was not its first TAO."""
from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Mapping, Sequence, Set
from dataclasses import replace

from .contracts import CONTRACT, PAYOUT, SIGNS, WALLETS
from .detect import RULES, UNDECIDED, Act, Detection, MovesFn, Need, Swap, TaoFn, _ended, is_keyless, is_open
from .former_owner import cut_moves, cut_tao, starts
from .model import RAO, Cls, Kind, Member, Move, SubnetId
from .owner_links import Era, Got, second_owner
from .payout_status import Judged, Span, Status, Then
from .sign_subnet import Sign, SignInputs, Subnet
from .signs import TESTS, in_use, payment_router, tao_in

__all__ = ["MADE", "RULES_NOW", "Sign", "SignInputs", "Subnet", "detect_deep", "other_side"]
MADE = "made"                                      # source of a row that was made or tested under the rule above: it stays, whatever comes later
RULES_NOW = frozenset({*TESTS, "payout_router", "coldkey_swap", *SIGNS})
LATER = "a payout contract or not: the next search goes on with it"
ROUNDS = 40                                        # the side grows by at least one wallet per round; 6 were the most on 24 Dec 2026


# ================================================================ a second owner
def _second(s: Subnet, w: str) -> Era | str | None:
    """the unrelated owner of another subnet who makes the wallet a paid one here; None = there is none; a text = it cannot be decided, why"""
    x, win = s.x, s.windows(w)
    if x.owners is None or x.alpha_from is None or x.slow_price is None:
        return "the owners of the other subnets are not given"
    own = x.owners.related(s.sid.netuid, s.sid.reg_block)
    if not own:
        return "the owner of this subnet was not read"
    if his := next((e for e in x.owners.of(w) if x.owners.group[e] not in own), None):
        return his
    sent = {(n, b, src) for k, rows in x.alpha_from(win).items() for n, b, src in rows if (win[k] is None or b <= win[k]) and src not in win}
    here = {e for e in x.owners.eras if (e.netuid, e.reg_block) == (s.sid.netuid, s.sid.reg_block) and x.owners.group[e] not in own}      # a change here is former_owner.py's
    eras = [e for e in x.owners.eras if e not in here and any(n == e.netuid and src in e.keys and e.covers(b) for n, b, src in sent)]
    cash = _tao_from_owners(s, w, here)
    if all(x.owners.group[e] in own for e in (*eras, *(g.era for g in cash))):
        return None
    cash += _from_his_side(s, w, next(e for e in x.owners.eras if x.owners.group[e] in own and (e.netuid, e.reg_block) == (s.sid.netuid, s.sid.reg_block)))
    got = cash + [Got(e, (m.block, m.event_idx), None if (p := x.slow_price(e.netuid, e.reg_block, m.block)) is None else (m.alpha or 0) / RAO * p)
           for e in eras for m in _owner_alpha_on(s, w, e)]
    if any(g.worth is None for g in got):
        return "a slow price is missing"
    return second_owner(got, own, x.owners.group)


def _tao_from_owners(s: Subnet, w: str, here: Collection[Era]) -> list[Got]:
    """TAO the owners of any subnets sent it while they had one; what this owner's side sent is counted in _from_his_side. An account that owns several is one owner, so any of its subnets stands for it"""
    assert s.x.owners is not None
    win, out = s.windows(w), []
    s.load_tao((), win)
    for t in {t for k, end in win.items() for t in s.into[k] if t.src not in win and (end is None or t.block <= end)}:
        if t.src not in s.side and (e := next((e for e in s.x.owners.eras if t.src in e.keys and e.covers(t.block) and e not in here), None)):
            out.append(Got(e, (t.block, t.event_idx), t.amount / RAO))
    return out


def _from_his_side(s: Subnet, w: str, his: Era) -> list[Got]:
    """TAO from everybody on his side, at any time, and alpha of this subnet from those that are no owner accounts (theirs is in the other list)"""
    assert s.x.owners is not None and s.x.slow_price is not None
    win = s.windows(w)
    accounts = {k for e, g in s.x.owners.group.items() if g == s.x.owners.group[his] for k in e.keys}
    out = [Got(his, (t.block, t.event_idx), t.amount / RAO) for k, end in win.items() for t in s.into[k] if t.src in s.side and t.src not in win and (end is None or t.block <= end)]
    return out + [Got(his, (m.block, m.event_idx), None if (p := s.x.slow_price(s.sid.netuid, s.sid.reg_block, m.block)) is None else (m.alpha or 0) / RAO * p)
                  for m in s.moves_of(w) if m.kind is Kind.XFER_IN and m.peer in s.side - accounts and (m.alpha or 0) > 0]


def _owner_alpha_on(s: Subnet, w: str, e: Era) -> list[Move]:
    """what the owner's own keys sent the wallet on a subnet while he had it"""
    win = s.windows(w)
    return [m for m in s._moves(SubnetId(e.netuid, e.reg_block), sorted(win), e.reg_block, s.hi) if m.kind is Kind.XFER_IN and m.peer in e.keys and m.peer not in win
            and (m.alpha or 0) > 0 and e.covers(m.block) and (win[m.coldkey] is None or m.block <= win[m.coldkey])]


def shared(s: Subnet, wallets: Iterable[str]) -> set[str]:
    """those with a second owner. One that cannot be decided stays what it is: a held one is no member of this set, a new one is not linked"""
    out = set()
    for w in sorted(set(wallets)):
        s.second[w] = _second(s, w)                                 # asked again every time: his side grows with every round
        if s.second[w] is not None and (w not in s.held or not isinstance(s.second[w], str)):
            out.add(w)
    return out


# ================================================================ the payment routers, from the owner keys alone
def routers_of(s: Subnet) -> dict[str, Sign]:
    """the large miners the owner's own keys pay again and again, with every later key. Asked while nobody but the owner keys is on the
    side. One that is a router by its row and cannot be decided now stays one, and so does one whose sign was made, whatever its part of the rewards is today (s.kept: why)"""
    big = set(s.x.big_miners or ()) | s.was_router.keys()
    found: dict[str, Sign] = {}
    for w in sorted(big - s.keys - s.barred):
        if not is_keyless(w) and (sign := payment_router(s, w)):
            found[w] = sign
    made = {w for w in s.was_router.keys() - found.keys() - s.barred if _made_by(s, w, s.keys)}
    for w in shared(s, [*found, *s.unsettled, *made]):
        if found.pop(w, None) or w in made:
            s.two_owners.add(w)
        s.unsettled.pop(w, None)
        made.discard(w)
    s.kept |= dict.fromkeys(made, "kept: it was made, and what came later changes nothing")
    found |= {w: Sign("payout_router", 0, (), "held") for w in made}
    rest = {w for w in s.was_router.keys() - found.keys() if s.unsettled.get(w)}
    s.kept |= {w: ("kept, not decided: " if w in rest else "not decided: ") + ", ".join(sorted(why)) for w, why in s.unsettled.items() if why}
    found |= {w: Sign("payout_router", 0, (), "held") for w in rest}
    found |= _later_keys(s, found)                                              # a later key stands under the swap, also when it is a large miner itself
    s.asked |= s.needs
    s.unsettled.clear()
    return found


# ================================================================ the contracts a payment router pays into
def contracts_of(s: Subnet, routers: Set[str], rows: Iterable[Member]) -> dict[str, Act]:
    """contract -> the first transfer of a payment router into it, when it was a contract at that block. That is all it takes; not an exchange, an owner key or a wallet a second owner
    pays. What was not read links nobody, and ends no link"""
    old = {w for w in s.was_router.keys() - routers - s.barred if _made_by(s, w, routers)}             # the one a router of up to 0.2.13 paid through: two rows of the router's sign
    held = {m.coldkey: m.evidence[0] for m in rows if is_open(m) and m.evidence and (m.sign in SIGNS or m.coldkey in old)} if routers else {}
    if s.x.contracts is None:
        return held
    first: dict[str, Act] = {}
    for w in sorted(routers):
        for m in s.moves_of(w):
            if m.kind is Kind.XFER_OUT and m.peer in s.x.contracts and m.peer not in s.keys and m.peer not in s.barred and (m.alpha or 0) > 0:
                first[m.peer] = min(first.get(m.peer, (m.block, m.event_idx)), (m.block, m.event_idx))
    for c, (block, _idx) in sorted(first.items()):
        if (was := s.x.contract_reads.get(f"{c}|{block}")) is None:
            s.asked.add(Need("contract_read", s.sid.netuid, c, block))
        if not (c in held if was is None else was):
            del first[c]
    return {c: act for c, act in first.items() if not shared(s, [c])}


# ================================================================ the owner side, from the owner keys outwards
def controlled(s: Subnet, active: Callable[[Iterable[str]], set[str]]) -> dict[str, Sign]:
    """every wallet with a control sign made by the owner keys or by a controlled wallet (RULES 3). Nobody is on the owner side to begin with but the owner
    keys and the routers: a held link is tested like a new one and counts from the round it is shown in. So a link never rests on a wallet whose own link
    has ended, and two links never on each other. A wallet that failed is tested again after each growth."""
    found: dict[str, Sign] = {}
    for _ in range(ROUNDS):
        new = _shown(s, active) or _left(s, found)
        if not new:
            return found
        new |= {k: v for k, v in _later_keys(s, new).items() if k not in new}
        found = new | found
        s.grow(new)
    raise RuntimeError(f"SN{s.sid.netuid}: the owner side still grows after {ROUNDS} rounds")


def _shown(s: Subnet, active: Callable[[Iterable[str]], set[str]]) -> dict[str, Sign]:
    """one round: the wallets not on the owner side yet that carry a sign with the side as it is now"""
    tests = [f for name, f in TESTS.items() if s.x.tests is None or name in s.x.tests]
    s.unsettled.clear()
    s.needs.clear()
    s.life.load(s.side)
    cand = {w for w in s.receivers() | s.tao_receivers(active) | s.held.keys() if w not in s.side and w not in s.barred and not is_keyless(w)}
    s.life.load(cand)
    keys = {k for w in cand for k in s.windows(w)}
    s.load_tao(keys, keys)
    new: dict[str, Sign] = {}
    for w in sorted(cand):
        mine = [TESTS[s.held[w]], *tests] if s.held.get(w) in TESTS else tests                 # a sign that is no rule any more: only those of now
        hits = (h for t in mine if (h := _sign(s, w, t)))
        hit = min(hits, key=lambda h: h.block, default=None) if w in s.swapped else next(hits, None)              # which swaps carry the link on depends on the block
        had = s.held.get(w, "")
        if hit and hit.name != had and w in s.shown and any(why.split(":")[0] == had for why in s.unsettled.get(w, ())) and not (_rests_on(s, w, s.lost | s.payouts) or _paid_by_no_key(s, w)):
            s.kept[w] = f"kept, not decided: {had}"                                             # no answer is no proof against its own sign: another one doesn't take its place
            hit = Sign(had, 0, (), "held")
        if hit:
            new[w] = hit
            s.unsettled.pop(w, None)
    for w in shared(s, [*new, *s.unsettled]):                  # a second owner: paid, not controlled, whatever sign it carries
        if new.pop(w, None):
            s.two_owners.add(w)
        s.unsettled.pop(w, None)
    return new


def _sign(s: Subnet, w: str, test: Callable[[Subnet, str], Sign | None]) -> Sign | None:
    """the sign at the first moment it is true for this wallet. Old and new key are one wallet from the swap on and were two before (RULES 10.3.2, Coldkey swap): so what another key did counts
    here from its swap on, a sign its history made before that counts from the swap, and a sign this key made by itself before is not undone by it"""
    into = sorted({b for b, _old, new in s.swap_rows if new == w}) if w in s.swapped else []
    if not into:
        return test(s, w)
    try:
        for a, b in zip([0, *into], [*into, s.hi], strict=True):
            s.known_to[w] = a
            if (h := test(s, w)) and h.block <= b:
                return h._replace(block=max(h.block, a))
    finally:
        del s.known_to[w]
    return None


def _complete_first(s: Subnet, found: Mapping[str, Sign]) -> dict[str, Sign]:
    """a wallet that carries more than one sign is on the owner side from the one that was complete first (RULES 10.3.1), whichever the search met first and whatever its row says: so a new
    installation and one that runs for months come to the same row. A sign that cannot be read is asked for (s.needs), named (s.kept) and changes nothing"""
    out, at = dict(found), {w: s.began[w] if x.why == "held" else x.block for w, x in found.items()}
    for w, now in found.items():
        if (s.held[w] if now.why == "held" else now.name) not in {*TESTS, "coldkey_swap"}:
            continue
        s.unsettled.pop(w, None)
        shown = [h for t, f in TESTS.items() if (s.x.tests is None or t in s.x.tests) and (h := _sign(s, w, f))]
        best = min(shown, key=lambda h: h.block, default=now)
        if best.block < at[w]:
            out[w], at[w] = best, best.block
        if signs := {why.split(":")[0] for why in s.unsettled.pop(w, ())} - {out[w].name, s.held.get(w)}:
            s.kept.setdefault(w, f"stays as it is, not decided: was {', '.join(sorted(signs))} complete before")
    for x in sorted(s.swaps, key=lambda x: (x.block, x.event_idx)):           # a linked wallet that was swapped to it brings it over at the swap
        if x.new in out and x.old in at and at[x.old] <= x.block <= at[x.new] and out[x.new].name in {*TESTS, "coldkey_swap"}:
            out[x.new], at[x.new] = Sign("coldkey_swap", x.block, ((x.block, x.event_idx),), f"swapped from {x.old[:8]}"), x.block
    return out


def _left(s: Subnet, found: Mapping[str, Sign]) -> dict[str, Sign]:
    """held links that stay although no sign is shown now (s.kept: why): it cannot be decided, or something came later. Not one that rests on a wallet whose
    own link has ended"""
    rest = s.held.keys() - found.keys() - s.barred
    rest -= shared(s, rest)
    lost = (s.lost | s.held.keys()) - found.keys() - s.side
    carried = {x.new for x in s.swaps if x.old in found and (found[x.old].block or s.began.get(x.old, 0)) <= x.block}
    s.kept |= (new := {w: why for w in sorted(rest) if (why := _stays(s, w, lost, w in carried))})
    s.asked |= {n for n in s.needs if any(n.coldkey in s.windows(w) for w in new)}           # the next round begins a new list
    return {w: Sign(s.held[w], 0, (), "held") for w in new}


def _stays(s: Subnet, w: str, lost: set[str], from_controlled: bool) -> str | None:
    sign = s.held[w]
    if sign == "coldkey_swap":
        return "kept: a coldkey swap carries the control of the old key (10.18)" if from_controlled else None if s.swaps_read else "kept: the coldkey swaps were not read"
    if _rests_on(s, w, lost | s.payouts) or _paid_by_no_key(s, w):               # the alpha of a payout contract is a payout, as a router's is
        return None
    if s.unsettled.get(w):
        return "kept, not decided: " + ", ".join(sorted(s.unsettled[w]))
    if sign in TESTS and w in s.shown and not (sign == "first_tao" and in_use(s, w)) and not _holds_with(s, w, lost):
        return "kept: it was made, and what came later changes nothing"
    return None


def _rests_on(s: Subnet, w: str, lost: Collection[str]) -> bool:
    """does a transaction of its row come from one of them?"""
    acts, win = set(s.acts.get(w, ())), s.windows(w)
    s.load_tao((), win)
    return any(t.src in lost for k in win for t in s.into[k] if (t.block, t.event_idx) in acts) or any(
        m.peer in lost for m in s.moves_of(w) if (m.block, m.event_idx) in acts and m.kind is Kind.XFER_IN)


def _paid_by_no_key(s: Subnet, w: str) -> bool:
    """is a transaction of its row, one that only an owner key can make, from an account that never was one (old_proxies.py)? Also when that account is a controlled wallet
    today: 0.2.8 took it for an owner key and linked the wallets it paid. The first TAO needs a key, the alpha that comes with it does not"""
    never, acts, win = s.x.no_keys - s.keys, set(s.acts.get(w, ())), s.windows(w)
    if not never:
        return False
    s.load_tao((), win)
    return any(t.src in never for k in win for t in s.into[k] if (t.block, t.event_idx) in acts) or s.held[w] == "repeat_owner_transfers" and any(
        m.peer in never for m in s.moves_of(w) if (m.block, m.event_idx) in acts and m.kind is Kind.XFER_IN)


def _made_by(s: Subnet, w: str, senders: Collection[str]) -> bool:
    """was its router row made by transfers of these? A row from a list by name has no transactions"""
    row = s.was_router[w]
    if row.sign != "payout_router" or not row.evidence:
        return False
    acts, win = set(row.evidence), s.windows(w)
    s.load_tao((), win)
    froms = {t.src for k in win for t in s.into[k] if (t.block, t.event_idx) in acts} | {m.peer for m in s.moves_of(w) if (m.block, m.event_idx) in acts and m.kind is Kind.XFER_IN}
    return bool(froms) and froms <= set(senders)


def _holds_with(s: Subnet, w: str, more: set[str]) -> bool:
    """would the wallet carry its sign if these were on the owner side?"""
    side, open_, needs = set(s.side), dict(s.unsettled), set(s.needs)
    s.grow(more - {w})
    try:
        return TESTS[s.held[w]](s, w) is not None
    finally:
        s.side = side
        s.grow(())
        s.unsettled.clear()
        s.unsettled.update(open_)
        s.needs = needs


def _later_keys(s: Subnet, signs: Mapping[str, Sign]) -> dict[str, Sign]:
    """10.18: the keys a controlled wallet was swapped to after its sign carry the control on: the holding is there, the old key is empty"""
    at = {(x.block, x.new): x for x in s.swaps}
    out = {}
    for w, sign in signs.items():
        for k, block in RULES.swap_final_key(s.swap_rows, w, sign.block or s.began.get(w, 0))[1] if w in s.swapped else ():
            if k != w and k not in s.keys and k not in s.barred and k not in s.routers and (k not in out or block < out[k].block):      # swapped away and back: under its own sign; to the same key again: from the first time
                out[k] = Sign("coldkey_swap", block, ((block, at[(block, k)].event_idx),), f"swapped from {w[:8]}")
    return out


NAMES = {"first_trade": "first_tao: acts before the first TAO not checked", "accounts": "first_tao: accounts older than the TAO history not checked",
         "registered": "first_tao: miner registrations not given", "big_miners": "payout_router: the large miners not given, the routers of the members stay",
         "owners": "second owners not looked for", "slow_price": "no slow prices", "alpha_from": "alpha from other owners not looked for",
         "acts_on": "payout_router: trades on other subnets not checked", "contracts": "the list of contracts not given, those of the members stay", "exchanges": "exchange wallets not taken out"}


def _side_at(sid: SubnetId, members: Sequence[Member], had: Mapping[str, Sequence[Span]], swaps: Sequence[Swap], moves: MovesFn, tao: TaoFn, miner_reads: Mapping[str, bool], inputs: SignInputs,
             asked: set[Need]) -> Callable[[int, Callable[[Collection[str]], frozenset[str]]], Then]:
    """the owner side as the chain showed it up to a block, for payout_status.Status: the same search with nothing that came later. Of the rows only the payment routers are looked at,
    because one that was made stays when its part of the rewards falls. The owner keys of then: the owner account, and `had` (_key_spans)"""
    def side_at(block: int, silent: Callable[[Collection[str]], frozenset[str]]) -> Then:
        owners = inputs.owners and inputs.owners.at(block)
        era = next((e for e in owners.eras if (e.netuid, e.reg_block, e.end) == (sid.netuid, sid.reg_block, None)), None) if owners else None
        then = {ck for ck in (era.keys if era else ()) if not is_keyless(ck)} | {ck for ck, spans in had.items() if any(a <= block and (b is None or block < b) for a, b in spans)}
        x = replace(inputs, owners=owners, registered=None if inputs.registered is None else {ck: b for ck, b in inputs.registered.items() if b <= block},
                    alpha_from=(ask := inputs.alpha_from) and (lambda ws: {ck: [t for t in got if t[1] <= block] for ck, got in ask(ws).items()}))
        s = Subnet(sid, block, then, (), [w for w in swaps if w.block <= block], miner_reads, moves, tao, x)
        s.was_router = {m.coldkey: m for m in members if m.sid == sid and is_open(m) and m.cls is Cls.ROUTER and m.from_block <= block and m.coldkey not in then}
        routers = routers_of(s)
        contracts = contracts_of(s, routers.keys(), ())
        s.payouts = silent(contracts)
        s.add_routers([*(w for w in routers if w not in contracts), *s.payouts])
        s.grow(contracts)
        controlled(s, _active(s))
        asked.update(s.needs | s.asked)
        unread = {n.coldkey for n in s.asked if n.kind == "contract_read"}
        return Then(frozenset(s.side), frozenset(s.two_owners), frozenset(s.unsettled) - s.side | unread, sid.reg_block if era is None else era.start)
    return side_at


def _ends_after(s: Subnet, had: Mapping[str, Sequence[Span]], routers: Mapping[str, Sign], contracts: Set[str]) -> Callable[[str, frozenset[str], int], int | None]:
    """for payout_status.Status: the first block after `at` at which a link of the owner side can have ended (it need not have). That takes another owner of the subnet, an owner key that is none any more, another owner who
    pays one of them or whom one of them becomes, a new payment router, a key swap of one of them, or another contract that can have become a payout contract"""
    sid, eras = s.sid, s.x.owners.eras if s.x.owners else []
    here = [e for e in eras if (e.netuid, e.reg_block) == (sid.netuid, sid.reg_block)]
    his = {k for e in here if e.end is None for k in e.keys}
    others = [e for e in eras if e not in here]
    keys: dict[str, list[Era]] = {}
    for e in others:
        for k in e.keys - his:
            keys.setdefault(k, []).append(e)
    fixed = {e.start for e in here} | {b for spans in had.values() for _a, b in spans if b is not None} | {m.from_block for m in s.was_router.values()} | {sign.block for sign in routers.values()}

    def ends_after(contract: str, side: frozenset[str], at: int) -> int | None:
        got = {*fixed, *(e.start for k in side for e in keys.get(k, ())), *(b for b, old, new in s.swap_rows if old in side or new in side)}
        got |= {b for ck, rows in (s.x.alpha_from(side) if s.x.alpha_from else {}).items() for _n, b, src in rows if src in keys}
        got |= {t.block for t in s._tao(sorted(side), at, s.hi) if t.dst in side and t.src in keys}
        for c in contracts - {contract}:
            paid = set[str]()
            for m in s.life.of(c):
                if m.kind is Kind.XFER_OUT and m.peer and (m.alpha or 0) > 0:
                    paid.add(m.peer)
                    if len(paid) >= WALLETS and m.block > at:
                        got.add(m.block)
                        break
        return min((b for b in got if b > at), default=None)
    return ends_after


def _key_spans(members: Sequence[Member], given: Mapping[str, Sequence[Span]], never: Set[str]) -> dict[str, list[Span]]:
    """what our events say (PgSource.key_spans), and for a wallet they don't name the owner keys of our rows that are none any more: whose a former owner hotkey was, no event says. One that is
    a key today and of which the events don't say since when counts as none"""
    out = {ck: list(spans) for ck, spans in given.items()}
    for m in members:
        if m.cls is Cls.OWNER_KEY and m.to_block is not None and not is_keyless(m.coldkey) and m.coldkey not in never and m.coldkey not in given:
            out.setdefault(m.coldkey, []).append((m.from_block, m.to_block))
    return out


def _active(s: Subnet) -> Callable[[Iterable[str]], set[str]]:
    def active(ws: Iterable[str]) -> set[str]:
        want = set(ws)
        s.life.load(want)
        return {w for w in want if s.life.of(w) or w in (s.x.registered or {})}
    return active


def detect_deep(sid: SubnetId, hi: int, members: Sequence[Member], swaps: Sequence[Swap] | None, moves: MovesFn, tao_transfers: TaoFn, *,
                miner_reads: Mapping[str, bool], inputs: SignInputs, source: str = "daily") -> Detection:
    """New and closed CONTROLLED and ROUTER rows at `hi`. The owner keys are the open rows of `members`. When the owner side changes, side_changed is True:
    run detect_live(..., rebuild=True) at the same block, because the payees of the owner side change too.
    A held row whose sign cannot be tested with the inputs given stays open and is named in not_evaluated."""
    open_rows = [m for m in members if m.sid == sid and is_open(m)]
    keys = {m.coldkey for m in open_rows if m.cls is Cls.OWNER_KEY and not is_keyless(m.coldkey)}
    never = inputs.no_keys - keys
    since = starts(open_rows)                                  # a former owner that is a key again counts from the change on only
    moves, tao_transfers = cut_moves(moves, since), cut_tao(tao_transfers, since)
    s = Subnet(sid, hi, keys, (), [x for x in swaps or () if x.block <= hi], miner_reads, moves, tao_transfers, inputs)
    s.was_router = {m.coldkey: m for m in open_rows if m.cls is Cls.ROUTER and m.coldkey not in keys}
    s.held = {m.coldkey: m.sign for m in open_rows if m.cls in (Cls.CONTROLLED, Cls.ROUTER) and m.coldkey not in keys}
    s.began = {m.coldkey: m.from_block for m in open_rows if m.cls in (Cls.CONTROLLED, Cls.ROUTER)}
    routers = routers_of(s)
    mine = [m for m in members if m.sid == sid]
    contracts = contracts_of(s, routers.keys(), mine)
    routers = {w: x for w, x in routers.items() if w not in contracts}              # this rule goes before a sign of its own
    asked = set[Need]()
    had = _key_spans(mine, inputs.key_spans, never)
    status = Status(hi, _side_at(sid, open_rows, had, s.swaps, moves, tao_transfers, miner_reads, inputs, asked), _ends_after(s, had, routers, contracts.keys()), s.life.of, s.swap_rows,
                    {m.coldkey: m.evidence[1] for m in mine if m.sign == PAYOUT and len(m.evidence) > 1},
                    (Judged() if inputs.judged is None else inputs.judged).on((inputs.contracts, frozenset(inputs.contract_reads.items()))))
    reached = {c: act for c in sorted(contracts) if (act := status.reached(c))}
    s.payouts = frozenset(reached)
    s.add_routers([*routers, *s.payouts])                                       # what a payout contract sends out is no payment, like a router's payouts
    s.grow(contracts)
    held = {m.coldkey: m for m in open_rows if m.cls is Cls.CONTROLLED and m.coldkey not in keys | routers.keys() | contracts.keys()}
    s.held = {ck: m.sign for ck, m in held.items()}
    s.shown = {ck for ck, m in held.items() if m.source == MADE}
    s.acts = {ck: m.evidence for ck, m in held.items()}
    s.lost = {m.coldkey for m in members if m.sid == sid and m.cls is Cls.CONTROLLED and not is_open(m)} - held.keys() | never
    s.swaps_read = swaps is not None

    out = Detection()
    out.not_evaluated = {f"input:{k}": why for k, why in NAMES.items() if getattr(inputs, k) is None}
    if inputs.tests is not None:
        out.not_evaluated |= {f"sign:{n}": "not looked for on new wallets" for n in TESTS if n not in inputs.tests}
    if swaps is None:
        out.not_evaluated["coldkey_swaps"] = "swaps of linked wallets not followed"
    found = _complete_first(s, controlled(s, _active(s)))
    # a row from before the rule is replaced by one that names its transactions; one whose sign fell while another one holds the wallet, and one that names a payout, too
    other = {ck for ck, m in held.items() if ck in found and found[ck].why != "held" and (ck not in s.shown or found[ck].name != m.sign or found[ck].block < m.from_block or ck in s.swapped and found[ck].block > m.from_block or _rests_on(s, ck, s.payouts))}
    gone = sorted(held.keys() - found.keys())
    out.ended = {ck: _why_ended(s, ck, set(gone) | s.lost) for ck in gone}
    out.not_evaluated |= {f"wallet:{ck}": f"second owner not decided: {why}" for ck, why in sorted(s.second.items()) if isinstance(why, str)}
    out.not_evaluated |= {f"wallet:{ck}": why for ck, why in sorted(s.kept.items())}
    out.closed = [_ended(held[ck], hi) for ck in sorted({*gone, *other})]
    out.new = [Member(sid, ck, Cls.CONTROLLED, max(sid.reg_block, sg.block), None, sg.name, sg.evidence, MADE) for ck, sg in sorted(found.items())
               if ck not in held or ck in other]
    out.new = [m for m in out.new if m.coldkey in other or m.coldkey not in {x.coldkey for x in open_rows if x.cls in (Cls.CONTROLLED, Cls.OWNER_KEY)}]
    _router_rows(s, open_rows, routers, out)
    _contract_rows(s, open_rows, {c: (act, reached.get(c)) for c, act in contracts.items()}, out)
    for ck, sign in sorted(s.held.items()):
        if sign == "first_tao" and ck in found and tao_in(s, ck)[1] is None:
            out.not_evaluated[f"wallet:{ck}"] = "kept: the event store cannot prove that the owner's transfer was its first TAO"
    waits = {m.coldkey: m for m in open_rows if m.sign == UNDECIDED}
    for ck, signs in sorted(s.unsettled.items()):
        if ck not in found and ck not in held:
            out.not_evaluated[f"wallet:{ck}"] = "not decided: " + ", ".join(sorted(signs))
            if ck not in waits and s.life.of(ck):              # it has alpha here: as a controlled wallet it would count
                out.new.append(Member(sid, ck, Cls.PENDING, hi, None, UNDECIDED, (), source))
    out.closed += [_ended(m, hi) for ck, m in sorted(waits.items()) if ck in found or not s.unsettled.get(ck)]
    if undecided := {ck for cks in status.open.values() for ck in cks}:
        out.not_evaluated |= {f"wallet:{c}": "a payout contract or not: not decided" for c in status.open}
        near = {k for ck in undecided for k in s.windows(ck)}
        s.asked |= {n for n in asked if n.coldkey in near}
    out.not_evaluated |= {f"wallet:{c}": LATER for c in status.later}
    s.asked |= {n for n in asked if n.kind == "contract_read"}
    out.needs, out.side_changed = s.needs | s.asked, other_side(out)
    return out


def other_side(d: Detection) -> bool:
    """is somebody new on the owner side, a payment router or a payout contract, or nobody any more? Not when a row only gets its transactions"""
    new, closed = ({(m.coldkey, m.cls, m.sign == PAYOUT) for m in rows if m.cls in (Cls.CONTROLLED, Cls.ROUTER)} for rows in (d.new, d.closed))
    return new != closed


def _router_rows(s: Subnet, open_rows: Sequence[Member], routers: Mapping[str, Sign], out: Detection) -> None:
    """a payment router has two rows, ROUTER and CONTROLLED, with the same sign and transactions. A row from before the rule is replaced by one that names them"""
    for cls in (Cls.ROUTER, Cls.CONTROLLED):
        have = {m.coldkey: m for m in open_rows if m.cls is cls and (cls is Cls.ROUTER or m.coldkey in routers)}
        stays = {w for w, sg in routers.items() if w in have and (sg.why == "held" or (have[w].sign, bool(have[w].evidence)) == (sg.name, True))}
        out.closed += [_ended(have[w], s.hi) for w in sorted(have.keys() - stays)]
        out.new += [Member(s.sid, w, cls, max(s.sid.reg_block, sg.block), None, sg.name, sg.evidence, MADE) for w, sg in sorted(routers.items()) if w not in stays and sg.why != "held"]


def _contract_rows(s: Subnet, open_rows: Sequence[Member], contracts: Mapping[str, tuple[Act, Act | None]], out: Detection) -> None:
    """one row for each contract, from the first transfer of a router into it on: the reason is that transfer. A payout contract names its 10th wallet too"""
    for c, (first, ten) in sorted(contracts.items()):
        have = [m for m in open_rows if m.cls is Cls.CONTROLLED and m.coldkey == c]
        sign = PAYOUT if ten else CONTRACT
        if any(m.sign == sign and m.evidence for m in have):
            continue
        out.closed += [_ended(m, s.hi) for m in have]
        out.new.append(Member(s.sid, c, Cls.CONTROLLED, max(s.sid.reg_block, first[0]), None, sign, (first, ten) if ten else (first,), MADE))


def _why_ended(s: Subnet, w: str, lost: set[str]) -> str:
    if isinstance(e := s.second.get(w), Era):
        return f"a second owner: SN{e.netuid}"
    if w in s.barred:
        return "an exchange wallet"
    if s.held[w] not in RULES_NOW:
        return f"its sign ({s.held[w] or 'none'}) is no rule any more, and the chain shows none of the others"
    if s.held[w] in SIGNS:
        return "no payment router of the subnet that is linked pays into it"
    if s.held[w] == "coldkey_swap" or _rests_on(s, w, lost) or s.held[w] in TESTS and _holds_with(s, w, lost):
        return "the link it rested on ended"
    return "the chain shows no such sign"
