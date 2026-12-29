"""Bundle at any block from the three inputs of a score: the exact chain reads (reads.to_json), the member rows (detect) and the moves (events).

Pure, except `main` at the end (the snapshot command). The snapshot, the H0 test and the live source build their bundles here.

    cd platform && ../.venv/bin/python -m dtao_live.bundles pairs --members M.json --stores S1 S2 --out pairs.json     (input of reads.py)
    cd platform && ../.venv/bin/python -m dtao_live.bundles score --reads R.json --members M.json --stores S1 S2 --out results.json
    cd platform && ../.venv/bin/python -m dtao_live.bundles gamma --reads R.json --stores S1 S2 --out gamma_blocks.json     (evidence.json)

A coldkey swap of a linked wallet carries its link to the new key (RULES 10.18 T-b): one row per wallet under its final key, with the receipts
and sales of every key it had. What a key sent out counts only for its own tenure (dc_rules.returns_key_windows)."""
from __future__ import annotations

import dataclasses
import json
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from .redact import clean
from .contracts import final_keys
from .events import GAMMA_KEY
from .former_owner import HOLDS, cut_moves
from .model import BLOCKS_PER_DAY, Bundle, CheckValue, Cls, DayPart, Kind, LockPoint, Member, Move, PoolPath, PoolPoint, Result, SubnetId, View, WalletPoint
from .score import GAMMA_LEGS, LINKED, RULES, TAO_ONLY, gamma_leg, null_results, score

MovesFn = Callable[[SubnetId, Iterable[str] | None, int, int], Sequence[Move]]          # model.Source.moves
Swaps = Sequence[tuple[int, str, str]]                                                  # (block, old, new), every ColdkeySwapped up to the block
Windows = dict[str, tuple[int, int | None]]
WINDOWS = (30, 180)
CARRIED = "coldkey_swap"
SCORER_ERROR = "scorer error:"
PLEDGE_FROM = 9_773_892          # runtime 601: from here a buy-long can hold locked alpha (Lending.BuyLongLockedCollateral)
SIDE = frozenset({Cls.OWNER_KEY, Cls.CONTROLLED, Cls.ROUTER})


# ---------------------------------------------------------------- coldkey swaps of linked wallets
def _roots(m: Member, swaps: Swaps, first: int) -> list[str]:
    """the keys the link began on: the row's own key, and for a row a swap carried over the old keys that lead to it. `first` = the
    wallet's earliest payment over all its rows"""
    if m.sign != CARRIED:
        return [m.coldkey]
    old = [k for _, k in RULES.predecessors(swaps, m.coldkey, m.sid.reg_block)]
    return [k for k in old if m.coldkey in {n for n, _ in RULES.swap_final_key(swaps, k, first)[1]}] or [m.coldkey]


def _join(a: tuple[int, int | None] | None, b: tuple[int, int | None]) -> tuple[int, int | None]:
    if a is None:
        return b
    return min(a[0], b[0]), None if a[1] is None or b[1] is None else max(a[1], b[1])


def carry_swaps(members: Sequence[Member], swaps: Swaps) -> tuple[list[Member], dict[str, Windows]]:
    """(rows with every linked wallet under its final key, final key -> {each of its keys: tenure}). Swaps are followed from the earliest
    payment of the WALLET, whichever row names it. A chain that ends in an owner-side wallet is not followed: that wallet counts in full by
    itself."""
    side = {m.coldkey for m in members if m.cls in SIDE}
    linked = [m for m in members if m.cls in LINKED and m.evidence and m.sign != TAO_ONLY]
    first: dict[str, int] = {}
    for m in linked:
        first[m.coldkey] = min([first.get(m.coldkey, m.evidence[0][0]), *(b for b, _ in m.evidence)])
    chains: dict[str, dict[str, Windows]] = defaultdict(dict)                # final key -> first key of a chain -> its windows
    final: dict[str, str] = {}
    for m in linked:
        for root in _roots(m, swaps, first[m.coldkey]):
            windows = RULES.returns_key_windows(swaps, root, min(first[m.coldkey], first.get(root, first[m.coldkey])))
            if windows.keys() & side:
                root, windows = m.coldkey, {m.coldkey: (first[m.coldkey], None)}
            final[m.coldkey] = list(windows)[-1]
            chains[final[m.coldkey]][root] = windows
    keys: dict[str, Windows] = {}
    for f, by_root in chains.items():
        later = {k for root, windows in by_root.items() for k in windows if k != root}
        keys[f] = {}
        for root, windows in by_root.items():
            for k, (lo, hi) in windows.items():
                # the first key of all has no start: score.py finds its first receipt itself (a miner payout can come before the payment)
                keys[f][k] = _join(keys[f].get(k), (0 if k == root and k not in later else lo, hi))
    return [dataclasses.replace(m, coldkey=final[m.coldkey]) if m in linked and final[m.coldkey] != m.coldkey else m for m in members], keys


