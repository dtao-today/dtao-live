"""Why a subnet has no new score, in words for the owner's message. The code's own reasons name wallets, blocks and errors; REASONS turns every kind of them into one plain
sentence part. tests/test_alerts.py goes through the reasons in the code: a new one without words fails there."""
from __future__ import annotations

import re
from collections.abc import Collection, Iterable

from .model import View

NAMES = {"lock": "Owner alpha lock", "rug": "Rug risk", "cut": "Owner cut lock", "flow": "Owner flow"}
UNKNOWN = "a value could not be read or worked out"
# the first part that is found in the reason decides; what waits for the hour first, then single wallets, then whole reads
REASONS: tuple[tuple[str, str], ...] = (
    ("trail of the owner's alpha", "what became of the owner's alpha is not known yet: an old value of the chain is still being read"),
    ("not settled", "it is still being checked whether a wallet belongs to the owner"),
    ("made while a hold was open", "the scores are paused"),
    ("former owner", "the owner of the subnet changed"),
    ("older than 36 hours", "the last value is older than 36 hours"),
    ("owner key was added", "the owner has a new wallet, it counts from the next hourly update on"),
    ("wallet list changed", "the old days of a newly linked wallet are still being read"),
    ("trade or lock changed", "a new trade or lock could not be worked out yet, the next hourly update does it"),
    ("paid wallets not measured", "a payment of the owner could not be followed yet, the next hourly update does it"),
    ("no payment act", "a payment of the owner could not be followed"),
    ("not worked out yet", "it is worked out for the first time"),
    ("lent alpha", "alpha that was lent could not be read"), ("open longs", "the open longs could not be read"), ("cash long", "somebody has a kind of long open that the service does not count yet"),
    ("holder", "it is not sure that every large holder is known"), ("near 10%", "it is not sure that every large holder is known"), ("TotalAlphaStaked", "it is not sure that every large holder is known"),
    ("day parts", "some old days are missing"), ("not read for blocks", "some old days are missing"), ("days of", "some old days are missing"),
    ("router", "the stake of a payment router could not be read"),
    ("miner deposit", "the deposit of a miner could not be read"),
    ("pledged", "the locks of a wallet do not add up"), ("locks do not add up", "the locks of a wallet do not add up"), ("larger than its events say", "the locks of a wallet do not add up"), ("left without a known transfer", "the locks of a wallet do not add up"),
    ("two modes", "the locks of a wallet do not add up"), ("is more than", "the numbers of a wallet do not add up"),
    ("lock", "a lock could not be read"), ("gamma", "TAO that went into the pool past the trades could not be read"),
    ("TAO value of the transfer", "a payment of the owner could not be valued"),
    ("without an amount", "the amount of a trade or transfer is not known"), ("moves", "the trades of a wallet could not be read"), ("sell to pay back", "the loan of a wallet could not be read"),
    ("holding of", "the holding of a wallet could not be read"), ("stake", "the holding of a wallet could not be read"), ("collateral", "the holding of a wallet could not be read"),
    ("window", "the start of the 30 or 180 days could not be read"),
    ("miner emission", "the rewards could not be read"), ("new alpha", "the rewards could not be read"),
    ("owner", "the owner of the subnet could not be read"), ("TAO total", "the trades of the owner side could not be added up"),
    ("circulating", "the pool could not be read"), ("pool", "the pool could not be read"), ("price", "the pool could not be read"),
    ("unknown event", "the chain sent an event the service does not know"),
    ("wallet classes", "the wallets of the owner could not be worked out"), ("holds less", "the stored trades and the chain do not agree"), ("explain", "the stored trades and the chain do not agree"),
    ("no number", "a value could not be worked out"), ("not scored at this block", "it was not scored"), ("timeout", "our node did not answer in time"), ("timed out", "our node did not answer in time"),
)
PART = re.compile(r"(?:^|; )(lock|rug|cut|flow): ")


def reason(why: str | None) -> str:
    return next((text for part, text in REASONS if re.search(rf"(?<![A-Za-z]){re.escape(part)}", why or "")), UNKNOWN)         # "lock" is not in "block"


def which(views: Collection[View]) -> str:
    """the views it is about, when not all"""
    on, days = {v.tracing for v in views}, {v.days for v in views}
    out = [f"{next(iter(days))} days"] if len(days) == 1 else []
    out += [f"Tracing {'on' if next(iter(on)) else 'off'}"] if len(on) == 1 else []
    return f" ({', '.join(out)})" if out else ""


def missing(what: Iterable[str], why: str | None) -> str:
    """what: ("score",) = the whole view, its reason names the checks; else the checks that are older"""
    names = [k for k in what if k in NAMES]
    if not names and (found := PART.split(why or ""))[1:]:
        names, why = found[1::2], found[2]
    text = reason(why)
    if not names:
        return text
    return f"{' and '.join(dict.fromkeys(NAMES[k] for k in names))} {'is' if len(set(names)) == 1 else 'are'} missing: {text}"
