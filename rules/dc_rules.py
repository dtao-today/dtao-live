import math
from blocks import UNLOCK_RATE  # noqa: E402
LOCK_TAU = UNLOCK_RATE            # 4.1 / 10.10: releasing locks decay as exp(-blocks / UNLOCK_RATE) (934,866 blocks, rules/blocks.py)
MONTH_DAYS = 30                   # 10.4: 180d Owner flow graded per month = figure x 30 / window days used
# 10.4, the grades 0 to 10. Per check its steps [grade, limit], from the lowest to the highest: a value has the highest grade whose limit it reaches (Rug risk: is under), no limit = every value reaches it; none = 0.
# This is the only place a limit is written. A host may use others: src/dtao_live/limits.py puts them in here, and the site shows those it is told
LADDER = {"rug": [[1, 80], [2, 66], [3, 50], [4, 33], [5, 25], [6, 20], [7, 15], [8, 10], [9, 5], [10, 3]],              # Rug risk
          "imp": [[1, -50], [2, -30], [3, -20], [4, -15], [5, -10], [7, -5], [8, -3], [9, -1], [10, 0]],                # Owner flow
          "size": [[4, None], [5, 3], [7, 5], [8, 10], [9, 15], [10, 20]],                                              # Owner alpha lock
          "nc": [[4, None], [5, 25], [7, 50], [8, 75], [9, 90], [10, 95]]}                                              # Owner cut lock
BEST = 10
DUST = 1e-9           # % of price: an Owner flow under it is what is left of a sum of floats that is 0. Its sign is chance, and 0 is a limit
TIERS = {"A": 8, "M": 5, "R": 0}      # the lowest score of Aligned, Mixed and At risk
FLOAT_EPS_ALPHA = 0.011   # 10.14: float-noise tolerance for alpha identities only (at most 0.011 alpha); never decides a class or a grade
WALLET_ROWS_TOL = 0.011       # the rows of a table add up to so much (alpha / tau); amounts are stored at 4 decimals


def not_paid_after_returns(received, returned):
    """10.9: 'A wallet is "not paid" only when it returned to the owner side at least what it received.' No tau floor, no % bar."""
    return returned >= received
OWNER_SIDE_CLASSES = ("owner_key", "controlled", "router")


def receiver_class(payer_class, payer_net_paid=0.0):
    """10.8 (a) payer owner side (owner's key, controlled wallet, linked router) -> the receiver is 'paid' (miner / router payouts are
    excepted by the caller); (b) payer itself paid by the owner side with net of returns above zero -> 'passed_on'; (c) otherwise (incl.
    a pass-on payer: receivers of a pass-on wallet are not followed) -> None (not linked)."""
    if payer_class in OWNER_SIDE_CLASSES:
        return "paid"
    if payer_class == "paid" and payer_net_paid > 0:
        return "passed_on"
    return None


def passon_alloc(owner_receipts, returns, outflows):
    """10.8 (b) + 10.3.2, ONE payer: its payees are capped, never dropped. The cap is the owner alpha the payer received net of what it
    returned; it is used first in, first out: outflows in block order take from the owner alpha that has arrived by their block (net of
    returns made by then). Every outflow at or after the first owner receipt yields one row with its capped amount (0 once the cap is used
    up: listed, counts nothing). An outflow before the first owner receipt cannot carry owner alpha and is not a pass-on.
      owner_receipts: [(block, alpha)]   returns: [(block, alpha)]   outflows: [(block, receiver, alpha[, extrinsic_idx])]
      -> [dict(block, to, amount, counted)]
    10.13 'taken in block order': outflows of one block are taken in their order inside the block (extrinsic
    index); an outflow given without an index keeps its input position (stable sort), never the receiver's address."""
    rec = sorted(owner_receipts); ret = sorted(returns)
    if not rec:
        return []
    first = rec[0][0]; used = 0.0; out = []
    _ord = sorted(((x[0], x[3] if len(x) > 3 else -1, i, x[1], x[2]) for i, x in enumerate(outflows)), key=lambda z: (z[0], z[1], z[2]))
    for blk, _x, _i, to, amt in _ord:
        if blk < first:
            continue
        arrived = sum(a for b, a in rec if b <= blk) - sum(a for b, a in ret if b <= blk)
        cnt = min(max(amt, 0.0), max(arrived - used, 0.0))
        used += cnt
        out.append(dict(block=blk, to=to, amount=amt, counted=cnt))
    return out


