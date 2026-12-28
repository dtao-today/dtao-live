"""How amounts are written, the same everywhere: millions from 1,000k on, a plain "0%" where a value rounds to 0, the line under Owner flow and Core flow, and the hint of the
Mcap as a sum"""
from __future__ import annotations


def supply(issued: float, pool: float, burned: float, chain: float, lent: float, loan: float) -> list[str]:
    """the amounts of the hint, in alpha: all in one unit with the same decimals, and the rows add up as they are shown: what rounding leaves over goes to the largest part"""
    size, digits, unit = next(z for at, *z in ((1e6, 1e6, 2, "M"), (1e3, 1e3, 1, "k"), (0, 1, 0, "")) if issued >= at)
    step = size / 10 ** digits
    parts = [round(x / step) for x in (pool, burned, chain, lent, loan)]
    whole, held = round(issued / step), round((issued - pool - burned - chain - lent - loan) / step)
    parts[parts.index(max(parts))] += whole - held - sum(parts)
    return [f"{x * step / size:.{digits}f}{unit}" for x in (whole, *parts, held)]
