"""A class row never ends before it began, whatever an older act the search finds: on the rows, and in the database, whose CHECK stops the whole step otherwise.
SN23 on the evening of 25 Dec 2026: an owner key was missing, so its search began at the registration and found payments from before the stored rows."""
from __future__ import annotations

import pytest

from dtao_live.cycle import difference
from dtao_live.db.points import Points
from dtao_live.db.store import EventStore
from dtao_live.detect import OwnerChange, apply, is_open
from dtao_live.model import Cls, Member
from dtao_live.score import _alive as valid_at
from dtao_live.tests.pgtest import BOTH, connect
from dtao_live.tests.test_detect import HI, NEW, OWNER, SID, A, B, C, Chain, live, owner, seed

OLD_KEY = NEW                                                   # an owner key that the stored rows lacked
PASSED = Member(SID, B, Cls.PASSED_ON, 2600, None, "pass_on", ((2600, 2),), "H0")
PAID = Member(SID, A, Cls.PAID, 2000, None, "direct_payment", ((2000, 1),), "H0")


def older_payment() -> tuple[list[Member], list[Member]]:
    """(stored rows, rows after the search): the missing key had paid B before A passed something on to it, and C before it paid A"""
    c = Chain().send(1500, OLD_KEY, B, 5).send(2000, OWNER, A, 5).send(2600, A, B, 2)
    stored = [*seed(), PAID, PASSED]
    rows = [*stored, Member(SID, OLD_KEY, Cls.OWNER_KEY, 100, None, "coldkey_swap", (), "made")]
    return stored, apply(rows, live(c, rows, lo=SID.reg_block, own=owner((), (), OWNER, OLD_KEY), rebuild=True))


def at(rows: list[Member], ck: str, block: int) -> set[Cls]:
    return {m.cls for m in rows if m.coldkey == ck and valid_at(m, block)}


def test_an_older_act_ends_the_row_where_it_began_and_the_new_row_holds_from_the_act_on():
    _, rows = older_payment()
    assert [(m.cls, m.from_block, m.to_block) for m in rows if m.coldkey == B] == [(Cls.PASSED_ON, 2600, 2600), (Cls.PAID, 1500, None)]
    assert [at(rows, B, b) for b in (1499, 1500, 2599, 2600, HI)] == [set(), {Cls.PAID}, {Cls.PAID}, {Cls.PAID}, {Cls.PAID}]


def test_an_owner_change_from_before_a_row_began_ends_it_at_its_begin():
    late = Member(SID, C, Cls.CONTROLLED, 3000, None, "first_tao", ((3000, 1),), "made")
    rows = apply([*seed(), late, PASSED], live(Chain(), [*seed(), late, PASSED], own=owner((OwnerChange(2500, OWNER, NEW),), (), NEW)))
    ends = {m.coldkey: m.to_block for m in rows if not is_open(m)}
    assert ends == {OWNER: 2500, C: 3000, B: 2600}


@pytest.mark.parametrize("db", BOTH)
def test_the_database_takes_every_row_of_such_a_search(db):
    points = Points(EventStore(connect(db)))
    stored, rows = older_payment()
    points.seed_members(stored, 3000)
    inside = Member(SID, C, Cls.PASSED_ON, 2800, 2800, "pass_on", ((2800, 3),), "live")            # made and ended in the same cycle: it goes in closed
    points.apply_detection(*difference(stored, [*rows, inside]), HI)
    assert sorted(points.members(SID), key=str) == sorted([*rows, inside], key=str) and points.detect_cursor() == HI
    assert difference(points.members(SID), rows) == ([], []), "nothing to do the second time"
