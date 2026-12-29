"""limits.py: one table of the limits of the grades, a setting of the host. Change one number there, and every grade follows, also those of stored scores"""
from __future__ import annotations

import json
import re
from dataclasses import asdict, replace
from pathlib import Path

import pytest

from dtao_live import held, limits
from dtao_live.model import CheckValue, Result, SubnetId, View
from dtao_live.pages import inputs
from dtao_live.regrade import doc_now, graded_now
from dtao_live.rule_code import RULES
from dtao_live.settings import load

HERE = Path(limits.__file__).parent
SID = SubnetId(1, 100)
NEW = "owner_flow = [-20, -12.5, -7, -4, -2]\n"


@pytest.fixture(autouse=True)
def built_in():
    yield
    limits.use(None)
    limits.fault = None


def result(size=20.0, rug=1.0, cut=95.0, flow=-1.4, rules="7.4", grade=4, **more) -> Result:
    given = {"lock": CheckValue(size, 5), "rug": CheckValue(rug, 5), "cut": CheckValue(cut, 5), "flow": CheckValue(flow, grade)} | more
    return Result(SID, View.L30, 1000, grade, None, **given, core_flow=CheckValue(-9.0, None), price_rao=1, mcap_rao=1, rules=rules)


# ---- the table
def test_the_built_in_limits_are_those_of_the_rule_book_7_5():
    """The grades of Owner flow; everything else as in 7.4"""
    assert limits.BUILT_IN["imp"] == [-15, -10, -5, -3, -1] and limits.mark() == limits.RULES_VERSION == "7.5"
    older = limits.of(RULES.OLDER_LIMITS["7.4"])
    assert older.pop("imp") == [-10, -5, -3, -2, -1] and older == {k: v for k, v in limits.BUILT_IN.items() if k != "imp"}
    assert [RULES.check_grade("imp", x) for x in (-1, -1.0001, -3, -3.1, -5, -10, -15, -15.1)] == [5, 4, 4, 3, 3, 2, 1, 0]


def test_the_rule_book_has_the_table_of_the_code():
    book = (HERE / "RULES_FINAL_7_0.md").read_text(encoding="utf-8")
    rows = re.findall(r"^\| ([1-5]) \| (\d+)% or more \| under (\d+)% \| (?:under )?(\d+)%(?: or more)? \| −(\d+)% or better \|$", book, flags=re.M)
    assert [(int(g), (float(s), float(r), None if g == "1" else float(c), -float(i))) for g, s, r, c, i in rows] == [(g, limits.RULES.LADDER[g]) for g in (5, 4, 3, 2, 1)]


@pytest.mark.parametrize(("text", "says"), [
    ("owner_flow = [-15, -10, -5, -3, 1]", "line 1, owner_flow: 1 is not between -100 and 0"), ("\n# x\nowner_flow = [15, 10, 5, 3, 1]", "line 3, owner_flow: 15"),
    ("owner_flow = [-15, -10, -5, -3]", "line 1, owner_flow: 4 numbers instead of 5"), ("rug_risk = [50, 25, 15, 10, 10]", "each one stricter"),
    ("rug_risk = [5, 10, 15, 25, 50]", "line 1, rug_risk"), ("owner_cut_lock = [1, 25, 50, 75, 90]", "5 numbers instead of 4"), ("owner_flow = -3", "not a list"),
    ("owner_flow = [-15, -10, -5, true, -1]", "True is not a number"), ("owner_flow = [-15, -10, -5, '-3', -1]", "'-3' is not a number"), ("owner_flow = [-15, -10, -5, -3.25, -1]", "more than one decimal"),
    ("owner_alpha_lock = [0, 3, 5, 10, 15]", "0 is not between"), ("owner_alpha_lock = [1, 3, 5, 10, nan]", "nan is not a number"), ("core_flow = [1]", "line 1: core_flow is none of"),
    ("rug_risk = [50, 25\n\n", "line 1"), ("rug_risk [50]", "line 1"), ("rug_risk = [50, 25, 15, 10, 5]\nrug_risk = [50, 25, 15, 10, 5]", "line 2"),
    (f"\nowner_flow = [-{'9' * 400}, -10, -5, -3, -1]", "line 2, owner_flow: a very long number"), (f"rug_risk = [0x{'f' * 9000}, 25, 15, 10, 5]", "line 1, rug_risk: a very long number"), (f"rug_risk = [{'9' * 9000}, 25, 15, 10, 5]", "digits"),
    ("rug_risk = [1e999, 25, 15, 10, 5]", "inf is not a number"), (f"rug_risk = {'[' * 20_000}{']' * 20_000}", "cannot be read (RecursionError)")])
