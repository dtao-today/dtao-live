"""The 180-day view of Owner flow and Core flow shows a month of its window: x 30 / its days, as the scorer gives it (flow_path.py). A window of fewer than 30 days of a new subnet is not
turned into a month: the plain figure since trading started, in %, in τ and for sorting (score_rows gives no monthly value then, so all follows)."""
from __future__ import annotations

FULL = 30                                                    # days: a month


def scaled(days: float, new: bool, traded: bool = True) -> bool:
    """A subnet that does not trade yet has a plain 0% either way. One that has a score keeps the value the score was made from, whatever its window"""
    return days >= FULL or not new or not traded
