"""New contract = old contract (shape, texts, labels, trace facts) + every figure from the Results and reads of one block.

`build(old_docs, snap)` returns the documents of contract v1 at snap.block. It never reads a file. Refused (`Refused`): a wallet table that
does not add up to its check, a null value without a reason, a check without its grade."""
from __future__ import annotations
from ..model import BLOCKS_PER_DAY
from . import age
from .inputs import VIEW_OF, Snap
from .score_rows import Ctx


def ctx(snap: Snap, netuid: int, view: str) -> Ctx:
    days = VIEW_OF[view].days
    sub, trading = snap.subnet(netuid), snap.trading(netuid)
    pool = snap.pool(netuid) if trading else None
    reg = sub["sid"]["reg_block"]
    start, nu, d = snap.start(netuid, days), str(netuid), str(days)
    older = {b: (x.starts[d].get(nu) or min(b, max(b - days * BLOCKS_PER_DAY, reg)), x.pool_starts[d].get(nu)) for b, x in snap.older.items()}
    return Ctx(netuid, view, snap.block, start if start is not None else max(snap.block - days * BLOCKS_PER_DAY, reg), pool, snap.pool(netuid, days), trading != "not_started",
               age.young(snap.block, sub), (snap.extra.get("owner_cut_setting") or {}).get(str(netuid)), snap.price(netuid), older)
