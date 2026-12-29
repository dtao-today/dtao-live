"""The wallet part of one subnet's contract file, from the check rows of the four Results: the wallet table, the lock and holder lists of
Rug risk and Owner alpha lock, the Owner flow rows and the backer rows. A wallet's amounts are always the Result's own rows, so the table
adds up to the checks. Labels of known third parties come from the old contract by address; amounts never do."""
from __future__ import annotations
LINES = ("sold_by_others", "sold_by_former_owner", "sent_to_exchanges")      # the lines of Owner flow beside the owner side's own trades
