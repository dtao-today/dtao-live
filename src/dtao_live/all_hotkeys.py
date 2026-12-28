"""Which hotkeys hold alpha on which subnet: read from the chain once a day, and after a start. It tells holders.py whom to ask when the list of wallets near 10%
is not proven. Alpha that was mined and never bought leaves no stake event, so its wallet is on no reading list, and its hotkey may have lost its UID.

The list names hotkeys and nothing else: what they hold, and whose it is, is read at the score block. So an old or short list can leave a subnet unproven, it can
never make a wrong proof. A whole read is about 45 pages of 1,000 keys (24 Dec 2026); it is made in slices, so that no score block waits for it.
The first one after a start is read in one go, behind the first scores (service.care): until it is there, a subnet whose 10% line fell can have no proven list."""
from __future__ import annotations

import logging
from collections import defaultdict
from collections.abc import Callable, Mapping
from typing import Any

from .reads import PinnedReader, ReadError, prefix, ss58
from .redact import clean

EVERY_S = 86_400                                   # a new list
RETRY_S = 600                                      # after a failed read: from the page it stopped at
SLICE_S = 3.0                                      # no new page after this many seconds
WAIT_S = 5.0                                       # so long a slice waits for silent nodes, all of them together
MANY = 10_000                                      # hotkeys of one subnet: from here on a warning. All 140 subnets together had 45,530 on 24 Dec 2026
PAGE = 1000
ITEM = "SubtensorModule", "TotalHotkeyAlpha"       # key: hotkey (blake2_128_concat), netuid (2 bytes)
log = logging.getLogger("dtao.hotkeys")
Ask = Callable[[Callable[[PinnedReader], list[str]]], list[str]]


class AllHotkeys:
    def __init__(self) -> None:
        self.on: Mapping[int, list[str]] = {}      # the last whole list: netuid -> hotkeys. Empty until the first one is read
        self._new: dict[int, list[str]] = defaultdict(list)
        self._after: str | None = None             # the last key of the pages read so far
        self._next = 0.0                           # not before this time

    def step(self, ask: Ask, clock: Callable[[], float]) -> bool:
        """reads on for a few seconds; True when a new whole list is there. A failed read changes nothing: the old list stays"""
        t0 = clock()
        if t0 < self._next:
            return False
        try:
            while True:
                keys = ask(self._page)
                for raw in [bytes.fromhex(k[-68:]) for k in keys]:                # all of a page or none of it
                    self._new[int.from_bytes(raw[32:], "little")].append(ss58(raw[:32]))
                if len(keys) < PAGE:
                    break
                self._after = keys[-1]
                if clock() - t0 >= SLICE_S:
                    return False
        except Exception as e:  # noqa: BLE001 - no time left, a lost connection, an answer of another form: nothing that needs this list may end because of it
            log.warning("list of all hotkeys: %s: %s; the last one stays, next try in %s minutes", type(e).__name__, clean(str(e))[:200], RETRY_S // 60,
                        exc_info=not isinstance(e, ReadError | ValueError | OSError))
            self._next = clock() + RETRY_S
            return False
        self.on, self._new, self._after, self._next = dict(self._new), defaultdict(list), None, clock() + EVERY_S
        log.log(logging.WARNING if self.on and max(map(len, self.on.values())) >= MANY else logging.INFO, "list of all hotkeys: %s", self.words())
        return True

    def ready(self, now: float) -> bool:
        """may it be read now? Not right after a failed read"""
        return now >= self._next

    def words(self) -> str:
        """for the log and the status page. Every hotkey of a subnet without a proven list is read in its hourly search: very many make it dearer, not wrong. Never cut the
        list for that: the subnet could stay without a proof for good"""
        if not self.on:
            return "not read yet"
        n = max(sorted(self.on), key=lambda n: len(self.on[n]))
        return f"{sum(map(len, self.on.values()))} on {len(self.on)} subnets, most on SN{n}: {len(self.on[n])}" + (f" (the limit for a warning is {MANY})" if len(self.on[n]) >= MANY else "")

    def _page(self, r: PinnedReader) -> list[str]:
        """the next keys; a short page is the end, so a second connection must say the same"""
        head = prefix(*ITEM)

        def bad(got: Any) -> str | None:
            if not isinstance(got, list) or not got and self._after is None:
                return "no keys"
            return None if all(isinstance(k, str) and k.startswith(head) and len(k) == len(head) + 100 and k > (self._after or "") for k in got) else "keys of another form or order"
        ask = "all hotkeys", "state_getKeysPaged", [head, PAGE, self._after, r.pin.hash], bad
        got: list[str] = r.link.rpc(*ask)
        if len(got) < PAGE and r.link.second().rpc(*ask) != got:                   # the end of the list, or an answer cut short
            raise ReadError("two reads of the last page differ")
        return got
