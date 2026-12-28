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
