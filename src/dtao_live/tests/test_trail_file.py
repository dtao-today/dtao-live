"""trail_file.py: `replay` below works out every number of a file again from its transfers, trades and entries alone, as a reader would. It runs on made-up subnets here, on the cases of the rule
and on the random worlds of test_ledger_random.py."""
from __future__ import annotations

import json
import random
from collections import Counter, defaultdict
from dataclasses import replace

import pytest

from dtao_live import ledger as L, trail_file as T
from dtao_live.limits import RULES_VERSION
from dtao_live.model import RAO, Bundle, Cls, Kind, Member, SubnetId
from dtao_live.tests import test_ledger as TL, test_ledger_random as TR

IN, OUT = ("got", "start", "bought"), ("sold", "sent", "to_exchange", "ended", "home")
NOW = "2026-12-28T14:00:00Z"


def table(t: dict) -> list[dict]:
    return [dict(zip(t, x, strict=True)) for x in zip(*t.values(), strict=True)]


def wallets(doc: dict, view: str = "on") -> dict[str, dict]:
    v = doc["views"][view]["wallets"]
    return {doc["accounts"][r[0]]: dict(zip(v["fields"], r, strict=True)) for r in v["rows"]}


def replay(doc: dict, slack: int = 50) -> list[tuple]:
    """what does not fit, [] = every number of the file follows from its transfers, trades and entries. slack: rao for each step, the locks are fractions"""
    bad: list[tuple] = []
    moved, traded, name = table(doc["transfers"]), table(doc["trades"]), doc["accounts"]
    for view, v in doc["views"].items():
        acc: dict[int, Counter] = defaultdict(Counter)
        ended_rows, sums, steps = Counter(), Counter(), []
        rows = {w["wallet"]: w for w in wallets(doc, view).values()}
        keys = {k: ck for ck, w in rows.items() for k in w["keys"] if k not in rows}         # an earlier key of a wallet, also one that is used again: its acts are the wallet's
        exchanges = {ck for ck, w in rows.items() if w["role"] == "exchange"}
        for e in table(v["edges"]):
            t = moved[e["transfer"]]
            t = t | {k: keys.get(t[k], t[k]) for k in ("from", "to")}
            steps.append((t["block"], t["event"], 1, "edge", e, t))
            if e["free"] + e["locked"] > t["alpha"] + slack:
                bad.append((view, "more of the owner's than there was", e, t))
            pays, burns = T.KINDS[e["kind"]] == "miner", T.KINDS[e["kind"]] == "burn"
            if (e["ended"] != (e["free"] + e["locked"] if pays or burns else 0)) or pays != bool(e["pay"]) or e["mined"] is not None or e["used"] is not None:
                bad.append((view, "miner pay is all of a transfer or nothing, and says why", e, t))
        steps += [(x[0], x[1], 0, "entry", x, None) for x in v["entries"]]
        sales = table(v["sales"])
        for s in sales:
            at = traded[s["trade"]] if s["trade"] is not None else moved[s["transfer"]] if s["transfer"] is not None else s
            s["at"] = at["block"]
            if s["account"]:
                steps.append((at["block"], at["event"], 1, "sale", s, at))
            elif s["account"] is None:
                sums["to_exchange"] += s["alpha"]
                if s["transfer"] is None:
                    acc[s["wallet"]]["to_exchange"] += s["alpha"]
        for _block, _event, _rank, what, x, t in sorted(steps, key=lambda q: q[:3]):
            if what == "edge":
                whole, kind = x["free"] + x["locked"], T.KINDS[x["kind"]]
                if x["own"] and kind != "home":
                    sums["left"] += whole
                sums["home"] += whole if kind == "home" else 0
                sums["ended"] += x["ended"]
                if not x["own"]:
                    out = {"home": "home", "burn": "ended", "exchange": "to_exchange"}.get(kind, "sent")
                    acc[t["from"]][out] += x["free"]
                    acc[t["from"]]["sent" if kind == "exchange" else out] += x["locked"]
                if kind not in ("home", "burn"):
                    acc[t["to"]].update(got=whole, ended=x["ended"], to_exchange=x["free"] if kind == "exchange" else 0)
            elif what == "sale":
                acc[x["wallet"] if t["wallet"] not in acc else t["wallet"]]["sold"] += x["account"]
                sums["sold"] += x["account"]
            else:
                _b, _i, k, ck, other, alpha = x
                kind = T.ENTRIES[k]
                if kind in ("start", "bought"):
                    acc[ck][kind] += alpha
                    sums["left"] += alpha
                elif kind == "let_go":
                    acc[ck]["sent"] += alpha
                    sums[kind] += alpha
                elif kind == "swapped":
                    acc[other].update(acc.pop(ck, Counter()))
                else:
                    end = "home" if kind == "joined" else "ended"
                    acc[ck][end] += alpha
                    sums[end] += alpha
                    if kind == "joined" and other is not None:                   # the row stays under the key that is no wallet of its own any more
                        ended_rows.update(acc.pop(ck))
        much = slack * (len(steps) + 1)
        for ck, w in rows.items():
            if abs(sum(w[k] for k in IN) - sum(w[k] for k in (*OUT, "held", "locked"))) > much:
                bad.append((view, "a row that does not add up", name[ck], w))
        for k in (*IN, *OUT):
            if abs(sum(w[k] for w in rows.values()) - sum(a[k] for a in acc.values()) - ended_rows[k]) > much:
                bad.append((view, "the rows together", k))
            if not ended_rows:
                bad += [(view, "a row", name[ck], k, rows.get(ck, {}).get(k), a[k]) for ck, a in acc.items() if abs((rows[ck][k] if ck in rows else 0) - a[k]) > much]
        sums.update(held=sum(w["held"] for w in rows.values()), locked=sum(w["locked"] for w in rows.values()))
        bad += [(view, "the sum line", k, sums[k], x) for k, x in v["sums"].items() if abs(sums[k] - x) > much]
        if abs(v["sums"]["left"] - sum(x for k, x in v["sums"].items() if k != "left")) > much:
            bad.append((view, "the sum line does not add up", v["sums"]))
        bad += [(view, "a sale without a row", name[s["wallet"]]) for s in sales if s["wallet"] not in rows and s["wallet"] not in {o[0] for o in v["owners"]}]
        for days, line in v["lines"].items():
            if line is not None:
                got = [sum(s["tao"] for s in sales if s["line"] == i and s["at"] > line["after"]) for i in range(len(T.LINES))]
                bad += [(view, days, k, x, line[k]) for k, x in zip(T.LINES, got, strict=True) if x != line[k]]
                for ck, w in rows.items():
                    mine = [s for s in sales if s["wallet"] == ck and s["at"] > line["after"]]
                    if (sum(s["tao"] for s in mine), sum(s["alpha"] for s in mine)) != (w[f"tao_{days}"], w[f"alpha_{days}"]):
                        bad.append((view, days, "the window of a row", name[ck]))
        bad += [(view, "sold as an owner", name[ck]) for ck, w in rows.items() if w["sold_as_owner"] != sum(s["alpha"] for s in sales if s["wallet"] == ck and s["account"] == 0 and s["line"] > 1)]
        assert not exchanges & {o[0] for o in v["owners"]}
    return bad