class MissingMinerRead(Exception):
    pass


def was_miner(exact_reads, netuid, wallet, block):
    """10.9: 'A payment is exempt as a miner payout only if the receiver was a registered miner on that subnet at the block of the
    payment.' Only an exact read at that block decides; a payment without one stops the run (4.4: never a silent fallback)."""
    k = "%d|%s|%d" % (netuid, wallet, block)
    v = exact_reads.get(k)
    if v is None:
        raise MissingMinerRead("no exact miner read at the payment block for %s" % k)
    return bool(v)


def lock_now(mass, perpetual, blocks_since_update, tau=LOCK_TAU):
    """4.1: a permanent lock in full; a releasing one at what is still locked (exp decay, constant 934,866 blocks)."""
    return mass if perpetual else mass * math.exp(-max(blocks_since_update, 0) / tau)


def lock_s(start_permanent, start_releasing, window_blocks, tau=LOCK_TAU):
    """10.10: s = what is still locked at the score block OF THE LOCK IT HAD AT THE WINDOW START: a permanent lock all of it; a
    releasing lock its start amount after the chain's decay over the window; 0 if it had none."""
    return start_permanent + start_releasing * math.exp(-max(window_blocks, 0) / tau)


def paid_lock_cap(received_net, unlocked_at_score):
    """10.10: cap = alpha received from the owner side, net of returns (pass-on: the capped part), minus the alpha the wallet holds
    unlocked at the score block; never below 0."""
    return max(received_net - unlocked_at_score, 0.0)


def paid_lock_credit(cap, s, newly_locked):
    """10.10: credit = min(s + newly locked, cap) - min(s, cap). Never above the cap, never below 0."""
    cap = max(cap, 0.0); s = max(s, 0.0); n = max(newly_locked, 0.0)
    cr = min(s + n, cap) - min(s, cap)
    assert -1e-9 <= cr <= cap + 1e-9, (cap, s, newly_locked, cr)
    return max(cr, 0.0)


def no_key_address(pk):
    """10.13: 'Only addresses that have no private key by construction: the all-zero address and pallet accounts (the 32 bytes start with
    "modl"). Matched by full key. Nothing else is left out.' pk: the 32-byte public key. -> reason or None."""
    if len(pk) != 32:
        raise ValueError("public key must be 32 bytes")
    if pk == bytes(32):
        return "all-zero address (no private key)"
    if pk[:4] == b"modl":
        return "pallet account (32 bytes start with modl; no private key)"
    return None


def recycled_counted(events_alpha, gross_alpha):
    """10.8 'Recycled': alpha the owner side recycles or burns in the period is not kept, line 'Recycled' off the net; one convention in
    every view: the recycled events, at most the view's gross owner cut (it cannot remove more than the cut it comes off)."""
    if gross_alpha is None:
        return events_alpha
    return min(events_alpha, max(gross_alpha, 0.0))


def monthly_flow(flow_window_pct, window_days_used):
    """10.4: on the 180-day view Owner flow is judged on its average per month = the 180-day figure x 30 / days of the window used."""
    if flow_window_pct is None:
        return None
    if not window_days_used:
        raise ValueError("window days used missing")
    return flow_window_pct * MONTH_DAYS / window_days_used        # unrounded (10.13 L9)


def check_grade(key, v):
    """10.4: the score one check alone allows (size = Owner alpha lock, rug = Rug risk, nc = Owner cut lock, imp = Owner flow)."""
    if v is None:
        return None
    if key == "imp" and abs(v) < DUST:
        v = 0.0
    return max((g for g, x in LADDER[key] if x is None or (v < x if key == "rug" else v >= x)), default=0)


