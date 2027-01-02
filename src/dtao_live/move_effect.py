"""What a move of the owner side did to the four checks by itself: the value at a score block, and the value the same rules give at the same block when the move had not been (30 days, Tracing on).

  trades   their TAO and alpha go back: the TAO in the pool, the alpha in the pool, what the owner side holds, the circulating alpha, and the 30 days of Owner flow
  sent     alpha at an exchange comes back to the owner side, and what Owner flow counted for it goes
  locks    their alpha is no lock but unlocked alpha of the owner side; for Owner cut lock the matching of the rules (cut_match.py) runs once more without them
What others did after the move stays as it is. A purchase that was locked again, or alpha that was sent on since, makes the unlocked alpha without it too small: never under 0.

Pure but for CutWithout, which takes a bundle. The formulas are those of score.py, the numbers those of the stored score; nothing here decides what is a big move or a grade."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from .cut_match import UNLOCKED, Match, Off, Row
from .model import RAO
from .rule_code import RULES
from .score import net_pct, rug_pct

if TYPE_CHECKING:
    from .model import Bundle

Value = float | str | None                        # "c" = nothing kept, "d" = nothing due: not judged, the best grade
NOTHING_KEPT, NOTHING_DUE = "c", "d"              # as the trends write them
SAME = 1.0                                        # points: so far may Owner cut lock of the day point be from that of the score


def cut_value(check: Mapping[str, Any]) -> Value:
    parts = check.get("parts") or {}
    return NOTHING_KEPT if parts.get("nothing_kept") else NOTHING_DUE if parts.get("nothing_due") else check.get("value")


@dataclass(frozen=True)
class Base:
    """what the values of one score are made of, in TAO and alpha"""
    flow_tao: float
    tao_in: float
    alpha_in: float
    unlocked: float
    borrowed: float
    lent: float
    locked: float
    circulating: float
    values: Mapping[str, Value]                   # of the score itself: rug, flow, lock, cut

    @classmethod
    def of(cls, detail: Mapping[str, Any]) -> Base | None:
        """from the stored score with Tracing on, 30 days; None = a part is not known"""
        flow, rug, lock = (((detail.get(k) or {}).get("parts") or {}) for k in ("flow", "rug", "lock"))
        got = [flow.get("tao"), rug.get("tao_in"), rug.get("alpha_in"), rug.get("unlocked"), rug.get("borrowed_tao"), rug.get("lent_alpha"), lock.get("locked"), lock.get("circulating")]
        if any(x is None for x in got) or not got[1] or not got[2] or not got[7]:
            return None
        tao, tao_in, alpha_in, unlocked, borrowed, lent, locked, circulating = (float(x) for x in got if x is not None)
        return cls(tao, tao_in, alpha_in, unlocked, borrowed, lent, locked / RAO, circulating / RAO, {k: (detail.get(k) or {}).get("value") for k in ("rug", "flow", "lock")} | {"cut": cut_value(detail.get("cut") or {})})

    def _values(self) -> dict[str, Value]:
        return {"rug": rug_pct(self.alpha_in, self.unlocked, self.tao_in, self.borrowed, self.lent), "flow": 0.0 if abs(x := net_pct(self.flow_tao, self.tao_in)) < RULES.DUST else x,
                "lock": 100 * self.locked / self.circulating, "cut": self.values["cut"]}

    def without_trades(self, tao: float, alpha: float) -> dict[str, Value] | None:
        """tao: into the pool (a purchase +), alpha: out of it with the same sign. None = there is no such pool"""
        b = replace(self, flow_tao=self.flow_tao - tao, tao_in=self.tao_in - tao, alpha_in=self.alpha_in + alpha, unlocked=max(self.unlocked - alpha, 0.0), circulating=self.circulating - alpha)
        return b._values() if b.tao_in > 0 and b.alpha_in > 0 and b.circulating > 0 else None

    def without_sent(self, tao: float, alpha: float) -> dict[str, Value]:
        """alpha that went to an exchange: tao what Owner flow counts for it (a minus number), alpha with the same sign. The pool and the circulating alpha are the same with and without it"""
        return replace(self, flow_tao=self.flow_tao - tao, unlocked=max(self.unlocked - alpha, 0.0))._values()

    def without_locks(self, alpha: float, cut: Value) -> dict[str, Value]:
        """alpha: newly locked +, unlocked -; cut: CutWithout.value"""
        return replace(self, locked=max(self.locked - alpha, 0.0), unlocked=max(self.unlocked + alpha, 0.0))._values() | {"cut": cut}


def rows_without(rows: Sequence[Row], first: int) -> list[Row]:
    """the days of the matching as if the owner side had locked and unlocked nothing from block `first` on. What the chain released of such a lock goes with it, in proportion"""
    stays = {d: sum(a for b, a in r.made if b < first) / whole for d, r in enumerate(rows) if (whole := sum(a for _b, a in r.made)) > 0}

    def left(lock: int | None) -> float:
        return 1.0 if lock is None or lock < 0 else stays.get(lock, 1.0)
    return [replace(r, made=tuple(x for x in r.made if x[0] < first), outs=tuple((b, kind, lock, a * left(lock)) for b, kind, lock, a in r.outs if (kind != UNLOCKED or b < first) and left(lock) > 0),
                    released={lock: a * left(lock) for lock, a in r.released.items() if left(lock) > 0}) for r in rows]


class CutWithout:
    """Owner cut lock of the 30 days at a day point, with and without the latest locks"""

    def __init__(self, rows: Sequence[Row], top: Sequence[Row] | None):
        self.rows, self.top = rows, top            # top: the same days with the whole validator slot, when the take of a day is not known: a value counts only when both give it

    @classmethod
    def of(cls, bundle: Bundle) -> CutWithout:
        """raises score.Missing when a part of it is not known"""
        from .cut import _rows
        from .score import sets_of
        rows, top, _left = _rows(bundle, True, sets_of(bundle))
        return cls(rows, top)

    def value(self, first: int | None = None) -> Value:
        """without what was locked and unlocked from block `first` on; None = with all of it, and also the answer when it is not known"""
        got = []
        for rows in (self.rows, self.top):
            if rows is None:
                continue
            try:
                x = Match(rows if first is None else rows_without(rows, first)).judge(30)
            except Off:
                return None
            got.append(NOTHING_KEPT if x.nothing_kept else NOTHING_DUE if x.nothing_due else x.value)
        return got[0] if all(x == got[0] for x in got) else None


def near(a: Value, b: Value, most: float = SAME) -> bool:
    return a == b or isinstance(a, float | int) and isinstance(b, float | int) and abs(a - b) <= most