def the_file(feeds: dict[bool, L.Feed], moves: dict, starts: dict[int, int]) -> tuple[dict, Bundle, dict]:
    """the file of a made-up subnet: the walk that writes down gives the ledger of the one that does not"""
    block, got = feeds[True].block, {on: T.walk(f) for on, f in feeds.items()}
    for on, f in feeds.items():
        plain = L.walk(f)
        assert all(getattr(plain, k) == getattr(got[on], k) for k in ("accounts", "sales", "trail", "totals", "locks"))
    now = {on: {ck for ck, terms in f.terms.items() if any(t.holds(block) for t in terms)} for on, f in feeds.items()}
    sid = SubnetId(7, 0)
    members = [Member(sid, ck, Cls.OWNER_KEY if ck in now[False] else Cls.CONTROLLED, 0) for ck in sorted(now[True])]
    members += [Member(sid, ck, Cls.ROUTER, 0) for ck in sorted(feeds[True].routers) if ck in now[True]]
    own = {}
    for ck in now[True]:                                         # as bundles.py gives them: with those of its earlier keys, and of a former owner who still holds the owner hotkey only since the change
        keys = [ck]
        for k in keys:
            keys += [x.old for x in feeds[True].rekeyed if x.new == k and x.old not in keys]
        since = max(feeds[True].again.get(k, 0) for k in keys)
        own[ck] = [replace(m, coldkey=ck) for k in keys for m in moves.get(k, ()) if k not in now[True] - {ck} and m.block >= since]
    b = Bundle(sid, block, "0x", dict(starts), "", "", None, {}, members=members, moves=own, ledgers=got)
    return T.build(b, lambda at: at[1], None, NOW, {"exchange": "Kraken"}), b, got