def grade(values):
    """10.4: the score is the weakest check (a null check, 4.4, is shown with its reason and does not grade). Values are UNROUNDED
    (10.13 L9: rounding is for display only). Nothing kept (values['nothing_kept'] True: net owner cut under 1% of new alpha,
    10.14): Owner cut lock is not judged and shows grade 10; the stored share is not graded. For Owner flow on the 180-day view the
    caller passes the monthly figure as 'imp' (10.4)."""
    gs = [BEST if (k == "nc" and values.get("nothing_kept")) else check_grade(k, values.get(k)) for k in ("size", "rug", "nc", "imp")]
    known = [g for g in gs if g is not None]
    if len(known) < len(gs):          # 10.15 T3: a null check -> no score, unless another check is already at grade 0
        return 0 if 0 in known else None
    return min(known)


RELEASING_DUST_TAU = 1.0     # a lock worth <= 1 tau at H does not turn the flag red


def releasing_owner_side(lock_rows, on, price, include_backers=False):
    """Is a part of the owner side's lock releasing (backers and large lockers feed no flag or share), on the view's
    owner-side scope (Off = the owner's keys, kind own_key; On = + controlled wallets, kind owner_controls; lock_rows = rows
    {kind, locked_alpha, releasing_alpha}): scope_alpha = whole lock of the in-scope wallets; counted_alpha = releasing lock of the in-scope
    wallets whose lock is worth > 1 tau at H (price = SubnetTAO / SubnetAlphaIn); share = counted / scope (0.0 without a lock);
    flag = 'red' iff counted > 0, else 'none' (never null). A needed price that is missing -> MissingInput (10.14).
    include_backers=True gives the OTHER reading (backers in scope), for the record only."""
    kinds = {"own_key"} | ({"owner_controls"} if on else set()) | ({"backer"} if include_backers else set())
    rows = [r for r in lock_rows if r["kind"] in kinds]
    scope = sum(r["locked_alpha"] for r in rows)
    rel = [r for r in rows if (r.get("releasing_alpha") or 0.0) > 0]
    if rel and (not price or price <= 0):
        raise MissingInput("releasing_owner_side: price at H missing for a releasing owner-side lock")
    counted = sum(r["releasing_alpha"] for r in rel if r["locked_alpha"] * price > RELEASING_DUST_TAU)
    return dict(flag="red" if counted > 0 else "none", share=round(counted / scope, 4) if scope > 0 else 0.0,
                counted_alpha=round(counted, 4), scope_alpha=round(scope, 4))


def predecessors(swaps, ck, life):
    """On the complete ColdkeySwapped list (10.17): the keys whose position the wallet ck took over by ColdkeySwapped
    inside the subnet's current life (swap block > life = the subnet's registration block), multi-hop, each key once, oldest first.
    swaps: [(block, old, new)]. -> [(block, old)]"""
    into = {}
    for b, o, n in swaps:
        into.setdefault(n, []).append((int(b), o))
    out, stack, seen = [], [ck], set()
    while stack:
        c = stack.pop()
        for b, o in into.get(c, []):
            if b > life and o not in seen:
                seen.add(o); out.append((b, o)); stack.append(o)
    return sorted(out)


NEW_VIEW_REASON = "new"     # why_unrated of a new / immune subnet's view (< 60 days)


def registration_blocks(doc, h):
    """The registration input (registration_blocks_H.json: SubtensorModule.NetworkRegisteredAt at H). It must be
    read at the score block h, else MissingInput (10.14). -> {int netuid: int block}"""
    if not isinstance(doc, dict) or doc.get("block") != h or not isinstance(doc.get("registered"), dict):
        raise MissingInput("registration blocks not read at H %s (got block %s)" % (h, (doc or {}).get("block") if isinstance(doc, dict) else None))
    return {int(k): int(v) for k, v in doc["registered"].items()}


def registered_at(reg, netuid):
    """the subnet's current registration block; a netuid missing from the named input -> MissingInput"""
    if int(netuid) not in reg:
        raise MissingInput("no registration block for SN%s in the registration input" % netuid)
    return reg[int(netuid)]