def joined_keys(rows: Iterable[Member], keys: Mapping[str, Windows], swaps: Swaps) -> dict[str, Windows]:
    """the same with the wallets that swapped their key into one of the owner side: they are one wallet since, and all its trades are the owner side's own (RULES 10.17, 10.18 T-a)"""
    out, side, names, into = dict(keys), {m.coldkey for m in rows if m.cls in SIDE}, {m.coldkey for m in rows}, dict[str, str]()
    for _block, old, new in sorted(swaps, reverse=True):
        if (new in side or new in into) and old not in names:
            into[old] = into.get(new, new)
    for old, ck in into.items():
        out[ck] = {**out.get(ck, {ck: (0, None)}), old: (0, None)}
    return out


def rekey(moves: Iterable[Move], keys: Mapping[str, Windows]) -> dict[str, list[Move]]:
    """moves per wallet, those of a swapped wallet's keys under its final key. Its receipts and sales count on every key (the engine's
    paid_count); its transfers out only inside the tenure of the key that sent them."""
    final = {k: f for f, windows in keys.items() for k in windows}
    out: dict[str, list[Move]] = defaultdict(list)
    for m in moves:
        ck, peer = final.get(m.coldkey, m.coldkey), final.get(m.peer, m.peer) if m.peer else m.peer
        if len(keys.get(ck, ())) > 1 and m.kind is Kind.XFER_OUT:
            lo, hi = keys[ck][m.coldkey]
            if m.block < lo or (hi is not None and m.block > hi):
                continue
        out[ck].append(m if (ck, peer) == (m.coldkey, m.peer) else dataclasses.replace(m, coldkey=ck, peer=peer))
    return out


def former_owner_starts(members: Iterable[Member]) -> dict[str, int]:
    """{former owner that still holds today's owner hotkey: the owner change it counts from}. `members` = the rows valid at the block, also
    those closed later. A wallet that is an owner key by another row too counts for its whole life (RULES 10.18 T-a)."""
    keys = [m for m in members if m.cls is Cls.OWNER_KEY]
    whole = {m.coldkey for m in keys if m.sign != HOLDS}
    out: dict[str, int] = {}
    for m in keys:
        if m.coldkey not in whole:
            out[m.coldkey] = max(out.get(m.coldkey, 0), m.from_block)
    return out


def moves_of(sid: SubnetId, block: int, members: Sequence[Member], keys: Mapping[str, Windows], moves: MovesFn) -> dict[str, list[Move]]:
    """the whole life of every member on the subnet; [] = read, no move. What a former owner did before the owner change is left out, and to
    the others it is somebody else until then: no payment, no return (RULES 10.17, former_owner.py). score.py and the paid ledger of cut.py
    read nothing but these moves."""
    moves = cut_moves(moves, former_owner_starts(members))
    names = {m.coldkey for m in members} | {GAMMA_KEY}
    got = rekey(moves(sid, names | {k for w in keys.values() for k in w}, sid.reg_block, block), keys)
    return {ck: sorted(got.get(ck, []), key=lambda m: (m.block, m.event_idx)) for ck in names}


# ---------------------------------------------------------------- the reads file
def _sid(d: Mapping[str, Any]) -> SubnetId:
    return SubnetId(int(d["netuid"]), int(d["reg_block"]))


def _pool(d: Mapping[str, Any] | None) -> PoolPoint | None:
    if d is None:
        return None
    if lacks := {f.name for f in dataclasses.fields(PoolPoint)} - d.keys() - {"lent_alpha", "repay_alpha"}:            # no longs were read before 0.2.9: none counted
        raise ValueError(f"the reads file has no {', '.join(sorted(lacks))}: it is older than the format, read the block again")
    return PoolPoint(**{**d, "sid": _sid(d["sid"])})