def world(w: TL.World, days: float = 30, on: dict | None = None, contracts: dict[str, tuple[int, int]] | None = None) -> dict:
    """the file of a made-up subnet of test_ledger.py. on = who is on the owner side with Tracing on beside the owner's own wallets; contracts = payout contract -> its 10th payout"""
    kept: list[L.Feed] = []
    linked = w.terms | (on or {})

    def walk(f: L.Feed) -> L.Ledger:
        kept.append(replace(f, linked=linked, contracts=contracts or {}))
        return T.walk(kept[-1])
    real, L.walk = L.walk, walk
    try:
        w.walk(days)
        w.terms = w.terms | (on or {})
        w.walk(days)
    finally:
        L.walk = real
    doc, _b, _got = the_file({False: kept[0], True: kept[1]}, w.moves, {30: round(days * TL.DAY) - 30 * TL.DAY, 180: 0})
    assert replay(doc) == []
    return doc


def edges(doc: dict, view: str = "on") -> list[tuple]:
    a, t = doc["accounts"], table(doc["transfers"])
    return [(T.KINDS[e["kind"]], a[t[e["transfer"]]["from"]], a[t[e["transfer"]]["to"]], (e["free"] + e["locked"]) / RAO, e["ended"] / RAO) for e in table(doc["views"][view]["edges"])]


# ---------------------------------------------------------------- one case each
def test_every_wallet_on_the_way_has_a_row_that_adds_up_also_one_that_only_holds():
    """1,000 go to A, 600 of them to B; B sells 100 and holds 500, A sends 150 home and holds 250"""
    w = TL.World()
    w.send(10, "owner", "A", 1000)
    w.send(20, "A", "B", 600)
    w.sell(30, "B", 100, 7)
    w.send(40, "A", "owner", 150)
    doc = world(w)
    a, b = (wallets(doc)[x] for x in "AB")
    assert [a[k] / RAO for k in (*IN, *OUT, "held", "locked")] == [1000, 0, 0, 0, 600, 0, 0, 150, 250, 0] and a["steps"] == 1
    assert [b[k] / RAO for k in (*IN, *OUT, "held", "locked")] == [600, 0, 0, 100, 0, 0, 0, 0, 500, 0] and (b["steps"], b["tao_30"], b["alpha_30"]) == (2, -7 * RAO, 100 * RAO)
    assert edges(doc) == [("transfer", "owner", "A", 1000, 0), ("transfer", "A", "B", 600, 0), ("home", "A", "owner", 150, 0)]
    assert {k: x / RAO for k, x in doc["views"]["on"]["sums"].items()} == dict(left=1000, sold=100, to_exchange=0, ended=0, home=150, let_go=0, held=750, locked=0)


def test_alpha_the_owner_burns_himself_is_a_transfer_and_in_the_sum_line():
    w = TL.World()
    w.send(10, "owner", L.ZERO, 21_774)
    doc = world(w)
    assert edges(doc) == [("burn", "owner", L.ZERO, 21_774, 21_774)] and not wallets(doc)
    assert doc["views"]["on"]["sums"]["left"] == doc["views"]["on"]["sums"]["ended"] == 21_774 * RAO


def test_the_sales_of_a_former_owner_before_and_after_he_left_are_told_apart():
    """he sells 50 as the owner, holds 300 at the change and sells 40 after it: both count, and only the 40 are in the sum line"""
    w = TL.World(first=[L.Term(0, 100, True)])
    w.terms["owner"] = [L.Term(100)]
    w.stakes["first"] = 300 * RAO
    w.sell(50, "first", 50, 5)
    w.sell(150, "first", 40, 4)
    doc = world(w)
    row, sales = wallets(doc)["first"], table(doc["views"]["on"]["sales"])
    assert (row["role"], row["start"] / RAO, row["sold"] / RAO, row["sold_as_owner"] / RAO, row["held"] / RAO) == ("former_owner", 300, 40, 50, 260)
    assert [(s["alpha"] / RAO, s["account"] / RAO) for s in sales] == [(50, 0), (40, 40)] and doc["views"]["on"]["sums"]["sold"] == 40 * RAO