def after_registration(block, netuid, reg):
    """10.17 'A fresh start ... the subnet slot was registered anew': a netuid registered anew is a new subnet even with
    the same owner key; its history is not joined beyond the registration block. Only events AFTER the current registration count."""
    return int(block) > registered_at(reg, netuid)


def returns_start(owner_receipt_blocks, netuid, reg):
    """Returns start at the wallet's first owner-side receipt on the subnet, one measurement per wallet per subnet
    (10.13 / 10.14; 10.13 'Returns come off the amount from the start'; 10.14 'The amount paid is used up over the
    wallet's life'): THE start of a directly paid wallet's returns measurement = the first block at which it received owner-side alpha on
    the subnet (any owner-side transfer to it: payments, and also miner / router payouts, which are owner-side alpha it received), after
    the subnet's current registration. No receipt after the registration -> MissingInput (never a default start). -> block"""
    bs = [int(b) for b in owner_receipt_blocks if after_registration(b, netuid, reg)]
    if not bs:
        raise MissingInput("no owner-side receipt after the registration of SN%s: the returns start cannot be set" % netuid)
    return min(bs)


def returns_key_windows(swaps, wallet, start):
    """10.18 T-b carries the OLD key's history into the new key, not the other way round. Each
    key of the swap chain (swap_final_key from `start`) counts only for its own tenure: the old key up to its swap block, the new key from
    that swap block on (before the swap it was a different wallet). Both ends inclusive (the swap block's rows belong to the key that
    signed them). A key the wallet came back to, or that was used again and swapped into the wallet once more, counts from its first tenure to the end of its
    last: whoever signs with it is the same. -> {key: (lo, hi)}, hi None = up to the score block; the final key stands last"""
    final, chain = swap_final_key(swaps, wallet, start)
    out, k, lo = {}, wallet, int(start)
    for nk, b in chain:
        out[k] = (out.get(k, (lo,))[0], int(b)); k, lo = nk, int(b)
    out[k] = (out.pop(k, (lo,))[0], None)
    for b, o, n in swaps:
        if o != final and o in out and n in out and int(b) > out[o][1]:
            out[o] = (out[o][0], int(b))
    return out


def _long_label():
    import blocks as _BK          # the one source of the label
    return _BK.LONG_COLLATERAL_LABEL


def collateral_holding(alpha, collateral, lock, eps=FLOAT_EPS_ALPHA):
    """10.21: a holder's alpha on a subnet = stake (exact read at H, `alpha`) + its collateral in longs / buy-longs. The
    collateral is UNLOCKED: the chain takes it only from available stake (stake - lock), so the lock bears on the stake alone.
    over = the collateral exceeds the holder's available stake (holding - lock) by more than eps, i.e. lock > stake + eps: unlocked stake
    cannot explain it. collateral 0 -> the plain arithmetic
    (locked = min(lock, a), unlocked = max(0, a - locked)). -> {alpha, locked, unlocked, pledged, over}"""
    if not collateral:
        lk = min(lock, alpha)
        return dict(alpha=alpha, locked=lk, unlocked=max(0.0, alpha - lk), pledged=0.0, over=False)
    tot = alpha + collateral
    lk = min(lock, max(alpha, 0.0))
    return dict(alpha=tot, locked=lk, unlocked=max(0.0, tot - lk), pledged=collateral, over=collateral > (tot - lock) + eps)


def holding_at(coll, nu, ck, stake, lock):
    """The one place that gives a holding (10.21): (netuid, coldkey) with its exact stake at H and
    its effective lock at H -> collateral_holding(stake, coll[(nu, ck)] or 0, lock) = {alpha (held incl. collateral), locked, unlocked
    (incl. collateral), pledged, over}. Without collateral: the plain arithmetic."""
    return collateral_holding(stake, coll.get((int(nu), ck), 0.0) if coll else 0.0, lock)


