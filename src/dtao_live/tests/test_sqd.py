"""sqd.py: the pull of the past against a portal in memory that answers as the real one does: in parts, cut off, busy, or with nothing at all"""
from __future__ import annotations

import gzip
import json

import pytest

from dtao_live import sqd
from dtao_live.events_check import Later
from dtao_live.reads import ReadError

LO = sqd.FIRST + 4 * sqd.PIECE
URL, ADDED, SET = "https://sqd.example", "SubtensorModule.StakeAdded", "SubtensorModule.NeuronRegistered"


class Portal:
    """an event every third block; `faults` are the first answers"""

    def __init__(self, events=None, limit=7_000):
        self.events = events if events is not None else {n: [{"name": ADDED, "args": [str(n)], "extrinsicIndex": 1}, {"name": SET, "args": [1], "extrinsicIndex": 2}] for n in range(LO, LO + 60_000, 3)}
        self.limit, self.faults, self.asked = limit, [], []

    def __call__(self, url, body):
        q = json.loads(body)
        self.asked.append((q["fromBlock"], bool(q.get("includeAllBlocks"))))
        if self.faults and (f := self.faults.pop(0)) is not None:
            if isinstance(f, Exception):
                raise f
            return f
        names, hi = set(q["events"][0]["name"]), min(q["toBlock"], q["fromBlock"] + self.limit - 1)
        out = []
        for n in range(q["fromBlock"], hi + 1):
            got = [e for e in self.events.get(n, []) if e["name"] in names]
            if got or n == hi or q.get("includeAllBlocks"):                             # the portal always sends the header of the last block it looked at
                out.append(json.dumps({"header": {"number": n}, **({"events": got} if got else {})}))
        return ("\n".join(out) + "\n").encode()


def rows(folder, row):
    with gzip.open(folder / row["file"], "rt") as fh:
        return {int(x.split("\t")[0]): json.loads(x.split("\t")[1])["events"] for x in fh}


class Clock:
    def __init__(self):
        self.now, self.said = 0.0, []

    def sleep(self, s):
        self.now += s


def patient(portal, minutes=30):
    c = Clock()
    return sqd.Patient(portal, c.sleep, minutes * 60, lambda: c.now, lambda *a: c.said.append(a)), c


def pull(tmp, portal, n=1, **k):
    return sqd.pull_all(tmp, LO, LO + n * sqd.PIECE - 1, URL, patient(portal)[0], 0, **k)


def test_the_pieces_count_from_the_first_block():
    p = sqd.pieces(sqd.FIRST + 5, sqd.FIRST + 45_000)
    assert [(x.lo - sqd.FIRST, x.hi - sqd.FIRST) for x in p] == [(5, 19_999), (20_000, 39_999), (40_000, 45_000)]


def test_an_answer_in_parts_becomes_one_file_per_kind_of_name(tmp_path):
    portal = Portal()
    assert pull(tmp_path, portal, 2).done == 2 and len(portal.asked) == 6
    base, extra = sqd.folders(tmp_path)
    b, e = sqd.manifest(base), sqd.manifest(extra)
    assert [(c["lo"], c["hi"]) for c in b] == [(LO, LO + 19_999), (LO + 20_000, LO + 39_999)] and sqd.holes(tmp_path, LO, LO + 39_999) == []
    got, more = rows(base, b[0]), rows(extra, e[0])
    assert list(got) == sorted(n for n in portal.events if n < LO + sqd.PIECE) and got[LO][0]["args"] == [str(LO)] and b[0]["events"] == len(got)
    assert {x["name"] for v in more.values() for x in v} == {SET} and {x["name"] for v in got.values() for x in v} == {ADDED}
    assert not list(tmp_path.rglob("*.tmp"))


