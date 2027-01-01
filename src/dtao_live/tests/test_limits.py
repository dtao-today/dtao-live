"""limits.py: one table of the limits of the grades, a setting of the host. Change one number there, and every grade follows, also those of stored scores"""
from __future__ import annotations

import json
import re
from dataclasses import asdict, replace
from pathlib import Path

import pytest

from dtao_live import held, limits, publish, value_mark
from dtao_live.model import CheckValue, Result, SubnetId, View
from dtao_live.pages import cells, inputs
from dtao_live.regrade import doc_now, graded_now
from dtao_live.rule_code import RULES
from dtao_live.settings import load

HERE = Path(limits.__file__).parent
SID = SubnetId(1, 100)
FLOW = [[1, -50], [2, -30], [3, -20], [4, -12.5], [5, -8], [7, -4], [8, -2], [9, -0.5], [10, 0]]
NEW = f"owner_flow = {FLOW}\n"
RUG = "rug_risk = [[1, 80], [2, 66], [3, 50], [4, 33], [5, 25], [6, 20], [7, 15], [8, 10], [9, 5], [10, 3]]"
LOCK = "owner_alpha_lock = [[5, 3], [7, 5], [8, 10], [9, 15], [10, 20]]"
LONG = "9" * 400


@pytest.fixture(autouse=True)
def built_in():
    yield
    limits.use(None)
    limits.fault = None


def result(size=12.0, rug=1.0, cut=95.0, flow=-1.4, rules="8.1-0f3c", grade=4, **more) -> Result:
    given = {"lock": CheckValue(size, 5), "rug": CheckValue(rug, 5), "cut": CheckValue(cut, 5), "flow": CheckValue(flow, grade)} | more
    return Result(SID, View.L30, 1000, grade, None, **given, core_flow=CheckValue(-9.0, None), price_rao=1, mcap_rao=1, rules=rules)


# ---- the table
def test_the_built_in_limits_are_those_of_the_rule_book_8_1():
    """The grades 0 to 10 of every check at and beside each limit"""
    assert limits.mark() == limits.RULES_VERSION == "8.1" and limits.now() == limits.BUILT_IN == {
        "rug": [[1, 80], [2, 66], [3, 50], [4, 33], [5, 25], [6, 20], [7, 15], [8, 10], [9, 5], [10, 3]],
        "imp": [[1, -50], [2, -30], [3, -20], [4, -15], [5, -10], [7, -5], [8, -3], [9, -1], [10, 0]],
        "size": [[4, None], [5, 3], [7, 5], [8, 10], [9, 15], [10, 20]], "nc": [[4, None], [5, 25], [7, 50], [8, 75], [9, 90], [10, 95]]}
    for key, steps in limits.now().items():
        for (below, _x), (grade, x) in zip([(0, None), *steps], steps, strict=False):
            if x is not None:
                beside = x + 1e-9 if key == "rug" else x - 1e-9
                assert (RULES.check_grade(key, x), RULES.check_grade(key, beside)) == ((below, below) if key == "rug" else (grade, below)), (key, x)
                assert key != "rug" or RULES.check_grade(key, x - 1e-9) == grade
    assert [RULES.check_grade(k, 0.0) for k in ("rug", "imp", "size", "nc")] == [10, 10, 4, 4] and RULES.check_grade("imp", -1e-7) == 9


@pytest.mark.parametrize(("values", "grade"), [
    ({"size": 0.0, "rug": 62.8, "nc": 0.0, "imp": 0.0}, 2), ({"size": 0.0, "rug": 2.0, "nc": 0.0, "imp": 0.0}, 4), ({"size": 25.0, "rug": 2.0, "nc": 95.0, "imp": 1.0}, 10),
    ({"size": 0.0, "rug": None, "nc": 0.0, "imp": 0.0}, None), ({"size": 0.0, "rug": None, "nc": None, "imp": -60.0}, 0), ({"size": None, "rug": 80.0, "nc": None, "imp": None}, 0),
    ({"size": 25.0, "rug": 2.0, "nc": None, "imp": 1.0}, None), ({"size": 25.0, "rug": 2.0, "nc": None, "imp": 1.0, "nothing_kept": True}, 10)])
