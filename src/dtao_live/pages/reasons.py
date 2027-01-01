"""Why a value or a score is missing, in one sentence for the reader; the same on the subnet pages and in the hints of the live
table (live.json `show.why`). The reasons are those of publish.REASONS, the only ones that leave the service.

One word for a missing score, everywhere: "Not scored" when the data at the block cannot give one by the rules, "pending" when it comes with a later reading."""
from __future__ import annotations

from typing import Any
from ..publish import public_reason
from .cells import PENDING

Doc = dict[str, Any]
NOT_SCORED = "Not scored"
NEXT = "The value comes with the next one."
DAYS = "some days of this window are not read yet"            # publish.REASONS of the service names it
LATER = "The value could not be read just now. It comes with a later update."
SAID = {
    "a wallet is still being checked": "A wallet is being checked. The value comes when that is done.",
    "the owner changed inside this window": "The subnet changed owner in this period, so there is no value.",
    "an owner key was added since the last hourly value": f"An owner key was added after the last full count. {NEXT}",
    "a lock changed since the last hourly value": f"A lock changed after the last full count. {NEXT}",
    "being worked out again": "The value is being worked out again.",
    "being worked out": "The value is being worked out.",
    "not trading yet": "Trading has not opened yet.",
    "no new alpha in this window": "No new alpha in this period, so there is nothing to measure.",
    "under 1% of new alpha is kept as owner cut": "Under 1% of new alpha is kept as owner cut, so there is nothing to lock.",
    "new subnet": "New subnets have no score yet.",
    DAYS: "Some days of this period are still being read. The value comes when that is done.",
    "an open long of a kind we do not count yet": "An open loan here is of a new kind. We don't know yet whose alpha it is, so there is no value.",
    "the locks of a wallet do not add up": LATER,
    "not available at this block": LATER,
}
BY_RULE = ("the owner changed inside this window", "not trading yet", "no new alpha in this window", "under 1% of new alpha is kept as owner cut", "new subnet")
ONLY_CUT = "Owner cut lock has no value here, and without it we cannot give a score."        # HINTS.UI["unscored_nc"]
FIELD = {"rug": "rug", "pi": "flow", "lk": "lock", "ct": "cut", "bf": "core_flow"}                          # cell of live.json -> check of the Result


def known(why: str | None) -> str:
    """one of the public reasons"""
    return why if why in SAID else public_reason(why or "") or ""


def word(why: str | None) -> str:
    return NOT_SCORED if known(why) in BY_RULE else PENDING


def missing(res: Doc, cells: Doc) -> Doc:
    """of one view, only what is missing: {"al": [word, sentence, ...], "ct": sentence, ...}; cells = cells.view"""
    out: Doc = {k: SAID[known(res[name]["why_null"])] for k, name in FIELD.items() if cells[k][0] == PENDING}
    if cells["al"][1] == "x":
        only = "ct" in out and not {"rug", "pi", "lk"} & out.keys()
        out["al"] = [word(res["why_unrated"]), *([ONLY_CUT] if only else []), SAID[known((res["cut"]["why_null"] if "ct" in out else None) or res["why_unrated"])]]
    return out
