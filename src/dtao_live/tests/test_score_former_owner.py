"""A former owner that still holds today's owner hotkey is an owner key from the owner change on (former_owner.py, row sign HOLDS). RULES 10.17: what
it did before the change does not count. Every other owner key counts for its whole life (10.18 T-a)."""
from __future__ import annotations

import copy

import pytest

from dtao_live.bundles import Reads
from dtao_live.events import GAMMA_KEY
from dtao_live.former_owner import HOLDS
from dtao_live.model import RAO, Cls, Kind, Member, Move, View
from dtao_live.score import flow_check, paid_ledger, sets_of
from dtao_live.tests.test_score_bundles import DOC, KEY, NEW, OLD, OWNER, SID

END = DOC["block"]
CHANGE = END - 10_000                      # inside both windows
FORMER, PAID = OLD, NEW


def mv(ck: str, kind: Kind, block: int, alpha: float, tao: float | None = None, peer: str | None = None, source: str = "") -> Move:
    return Move(SID, block, 1, ck, None, kind, round(alpha * RAO), None if tao is None else round(tao * RAO), peer, source)


def sent(src: str, dst: str, block: int, alpha: float) -> list[Move]:
    return [mv(src, Kind.XFER_OUT, block, alpha, peer=dst), mv(dst, Kind.XFER_IN, block, alpha, peer=src)]


def flow(moves: list[Move], *rows: Member, sign: str = HOLDS):
    b = built(moves, *rows, sign=sign)
    return flow_check(b, View.L30)


def built(moves: list[Move], *rows: Member, sign: str = HOLDS, to_block: int | None = None):
    former = Member(SID, FORMER, Cls.OWNER_KEY, CHANGE, to_block, sign=sign)

    def source(_sid, cks, lo, hi):
        return [m for m in moves if m.coldkey in cks and lo < m.block <= hi]
    return Reads(copy.deepcopy(DOC)).bundle(SID, [OWNER, former, *rows], [], source)


def paid_row(*acts: int, cls: Cls = Cls.PAID) -> Member:
    return Member(SID, PAID, cls, acts[0], evidence=tuple((b, 1) for b in acts))


def test_its_trades_count_from_the_change_on_only() -> None:
    ms = [mv(FORMER, Kind.SELL, CHANGE - 1, 1, 50), mv(FORMER, Kind.SELL, CHANGE, 1, 7), mv(FORMER, Kind.BUY, CHANGE + 5, 1, 2)]
    assert flow(ms).parts["tao"] == pytest.approx(-5)


def test_other_owner_keys_count_for_their_whole_life() -> None:
    ms = [mv(FORMER, Kind.SELL, CHANGE - 1, 1, 50), mv(KEY, Kind.SELL, CHANGE - 1, 1, 3)]
    assert flow(ms).parts["tao"] == pytest.approx(-3)
    assert flow(ms, sign="coldkey_swap").parts["tao"] == pytest.approx(-53)
    assert flow(ms, Member(SID, FORMER, Cls.OWNER_KEY, 100)).parts["tao"] == pytest.approx(-53)       # it is an owner key by another row too


def test_the_cut_holds_at_a_block_before_the_row_was_closed() -> None:
    b = built([mv(FORMER, Kind.SELL, CHANGE - 1, 1, 50)], to_block=END + 1)
    assert flow_check(b, View.L30).parts["tao"] == 0


def test_its_payments_before_the_change_are_no_payments_of_the_owner_side() -> None:
    ms = [*sent(FORMER, PAID, CHANGE - 1, 60), *sent(FORMER, PAID, CHANGE + 1, 40), mv(PAID, Kind.SELL, END - 1, 100, 100)]
    assert flow(ms, paid_row(CHANGE + 1)).parts["paid"] == pytest.approx(-40)
    late = flow(ms, paid_row(CHANGE - 1, CHANGE + 1))                                                # a row that names the old payment is wrong
    assert late.value is None and str(CHANGE - 1) in (late.why_null or "")


def test_alpha_sent_to_it_before_the_change_is_no_return() -> None:
    ms = [*sent(KEY, PAID, CHANGE - 50, 100), *sent(PAID, FORMER, CHANGE - 20, 30), *sent(PAID, FORMER, CHANGE + 20, 10),
          mv(PAID, Kind.SELL, END - 1, 100, 100)]
    b = built(ms, paid_row(CHANGE - 50))
    p = paid_ledger(b, sets_of(b))[PAID]
    assert (p.received, p.returned) == (pytest.approx(100), pytest.approx(10))


def test_gamma_belongs_to_the_subnet_and_is_not_cut() -> None:
    ms = [mv(GAMMA_KEY, Kind.GAMMA_IN, CHANGE - 1, 0, 9, source="GammaEmissionMinted")]
    assert flow(ms).parts["gamma_in_routed"] == pytest.approx(9)