def _wallet(d: Mapping[str, Any]) -> WalletPoint:
    return WalletPoint(_sid(d["sid"]), d["block"], d["coldkey"], d["alpha"], tuple(LockPoint(**x) for x in d["locks"]), d["collateral"], d.get("borrowed_tao", 0), d.get("lent_alpha", 0),
                       d.get("miner_deposit", 0))                     # a file from before 0.2.9 has none: as it was scored then


def member(d: Mapping[str, Any]) -> Member:
    return Member(_sid(d["sid"]), d["coldkey"], Cls(d["cls"]), d["from_block"], d.get("to_block"), d.get("sign", ""),
                  tuple((int(b), int(i)) for b, i in d.get("evidence", ())), d.get("source", ""))


def members_by_subnet(doc: Mapping[str, Any]) -> dict[int, list[Member]]:
    """members.json {"members": [row, ...], ...}; {netuid: [row]} is read too"""
    rows = doc.get("members", doc)
    out: dict[int, list[Member]] = defaultdict(list)
    for r in rows if isinstance(rows, list) else [r for per in rows.values() for r in per]:
        out[int(r["sid"]["netuid"])].append(member(r))
    return dict(out)


class Reads:
    """one reads.to_json document"""

    def __init__(self, doc: Mapping[str, Any]) -> None:
        self.doc, self.block, self.block_hash = doc, int(doc["block"]), str(doc["block_hash"])
        self.missing: Mapping[str, str] = doc["missing"]
        self.sids = {int(n): _sid(s["sid"]) for n, s in doc["subnets"].items()}
        for pools in (doc["pools"], *doc["pool_starts"].values()):          # a file of an older format is refused as a whole
            for p in pools.values():
                _pool(p)
        locks = [x for w in doc["wallets"].values() if w for x in w["locks"]] + [x for per in doc["locks_on_owner"].values() for x in per or ()]
        if self.block >= PLEDGE_FROM and any("pledged" not in x for x in locks):
            raise ValueError("the reads file has no pledged locks (runtime 601): it is older than the format, read the block again")
        self._wallets: dict[int, dict[str, WalletPoint]] = defaultdict(dict)
        for key, w in doc["wallets"].items():
            if w is not None:
                self._wallets[int(key.split("|")[0])][w["coldkey"]] = _wallet(w)

    def _missing(self, netuid: int) -> dict[str, str]:
        """the reasons of this subnet, under the names score.py asks for"""
        out: dict[str, str] = {}
        for key, why in self.missing.items():
            kind, _, rest = key.partition(":")
            nu, _, ck = rest.partition(":")
            if nu == str(netuid):
                name = {"pool_start_30": "pool_start:30", "pool_start_180": "pool_start:180", "near": "holders", "wallet": f"wallet:{ck}"}
                out[name.get(kind, kind)] = why
        if self.doc["locks_on_owner"].get(str(netuid)) is None:
            out["locks_on_owner"] = self.missing.get("locks", "locks on the owner hotkey not read")
        near = self.doc["near"].get(str(netuid))
        if near is None:
            out.setdefault("holders", "the list of wallets near 10% is not proven complete")
        elif lost := [ck for ck in near if ck not in self._wallets.get(netuid, {})]:
            out["holders"] = f"holding of {', '.join(lost[:3])} not read ({len(lost)} of {len(near)} wallets near 10%)"
        return out

    def _owner(self, sid: SubnetId, rows: Iterable[Member]) -> str | None:
        """why the member rows do not fit the owner read at the block (RULES 10.15: the owner coldkey and the owner of the owner hotkey)"""
        info, keys = self.doc["subnets"][str(sid.netuid)], {m.coldkey for m in rows if m.cls is Cls.OWNER_KEY}
        for name, ck in (("owner", info.get("owner_coldkey")), ("owner of the owner hotkey", info.get("hotkey_coldkey"))):
            if ck is None:
                return f"the {name} was not read at the block"
            if ck not in keys:
                return f"the {name} at the block, {ck}, is not an owner key in the member rows"
        return None

    def bundle(self, sid: SubnetId, members: Sequence[Member], swaps: Swaps, moves: MovesFn, day_parts: Sequence[DayPart] = (),
               path: PoolPath | None = None) -> Bundle:
        """`members` = every row of the subnet number; rows of an earlier registration, not yet valid or closed are left out"""
        nu, info = str(sid.netuid), self.doc["subnets"][str(sid.netuid)]
        if self.sids[sid.netuid] != sid:
            raise ValueError(f"the reads have {self.sids[sid.netuid]}, not {sid}")
        live = [m for m in members if m.sid == sid and m.from_block <= self.block and (m.to_block is None or m.to_block > self.block)]
        rows, keys = carry_swaps(live, [s for s in swaps if s[0] <= self.block])
        starts = {d: self.doc["starts"][str(d)].get(nu) for d in WINDOWS}
        missing = self._missing(sid.netuid)
        if why := self._owner(sid, rows):
            missing["owner"] = why
        if not day_parts:
            missing["day_parts"] = "day parts not given"
        done = [s for s in swaps if s[0] <= self.block]
        got = moves_of(sid, self.block, rows, joined_keys(rows, keys, done), moves)
        return Bundle(
            sid=sid, block=self.block, block_hash=self.block_hash,
            window_start={d: sid.reg_block if b is None else b for d, b in starts.items()},          # never started: since the registration
            owner_coldkey=info["owner_coldkey"], owner_hotkey=info["owner_hotkey"], pool=_pool(self.doc["pools"].get(nu)),
            pool_start={d: _pool(self.doc["pool_starts"][str(d)].get(nu)) for d in WINDOWS}, members=rows,
            wallets=dict(self._wallets.get(sid.netuid, {})), locks_on_owner=[LockPoint(**x) for x in self.doc["locks_on_owner"].get(nu) or ()],
            moves=got, last_key=final_keys(done), swaps=done, day_parts=list(day_parts), missing=missing, path=path,
            opened=None if info.get("activation") is None else info["activation"] - 1)