def test_the_score_is_the_weakest_check_and_a_missing_value_leaves_none(values, grade):
    """SN59: no lock and Rug risk not known was a 0 before 8.0, because no lock was a 0. Now only Rug risk and Owner flow can decide alone"""
    assert RULES.grade(values) == grade


def test_the_three_groups():
    assert "".join(limits.tier(g) for g in range(11)) == "RRRRRMMMAAA" and RULES.BEST == 10


def test_the_rule_book_has_the_table_of_the_code():
    book = (HERE / "RULES_FINAL_7_0.md").read_text(encoding="utf-8")
    table = book[book.index("### 10.4 "):book.index("### 10.5 ")]
    rows = [[c.strip() for c in x.strip("|").split("|")] for x in table.splitlines() if re.match(r"\| (\d+) \|", x)]
    assert [int(r[0]) for r in rows] == list(range(10, -1, -1))
    said = {k: {int(r[0]): float(m[1].replace("−", "-")) for r in rows if (m := re.search(r"(−?\d+)%", r[i]))} for i, k in ((1, "rug"), (2, "imp"), (3, "size"), (4, "nc"))}
    assert said == {k: {g: float(x) for g, x in steps if x is not None} for k, steps in limits.now().items()}
    assert all("everything below" in r[3] and "everything below" in r[4] for r in rows if r[0] == "4")


@pytest.mark.parametrize(("text", "says"), [
    (NEW.replace("[10, 0]", "[10, 1]"), "line 1, owner_flow: 1 is not between -100 and 0"), ("\n# x\n" + NEW.replace("-", ""), "line 3, owner_flow: 50"),
    (NEW.replace(", [10, 0]", ""), "line 1, owner_flow: it needs one pair for each of the grades 1, 2, 3, 4, 5, 7, 8, 9, 10"), (NEW.replace("[5, -8]", "[6, -8]"), "it needs one pair for each"),
    (RUG.replace("[10, 3]", "[10, 5]"), "stricter than the one before"), (RUG.replace("[1, 80]", "[1, 8]"), "line 1, rug_risk"), ("rug_risk = [50, 25, 15, 10, 5]", "line 1, rug_risk: 50 is not a pair [grade, limit], like [10, 3]"),
    ("owner_cut_lock = [25, 50, 75, 90]", "line 1, owner_cut_lock: 25 is not a pair"), (LOCK.replace("[[5", "[[4, 1], [5"), "one pair for each of the grades 5, 7, 8, 9, 10, in this order"), ("owner_flow = -3", "not a list"),
    ("owner_flow = []", "one pair for each"), (NEW.replace("-8]", "true]"), "True is not a number"), (NEW.replace("-8]", "'-8']"), "'-8' is not a number"), (NEW.replace("[5,", "[true,"), "is not a pair"), (NEW.replace("-8]", "-8.25]"), "more than one decimal"),
    (LOCK.replace("[5, 3]", "[5, 0]"), "0 is not between"), (LOCK.replace("20]", "nan]"), "nan is not a number"), ("core_flow = [1]", "line 1: core_flow is none of"),
    ("rug_risk = [[1, 80\n\n", "line 1"), ("rug_risk [50]", "line 1"), (f"{RUG}\n{RUG}", "line 2"),
    ("\n" + NEW.replace("-50", "-" + LONG), "line 2, owner_flow: a very long number"), (RUG.replace("80", "0x" + "f" * 9000), "line 1, rug_risk: a very long number"), (RUG.replace("80", "9" * 9000), "digit"),
    (RUG.replace("80", "1e999"), "inf is not a number"), (f"rug_risk = {'[' * 20_000}{']' * 20_000}", "cannot be read (RecursionError)")])
