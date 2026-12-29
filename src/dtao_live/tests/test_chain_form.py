"""chain_form.py and reads.guard: a chain upgrade changes the name or the form of a value we read, or empties it (audit of 28 Dec 2026). Never a wrong number, never "0": the last numbers with
their time, and a message that names the value"""
from __future__ import annotations

import copy
import hashlib
import json

import pytest

from dtao_live import chain_form as F
from dtao_live import names as N
from dtao_live import reads
from dtao_live.cut_reads import KINDS, SM
from dtao_live.model import RAO
from dtao_live.reads import POOL, Lost, Pin, ReadError
from dtao_live.tests import key_check
from dtao_live.tests import test_db_reads as TR
from dtao_live.tests.pgtest import BOTH, connect
from dtao_live.tests.test_service import World

KNOWN = json.loads(F.FORMS.read_text())["forms"]


@pytest.fixture(autouse=True)
def clean():
    def zero():
        reads.REFUSED.clear()
        reads.EMPTY.clear()
        reads.FROM_POOL.clear()
        reads.GUARD_FROM[0] = 2**63
    zero()
    yield
    zero()


# ---------------------------------------------------------------- the comparison
def test_every_value_that_is_read_has_its_form_here():
    assert KNOWN.keys() == F.USED.keys() and {u.who for u in F.USED.values()} == {F.SCORE, F.HOUR, F.PRICE, F.ASIDE}
    assert all(F.differs(n, was, copy.deepcopy(was)) is None for n, was in KNOWN.items())
    assert all({f for f in F._fields(KNOWN[n]["value"], u.fields)} == set(u.fields) for n, u in F.USED.items() if u.fields), "a field we name is there"


def other(x):
    """the same value with one number of another size or its fields under other names"""
    if isinstance(x, dict):
        return {f"{k}_v2": other(v) for k, v in x.items()}
    if isinstance(x, list) and x:
        return [*x[:-1], other(x[-1])]
    return "u128" if x != "u128" else "u64"


@pytest.mark.parametrize("name", sorted(F.USED))
def test_each_value_gone_or_changed_is_noticed_and_refused(name):
    now = {k: v for k, v in KNOWN.items() if k != name}
    assert F.differs(name, KNOWN[name], now.get(name)) == "it is not there any more"
    changed = KNOWN[name] | ({"key": "u32"} if F.USED[name].whether else {"value": other(KNOWN[name]["value"])})
    assert "another form" in F.differs(name, KNOWN[name], changed)
    for part in KNOWN[name].keys() & {"hashers", "key"}:
        assert "its key has another form" in F.differs(name, KNOWN[name], KNOWN[name] | {part: ["x"]})
    form = F.ChainForm(KNOWN)
    form_of(form, 604, now)
    assert name.removeprefix("api:") in form.problem() and F.EFFECT[F.USED[name].who] in form.problem() and (form.stops() is not None) == (F.USED[name].who == F.SCORE)
    node = TR.Node()
    r = reads.PinnedReader(reads.Link(node.connect), Pin(TR.HEAD, TR.h(TR.HEAD)))
    with pytest.raises(Lost, match="604"):
        if name.startswith("api:"):
            r.api(*name.removeprefix("api:").split("."), [])
        elif name == "System.Number":
            reads.refused(name, TR.HEAD)
        else:
            r.storage([reads.prefix(*name.split(".")) + "0100"])
    form_of(form, 605, KNOWN)
    assert form.problem() is None and form.stops() is None and reads.REFUSED == {}


def form_of(form, spec, now, block=TR.HEAD, second=None, since=None):
    """now: what the first node says; second: what another one says, None = there is none"""
    def ask(fn, other):
        if other and second is None:
            raise ReadError("no other node")
        return fn(type("L", (), {"do": staticmethod(lambda _w, _f, bad=None: second if other else now)}))
    real, F.forms = F.forms, lambda x: x
    try:
        form.step(spec, Pin(block, TR.h(block)), ask, since)
    finally:
        F.forms = real


def without(*names):
    return {k: v for k, v in KNOWN.items() if k not in names}


def test_a_refused_value_is_refused_from_the_first_block_of_that_version():
    """after a restart the refusal began at the block of the look, and the hour before it read "nothing there" as 0"""
    form = F.ChainForm(KNOWN)
    form_of(form, 604, without("SubtensorModule.ChildkeyTake"), since=TR.HEAD - 3000)
    for back in (0, 300, 2700, 3000):
        with pytest.raises(Lost):
            reads.refused("SubtensorModule.ChildkeyTake", TR.HEAD - back)
    reads.refused("SubtensorModule.ChildkeyTake", TR.HEAD - 3001)
    assert reads.GUARD_FROM == [TR.HEAD - 3000]


