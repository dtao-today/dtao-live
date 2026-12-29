"""Holders near 10% of circulating alpha: found from candidates, then PROVEN complete against the chain's own total.

    unseen = TotalAlphaStaked - all stake we know exactly.  A wallet we have not read holds at most `unseen` (+ the part of it we saw on
    single hotkeys). When that is under 8% of circulating for every such wallet, nobody near the line can be missing: the list is complete.

Where the wallets to read come from, in order, only for subnets that are not proven yet:
  1. `candidates` (netuid -> coldkeys, best first; from the event history, db/points.py refresh_estimates), in growing steps;
  2. the owners of hotkeys that hold stake nobody we read explains (rewards leave no stake event): the subnet's registered hotkeys, those our wallets stake to,
     and those of the daily list of all hotkeys (all_hotkeys.py), largest first until the rest is well under the line;
  3. DelegateInfoRuntimeApi.get_delegate for the hotkeys with the most unexplained stake: it names every nominator of one hotkey;
  4. full=True: every wallet of StakingHotkeys (about coldkeys / 1000 + coldkeys / 100 calls).
A subnet that stays unproven gets near = None with the size of the gap."""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from .model import LENT_CASH, LENT_UNKNOWN
from .reads import (
    Lost,
    PinnedReader,
    ReadError,
    State,
    account,
    integer,
    key_account,
    key_netuid,
    plain,
    ss58,
    uint,
)
from .stakes import ByHotkey, Control, Stakes, read_stakes

LINE = 0.10                  # RULES section 3: wallets above 10% of circulating
NEAR_FRAC = 0.8              # read scope, not a rule: a wallet that some list puts at 80% of the line or more is read exactly
OVERCOUNT_TOL = 0.005        # known stake may exceed the chain's total by rounding only; more = the numbers do not belong together
FIRST_STEP = 64              # candidates per subnet in the first round; doubles every round
BIG = 0.001                  # a hotkey with this part of the subnet unexplained is always asked for its owner and its nominators
REST = 0.5                   # smaller ones too, until what is left is under this part of the line
DELEGATE_CALLS = 60          # get_delegate calls per score block at most
Pair = tuple[int, str]


@dataclass
class Book:
    """what is known exactly about one subnet's stake"""
    total: int                                                       # TotalAlphaStaked
    line: float                                                      # 8% of circulating
    held: dict[str, dict[str, int]] = field(default_factory=dict)    # coldkey -> hotkey -> rao
    whole: set[str] = field(default_factory=set)                     # coldkeys whose every hotkey is in `held`
    collateral: dict[str, int] = field(default_factory=dict)

    def amount(self, ck: str) -> int:
        return sum(self.held.get(ck, {}).values()) + self.collateral.get(ck, 0)

    @property
    def unseen(self) -> int:
        return self.total - sum(sum(per.values()) for per in self.held.values())

    def on_hotkeys(self) -> dict[str, int]:
        out: dict[str, int] = defaultdict(int)
        for per in self.held.values():
            for hk, a in per.items():
                out[hk] += a
        return out

    def open_wallets(self) -> list[str]:
        """known in part: with everything unseen on top they could reach the line"""
        slack = max(self.unseen, 0)
        return [ck for ck in {*self.held, *self.collateral} - self.whole if self.amount(ck) + slack >= self.line]

    @property
    def complete(self) -> bool:
        return -OVERCOUNT_TOL * self.total <= self.unseen < self.line and not self.open_wallets()

    def near(self) -> list[str]:
        return sorted(ck for ck in self.whole if self.amount(ck) >= self.line)

    def proof(self) -> dict[str, Any]:
        return dict(complete=self.complete, wallets=len(self.whole), total=self.total, unseen=self.unseen, line=int(self.line))


def book_of(circulating: int, total: int, collateral: Mapping[str, int]) -> Book:
    return Book(total, NEAR_FRAC * LINE * circulating, collateral=dict(collateral))


