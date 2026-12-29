"""Nodes.aside and within(): a read that can wait never holds up the service and never costs a node its place"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from dtao_live import all_hotkeys
from dtao_live import nodes as N
from dtao_live.all_hotkeys import AllHotkeys
from dtao_live.reads import Pin, PinnedReader, ReadError

HASH = "0x" + "ab" * 32


@pytest.fixture
def silent(monkeypatch):
    """two real connectors to nodes that take the connection and never answer; the clock is ours"""
    now = [1000.0]
    clock = SimpleNamespace(monotonic=lambda: now[0], time=lambda: now[0], sleep=lambda s: now.__setitem__(0, now[0] + s))
    monkeypatch.setattr(N, "time", clock)
    asked = []

    class Client:
        def __init__(self, url, retry_timeout, max_retries):
            self.url, self.retry_timeout, self.max_retries = url, retry_timeout, max_retries
            self.ws = SimpleNamespace(close=lambda: None)

        def rpc_request(self, method, _params):
            asked.append((self.url, method, self.retry_timeout, self.max_retries))
            now[0] += self.retry_timeout * self.max_retries
            raise TimeoutError("timed out")

        def close(self):
            pass
    import async_substrate_interface.sync_substrate as lib
    monkeypatch.setattr(lib, "SubstrateInterface", Client)
    nodes = N.Nodes([N.Node(x, N.connector(f"ws://{x}.example:9944", 60.0)) for x in ("own", "backup")], clock=lambda: now[0])
    for n in nodes.nodes:
        n.head, n.good_polls = 100, 5
    nodes.active = nodes.nodes[0]
    return nodes, now, asked


def test_a_silent_node_costs_seconds_and_keeps_its_place(silent):
    nodes, now, asked = silent
    a = AllHotkeys()
    a.on = {1: ["old"]}

    def step():
        with N.within(all_hotkeys.WAIT_S):
            return a.step(lambda fn: nodes.aside(100, "all hotkeys", lambda node: fn(PinnedReader(node.link(), Pin(100, HASH)))), lambda: now[0])
    t0 = now[0]
    assert not step()
    assert 0 < now[0] - t0 <= 15 and asked                                        # over both nodes and all tries
    assert [n.fails for n in nodes.nodes] == [0, 0] and [n.head for n in nodes.nodes] == [100, 100] and nodes.order(100) == nodes.nodes
    assert a.on == {1: ["old"]}
    n, t0 = len(asked), now[0]
    now[0] += all_hotkeys.RETRY_S - 10
    assert not step() and len(asked) == n
    now[0] += 11
    assert not step() and len(asked) > n


def test_other_reads_have_their_normal_patience_afterwards(silent):
    nodes, _now, asked = silent
    with pytest.raises(ReadError), N.within(5):
        nodes.aside(100, "x", lambda node: node.hash_of(5))
    asked.clear()
    with pytest.raises(ReadError):
        nodes.try_each(100, "x", lambda node: node.hash_of(5))
    assert {(wait, tries) for _u, _m, wait, tries in asked} == {(60.0, 2)}
    assert nodes.nodes[0].fails > 0                                               # this one counts


def test_the_second_node_is_asked_when_the_first_fails_at_once(silent):
    nodes, *_ = silent

    def fn(node):
        if node.name == "own":
            raise ReadError("gone")
        return node.name
    assert nodes.aside(100, "x", fn) == "backup" and nodes.nodes[0].fails == 0


# ---------------------------------------------------------------- a node that refuses because of too many requests (settings.calls_s)
@pytest.fixture
def clock(monkeypatch):
    now = [100.0]
    monkeypatch.setattr(N.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(N.time, "sleep", lambda s: now.__setitem__(0, now[0] + max(0, s)))
    return now


def refused():
    raise RuntimeError("Historical work rate limit exceeded")


def test_a_read_with_its_own_time_does_not_wait_out_the_patience(clock):
    """with 900 seconds of patience a read that may take 40 stood still for 15 minutes"""
    p = N.Pace()
    p.patience = 900.0
    with N.within(40.0), pytest.raises((RuntimeError, TimeoutError)):
        p.ask(refused)
    assert clock[0] - 100 <= 40
    at = clock[0]
    with N.within(5.0), pytest.raises(TimeoutError, match="no time left for this read"):          # all wait, longer than this read has: it is told at once and asks nothing
        p.ask(lambda: pytest.fail("asked"))
    assert clock[0] == at
    with pytest.raises(RuntimeError, match="rate limit"):                                             # without a time of its own: the whole patience, as before
        p.ask(refused)
    assert 900 <= clock[0] - at <= 1000


def test_through_the_connector_a_pause_takes_from_the_time_of_the_read(clock, monkeypatch):
    """the time left was worked out before the pause: after 30 of 40 seconds of waiting a silent node still got 40 more"""
    asked, busy = [], [2]

    class Client:
        def __init__(self, url, retry_timeout, max_retries):
            asked.append(("connect", retry_timeout, max_retries))
            self.retry_timeout, self.max_retries, self.ws = retry_timeout, max_retries, SimpleNamespace(close=lambda: None)

        def rpc_request(self, *_a):
            asked.append(("ask", self.retry_timeout, self.max_retries))
            if busy[0]:
                busy[0] -= 1
                refused()
            clock[0] += self.retry_timeout * self.max_retries                                         # silent from now on
            raise OSError("timed out")
    import async_substrate_interface.sync_substrate as lib
    monkeypatch.setattr(lib, "SubstrateInterface", Client)
    monkeypatch.setattr(N, "_pace", N.Pace())
    N._pace.patience = 900.0
    connect = N.connector("ws://x.example:9944", 60.0)
    t0 = clock[0]
    with N.within(40.0), pytest.raises(RuntimeError, match="timed out"):
        connect().rpc_request("x", [])
    assert clock[0] - t0 <= 40 and asked == [("connect", 40.0, 1), ("ask", 40.0, 1), ("ask", 30.0, 1), ("ask", 10.0, 1)]     # pauses of 10 and 20 seconds
    asked.clear()
    N._pace._next = clock[0] + 25                                                                    # the connection itself waits too
    with N.within(40.0):
        connect()
    assert asked == [("connect", 15.0, 1)]


def test_a_node_that_refuses_is_told_once_a_minute_with_the_count(clock, caplog):
    p = N.Pace()
    p.patience = 900.0
    with caplog.at_level("INFO", logger=N.log.name), pytest.raises(RuntimeError):
        p.ask(refused)
    said = [r.getMessage() for r in caplog.records]
    assert 10 <= len(said) <= 16 and "times since" not in said[0] and any("times since the last line like this" in x for x in said[1:])