def test_a_wallet_that_counts_only_for_its_time_as_an_owner_has_a_row():
    w = TL.World(first=[L.Term(0, 100, True)])
    w.terms["owner"] = [L.Term(100)]
    w.stakes["first"] = 0
    w.sell(50, "first", 50, 5)
    row = wallets(world(w))["first"]
    assert (row["got"], row["start"], row["sold"], row["sold_as_owner"], row["first"], row["last"], row["tao_30"]) == (0, 0, 0, 50 * RAO, 50, 50, -5 * RAO)


def pays(doc: dict, view: str = "on") -> list[tuple]:
    a, t = doc["accounts"], table(doc["transfers"])
    return [(a[t[e["transfer"]]["to"]], T.PAYS[e["pay"]], e["ended"] / RAO) for e in table(doc["views"][view]["edges"])]


def test_pay_to_a_miner_is_miner_pay_in_full_and_a_wallet_without_a_reward_gets_none():
    """M got one reward of 1 alpha: all 6,000 are pay, however little he mined. U has a UID and no reward, A is a plain wallet: their alpha is followed"""
    w = TL.World()
    w.uids["M"], w.mined["M"] = 0, lambda _b: RAO
    w.uids["U"], w.mined["U"] = 0, lambda _b: 0
    for block, ck, x in ((10, "M", 3000), (20, "M", 3000), (30, "U", 700), (40, "A", 500)):
        w.send(block, "owner", ck, x)
    w.sell(50, "M", 100, 1)
    w.sell(60, "U", 100, 1)
    doc = world(w)
    rows = wallets(doc)
    for view in ("off", "on"):
        assert pays(doc, view) == [("M", "miner", 3000), ("M", "miner", 3000), ("U", "", 0), ("A", "", 0)]
    assert [(rows[k]["role"], rows[k]["got"] / RAO, rows[k]["ended"] / RAO, rows[k]["held"] / RAO, rows[k]["steps"]) for k in "MUA"] == [
        ("miner", 6000, 6000, 0, 1), ("other", 700, 0, 600, 1), ("other", 500, 0, 500, 1)]
    assert [doc["accounts"][x] for x in doc["views"]["on"]["sales"]["wallet"]] == ["U"], "what a miner sells of his pay is his own"


def test_what_the_owners_lock_carries_to_a_miner_is_pay_too():
    w = TL.World()
    w.mined["M"] = lambda _b: RAO
    for ck in ("owner", "M"):
        w.lock(1, ck, 1, "mode")
    w.lock(5, "owner", 400)
    w.send(10, "owner", "M", 1000, locked=400)
    doc = world(w)
    e, row = table(doc["views"]["on"]["edges"])[0], wallets(doc)["M"]
    assert [round(e[k] / RAO) for k in ("free", "locked", "ended")] == [600, 400, 1000] and [round(row[k] / RAO) for k in ("got", "ended", "held", "locked")] == [1000, 1000, 0, 0]


def test_a_contract_from_its_tenth_wallet_on_in_both_views():
    """The owner puts 100 into C, C pays 30 to its 10th wallet at block 20: the 70 that lay in it are miner pay at that event. What the owner sends in later is pay when it goes in, and what C pays
    out or sends back after that is in no account"""
    w = TL.World()
    w.mined["W"] = lambda _b: 0
    w.send(10, "owner", "C", 100)
    w.send(20, "C", "W", 30)
    tenth = 20, w.moves["C"][-1].event_idx
    w.send(30, "owner", "C", 50)
    w.send(40, "C", "V", 60)
    w.send(50, "C", "owner", 5)
    doc = world(w, on={"C": [L.Term(0)]}, contracts={"C": tenth})
    off, on = (wallets(doc, v) for v in ("off", "on"))
    paid_in = {v: [(T.ENTRIES[x[2]], doc["accounts"][x[3]], x[5] / RAO) for x in doc["views"][v]["entries"]] for v in ("off", "on")}
    assert paid_in == {"off": [("paid_in", "C", 70)], "on": [("start", "C", 70), ("paid_in", "C", 70)]}
    assert [x for x in pays(doc) if x[1]] == [x for x in pays(doc, "off") if x[1]] == [("C", "contract", 50)]
    assert {k: off["C"][k] / RAO for k in ("got", "start", "sent", "ended", "held")} == dict(got=150, start=0, sent=30, ended=120, held=0)
    assert {k: on["C"][k] / RAO for k in ("got", "start", "sent", "ended", "held")} == dict(got=50, start=70, sent=0, ended=120, held=0)
    assert off["C"]["role"] == on["C"]["role"] == "contract" and "V" not in off and "V" not in on and off["W"]["held"] == on["W"]["held"] == 30 * RAO
    assert doc["views"]["on"]["sums"]["ended"] == doc["views"]["off"]["sums"]["ended"] == 120 * RAO