def test_a_mistake_is_named_with_its_line_and_the_last_good_limits_stay(tmp_path, text, says):
    path = tmp_path / limits.FILE
    path.write_text(NEW)
    limits.begin(path, tmp_path)
    limits.keep(tmp_path)
    good, mark = limits.now(), limits.mark()
    assert good["imp"] == [-20, -12.5, -7, -4, -2] and limits.fault is None and re.fullmatch(r"7\.5-[0-9a-f]{4}", mark)
    path.write_text(text)
    limits.begin(path, tmp_path)
    assert says in str(limits.fault) and str(path) in str(limits.fault) and "The limits from before stay" in str(limits.fault) and (limits.now(), limits.mark()) == (good, mark)
    limits.keep(tmp_path)                                                    # a bad file never becomes the good one
    limits.use(None)
    limits.begin(path, tmp_path)
    assert limits.now() == good
    imp = json.dumps(limits.now() | {"imp": 0}).replace('"imp": 0', '"imp": %s')
    for broken in ("{", "", "[]", "null", "[" * 100_000, imp % "7", imp % "null", imp % f"[-{'9' * 400}, -10, -5, -3, -1]", imp % '[[], {}, "x", -3, -1]'):          # nor does a broken memory stop anything
        limits.use(limits.read(NEW))
        (tmp_path / limits.GOOD).write_text(broken)
        limits.begin(path, tmp_path)
        assert limits.now() == limits.BUILT_IN and "scores can change now" in str(limits.fault), broken[:40]
    path.unlink()                                                           # no file: the built-in ones, and nothing is wrong
    limits.begin(path, tmp_path)
    assert limits.now() == limits.BUILT_IN and limits.fault is None


def test_the_printed_limits_can_be_put_into_the_file():
    limits.use(limits.read(NEW))
    assert limits.read("\n".join(limits.lines())) == limits.now() != limits.BUILT_IN
    assert limits.read((HERE / "deploy/limits.example.toml").read_text(encoding="utf-8")) == limits.BUILT_IN, "the example changes nothing"


def test_every_program_takes_them_with_its_settings(tmp_path):
    conf = tmp_path / "config.toml"
    conf.write_text(f'dsn = "dbname=x host=/x"\ndata_dir = "{tmp_path}"\nendpoints = [{{name = "own", url = "ws://127.0.0.1:1"}}]\n')
    load(conf)
    assert limits.mark() == "7.5"
    (tmp_path / limits.FILE).write_text(NEW)
    load(conf)
    assert limits.now()["imp"] == [-20, -12.5, -7, -4, -2] and RULES.check_grade("imp", -3.9) == 4
    (tmp_path / limits.FILE).write_text("owner_flow = [")
    load(conf)                                                               # no SystemExit
    assert limits.fault


# ---- stored grades
def test_a_score_of_other_limits_is_graded_again_from_its_values():
    r = graded_now(result(flow=-2.5, grade=3))
    assert (r.rules, r.grade, r.flow.grade, r.flow.value, r.core_flow.grade) == ("7.5", 4, 4, -2.5, None)
    limits.use(limits.read("rug_risk = [50, 25, 15, 10, 0.5]"))
    again = graded_now(r)
    assert (again.rules, again.grade, again.rug.grade) == (limits.mark(), 4, 4) and again.rules != "7.5"
    older = graded_now(replace(r, rules="7.2"))
    assert graded_now(again) is again and (older.rules, older.grade, older.rug.grade, older.flow.value) == ("7.2", 4, 4, -2.5), "older rules keep their name and values"
    assert doc_now(asdict(r)) == asdict(again)


def test_nothing_kept_and_missing_checks_stay_what_they_are():
    nothing = graded_now(replace(result(), cut=CheckValue(0.0, 5, RULES.NOTHING_KEPT_REASON, parts={"nothing_kept": 1.0})))
    assert (nothing.cut.grade, nothing.grade) == (5, 4)
    unread = replace(result(flow=-12.0, grade=0), cut=CheckValue(None, None, "not read"))
    r = graded_now(unread)                                                   # it was a 0 whatever the unread check is; −12% is a 1 now
    assert (r.grade, r.why_unrated, r.flow.grade) == (None, "cut: not read", 1) and doc_now(asdict(unread)) == asdict(r)
    new = replace(result(), grade=None, why_unrated=RULES.NEW_VIEW_REASON)
    assert (graded_now(new).grade, graded_now(new).why_unrated) == (None, RULES.NEW_VIEW_REASON)


class Store:
    def __init__(self, old):
        self.old = old

    def last_with(self, *_a, **_k):
        return self.old


def shown(old: Result, block: int) -> tuple[Result, held.Shown]:
    now = Result(SID, View.L30, block, None, "flow: not read", CheckValue(20.0, 5), CheckValue(1.0, 5), CheckValue(95.0, 5), CheckValue(None, None, "not read"), CheckValue(None, None, "x"), 7, 7)
    out = held.shown(block, [now], {}, {}, Store(old))
    return out.results[0], out


def test_a_held_score_has_the_limits_of_now():
    far = 100_000
    r, out = shown(result(flow=-2.5, grade=3), far)
    assert (r.grade, r.rules, r.flow.grade) == (4, "7.5", 4)
    limits.use(limits.read(NEW))
    r, out = shown(replace(result(flow=-2.5, grade=3), rules="7.5"), far)
    assert (r.grade, r.rules) == (4, limits.mark())
    limits.use(None)
    r, out = shown(result(flow=-2.5, grade=3, rules="7.2"), far)
    assert (r.grade, r.flow.grade, r.rules) == (4, 4, "7.2") and out.held


# ---- the pages
def test_a_page_input_brings_its_limits_and_a_score_of_7_4_is_graded_again():
    snap = inputs.Snap(1000, "0x", {"1": {"L30": asdict(result(flow=-2.5, grade=3))}}, {}, alpha_of_legs=True)
    assert snap.unfit(limits.mark()) == [] and snap.results["1"]["L30"]["grade"] == 4
    assert "made with rules ['7.2']" in inputs.Snap(1000, "0x", {"1": {"L30": asdict(result(rules="7.2"))}}, {}, alpha_of_legs=True).unfit(limits.mark())[0]