def pledged_row_fields(collateral, label=None):
    """10.21: a holder row with collateral carries it and the label 'pledged in a long'; a row without collateral is unchanged."""
    return dict(pledged_in_long_alpha=round(collateral, 4), pledged_label=label or _long_label()) if collateral else {}


ROW_AMOUNTS = ("locked_alpha", "unlocked_alpha", "traded_tau", "counted_new_locks_alpha")


def row_adds(row):
    """Section 5 / 10.12: what a paid row adds to the checks = any amount on it that counts: its lock on the owner hotkey (Owner alpha
    lock, backing), its unlocked alpha when it is a large holder (Rug risk), its counted sales (Owner flow, after the cap) and its
    credited new locks (Owner cut lock, 10.10). True when any is non-zero."""
    return any(row.get(k) for k in ROW_AMOUNTS)


# ================================================================ Owner flow
def owner_side_flow(buy_tau, sell_tau):
    """Section 2 / 4.3: the owner's keys and controlled wallets: ALL trades count in Owner flow (buys +, sells -)."""
    return float(buy_tau) - float(sell_tau)


def paid_sales_counted(receipts, returned, sales, window_start):
    """10.3.1 / 10.3.2 / 10.6 / 10.13 L2 + L3: a paid (or pass-on) wallet's SALES count in Owner flow up to the alpha it received from the
    owner side, net of returns, counted in ALPHA.
      receipts : [(block, alpha)] owner alpha received (pass-on: the capped part)
      returned : alpha it sent back to the owner side; taken off from the start (off the first receipts) (10.13 'Returns come off the
                 amount from the start')
      sales    : [(block, tau, alpha)] its pool SALES only. Buys never enter (L3: 'only sales'); transfers out never enter (L2: the
                 pass-on cap is separate - 'two caps')
      window_start : last block before the window; a sale counts when block > window_start
    10.14 'The amount paid is used up over the wallet's life': sales in block order take the owner alpha that has arrived by their
    block (receipts before sales at the same block); sales at or before the window start use it up without counting; what is left caps
    the sales counted in the window. A sale's counted tau = its tau x counted alpha / its alpha.
    -> dict(cap, counted_alpha, counted_tau, window_sales_alpha, window_sales_tau, used_before_window)"""
    left = max(float(returned or 0.0), 0.0); rec = []
    for b, a in sorted((int(b), float(a)) for b, a in receipts):
        t = min(max(a, 0.0), left); left -= t; rec.append((b, max(a, 0.0) - t))
    cap = sum(a for _, a in rec)
    ev = [(b, 0, a, 0.0) for b, a in rec] + [(int(b), 1, float(a), float(t)) for b, t, a in sales]
    bucket = cnt_a = cnt_t = win_a = win_t = before = 0.0
    for b, kind, a, t in sorted(ev, key=lambda z: (z[0], z[1])):
        if kind == 0:
            bucket += a
            continue
        if a <= 0:
            continue
        c = min(a, bucket); bucket -= c
        if b > window_start:
            win_a += a; win_t += t; cnt_a += c; cnt_t += t * c / a
        else:
            before += c
    assert -1e-9 <= cnt_a <= cap + 1e-9 and cnt_a <= win_a + 1e-9, (cap, cnt_a, win_a)
    return dict(cap=cap, counted_alpha=cnt_a, counted_tau=cnt_t, window_sales_alpha=win_a, window_sales_tau=win_t, used_before_window=before)


NOTHING_KEPT_FRAC = 0.01          # 10.14 / 10.15 T5 : net owner cut under 1% of new alpha -> nothing kept
DAYS_TO_LOCK = 30                 # 10.14 (8.1): kept alpha that is younger and not locked is not due yet; the period reaches as far back behind the window
NOTHING_DUE_REASON = "nothing due yet (what the owner side kept is under 30 days old and not locked, RULES 10.14): Owner cut lock not judged"
NOTHING_KEPT_REASON = "nothing kept (net owner cut under 1% of new alpha, RULES 10.14): Owner cut lock not judged"