def test_what_somebody_else_put_into_a_payout_contract_is_let_go_when_it_leaves():
    """A got 200 from the owner and puts 100 of it into C after its 10th payout: that is no pay of the owner side. C sends 60 to V: they are not followed any more, 40 are still there"""
    w = TL.World()
    w.send(5, "owner", "C", 30)
    w.send(6, "C", "W", 30)
    tenth = 6, w.moves["C"][-1].event_idx
    w.send(10, "owner", "A", 200)
    w.send(20, "A", "C", 100)
    w.send(30, "C", "V", 60)
    doc = world(w, on={"C": [L.Term(0)]}, contracts={"C": tenth})
    off, sums = wallets(doc, "off"), doc["views"]["off"]["sums"]
    assert {k: off["C"][k] / RAO for k in ("got", "sent", "ended", "held")} == dict(got=130, sent=90, ended=0, held=40) and "V" not in off
    assert [(T.ENTRIES[x[2]], doc["accounts"][x[3]], doc["accounts"][x[4]], x[5] / RAO) for x in doc["views"]["off"]["entries"]] == [("let_go", "C", "V", 60)]
    assert {k: x / RAO for k, x in sums.items()} == dict(left=230, sold=0, to_exchange=0, ended=0, home=0, held=170, locked=0, let_go=60)
    assert doc["views"]["on"]["sums"]["let_go"] == 0 and wallets(doc)["A"]["home"] == 100 * RAO, "with Tracing on C is the owner's own"


def test_a_deposit_at_an_exchange_stands_with_its_sender_and_names_the_exchange():
    w = TL.World()
    w.send(10, "owner", "A", 500)
    w.send(20, "A", "exchange", 200)
    w.send(30, "owner", "exchange", 100)
    doc = world(w)
    rows, place = wallets(doc), doc["accounts"].index("exchange")
    assert doc["names"] == {str(place): "Kraken"} and rows["exchange"]["role"] == "exchange"
    assert (rows["A"]["to_exchange"] / RAO, rows["exchange"]["got"] / RAO, doc["views"]["on"]["sums"]["to_exchange"] / RAO) == (200, 300, 300)
    got = {doc["accounts"][s["wallet"]]: (s["trade"], s["account"], doc["transfers"]["block"][s["transfer"]]) for s in table(doc["views"]["on"]["sales"])}
    assert got == {"A": (None, None, 20), "owner": (None, None, 30)}


def test_what_a_payment_router_pays_out_is_pay_and_only_the_owners_part_of_it_with_tracing_off():
    """the owner puts 1,000 into the router R, which buys 300 and pays 1,500 to A. Off: R is another wallet, 1,000 of the 1,500 are the owner's. On: R is the owner side, all of it is"""
    w = TL.World()
    w.routers = {"R"}
    w.send(10, "owner", "R", 1000)
    w.buy(20, "R", 300)
    w.send(30, "R", "A", 1500)
    w.sell(40, "A", 1500, 9)
    doc = world(w, on={"R": [L.Term(0)]})
    off, on = (wallets(doc, v) for v in ("off", "on"))
    assert edges(doc, "off") == [("router", "owner", "R", 1000, 0), ("miner", "R", "A", 1000, 1000)] and pays(doc, "off")[-1] == ("A", "router", 1000)
    assert edges(doc) == [("miner", "R", "A", 1500, 1500)] and pays(doc) == [("A", "router", 1500)]
    assert (off["R"]["role"], off["R"]["got"] / RAO, off["R"]["sent"] / RAO, off["R"]["held"]) == ("router", 1000, 1000, 0) and "R" not in on
    assert [(x["A"]["role"], x["A"]["ended"] / RAO, x["A"]["held"], x["A"]["sold"]) for x in (off, on)] == [("other", 1000, 0, 0), ("other", 1500, 0, 0)]