def test_a_mistake_is_named_with_its_line_and_the_last_good_limits_stay(tmp_path, text, says):
    path = tmp_path / limits.FILE
    path.write_text(NEW)
    limits.begin(path, tmp_path)
    limits.keep(tmp_path)
    good, mark = limits.now(), limits.mark()
    assert good["imp"] == FLOW and limits.fault is None and re.fullmatch(r"8\.1-[0-9a-f]{4}", mark)
    path.write_text(text)
    limits.begin(path, tmp_path)
    assert says in str(limits.fault) and str(path) in str(limits.fault) and "The limits from before stay" in str(limits.fault) and (limits.now(), limits.mark()) == (good, mark)
    limits.keep(tmp_path)                                                    # a bad file never becomes the good one
    limits.use(None)
    limits.begin(path, tmp_path)
    assert limits.now() == good
    imp = json.dumps(limits.now() | {"imp": 0}).replace('"imp": 0', '"imp": %s')
    for broken in ("{", "", "[]", "null", "[" * 100_000, imp % "7", imp % "null", imp % "[-15, -10, -5, -3, -1]", imp % '[[], {}, "x", -3, -1]'):          # nor does a broken memory stop anything, or that of 0.2.18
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
    example = (HERE / "deploy/limits.example.toml").read_text(encoding="utf-8")
    assert limits.read(example) == limits.BUILT_IN, "the example changes nothing"
    limits.use(None)
    assert limits.read(re.sub(r"(?m)^#   ", "", example)) == limits.BUILT_IN and [x for x in limits.lines() if f"#   {x}" not in example] == [], "its lines are the built-in ones"


def test_what_is_the_same_number_is_the_same_mark():
    limits.use(limits.read(RUG.replace("80]", "80.0]")))
    assert limits.mark() == "8.1" and limits.now() == limits.BUILT_IN
    limits.now()["rug"][0][1] = 1                                            # a copy: nobody changes the table by reading it
    assert limits.now() == limits.BUILT_IN


def test_every_program_takes_them_with_its_settings(tmp_path):
    conf = tmp_path / "config.toml"
    conf.write_text(f'dsn = "dbname=x host=/x"\ndata_dir = "{tmp_path}"\nendpoints = [{{name = "own", url = "ws://127.0.0.1:1"}}]\n')
    load(conf)
    assert limits.mark() == "8.1"
    (tmp_path / limits.FILE).write_text(NEW)
    load(conf)
    assert limits.now()["imp"] == FLOW and RULES.check_grade("imp", -3.9) == 7
    (tmp_path / limits.FILE).write_text("owner_flow = [")
    load(conf)                                                               # no SystemExit
    assert limits.fault


# ---- stored grades
@pytest.mark.parametrize("rules", ["8.1-0f3c", "8.1-3fa2"])
def test_a_score_of_other_limits_is_graded_again_from_its_values(rules):
    r = graded_now(result(rules=rules))
    assert (r.rules, r.grade, r.flow.grade, r.flow.value, r.lock.grade, r.rug.grade, r.cut.grade, r.core_flow.grade) == ("8.1", 8, 8, -1.4, 8, 10, 10, None)
    limits.use(limits.read(RUG.replace("[9, 5], [10, 3]", "[9, 0.9], [10, 0.5]")))
    again = graded_now(r)
    assert (again.rules, again.grade, again.rug.grade) == (limits.mark(), 8, 8) and again.rules != "8.1"
    assert graded_now(again) is again and doc_now(asdict(r)) == asdict(again)


