"""The release icon beside Owner alpha lock: it shows from 1% of the owner side's locked alpha, and its hint says how much unlocks per day, in alpha and τ.
No value, grade or sort key changes; the small amounts stay in the lock hint and on the subnet page.

The alpha per day is the figure of the line "Releasing … α, about … α/day now" in the lock hint, for the owner side alone; its τ is at the price of the table."""
from __future__ import annotations

FROM = 0.01                                   # share of the owner side's locked alpha, exact; the share in the file is rounded
