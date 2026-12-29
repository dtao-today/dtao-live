"""How long something on the chain takes until it is on the site: measured at every upload, shown on the status page, told when it is too long.

  prices   from the time of the block to prices.json online
  scores   an owner's trade, transfer or lock: from its block to live.json with the score. A trade can be in any block since the last score block, so this is
           the age of the block in the middle between the two
  page     the same for the file of a subnet whose owner side acted, from the block of the act
  hour     from the hour block to the end of the hourly update that shows it

The steps of a score (from the time of its block): stored, begun, then the seconds of its parts."""
from __future__ import annotations

from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass, field
from statistics import median

HOUR_S = 3600
LEAST = 3                                     # so many uploads in the hour before anything is said: the slower it is, the fewer there are
OLDEST_S = 720                                # so old the last live.json may get; after 15 minutes the page says itself that its numbers are old
LIMIT_S = {"prices": 240, "scores": 360, "page": 420}
NAMES = {"prices": "Prices", "scores": "Scores after an owner's trade or lock", "page": "Subnet pages after an owner's trade or lock"}


@dataclass
class Latency:
    rows: dict[str, deque[tuple[float, float]]] = field(default_factory=dict)          # kind -> (when, seconds)

    def add(self, kind: str, now: float, seconds: float) -> None:
        self.rows.setdefault(kind, deque(maxlen=400)).append((now, seconds))

    def steps(self, now: float, steps: Mapping[str, float]) -> None:
        for k, s in steps.items():
            self.add(f"step {k}", now, s)

    def medians(self, now: float) -> dict[str, tuple[int, int, int]]:
        """kind -> (median, longest, number) of the last hour, in seconds"""
        out = {}
        for k, all_ in list(self.rows.items()):
            if x := [s for t, s in list(all_) if now - t <= HOUR_S]:
                out[k] = round(median(x)), round(max(x)), len(x)
        return out

    def slow(self, now: float) -> str | None:
        """for the owner's summary: what took longer than promised, half of the time in the last hour"""
        late = [f"{NAMES[k]} take {mid / 60:.0f} minutes (planned are at most {LIMIT_S[k] // 60})" for k, (mid, _most, n) in self.medians(now).items()
                if k in LIMIT_S and n >= LEAST and mid > LIMIT_S[k]]
        return "; ".join(late) or None

    @staticmethod
    def old(now: float, last: float | None) -> str | None:
        """for the owner's message. last: when live.json went up, None = none was expected"""
        return None if last is None or now - last <= OLDEST_S else "No new live.json for more than 12 minutes"

    def words(self, now: float) -> dict[str, str]:
        """for the status page"""
        return {k: f"{mid} s, longest {most} s, {n} times" for k, (mid, most, n) in self.medians(now).items()}