def test_a_description_without_runtime_calls_says_nothing_about_them():
    form = F.ChainForm(KNOWN)
    form_of(form, 604, without(*(n for n in KNOWN if n.startswith("api:"))))
    assert form.stops() is None and form.problem() is None and form.spec == 604


def test_a_second_node_has_to_say_so_before_the_scores_stop_and_it_is_looked_at_again():
    now = [0.0]
    form = F.ChainForm(KNOWN, lambda: now[0])
    form_of(form, 604, without("SubtensorModule.Lock"), second=KNOWN)
    assert form.stops() is None and form.next is None, "one node alone is odd"
    form_of(form, 605, without("SubtensorModule.Lock"), second=without("SubtensorModule.Lock"))
    assert "Lock" in form.stops()
    now[0] = 600
    form_of(form, 605, KNOWN, second=KNOWN)
    assert form.stops() is not None, "not yet"
    now[0] = 1300
    form_of(form, 605, KNOWN, second=KNOWN)
    assert form.stops() is None and reads.REFUSED == {} and form.next is None


def test_a_new_kind_of_proxy_is_no_matter():
    changed = copy.deepcopy(KNOWN)
    changed["Proxy.Proxies"]["value"] = "anything"
    form = F.ChainForm(KNOWN)
    form_of(form, 604, changed)
    assert form.problem() is None
    changed["Proxy.Proxies"]["key"] = "u32"
    form_of(form, 605, changed)
    assert "Proxies" in form.problem() and form.stops() is None


def test_a_field_we_do_not_read_may_change():
    lock = KNOWN["SubtensorModule.Lock"]
    assert F.differs("SubtensorModule.Lock", lock, lock | {"value": {"locked_mass": "u64", "last_update": "u64", "something": "u32"}}) is None
    assert "locked_mass" in F.differs("SubtensorModule.Lock", lock, lock | {"value": {"mass": "u64", "last_update": "u64"}})


def test_a_chain_that_does_not_describe_itself_holds_the_scores_up_for_a_few_rounds_only():
    now = [0.0]
    form, at = F.ChainForm(KNOWN, lambda: now[0]), Pin(5, "0x5")

    def ask(_fn, _other):
        raise ReadError("no answer")
    for _ in range(F.TRIES - 1):
        with pytest.raises(ReadError, match="was not looked at"):
            form.step(604, at, ask)
    form.step(604, at, ask)
    assert form.spec == 604 and form.problem() is None and reads.GUARD_FROM == [5], "from here on only what is empty is noticed"
    assert "was not looked at" in form.unseen and "no answer" in form.unseen, "a line in the summary of the day"
    now[0] = 3700
    form_of(form, 604, KNOWN)
    assert form.unseen is None and "as we know them" in form.note, "looked at again after an hour"


def test_a_map_that_is_empty_for_everybody_is_no_answer(monkeypatch):
    node = TR.Node(range(0, 61))
    r = reads.PinnedReader(reads.Link(node.connect), Pin(TR.HEAD, TR.h(TR.HEAD)))
    keys = [reads.key_netuid("SubtensorModule", "SubnetProtocolAlpha", n) for n in range(1, 61)]
    assert not any(any(v or b"") for v in r.storage(keys).values()), "before the present chain version nobody guards"
    reads.GUARD_FROM[0] = TR.HEAD
    with pytest.raises(Lost, match="SubtensorModule.SubnetProtocolAlpha is empty for all 60"):
        r.storage(keys)
    assert reads.EMPTY == {"SubtensorModule.SubnetProtocolAlpha": TR.HEAD} and "no new scores): empty for all subnets at once" in F.ChainForm(KNOWN).problem()
    assert len(r.storage(keys, again=True)) == 60 and len(r.storage(keys[:20])) == 20, "a second look at the empty ones, or a few of them"
    node.pool[7]["protocol"] = 5
    assert any(any(v or b"") for v in r.storage(keys).values()) and reads.EMPTY == {}


HASH = {"identity": "Identity", "twox64": "Twox64Concat", "blake2": "Blake2_128Concat"}