@pytest.mark.parametrize(("rules", "name"), [("7.4", "8.1"), ("7.5", "8.1"), ("7.5-3fa2", "8.1"), ("8.0", "8.1"), ("7.2", "7.2")])
def test_an_owner_cut_lock_of_older_rules_is_never_one_of_today(rules, name):
    """since 8.1 it is another number; every other value of 7.4 to 8.0 is as today. 0 stays 0 whatever the missing check is"""
    old = result(rules=rules)
    r = graded_now(old)
    assert (r.rules, r.cut.value, r.cut.grade, r.grade, r.flow.grade, r.lock.grade, r.rug.grade) == (name, None, None, None, 8, 8, 10) and r.why_unrated == f"cut: {r.cut.why_null}"
    assert doc_now(asdict(old)) == asdict(r)
    zero = graded_now(replace(old, flow=CheckValue(-60.0, 0)))
    assert (zero.grade, zero.cut.value) == (0, None)
    nothing = graded_now(replace(old, cut=CheckValue(None, 5, RULES.NOTHING_KEPT_REASON, parts={"nothing_kept": 1.0})))
    assert (nothing.cut.grade, nothing.grade) == (None, None), "0% cut of the old rules is not judged over the same days"


def test_float_dust_is_no_owner_flow_and_everything_from_there_on_is_one():
    """what is left of a sum of floats that is 0: its sign is chance, and 0 is the limit of 10. Every grade comes from check_grade: of a new score, a stored and a held one"""
    under, over = 1e-9 * (1 - 1e-6), 1e-9 * (1 + 1e-6)
    assert [RULES.check_grade("imp", x) for x in (1e-12, -1e-12, under, -under, 0.0, -0.0)] == [10] * 6 and [RULES.check_grade("imp", x) for x in (-1e-9, -over, over)] == [9, 9, 10]
    assert [RULES.check_grade("size", x) for x in (3.0 - 5e-10, 3.0)] == [4, 5] and RULES.check_grade("rug", 3.0 - 5e-10) == 10, "no other check has it"
    old = result(flow=-1e-12, size=25.0)                                     # stored before the calculation made a 0 of it
    assert (r := graded_now(old)).flow.grade == r.grade == 10 and r.flow.value == -1e-12 and doc_now(asdict(old))["grade"] == 10
    stay = held.shown(100_000, [graded_now(replace(old, block=100_000, grade=None, why_unrated="cut: not read", cut=CheckValue(None, None, "not read")))], {}, {}, Store(old))
    assert (stay.results[0].grade, stay.results[0].flow.grade) == (10, 10) and stay.held
    assert [cells.pct(x, True, "imp") for x in (-1e-12, 1e-12, -over, -0.0004, -0.004)] == ["0%", "0%", "−0.001%", "−0.001%", "−0.004%"], "a sale is never shown as 0"


@pytest.mark.parametrize("check", ["rug", "imp", "size", "nc"])
def test_a_shown_value_never_has_another_grade_than_the_exact_one(check):
    """9.9976% of Rug risk was shown as 10.00%, which is the grade below. Beside every limit, on both sides, and with the limits of a host that have a decimal"""
    said = lambda x: float(cells.pct(x, check == "imp", check).replace("−", "-").strip("%+"))  # noqa: E731
    for limit in [x for _g, x in limits.now()[check] if x is not None]:
        for off in (0, 1.1e-9, 1e-7, 1e-5, 3e-4, 5e-4, 0.0024, 0.004, 0.005, 0.03, 0.049, 0.05, 0.051, 0.4):
            for x in {limit - off, limit + off}:
                assert x < 0 and check != "imp" or RULES.check_grade(check, said(x)) == RULES.check_grade(check, x), (x, cells.pct(x, True, check))
    assert cells.pct(9.9976, False, "rug") == "9.998%" and cells.pct(9.99996, False, "rug") == "9.999%" and cells.pct(12.34, False, "rug") == "12.3%" and cells.pct(0.0004, True, "imp") == "0%"


@pytest.mark.parametrize(("check", "signed"), [("size", False), ("rug", False), ("nc", False), (None, True), (None, False), ("imp", True)])
def test_what_is_not_zero_never_shows_as_0(check, signed):
    """every shown value; None = Core flow, and the shares beside a lock. A purchase in Owner flow alone keeps its plain 0%"""
    plus, minus = "+" if signed else "", "−" if signed else ""
    want = {0.0041: "0.004%", 0.0004: "0.001%", 2e-9: "0.001%", 0.0049999: "0.005%", 0.005001: "0.01%", 0.0: "0%", 1e-12: "0%"}
    assert {x: cells.pct(x, signed, check) for x in want} == {x: "0%" if check == "imp" and x < .005 else t if t == "0%" else plus + t for x, t in want.items()}
    if signed:
        assert [cells.pct(-x, True, check) for x in (0.0041, 0.0004, 2e-9, 1e-12)] == [minus + "0.004%", minus + "0.001%", minus + "0.001%", "0%"]