def nothing_kept(net_take_frac):
    """10.14: the view keeps nothing when its net owner cut (fraction of new alpha) is under 1%. A missing net cut is a missing input
    (10.14 'Exact inputs or stop'): ValueError."""
    if net_take_frac is None:
        raise ValueError("net owner cut (take.total) missing: nothing-kept cannot be decided")
    return float(net_take_frac) < NOTHING_KEPT_FRAC


def apply_nothing_kept(values, net_take_frac):
    """10.14 in every file that grades: sets values['nothing_kept']; when True the Owner cut lock is not judged (grade 5 via grade()) and
    the stored share is NOT kept as if graded: values['nc'] becomes None with values['nc_null_reason'] (the former number is moved to
    values['nc_not_graded'] for the audit only). Returns the flag."""
    f = nothing_kept(net_take_frac)
    values["nothing_kept"] = f
    if f:
        if values.get("nc") is not None:
            values["nc_not_graded"] = values["nc"]
        values["nc"] = None; values["nc_null_reason"] = NOTHING_KEPT_REASON
    elif values.get("nc_null_reason") == NOTHING_KEPT_REASON:
        values.pop("nc_null_reason", None); values.pop("nc_not_graded", None)
    return f


# ================================================================ links and owner changes
class MissingInput(Exception):
    """10.14 'Exact inputs or stop' / 4.4: a value the rule needs is not in the input. The caller stops the run and names it."""


def owner_side_sets(owner_keys, previous_keys, controlled):
    """10.15 'Owner's keys': ONE owner-side set per subnet = the keys of TODAY's owner party (today's key and its earlier
    keys through same-owner key changes: package field `owner_keys`) plus the wallets they control. Previous owners are in no set: a
    previous-party key (package field `previous_owner_keys`) found in the controlled list stops (ValueError), never silently dropped.
      owner_keys, previous_keys: {netuid: [key]} (netuid str or int);  controlled: iterable of "netuid|wallet" (the final K + C list)
      -> {int netuid: set(wallets)}"""
    out = {}
    for nu, ks in owner_keys.items():
        out.setdefault(int(nu), set()).update(ks)
    prev = {(int(nu), k) for nu, ks in previous_keys.items() for k in ks}
    bad = []
    for x in controlled:
        nu, w = int(x.split("|")[0]), x.split("|")[1]
        if (nu, w) in prev and w not in out.get(nu, ()):
            bad.append(x); continue
        out.setdefault(nu, set()).add(w)
    if bad:
        raise ValueError("previous owners are in no set (10.15): %d previous-party key(s) in the controlled list, e.g. %s" % (len(bad), bad[:3]))
    return out


FWD_HOW = "owner-run (forwards to an owner-paid collector)"


def package_link_class(how, payer_class, payer_net_paid=0.0):
    """The class of a link.
      how: the link's `how` list; payer_class: the payer's class ('owner_key' / 'controlled' / 'router' / 'paid').
      forwarding collector (sections 3 (d) / 9; its share is OPEN, 10.13 / 10.15 T10) -> 'own' (controlled by its sign)
      pass-on link ('hop')   -> receiver_class: 'passed_on' when the paying wallet is paid with net above zero, else None (not linked)
      direct link            -> receiver_class: 'paid' when the payer is owner side, else None
    -> 'own' / 'paid' / 'passed_on' / None"""
    how = [how] if isinstance(how, str) else list(how or [])
    if FWD_HOW in how:
        return "own"
    if "hop" in how:
        return receiver_class("paid" if payer_class == "paid" else None, payer_net_paid)
    return receiver_class(payer_class if payer_class in OWNER_SIDE_CLASSES else None)


REPEAT_MIN_TRANSFERS = 2     # RULES 10.17: the owner side sent the wallet alpha at least twice ...
REPEAT_MIN_DAYS = 30.0       # ... first and last 30 days or more apart: RULES 10.17 'Repeated-owner-alpha sign, numbers'
BLOCKS_PER_DAY = 7200