def test_every_map_by_subnet_is_asked_with_the_hash_the_chain_has():
    """28 Dec: the names were asked with another one, so the answer was "nothing there" for every subnet, on the real chain only. The tests had the same wrong key on both sides"""
    asked = {f"{p}.{i}": h for p, i, h in POOL.values()} | {"SubtensorModule.SubnetIdentitiesV3": "blake2", "SubtensorModule.MechanismCountCurrent": "twox64", "SubtensorModule.MechanismEmissionSplit": "twox64"}
    one = {n: f["hashers"] for n, f in KNOWN.items() if f.get("key") == "u16"}
    assert {n: h for n, h in one.items() if h != ["Identity"]} == {n: [HASH[asked[n]]] for n in asked if asked[n] != "identity"} | {"Swap.FeeRate": ["Twox64Concat"]}, "Swap.FeeRate is read as a whole map"
    assert N.key(8) == reads.prefix("SubtensorModule", "SubnetIdentitiesV3") + hashlib.blake2b(b"\x08\x00", digest_size=16).hexdigest() + "0800"
    wrong = {i: (list(h), KNOWN[f"{SM}.{i}"].get("hashers", [])) for i, _o, h in KINDS.values() if list(h) != KNOWN[f"{SM}.{i}"].get("hashers", [])}
    assert wrong == {}, "the maps of the hourly update"


def test_a_key_of_another_form_is_found_in_every_test():
    good = N.key(8)
    assert key_check.fits(good) and key_check.fits(good[:66], whole=False) and not key_check.fits(good[:66]) and not key_check.fits(good + "00")
    assert not key_check.fits(reads.prefix("SubtensorModule", "SubnetIdentitiesV3") + "0800"), "the key of 0.2.15"


@pytest.mark.parametrize("name", sorted(reads.ALWAYS))
def test_each_map_that_always_has_values_is_guarded(name, monkeypatch):
    r = reads.PinnedReader(reads.Link(TR.Node().connect), Pin(TR.HEAD, TR.h(TR.HEAD)))
    reads.GUARD_FROM[0] = TR.HEAD
    keys = [reads.prefix(*name.split(".")) + f"{n:04x}" for n in range(reads.LEAST)]
    for filled in ({}, {keys[3]: b"\x01"}):
        got = {k: filled.get(k) for k in keys}
        if filled:
            r._guard(got)
        else:
            with pytest.raises(Lost, match=f"{name} is empty for all 50"):
                r._guard(got)


# ---------------------------------------------------------------- in the service
@pytest.fixture(params=BOTH)
def w(request, tmp_path):
    world = World(connect(request.param), tmp_path)
    for n in world.state.netuids[1:]:
        world.state.pool[n]["protocol"] = 400_000 * RAO
    world.svc.form = F.ChainForm(KNOWN)
    world.now_form = dict(KNOWN)
    return world


def upgrade(w, monkeypatch, spec=601, **change):
    monkeypatch.setattr(F, "described", lambda _sub, _h: "x")
    monkeypatch.setattr(F, "forms", lambda _meta: {k: v for k, v in KNOWN.items() if k not in change.get("gone", ())})
    w.chain.specs[w.chain.head + 1] = spec


@pytest.mark.parametrize("name", ["SubtensorModule.SubnetProtocolAlpha", "SubtensorModule.Lock", "api:StakeInfoRuntimeApi.get_stake_info_for_coldkeys"])
def test_a_value_every_score_needs_is_gone_the_last_scores_stay_and_a_message_names_it(w, monkeypatch, name):
    upgrade(w, monkeypatch)
    assert w.step(deep=True) and "as we know them" in w.svc.form.note
    before, online = w.view(1), w.live()
    upgrade(w, monkeypatch, 602, gone=(name,))
    for _ in range(4):
        assert w.step(blocks=5, seconds=120) is False
        w.svc.care()
    assert w.live() == online and w.view(1) == before and w.source.store.cursor()[0] == w.chain.head, "the events go on"
    assert name.removeprefix("api:") in w.alerts.open()["values"].text and any("The chain gives a value in another form" in t for t in w.sent)
    upgrade(w, monkeypatch, 603)
    assert w.step(blocks=5, seconds=120) and w.live()["block"] == w.chain.head
    w.svc.care()
    assert "values" not in w.alerts.open()


def test_a_value_of_the_hour_is_gone_and_the_scores_go_on(w, monkeypatch):
    upgrade(w, monkeypatch, gone=("SubtensorModule.ChildkeyTake",))
    assert w.step(deep=True) and w.step() and w.live()["block"] == w.chain.head
    w.svc.care()
    assert "ChildkeyTake (Owner cut lock and Core flow keep their last value)" in w.alerts.open()["values"].text


def test_the_price_answer_is_gone_and_the_prices_come_from_the_pools(w, monkeypatch):
    upgrade(w, monkeypatch, gone=("api:SwapRuntimeApi.current_alpha_price_all",))
    assert w.step(deep=True) and w.step()
    p = w.svc.outcome.state.pools[1]
    assert p.price_rao == round(p.tao_in * 10**9 / p.alpha_in) and w.live()["block"] == w.chain.head
    w.svc.care()
    assert "worked out from the pools instead" in w.alerts.open()["values"].text