def test_no_stored_value_and_no_file_can_hold_what_is_no_number(tmp_path):
    """NaN has the lowest grade in the rules. A new one ends in score._view; the database (jsonb), the input of the page builder and live.json refuse it"""
    for write in (publish.encode, lambda x: inputs.write_results(tmp_path / "x.json", 1, "0x", {1: {"L30": x}})):
        with pytest.raises(ValueError):
            write({"value": float("nan")})


def test_the_update_makes_every_value_again():
    """Owner cut lock is another number: the scores wait until every subnet has its new one (value_mark.ours, HourlyChecks.of_older_rules)"""
    assert not any(value_mark.ours({"rules": x}) for x in ("7.4", "7.5", "8.0", "7.2")) and not value_mark.ours({}) and value_mark.marked({"side": []})["rules"] == "8.1" and value_mark.ours({"rules": "8.1"})


def test_nothing_kept_nothing_due_and_missing_checks_stay_what_they_are():
    for why, part in ((RULES.NOTHING_KEPT_REASON, "nothing_kept"), (RULES.NOTHING_DUE_REASON, "nothing_due")):
        old = replace(result(), cut=CheckValue(None, 5, why, parts={part: 1.0}))
        nothing = graded_now(old)
        assert (nothing.cut.grade, nothing.grade) == (10, 8) and doc_now(asdict(old)) == asdict(nothing)
    unread = replace(result(flow=-16.0, grade=0), cut=CheckValue(None, None, "not read"))
    r = graded_now(unread)                                                   # it was a 0 whatever the unread check is; −16% is a 3 now
    assert (r.grade, r.why_unrated, r.flow.grade) == (None, "cut: not read", 3) and doc_now(asdict(unread)) == asdict(r)
    new = replace(result(), grade=None, why_unrated=RULES.NEW_VIEW_REASON)
    assert (graded_now(new).grade, graded_now(new).why_unrated) == (None, RULES.NEW_VIEW_REASON)


class Store:
    def __init__(self, old):
        self.old = old

    def last_with(self, *_a, **_k):
        return self.old


def shown(old: Result, block: int) -> tuple[Result, held.Shown]:
    now = Result(SID, View.L30, block, None, "flow: not read", CheckValue(12.0, 8), CheckValue(1.0, 10), CheckValue(95.0, 10), CheckValue(None, None, "not read"), CheckValue(None, None, "x"), 7, 7)
    out = held.shown(block, [now], {}, {}, Store(old))
    return out.results[0], out


def test_a_held_score_has_the_limits_of_now():
    far = 100_000
    r, out = shown(result(), far)
    assert (r.grade, r.rules, r.flow.grade) == (8, "8.1", 8) and out.held and not out.fell
    limits.use(limits.read(NEW))
    r, out = shown(result(), far)
    assert (r.grade, r.rules, r.flow.grade) == (8, limits.mark(), 8)
    limits.use(None)
    r, out = shown(result(rules="7.5"), far)
    assert (r.grade, out.held) == (None, {}) and out.fell, "its Owner cut lock is another number"


def test_a_held_zero_that_no_check_has_any_more_is_let_go():
    """SN59 with Rug risk not known: beside a missing value a 0 stays only with Rug risk 80% or more, or Owner flow under −50%. The operator is told why"""
    old = replace(result(size=0.0, cut=0.0, flow=0.0, grade=0), rug=CheckValue(None, None, "holder"))
    _r, out = shown(old, 100_000)
    assert not out.held and out.regraded == {(SID, View.L30)} and "does not stand with the limits of now" in next(iter(out.problems().values()))[0]