def pairs_needed(members: Mapping[int, Sequence[Member]], swaps: Swaps) -> list[tuple[int, str]]:
    """every (netuid, coldkey) whose exact holding a score at the block may need: all members under their final keys and the old keys"""
    out: set[tuple[int, str]] = set()
    for nu, ms in members.items():
        rows, keys = carry_swaps([m for m in ms if m.to_block is None], swaps)
        out |= {(nu, m.coldkey) for m in rows} | {(nu, k) for w in keys.values() for k in w}
    return sorted(out)


# ---------------------------------------------------------------- the snapshot command
def score_all(reads: Reads, members: Mapping[int, Sequence[Member]], swaps: Swaps, moves: MovesFn,
              cut: Mapping[int, Mapping[View, CheckValue]] | None = None,
              core: Mapping[int, Mapping[View, CheckValue]] | None = None, path: Callable[[SubnetId], PoolPath] | None = None) -> dict[int, dict[View, Result]]:
    """every subnet of the reads; the root (0) is not one. A subnet whose scoring fails has nulls with the reason, the others go on."""
    out = {}
    for nu, sid in sorted(reads.sids.items()):
        if nu:
            try:
                out[nu] = score(reads.bundle(sid, members.get(nu, []), swaps, moves, path=path(sid) if path else None), (cut or {}).get(nu), (core or {}).get(nu))
            except Exception as e:  # noqa: BLE001
                out[nu] = null_results(sid, reads.block, f"{SCORER_ERROR} {type(e).__name__}: {clean(str(e))[:200]}")
    return out


def check_value(d: Mapping[str, Any]) -> CheckValue:
    return CheckValue(**d)


def _load(path: str) -> Any:
    return json.loads(Path(path).read_text())


def _save(path: str, doc: Any) -> None:
    tmp = Path(path + ".tmp")
    tmp.write_text(json.dumps(doc, separators=(",", ":")))
    tmp.replace(path)


def gamma_blocks(sids: Iterable[SubnetId], block: int, moves: MovesFn, days: int = 180) -> dict[str, dict[str, list[int]]]:
    """netuid -> leg -> blocks of the gamma events of the last `days` days (evidence.json of the pages): the events behind Owner flow's gamma
    legs. A block with several events of one leg is listed once, as on the site."""
    out = {}
    for sid in sids:
        legs: dict[str, set[int]] = {k: set() for k in GAMMA_LEGS}
        for m in moves(sid, [GAMMA_KEY], block - days * BLOCKS_PER_DAY, block):
            legs[gamma_leg(m)].add(m.block)
        out[str(sid.netuid)] = {k: sorted(v) for k, v in legs.items()}
    return out