class Search:
    def __init__(self, r: PinnedReader, books: dict[int, Book], stakes: Stakes, by_hotkey: ByHotkey, missing: dict[str, str], control: Control | None,
                 hotkeys: Mapping[int, Collection[str]] | None = None):
        self.r, self.books, self.stakes, self.by_hotkey, self.missing, self.control = r, books, stakes, by_hotkey, missing, control
        self.hotkeys = hotkeys or {}
        self._alpha: dict[Pair, int] = {}                                 # what a hotkey holds on a subnet at this block
        for ck, per in stakes.items():
            self._enter(ck, per)

    def open(self) -> list[int]:
        return [n for n, b in self.books.items() if not b.complete]

    def _enter(self, ck: str, per: Mapping[int, int] | None) -> None:
        if per is None:
            return
        for n, b in self.books.items():
            b.whole.add(ck)
            b.held[ck] = self.by_hotkey.get((n, ck), {}) if per.get(n) else {}

    def read(self, coldkeys: Iterable[str]) -> int:
        """exact stake of every wallet not read yet; a wallet counts for all subnets at once"""
        new = set(coldkeys) - self.stakes.keys()
        if new:
            got = read_stakes(self.r, new, self.missing, self.control, self.by_hotkey)
            self.stakes.update(got)
            for ck, per in got.items():
                self._enter(ck, per)
        return len(new)

    # ---- 1. candidates
    def by_candidates(self, candidates: Mapping[int, Sequence[str]]) -> None:
        at: dict[int, int] = defaultdict(int)
        step = FIRST_STEP
        self.read(ck for b in self.books.values() for ck in b.collateral)
        while True:
            todo = [n for n in self.open() if at[n] < len(candidates.get(n, ()))]
            if not todo:
                return
            want: set[str] = set()
            for n in todo:
                want.update(candidates[n][at[n]:at[n] + step])
                at[n] += step
            self.read(want)
            step *= 2

    # ---- 2. owners of registered hotkeys, 3. nominators of single hotkeys
    def by_hotkeys(self) -> None:
        todo = self.open()
        if not todo:
            return
        self.read(self._owners(self._largest(self._unexplained(todo, 0.0))))
        asked: set[str] = set()
        while (todo := self.open()) and len(asked) < DELEGATE_CALLS:
            rest = {k: a for k, a in self._unexplained(todo).items() if k[1] not in asked}
            pick = {max(((a, hk) for (m, hk), a in rest.items() if m == n), default=(0, ""))[1] for n in todo} - {""}
            if not pick:
                return
            for hk in sorted(pick)[:DELEGATE_CALLS - len(asked)]:
                asked.add(hk)
                self._name_nominators(hk)
            self.read(ck for n in self.open() if self.books[n].unseen < self.books[n].line for ck in self.books[n].open_wallets())

    def _hotkeys(self, netuids: list[int]) -> set[Pair]:
        """hotkeys registered on the subnets, those the wallets we read stake to and those of the daily list"""
        out = {(n, hk) for n in netuids for per in self.books[n].held.values() for hk in per} | {(n, hk) for n in netuids for hk in self.hotkeys.get(n, ())}
        ids = self.r.storage([key_netuid("SubtensorModule", "SubnetworkN", n) for n in netuids])
        uids = [key_netuid("SubtensorModule", "Keys", n) + u.to_bytes(2, "little").hex() for n in netuids
                for u in range(uint(ids[key_netuid("SubtensorModule", "SubnetworkN", n)] or b"\0\0", 2, "SubnetworkN"))]
        for k, v in self.r.storage(uids).items():
            if v is not None and len(v) == 32:
                out.add((int.from_bytes(bytes.fromhex(k[-8:-4]), "little"), ss58(v)))
        return out

    def _largest(self, rest: Mapping[Pair, int]) -> set[str]:
        """every hotkey with a big gap, and smaller ones, largest first, until the rest of the subnet is well under the line"""
        out, left = set(), {n: b.unseen for n, b in self.books.items()}
        for (n, hk), a in sorted(rest.items(), key=lambda x: (-x[1], x[0])):
            b = self.books[n]
            if a > BIG * b.total or left[n] >= REST * b.line:
                out.add(hk)
                left[n] -= a
        return out

    def _unexplained(self, netuids: list[int], least: float = BIG) -> dict[Pair, int]:
        """(netuid, hotkey) -> stake on it that belongs to nobody we know, where that is more than this part of the subnet"""
        pairs = self._hotkeys(netuids)
        keys = {pair: key_account("TotalHotkeyAlpha", pair[1]) + pair[0].to_bytes(2, "little").hex() for pair in pairs - self._alpha.keys()}
        got = self.r.storage(list(keys.values()), again=True)           # often one single subnet, and a young one can have many hotkeys without alpha
        self._alpha |= {pair: 0 if got[k] is None else uint(got[k], 8, "TotalHotkeyAlpha") for pair, k in keys.items()}
        known = {n: self.books[n].on_hotkeys() for n in netuids}
        out = {}
        for n, hk in pairs:
            left = self._alpha[n, hk] - known[n].get(hk, 0)
            if left > least * self.books[n].total:
                out[n, hk] = left
        return out

    def _owners(self, hotkeys: Iterable[str]) -> set[str]:
        got = self.r.storage([key_account("Owner", hk) for hk in sorted(hotkeys)])
        return {ss58(v) for v in got.values() if v is not None and len(v) == 32 and any(v)}

    def _name_nominators(self, hotkey: str) -> None:
        """every nominator of one hotkey with its stake there, at the pinned block; a failed call leaves the gap open"""
        try:
            d = self.r.api("DelegateInfoRuntimeApi", "get_delegate", [hotkey])
        except ReadError as e:
            self.missing[f"delegate:{hotkey}"] = str(e)
            return
        for who, stakes in (plain(d) or {}).get("nominators", []):
            ck = account(who)
            for n, amount in plain(stakes):
                b = self.books.get(integer(n, "netuid"))
                if b is not None and ck not in b.whole:
                    b.held.setdefault(ck, {})[hotkey] = integer(amount, "stake")

    # ---- 4. everybody
    def by_everyone(self) -> None:
        if self.open():
            self.read(ss58(bytes.fromhex(x[2:])[-32:]) for x in self.r.keys("SubtensorModule", "StakingHotkeys"))


