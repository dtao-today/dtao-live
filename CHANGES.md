# Differences from the backend of dtao.today

The backend of the site, release 0.2.15, has the same code for rules, scores, chain reads, events and the service as this repository,
together with the parts that belong to the site alone. The differences:

- **Installation:** `bootstrap.py` makes the whole past from public sources, and `docker/` runs everything in containers. The
  lists of miners are made on your machine and not shipped.
- **Added:** `sqd.py`, `recompute.py`, `report.py`, the local page, a limit for requests a second (`calls_s`), and the short test
  (`past.py`, `docker/dtao.sh start --short`).
- **Removed:** unused code for manual decisions, since all links come from the rules. Also the page builder and the design of the
  site, and the installer of its host.

## Release 0.2.15, December 2026

In the scoring code:

- **Locks that move with their alpha** (rule book 7.2, 10.14). Owner cut lock follows a lock and no longer the wallet. A lock that the owner
  side made stays its lock when the locked alpha goes to somebody else, for example in a sale outside the pool: while it is locked it counts
  as locked, and what is released is the owner side's own release. A lock that arrives at the owner side with alpha is never a new one. A
  payout of locked alpha to a miner ends it. The table `lock_move` (migration 015) holds these moves; the installation reads them in the new
  step "locks".
- **The owner's hotkey on old days.** What the chain held back of the miner rewards of an owner's hotkey counted as paid to outside miners
  when that owner has sold the subnet since. It concerned old days of seven subnets, and Core flow alone.
- **The scores go on after an upgrade of the chain** and after an event the program doesn't know. Before, they waited for a second node or a
  person. Now there is a message, and with a second node the first 600 blocks are compared. An event that has more fields than we know
  is read without them. The daily check and a difference to SQD stop nothing any more either; the check is repeated until it is clean.
- **The amount of an alpha transfer** in the subnet files was its value in TAO. Now it is the alpha that the receiver got.
- **Too many subnets with a problem** no longer stop the files. Each of them keeps its last score. Files still wait when more than 20% of
  the pools can't be read.
- **The service ended once** when a score was due at exactly the block of the daily check. Now the score comes first.

In the installation, which the site doesn't use (`bootstrap.py`):

- **The owner's and the validators' part of new alpha before block 9,319,004.** Before that block the chain doesn't say how it splits the
  new alpha, so these parts were "not known" on all older days, and with them Owner cut lock and Core flow. Now the split comes from
  the chain's rules of that time: 18% to the owner while the subnet has its owner cut switched on, the rest in halves to miners and
  validators. Compared with the first values the chain gives, at block 9,319,004: equal on all 128 subnets.
- **What the chain sold for root stakers before block 8,765,683.** Until then the chain sold these dividends in every block and not through
  baskets. The installation counted 0. Now it reads the chain's own counters each hour. Compared with the site's exact values on all 3,711
  days of subnets up to there: 29,407 of 29,408 TAO, at most 4.6 TAO of difference on one day.
- **The step "check"** stopped on every installation of the whole past: until block 8,765,682 the chain had an event of an older form
  (RootClaimed without an amount), and SQD writes its account in another way than the node. Now both are compared by what they say.
- **The list of miners:** a wallet that registered on a subnet soon after an owner gave it its first TAO, and whose coldkey was swapped
  later, was missing in that list, and so was its link to the owner. At least one wallet was affected, on SN89. Now the registration is
  listed under the key the wallet had at that time.

In the tests: no test can open the folders of a running service any more.

## Release 0.2.14, 27 December 2026, on the site only

It was never in this repository by itself. All of it is in 0.2.15.

In the scoring code:

- **Contracts a payment router pays into** (rule book 7.1, 10.8). Such a contract is on the owner side. Once it has paid 10 or more
  outside wallets, what the router sends into it counts as paid out to miners at that moment, and what another wallet of the owner
  side sends into it counts as sold. What it sends back to the owner side is taken off again. The whole balance counts in Rug risk.
  Today only SN75 has such a contract. It was named in a list before; now the rule finds it, and the list is gone.
- **Payouts to a miner whom the owner side also paid otherwise** counted nowhere. Now they are "Paid out to miners". It changed days on
  SN8, SN51, SN68, SN89 and SN107.
- **One miner reward belongs to one wallet.** On subnets with two mechanisms the days that came with the site's release gave some
  rewards of the second one to a wrong wallet. This repository never shipped these days.
- **A start ends only what is left of its own service.** It looked for a session that still held the writer's lock in the whole Postgres
  server. A second installation in another database of the same server was ended by it, also by the tests.

**If you installed an earlier version:** the repository has a new address and its history begins anew, so `git pull` doesn't work this time.
Keep a copy of your `.env`. In the old folder: `docker/dtao.sh remove`. It deletes the installation with its data. Then clone the new
address, put your `.env` there, and `docker/dtao.sh start`, or `start --short` for a short test.

- A whole installation needs this, because on days before block 9,319,004 its parts of new alpha are "not known".
- A short test has no wrong days, but it was made before there was the step "locks".
