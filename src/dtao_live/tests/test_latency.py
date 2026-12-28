"""How long something takes from the chain to the site."""
from __future__ import annotations

from dtao_live.latency import LEAST, LIMIT_S, Latency


def test_the_median_of_the_last_hour_counts():
    x = Latency()
    for i in range(5):
        x.add("scores", i, 9000)
    for i in range(5):
        x.add("scores", 5000 + i, 60 + i)
    assert x.medians(5010) == {"scores": (62, 64, 5)} and x.words(5010) == {"scores": "62 s, longest 64 s, 5 times"} and x.medians(10_000) == {}


def test_it_is_told_when_half_of_the_uploads_are_late():
    x = Latency()
    for i in range(LEAST - 1):
        x.add("prices", i, LIMIT_S["prices"] + 60)
    assert x.slow(10) is None                                         # too few to say anything
    x.add("prices", 10, 20 if LEAST > 3 else LIMIT_S["prices"] + 60)
    assert x.slow(11) == "Prices take 5 minutes (planned are at most 4)"
    for i in range(LEAST):
        x.add("prices", 12 + i, 20)
        x.add("hour", 12 + i, 10**6)                                  # only measured
    assert x.slow(40) is None
    assert x.old(40, 30) is None and x.old(1000, None) is None and x.old(1000, 100) == "No new live.json for more than 12 minutes"      # so slow that there is nothing to measure