def read_near(r: PinnedReader, state: State, stakes: Stakes, by_hotkey: ByHotkey, collateral: Mapping[Pair, int],
              candidates: Mapping[int, Sequence[str]], control: Control | None, *, full: bool = False,
              only: Collection[int] | None = None, hotkeys: Mapping[int, Collection[str]] | None = None) -> None:
    """Fills state.near / near_proof and adds the exact stakes it reads to `stakes`. only = these subnets; the others stay without an entry. hotkeys: netuid ->
    hotkeys that may hold alpha there; the list says only whom to ask, what they hold is read at this block"""
    asked = [n for n in state.pools if only is None or n in only]
    pools = {n: x for n in asked if (p := state.pools[n]) is not None and (x := p.circulating) is not None}
    pledged: dict[int, dict[str, int]] = defaultdict(dict)
    for (n, ck), a in collateral.items():
        pledged[n][ck] = a
    try:
        k = {n: key_netuid("SubtensorModule", "TotalAlphaStaked", n) for n in pools}
        got = r.storage(list(k.values()), frozenset(k.values()))
        books = {n: book_of(p, int.from_bytes(got[k[n]] or b"", "little"), pledged[n]) for n, p in pools.items()}
        search = Search(r, {n: b for n, b in books.items() if b.total}, stakes, by_hotkey, state.missing, control, hotkeys)
        search.by_candidates(candidates)
        search.by_hotkeys()
        if full:
            search.by_everyone()
    except Lost:
        raise
    except ReadError as e:
        state.near = dict.fromkeys(asked)
        state.missing["near"] = f"holder search failed: {e}"
        return
    for n in asked:
        b = books.get(n)
        state.near_proof[n] = b.proof() if b else {"complete": False}
        if b is None or not b.total:
            unknown = LENT_CASH if state.missing.get(f"lent:{n}") == LENT_CASH else LENT_UNKNOWN
            state.near[n], state.missing[f"near:{n}"] = None, ("no pool" if state.pools[n] is None else unknown) if b is None else "TotalAlphaStaked is empty"
        elif not b.complete:
            state.near[n] = None
            state.missing[f"near:{n}"] = f"holder list not proven complete: {b.unseen / 1e9:.0f} alpha not explained, line {b.line / 1e9:.0f}"
        else:
            state.near[n] = b.near()
