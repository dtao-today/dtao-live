"""What the code takes for granted about the chain, looked at again at the start, at every new chain version and once a day. A difference is a message to the owner and nothing else:
no score or price waits for it, and a look that fails is tried again an hour later.

  events of Lending    db/codec.py stores every event of this pallet and lets it pass, known or not (RAW_OK_PALLETS), because the longs and shorts are read as state. An event of a
                       new kind can mean a new kind of position, which that state read does not know. The names come from the chain's own description of itself, so the message
                       comes with the upgrade, before the first such event. The decoder stays as it is
  UnlockRate           the scores read it at their block; the hints and the constants of dc_rules.py have the value of 25 Dec 2026
  swap fee             positions.py works with 33 / 65535 on every subnet
  names of maps        an empty answer means "nobody has one" for these: under another name they would be empty too, and nobody would notice"""
from __future__ import annotations

import logging
import time
from collections.abc import Callable
from typing import Any

from .follower import event_names
from .reads import Link, PinnedReader, integer, pin, plain, rules

log = logging.getLogger("dtao.chain")
EVERY_S, RETRY_S = 24 * 3600, 3600
FEE = 33                                      # of 65,535, as in positions.FEE
# every event of the pallet in runtimes 600 to 603
LENDING = frozenset("""IsShortingEnabledSet ShortParamsSet LendingParamsSet PositionOpened PositionClosed InterestCharged ShortDefaulted ShortExpired ShortOverdue
    ShortSettledOnDissolution PositionRekeyed IsLongingEnabledSet IsBuyLongingEnabledSet BuyLongOpened BuyLongClosed BuyLongDefaulted BuyLongExpired LongParamsSet ShortFundingSet
    ShortYieldPerRootProportionSet LongYieldPerRootProportionSet ShortLifted ShortLiftReturned CollateralReturnedToOwnerHotkey CollateralReturnRefused LongOpened LongClosed
    LongInterestCharged LongDefaulted LongExpired LongSettledOnDissolution ShortSqueezeBurned ShortRootCollateralLocked ShortRootCollateralDrawn ShortRootCollateralReleased
    MaxPositionsPerHolderSet""".split())


# read whole or by key, and empty is a right answer: miner deposits, longs and the locks behind them
MAPS = ("SubtensorModule.ColdkeyMinerCollateral", "SubtensorModule.MinerCollateral", "Lending.LongPositions", "Lending.BuyLongPositions", "Lending.LongLiftTotal", "Lending.BuyLongLockedCollateral")


def map_names(sub: Any) -> set[str]:
    """pallet.item of every storage of the newest runtime"""
    runtime = sub.init_runtime(block_hash=sub.get_chain_finalised_head())
    return {f"{p.name}.{x.name}" for p in runtime.metadata.pallets for x in p.storage or ()}


def look(link: Link) -> dict[str, str | None]:
    """alert key -> what is different, None = as we know it. Raises ReadError when the chain did not answer"""
    names = link.do("event names", event_names, lambda v: None if v else "no events")
    new = sorted(n.removeprefix("Lending.") for n in names if n.startswith("Lending.") and n.removeprefix("Lending.") not in LENDING)
    have = link.do("map names", map_names, lambda v: None if v else "no maps")
    lost = [n for n in MAPS if n not in have]
    r = PinnedReader(link, pin(link, "finalized"))
    tau = integer(link.do("UnlockRate", lambda s: s.query("SubtensorModule", "UnlockRate", block_hash=r.pin.hash), lambda v: None if plain(v) else "zero"), "UnlockRate")
    usual = integer(link.do("DefaultFeeRateStore", lambda s: s.query("Swap", "DefaultFeeRateStore", block_hash=r.pin.hash)), "DefaultFeeRateStore")
    fees = {integer(k, "netuid"): integer(v, "FeeRate") for k, v in r.map("Swap", "FeeRate")}
    odd = {n: v for n, v in sorted(fees.items()) if v != FEE}
    want = rules().LOCK_TAU
    return {
        "chain:lending": f"The chain has {len(new)} new kind(s) of lending events: {', '.join(new[:8])}" if new else None,
        "chain:maps": f"The chain has no {', '.join(lost)} any more" if lost else None,
        "chain:unlock": f"The chain's UnlockRate is {tau:,} blocks, our texts and constants have {want:,}" if tau != want else None,
        "chain:fee": (f"The swap fee is {usual} of 65,535 for new subnets" if usual != FEE else f"The swap fee of {len(odd)} subnet(s) is another: "
                      + ", ".join(f"SN{n} {v}" for n, v in list(odd.items())[:8])) + f"; we count with {FEE}" if odd or usual != FEE else None}


class ChainWatch:
    def __init__(self, link: Callable[[], Link | None], clock: Callable[[], float] = time.time):
        self.link, self.clock = link, clock
        self.next, self.spec, self.tried = float("-inf"), None, None        # when to look again; the chain version of the last look, and of the last try
        self.note = "not looked at yet"

    def step(self, spec: int | None, alert: Callable[[str, str | None], Any]) -> None:
        """asked in every round. A look costs a handful of calls"""
        now = self.clock()
        if spec is None or (now < self.next and spec == self.tried):
            return
        self.next, self.tried = now + RETRY_S, spec
        try:
            if (link := self.link()) is None:
                return
            found = look(link)
        except Exception as e:  # noqa: BLE001 - never a reason to stop anything
            self.note = f"could not be looked at: {type(e).__name__}"
            log.warning("what we count on: %s: %s", type(e).__name__, e)
            return
        self.spec, self.next = spec, now + EVERY_S
        for key, text in found.items():
            alert(key, text and f"{text}.")
        self.note = "; ".join(t for t in found.values() if t) or f"as we know it, chain version {spec}"