def key_change_class(mechanism, events_read, swap_seen):
    """RULES 10.17 (replaces the two ties of 10.16): the history carries on IFF the chain shows a coldkey swap from the old key to the
    new key; then both keys are the owner's keys and every wallet linked through the old key stays linked ('same owner' = carries).
    No other tie (the funding tie is dropped). No swap (a new registration / takeover, or any change without a swap event): a fresh
    start; the earlier owner, its keys and wallets are in no set ('takeover' when the mechanism says so, else 'sale': labels only).
    A change whose events could not be read stops (MissingInput), never classed by default.
      mechanism: the inventory's mechanism text (label); events_read: the change's events were read; swap_seen: falsy / True / block
    -> (cls, why)"""
    if not events_read:
        raise MissingInput("owner change whose events were not read (10.17)")
    if swap_seen:
        return "same owner", "the history carries on: a coldkey swap old -> new on chain (ColdkeySwapped%s; 10.17)" % (
            "" if swap_seen is True else " at block %s" % format(swap_seen, ","))
    if str(mechanism or "").startswith("takeover"):
        return "takeover", "fresh start: no coldkey swap on chain; lock-conviction takeover (10.17)"
    return "sale", "fresh start: no coldkey swap from the old key to the new key on chain (10.17)"
SWAP_GRID_TOL = 300             # recorded change blocks sit on a coarse grid: a swap up to 300 blocks after the recorded block still matches


def swap_match(swaps, old, new, block, after, tol=SWAP_GRID_TOL):
    """10.17 (recorded change blocks are a coarse grid, up to ~40,600 blocks AFTER the swap): the change matches a
    ColdkeySwapped with the same (old, new) pair whose block lies AFTER `after` (the previous owner change of that subnet; None = no
    earlier change) and at or before the recorded change block + tol. Several -> the latest. swaps = [(block, old, new)] -> block or None"""
    lo = -1 if after is None else after
    hits = [b for b, o, n in swaps if o == old and n == new and lo < b <= block + tol]
    if hits:
        return max(hits)
    # old -> X -> ... -> new inside ONE recorded grid step (10.17; 10.18 T-b: every swap carries). The chain of
    # EXACT ColdkeySwapped events is followed from old with swap_final_key over the swaps inside (after, block + tol] only; the window
    # locates the events, the class comes from them. -> the block of the swap INTO new, or None
    _, chain = swap_final_key([(b, o, n) for b, o, n in swaps if lo < b <= block + tol], old, lo + 1)
    into = [b for k, b in chain if k == new]
    return into[0] if into else None


import collections  # noqa: E402


def swap_final_key(swaps, wallet, first_block):
    """10.18 T-b: a coldkey swap of a linked wallet carries its link to the new key. Follows the complete ColdkeySwapped list
    swaps = [(block, old, new)] from `wallet`, taking at each key its earliest swap after the previous step (from first_block, the
    wallet's first link evidence); within one block in the order of the list. A key can come again: a wallet swapped away and back stands
    under its first key. -> (final key, [(new key, swap block)])"""
    by_old = collections.defaultdict(list)
    for i, (b, o, n) in enumerate(swaps):
        if o != n:
            by_old[o].append((int(b), i, n))
    ck, at, chain = wallet, (int(first_block), -1), []
    while True:
        nx = min((x for x in by_old.get(ck, ()) if x[:2] > at), default=None)
        if nx is None:
            return ck, chain
        at, ck = nx[:2], nx[2]
        chain.append((ck, at[0]))


PARTS_ROUND_EPS_FRAC = 0.0001   # RULES 10.17: storage rounding of owner cut parts kept at 4 decimals (fraction of new alpha)


def in_window(block, start, end):
    """10.4: an event is inside a window when start < block <= end (the half-open range (START, H])."""
    return int(start) < int(block) <= int(end)


def repeat_qualifies(blocks):
    """RULES 10.17 numbers: >= REPEAT_MIN_TRANSFERS distinct transfer blocks, first and last >= REPEAT_MIN_DAYS apart"""
    bl = sorted(set(blocks))
    return len(bl) >= REPEAT_MIN_TRANSFERS and (bl[-1] - bl[0]) / BLOCKS_PER_DAY >= REPEAT_MIN_DAYS
