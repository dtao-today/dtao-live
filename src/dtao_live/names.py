"""The names of the subnets as the chain has them (SubnetIdentitiesV3.subnet_name), for live.json: a subnet that is new, or registered again, has its name on the site without a new build.

A name belongs to one registration: the chain deletes it with the subnet, so after a new registration there is none until it was read at a block behind it. Strangers write it: plain text, at most
LONGEST characters. A subnet that has none is sent as null, one that was not read yet has no field: then the page keeps the name it has. Read every ten minutes, and sooner when a subnet is there that was not before: one request or two."""
from __future__ import annotations

import json
import logging
import os
import re
import time
import unicodedata
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path

from .model import SubnetId
from .nodes import Nodes, within
from .reads import Pin, PinnedReader, ReadError, key_netuid
from .redact import clean

log = logging.getLogger("dtao.names")
FILE = "names.json"                              # {netuid: [registration block, name or null]}
LONGEST = 40
EVERY_S, AGAIN_S, WAIT_S = 600.0, 300.0, 15.0


def first_text(raw: bytes) -> bytes:
    """the first field of the identity: a SCALE Vec<u8>"""
    size = {0: 1, 1: 2, 2: 4}.get(raw[0] & 3)
    if size is None:
        raise ValueError("too long")
    n = int.from_bytes(raw[:size], "little") >> 2
    if len(raw) < size + n:
        raise ValueError("cut off")
    return raw[size:size + n]


# the same rule as on the site (its build and its script); tests/names_cases.json holds them together
SPACE = re.compile("[\t-\r\x1c-\x1f\x85]")
# signs that show nothing although their class does not say so: joiners, fillers of Hangul and Khmer, variation selectors, the empty braille cell
BLANK = re.compile("[<>\u034f\u115f\u1160\u17b4\u17b5\u180b-\u180f\u2800\u3164\uffa0\ufe00-\ufe0f\U000e0100-\U000e01ef]")
MARKS = 3                    # accents on one letter: as many as a script needs, not a tower of them


def plain(text: str) -> str:
    """'' when nothing of it can be seen"""
    out, marks = "", 0
    for c in SPACE.sub(" ", unicodedata.normalize("NFC", text)):
        kind = unicodedata.category(c)[0]
        if kind == "C" or BLANK.match(c):
            continue
        marks = marks + 1 if kind == "M" else 0
        if marks <= MARKS:
            out += " " if kind == "Z" else c
    out = re.sub(" +", " ", out).strip()
    while out and unicodedata.category(out[0])[0] == "M":
        out = out[1:]
    out = out.strip()
    if len(out) > LONGEST:
        out = out[:LONGEST - 1].rstrip() + "…"
    return out if any(unicodedata.category(c)[0] in "LNPS" for c in out) else ""


def key(netuid: int) -> str:
    return key_netuid("SubtensorModule", "SubnetIdentitiesV3", netuid, "blake2")


def label(raw: bytes | None) -> str | None:
    """what the site may show of it; None = nothing"""
    if not raw:
        return None
    try:
        return plain(first_text(raw).decode()) or None
    except (ValueError, IndexError):
        return None


class Names:
    def __init__(self, nodes: Nodes, folder: str | Path, clock: Callable[[], float] = time.time):
        self.nodes, self.path, self.clock = nodes, Path(folder) / FILE, clock
        self.next = 0.0
        self.known: dict[SubnetId, str | None] = {}
        try:
            self.known = {SubnetId(int(n), int(reg)): name for n, (reg, name) in json.loads(self.path.read_text()).items()}
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError, AttributeError) as e:
            log.warning("%s cannot be read, the names are read from the chain again: %s", FILE, type(e).__name__)

    def of(self, sids: Iterable[SubnetId]) -> dict[int, str | None]:
        """None = read, and the subnet has no name. One that was not read yet is left out"""
        return {s.netuid: self.known[s] or None for s in sids if s in self.known}

    def step(self, block: int, h: str, sids: Iterable[SubnetId]) -> None:
        """`sids`: the subnets of that very block, so a name is never that of the subnet before"""
        want, now = {s.netuid: s for s in sids}, self.clock()
        if not want or now < self.next and all(s in self.known for s in want.values()) or now < self.next - EVERY_S + AGAIN_S:
            return
        self.next = now + EVERY_S
        keys = {n: key(n) for n in want}
        try:
            with within(WAIT_S):
                got: Mapping[str, bytes | None] = self.nodes.aside(block, "names of the subnets", lambda node: PinnedReader(node.link(), Pin(block, h)).storage(list(keys.values())))
        except ReadError as e:
            log.warning("names of the subnets: %s", clean(str(e))[:200])
            return
        if not any(got.values()):                                         # no subnet at all has a name: that is no answer
            return
        self.known = {s: label(got[keys[n]]) for n, s in want.items()}
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({str(s.netuid): [s.reg_block, name] for s, name in sorted(self.known.items(), key=lambda x: x[0].netuid)}))
        os.replace(tmp, self.path)
