"""How much of a lock is releasing, as a word behind its share in the hint of Owner alpha lock."""
from __future__ import annotations

SMALL = 1.0          # TAO: a releasing lock of the owner side worth this or less has no word


def releasing_word(releasing: float, locked: float, tao: float | None = None) -> int:
    """0 none, 1 partly (from 1%), 2 mostly (from half), 3 releasing (from 99%), from the exact alpha; tao: what the owner side's lock is worth"""
    if locked <= 0 or tao is not None and tao <= SMALL:
        return 0
    part = releasing / locked
    return 0 if part < .01 else 1 if part < .5 else 2 if part < .99 else 3