def test_an_owners_lock_in_another_wallet_and_a_key_swap():
    w = TL.World()
    for ck in ("owner", "A"):
        w.lock(1, ck, 1, "mode")
    w.lock(5, "owner", 400)
    w.send(10, "owner", "A", 1000, locked=400)
    w.swap(20, "A", "B")
    w.sell(30, "B", 100, 1)
    doc = world(w)
    row = wallets(doc)["B"]
    assert "A" not in wallets(doc) and [doc["accounts"][k] for k in row["keys"]] == ["A"]
    assert (row["got"] / RAO, row["sold"] / RAO, row["held"] / RAO, round(row["locked"] / RAO)) == (1000, 100, 500, 400)


def test_a_wallet_that_joins_the_owner_side_is_home_and_keeps_its_row():
    w = TL.World()
    w.send(10, "owner", "A", 1000)
    w.sell(20, "A", 100, 1)
    doc = world(w, on={"A": [L.Term(50)]})
    on, off = wallets(doc)["A"], wallets(doc, "off")["A"]
    assert (on["role"], on["sold"] / RAO, on["home"] / RAO, on["held"]) == ("controlled", 100, 900, 0) and (off["home"], off["held"] / RAO) == (0, 900)
    assert T.LINES[table(doc["views"]["on"]["sales"])[0]["line"]] == "own_sold", "all its trades are the owner side's own now, and its account knows the sale too"


# ---------------------------------------------------------------- the file as a whole
def test_the_top_of_a_file_and_a_subnet_where_nothing_ever_left():
    doc = world(TL.World())
    assert (doc["schema"], doc["netuid"], doc["registered"], doc["block"], doc["time"], doc["rules"]) == (1, 7, 0, 30 * TL.DAY, NOW, RULES_VERSION)
    assert [doc["accounts"][o[0]] for o in doc["views"]["on"]["owners"]] == ["owner"] and not wallets(doc) and not doc["transfers"]["block"]
    assert set(doc["views"]["on"]["sums"].values()) == {0}


def test_the_form_the_page_reads():
    """columns and lists may grow at the end; another change needs a new SCHEMA and an answer of the page"""
    assert T.KINDS == ("transfer", "home", "exchange", "burn", "miner", "router", "protocol") and T.ENTRIES == ("start", "bought", "joined", "swapped", "burned", "taken", "paid_in", "let_go")
    assert T.PAYS == ("", "miner", "router", "contract")
    assert T.LINES == ("own_bought", "own_sold", "sold_by_others", "miner_pay_above_earnings_sold", "sold_by_former_owner", "sent_to_exchanges")
    assert [T.LINES.index(x) for x in ("sold_by_former_owner", "sent_to_exchanges")] == [4, 5] and {x.value for x in L.Line} <= set(T.LINES), "a place stays when a line of the ledger goes"
    assert T.WALLET == ("wallet", "role", "keys", "got", "start", "bought", "sold", "sent", "to_exchange", "ended", "home", "held", "locked", "first", "last", "steps", "tao_30", "tao_180",
                        "alpha_30", "alpha_180", "sold_as_owner")
    doc = world(TL.World())
    assert list(doc) == ["schema", "netuid", "registered", "block", "time", "rules", "names", "accounts", "transfers", "trades", "views"]
    assert list(doc["transfers"]) == ["block", "event", "extrinsic", "from", "to", "alpha"] and list(doc["trades"]) == ["block", "event", "extrinsic", "wallet", "buy", "alpha", "tao"]
    v = doc["views"]["on"]
    assert list(v) == ["wallets", "owners", "edges", "entries", "sales", "sums", "lines"] and list(v["edges"]) == ["transfer", "free", "locked", "ended", "mined", "used", "kind", "own", "pay"]
    assert list(v["sales"]) == ["trade", "transfer", "wallet", "alpha", "tao", "line", "account", "block"]