def test_busy_and_cut_off_answers_are_asked_again(tmp_path):
    good = Portal()(URL, json.dumps({"fromBlock": LO, "toBlock": LO + 19_999, "events": [{"name": [ADDED, SET]}]}).encode())
    portal = Portal()
    portal.faults = [Later("SQD: overloaded (HTTP 529)", 10), good[:len(good) // 2], b'{"header":{"num', None]
    assert pull(tmp_path, portal).failed == 0
    clean = Portal()
    pull(tmp_path / "other", clean)
    assert sqd.manifest(sqd.folders(tmp_path)[0]) == sqd.manifest(sqd.folders(tmp_path / "other")[0])           # the same bytes, whatever went wrong on the way


def test_a_refused_request_and_an_endless_silence_leave_nothing_behind(tmp_path):
    portal = Portal()
    portal.faults = [Later("SQD: malformed_request (HTTP 400)", 3600)]
    got = pull(tmp_path, portal)
    assert (got.done, got.failed) == (0, 1) and "malformed" in got.why and len(portal.asked) == 1
    portal = Portal()
    portal.faults = [Later("SQD: overloaded (HTTP 529)")] * 100
    got = pull(tmp_path, portal)
    assert got.failed == 1 and "no answer for 30 minutes (SQD: overloaded (HTTP 529))" in got.why
    assert sqd.holes(tmp_path, LO, LO + 19_999) == [(LO, LO + 19_999)] and not list(tmp_path.rglob("*.gz*"))


def test_nothing_is_no_proof_of_no_events(tmp_path):
    """an empty answer: the rest is asked for once more with every block header; when that is empty too the piece fails"""
    portal = Portal()
    portal.faults = [None, b""]
    assert pull(tmp_path, portal).done == 1 and [x[1] for x in portal.asked] == [False, False, True, True]
    silent = Portal()
    silent.faults = [None, b"", b""]
    assert "sent nothing" in pull(tmp_path / "b", silent).why


def test_a_block_outside_the_question_is_refused(tmp_path):
    portal = Portal()
    portal.faults = [json.dumps({"header": {"number": LO - 1}}).encode()]
    assert "sent block" in pull(tmp_path, portal).why


def test_a_stopped_pull_goes_on_and_a_longer_one_reads_its_last_piece_again(tmp_path):
    portal, told = Portal(), []
    sqd.pull_all(tmp_path, LO, LO + 29_999, URL, portal, 0, threads=1, stop=lambda: len(portal.asked) >= 1)
    first = len(sqd.manifest(sqd.folders(tmp_path)[0]))
    assert first == 1
    portal.asked.clear()
    sqd.pull_all(tmp_path, LO, LO + 29_999, URL, portal, 0, tell=lambda d, n: told.append((d, n)))
    assert sqd.holes(tmp_path, LO, LO + 29_999) == [] and told == [(2, 2)]
    portal.asked.clear()
    assert pull(tmp_path, portal, 2).done == 1 and min(portal.asked)[0] == LO + 20_000                          # the short piece became a whole one
    names = {c["file"] for c in sqd.manifest(sqd.folders(tmp_path)[0])}
    assert {f"chunks/{p.name}" for p in (tmp_path / "base/chunks").iterdir()} == names and len(names) == 2


def test_two_pulls_do_not_write_into_one_folder(tmp_path):
    with sqd.alone(tmp_path), pytest.raises(SystemExit, match="another pull"):
        pull(tmp_path, Portal())


def test_old_pieces_have_only_the_names_that_are_needed_for_the_whole_life():
    assert sqd.extra_names(sqd.Piece(1, 9), 10) == sqd.LIFE < sqd.extra_names(sqd.Piece(1, 10), 10) and not sqd.LIFE & sqd.ARCHIVE_NAMES


@pytest.mark.parametrize("second", ["the same", "another"])
def test_a_piece_with_few_events_is_read_twice(tmp_path, second):
    quiet = range(LO + 20_000, LO + 40_000)
    portal = Portal()
    portal.events = {n: v for n, v in portal.events.items() if n not in quiet or n % 60 == 0}
    pull(tmp_path, portal, 3)
    assert sqd.thin(tmp_path) == [sqd.Piece(quiet[0], quiet[-1])]
    if second == "another":
        portal = Portal()
    bad = sqd.read_twice(tmp_path, URL, portal, 0)
    assert bad == ([] if second == "the same" else [f"{quiet[0]} to {quiet[-1]}"]) and sqd.thin(tmp_path) == [] and sqd.holes(tmp_path, LO, LO + 59_999) == []


def test_a_wrong_answer_is_an_error_of_the_program(tmp_path):
    with pytest.raises(ZeroDivisionError):
        sqd.pull_all(tmp_path, LO, LO + 9, URL, lambda _u, _b: 1 // 0, 0)
    with pytest.raises(ReadError):
        list(sqd.whole(URL, LO, LO + 9, [ADDED], lambda _u, _b: b""))


def test_every_pause_is_told():
    portal = Portal()
    portal.faults = [Later("SQD: overloaded (HTTP 529)", 10)] * 8
    ask, clock = patient(portal)
    ask(URL, json.dumps({"fromBlock": LO, "toBlock": LO, "events": [{"name": []}]}).encode())
    assert [p for _why, _waited, p in clock.said] == [10, 10, 10, 10, 16, 32, 60, 60] and clock.said[-1][:2] == ("SQD: overloaded (HTTP 529)", 148)


def test_blocks_the_portal_does_not_deliver_come_from_the_node(tmp_path):
    """the portal gives a part, is silent for longer than the limit, and then answers again"""
    asked, whole = [], Portal()

    def node(n):
        asked.append(n)
        return [{"name": e["name"], "args": e["args"], "extrinsicIndex": e["extrinsicIndex"], "eventIndex": 7} for e in whole.events.get(n, [])]
    portal = Portal()
    portal.faults = [None, *[Later("SQD: overloaded (HTTP 529)", 60)] * 32]
    got = pull(tmp_path, portal, node=node)
    assert got.done == 1 and asked == list(range(LO + 7_000, LO + 7_000 + 2 * sqd.BY_NODE))                 # after the first 500 it was asked once, silent, and then it answered
    row = sqd.manifest(sqd.folders(tmp_path)[0])[0]
    pull(tmp_path / "all", whole)
    other = sqd.manifest(sqd.folders(tmp_path / "all")[0])[0]
    assert (row["node"], other["node"], row["events"]) == (1000, 0, other["events"])
    assert sqd.content(tmp_path / "base" / row["file"]) == sqd.content(tmp_path / "all/base" / other["file"])