def test_without_a_ledger_the_view_says_why():
    b = Bundle(SubnetId(7, 0), 100, "0x", {}, "", "", None, {}, missing={"ledger": "the pool is not read"})
    assert T.build(b, lambda _at: None)["views"]["on"] == {"why_null": "the pool is not read"}


def test_the_replay_finds_a_wrong_number():
    w = TL.World()
    w.send(10, "owner", "A", 1000)
    w.sell(20, "A", 100, 1)
    doc = world(w)
    for change in (lambda d: d["views"]["on"]["wallets"]["rows"][0].__setitem__(3, 999 * RAO), lambda d: d["views"]["on"]["sums"].update(left=1), lambda d: d["views"]["on"]["sales"]["account"].__setitem__(0, 0),
                   lambda d: d["views"]["on"]["edges"]["free"].__setitem__(0, 900 * RAO), lambda d: d["views"]["on"]["lines"]["30"].update(sold_by_others=0)):
        d = json.loads(json.dumps(doc))
        change(d)
        assert replay(d)


@pytest.mark.parametrize("seed", range(4))
def test_the_files_of_random_worlds_add_up_and_hold_the_lines_of_owner_flow(seed: int):
    rng, seen = random.Random(1000 + seed), Counter[str]()
    for n in range(150):
        cfg, ev, block = TR.gen(rng)
        feeds = {on: TR.feed(1 + on, cfg, ev, TR.Ref(1 + on, cfg).run(ev, block).stakes, block) for on in (False, True)}
        moves = {w: list(feeds[True].moves(w)) for e in ev for w in (e.get("w"), e.get("src"), e.get("dst")) if w}
        for m in [m for x in moves.values() for m in x if m.kind is Kind.XFER_OUT]:                      # the chain's events have both ends; the feed of that file only the sender's
            moves[m.peer].append(replace(m, coldkey=m.peer, kind=Kind.XFER_IN, peer=m.coldkey))
        for x in moves.values():
            x.sort(key=lambda m: (m.block, m.event_idx))
        # one wallet in three that sends is a payout contract from one of its payouts on, often the first
        outs = {w: [(m.block, m.event_idx) for m in x if m.kind is Kind.XFER_OUT and m.alpha and m.block <= block] for w, x in sorted(moves.items()) if w not in feeds[True].routers}
        contracts = {w: rng.choice([x[0], rng.choice(x)]) for w, x in outs.items() if x and rng.random() < 1 / 3 and w not in feeds[True].exchanges}
        # and a router's sign is complete from the start or only later, also after the contract it pays into had its 10th wallet
        signs = {r: rng.choice([0, 0, rng.choice([e["block"] for e in ev])]) for r in sorted(feeds[True].routers)}
        seen["a router with a later sign before a contract"] += sum(m.peer in contracts and m.block < signs[r] and (m.block, m.event_idx) < contracts[m.peer] for r in signs for m in moves.get(r, ()) if m.kind is Kind.XFER_OUT)
        feeds = {on: replace(f, linked=feeds[True].terms, contracts=contracts, routers=signs, moves=lambda ck, all_=moves: all_.get(ck, ())) for on, f in feeds.items()}
        try:
            doc, b, got = the_file(feeds, moves, {30: max(block - 216_000, 0), 180: 0})
        except L.Unknown:
            continue
        assert replay(json.loads(json.dumps(doc)), 5000) == [], (seed, n)
        seen.update(T.PAYS[x] for v in doc["views"].values() for x in v["edges"]["pay"])
        seen.update(T.ENTRIES[x[2]] for v in doc["views"].values() for x in v["entries"])
        for on, view in ((False, "off"), (True, "on")):
            for days, after in ((30, max(block - 216_000, 0)), (180, 0)):
                line = doc["views"][view]["lines"][str(days)]
                assert [line[x.value] for x in L.Line] == [-sum(s.tao for s in got[on].sales if s.line is x and s.block > after) for x in L.Line]
                for kind, name in ((Kind.BUY, "own_bought"), (Kind.SELL, "own_sold")):
                    ours = {m.coldkey for m in b.members if on or m.cls is Cls.OWNER_KEY}
                    assert abs(line[name]) == sum(m.tao for ck in ours for m in b.moves[ck] if m.kind is kind and m.block > after)
    assert min(seen[x] for x in ("", "miner", "router", "contract", "start", "paid_in")) > 1 and seen["let_go"], seen
