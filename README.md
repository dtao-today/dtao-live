# dtao-live

**See which owners lock alpha and which sell.**

dTao Today gives alpha holders one score per subnet: how aligned its owner is with them. It's open source on-chain forensics for the community, with a transparent methodology and numbers anyone can check.

Visible alignment gives owners a reason to lock more and sell less. Aligned owners and holders win together.

Aligned means the owner **builds for the long term and wins when alpha and TAO holders win**: keeps a large share of alpha locked,
sells little on the market, and gets liquidity OTC, by selling locked alpha or the whole subnet.

Intent can't be read from a chain. This program measures whether an owner's behaviour on the Bittensor chain fits that definition.
It is the program behind the scores of [dtao.today](https://dtao.today). It is for holders of alpha and TAO, for subnet owners,
and for anyone who wants to check those scores or run them on a machine of their own.

Why the owner's behaviour matters to a holder: the owner earns part of the subnet's new alpha and decides what to do with it.
Alpha sold in the pool takes TAO out of it and lowers the price for everyone who holds alpha. Alpha that stays locked can't be
sold there, and it can pass to a buyer with its lock.

## What the program does

It reads every finalized block and keeps the events in a Postgres database. From them it works out four checks for every subnet and
writes them as JSON files. Everything comes from the chain. No wallet is linked by hand; two short lists of accounts are named under
Limits.

- Method in plain words: https://dtao.today/methodology
- Exact chain reads and formulas: https://dtao.today/agents.md
- All rules, numbered: [RULES_FINAL_7_0.md](src/dtao_live/RULES_FINAL_7_0.md). The code names them, for example "RULES 10.22".

## The four checks

| Check | Question |
|---|---|
| **Rug risk** | How far would the price fall if the owner side sold everything it can? |
| **Owner flow** | Is the owner's alpha being sold? |
| **Owner alpha lock** | How much alpha did the owner side and backers lock? |
| **Owner cut lock** | Does the owner side lock the new alpha it earns, within 30 days? |

Each check gets a grade from 0 to 10. The score is the weakest one: 8 to 10 is Aligned, 5 to 7 Mixed, 0 to 4 At risk. Without locks a
subnet has at most a 4, and only Rug risk or Owner flow can bring it below 4. Every score exists for 30 and for 180 days, and in two views:
with Linked wallet tracing on or off. With Tracing on, wallets linked to the owner and large holders count too. With Tracing off, only the
owner's wallets and backers count. Alpha that leaves the owner's wallets is followed either way, through any number of wallets, until it is
sold: its sale counts in Owner flow. Alpha sent to a listed exchange counts as sold; what the owner pays a miner counts as sold in Core flow.

## Run it

**State (January 2027):** the scoring code is that of release 0.2.22 of the backend of dtao.today ([CHANGES.md](CHANGES.md)).
The short test ran through twice, on 26 December 2026 with the code of 0.2.13 and on 28 December with that of 0.2.15 ([what came out](INSTALL.md#a-short-test-first)). The
steps for the whole past ran one by one on 27 December, some of them with helper scripts and parts of them with earlier code
([what ran how](INSTALL.md#the-whole-past-so-far)). In one go, with this version, or in containers nothing has been run yet.
[Reports](https://github.com/dtao-today/dtao-live/issues) are welcome.

[INSTALL.md](INSTALL.md): one command on a machine with Docker. It needs no key from us, and all files it needs are in this repository. The past comes from the free
[SQD](https://sqd.dev) portal and an archive node; that takes hours to days. Every link of a present owner comes out of the rules on your machine. The
linked wallets of former owners up to block 9,818,417 come in a file (45 wallets on 7 subnets, see [Limits](#limits)); we found them by the same rules.

There is a **short test** first: `docker/dtao.sh start --short` goes through every step. It takes about an hour with a paid archive node or your own,
and about 5 hours with the free public nodes, longer when SQD is busy ([what we measured](INSTALL.md#a-short-test-first)). It
shows the values of the checks for the newest subnets alone; new subnets have no score yet. Then:

- **Your scores against ours**, at the same block, with every difference named: `docker/dtao.sh report`
- **One subnet again**, chain values read afresh: `docker/dtao.sh recompute 51`
- **Without a database**, only Owner alpha lock and Rug risk of one block, from a public archive node: up to about 350 requests, one to
  two minutes. Owner flow, Owner cut lock and the score need the database:

      PYTHONPATH=src:rules python -m dtao_live.recompute 51 --node wss://archive.chain.opentensor.ai:443 --wallets wallets.json --block 9784347

  You write `wallets.json` from the wallets on the site's page of the subnet, for example
  `[["5C...", "owner_key"], ["5D...", "controlled"], ["5E...", "other"]]`:

  | Class | On the page | |
  |---|---|---|
  | `owner_key` | Owner's wallets | The two keys the chain names at the block are read and need no line. An earlier key of the owner does: SN51 has one. The output names the keys it took |
  | `controlled` | Controlled by owner | A payout contract too. For the payment router `router` does the same |
  | `other` | Large holders | Counts in Rug risk alone, when it holds more than 10% of the circulating alpha. The script doesn't look for such wallets itself: without one of them Rug risk comes out too low |

  Leave the other groups out: backers are read from the chain, and the rest is in neither check. Any other class stops the script with a
  message.

You get JSON files (`live.json`, `prices.json`, `sn/<number>.json`) and a plain local page with the table and the wallets of each
subnet. The designed pages of dtao.today are not part of this repository.

### Tests

    python3.12 -m venv .venv
    .venv/bin/pip install --require-hashes -r src/dtao_live/deploy/requirements.lock
    PYTHONPATH=src:rules .venv/bin/python -m pytest -q -k "not duck and not postgres" src

These need no database and no network. With `pip install duckdb`, `-k duck` runs the database tests in memory (about 40 minutes).
With `DTAO_TEST_DSN` naming an EMPTY Postgres database whose name ends in `_test`, `-k postgres` runs them on the real thing;
see `src/dtao_live/tests/pgtest.py`.

## Where each rule is in the code

Paths are inside `src/dtao_live/`, except `rules/`.

| Rule | File and function |
|---|---|
| Grades and the weakest check (10.4) | `rules/dc_rules.py`: `LADDER` (all limits), `check_grade`, `grade`; `score.py`: `final_grade`; limits of your own: `limits.py`; stored scores graded again: `regrade.py` |
| Owner alpha lock (4.1) | `score.py`: `lock_check`; what a releasing lock still holds: `rules/dc_rules.py`: `lock_now` |
| Rug risk (4.2, 10.27) | `score.py`: `rug_check`, `rug_pct`, `large_holders`; finding all holders near 10%: `holders.py` |
| Owner cut (4.4, 10.8, 10.14) | `cut.py`: `owner_cut_lock`, `mined_parts`, `take_parts`; each day's parts: `cut_days.py` |
| Owner cut lock: which lock counts for which alpha (10.32) | `cut_match.py`: `Match`; its rows, one a day: `cut.py`: `judged`, `_rows`; what was locked and what left a lock on each day: `lock_walk.py`: `Days` |
| Owner flow (10.25) | `score.py`: `flow_check`, `net_pct` |
| Core flow (10.25), shown but not graded | `cut.py`: `core_flow` |
| The owner's alpha in other wallets, and its sales (10.3) | `ledger.py`: `walk`; a wallet's account: `Account`, one sale: `Sold`. A wallet with all its swapped keys (10.3.2): `one_wallet.py` |
| Alpha sent to an exchange, counted as sold (10.3.5) | `ledger.py`: `_Ledger._deposit`; the list: `exchanges.json` |
| Miner pay (10.3.6) | `ledger.py`: `_Ledger._miner_pay`; who was a miner: `ledger_feed.py`: `Answers.mined`, `Answers.had_uid`; in the checks: `cut.py`: `miner_pay`, `miner_pay_tao` |
| Circulating alpha (10.29) | `model.py`: `circulating_of` |
| Who is an owner key (10.17, 10.23) | `detect.py`: `detect_live`; `swapped_keys.py`; former owners: `former_owner.py` |
| Contracts a payment router pays into (10.8) | `payout_status.py`: from when on a contract counts; `contracts.py`: `returns`, what comes back from it |
| Locks that move with their alpha (10.14) | `lock_moves.py` |
| Signs that the owner controls a wallet (10.22) | `signs.py`: `repeat_transfers`, `first_tao`, `payment_router`; together: `detect_signs.py`: `controlled`, `routers_of` |
| When a wallet belongs to another owner (10.22) | `detect_signs.py`: `shared` |
| Who got the owner's alpha (10.3, 10.9) | `ledger.py`: `Ledger.accounts`, `Ledger.trail` (one `Hop` for each transfer), `way_to`; as a file: `trail_file.py` |
| Large trades and locks of the owner side in the last 9 days, as one file (not part of a score) | `big_moves.py`; the checks as they would be without such a move: `move_effect.py` |
| One value a day of each check, for the card Alignment trends of the site | `trends.py` |
| What happens when an input can't be read (10.24) | `score.py`: `Missing`; `held.py` |
| From events to purchases, sales and transfers | `db/codec.py`, `events.py` |

## Limits

- The score describes behaviour. It doesn't show what an owner intends.
- Core flow, shown but not graded, counts all miner rewards as sold, even if still held. This is our own choice, not a standard:
  mining costs money, so miners usually sell what they earn, and the chain can't tell why one holds.
- A link is drawn from transfers. It doesn't prove who holds a key. Section 6 of the rules lists what the checks can't see.
- An owner account can be a pure proxy, an account without a key of its own. Whoever holds a proxy of type Any on it then counts as
  an owner key. When that proxy is removed, the wallet counts as never linked (10.3.2), so only who holds one today is looked at.
- A friend and a buyer look the same on chain. When somebody who got the owner's alpha sells it, that counts for the owner, also when he
  paid for it.
- The buyer of a subnet is charged with the seller's later sales. Locks he made before he became the owner don't count in Owner cut lock.
- A market maker who got the owner's alpha counts with his sales alone. His purchases don't offset them.
- In a wallet that holds the owner's alpha and other alpha, the owner's leaves first. Where many people's alpha is mixed, others can carry the
  owner's alpha away, and the owner can take out alpha that is not followed.
- Free alpha of the owner that waits in another wallet is in no check until it is sold, unless that wallet holds more than 10% of the
  circulating alpha.
- What the owner pays a miner counts as sold when it is sent, in Core flow, whatever the amount, and never in Owner flow. We can't tell whether a
  miner is the owner's own: one registration and one reward from the chain make a miner. If he is, Owner flow, Owner cut lock and Rug risk can
  look better than they are; the payment shows in Core flow, which isn't graded.
- A miner is a wallet the chain paid a miner reward in the 216,000 blocks (30 days) before the payment. A miner whom the chain pays no rewards, and
  a miner's second wallet, can't be told from any other wallet: what the owner sends them stays the owner's alpha, and its sale counts in Owner
  flow. Before block 8,576,000 we can't read all rewards; until there a UID on the subnet counts instead.
- What a payment router pays out to wallets outside the owner side is miner pay, whoever receives it; only an exchange never is. We can't tell
  whether these wallets are outside miners or the owner's own.
- When an owner buys alpha and pays it to miners, Owner flow keeps the purchase as a plus; the payment shows in Core flow alone.
- TAO transfers are known from block 4,880,000 on.
- Two lists of accounts are written down in the code:
  - 88 exchange wallets, each with its source ([exchanges.json](src/dtao_live/exchanges.json)). They are never taken as controlled
    by an owner. Free alpha of the owner that is sent to one counts as sold, also when it is never sold there. 86 are labelled by TaoMarketCap. Two only carry the name "TAO.com Swap" on chain, and what they are for is not
    known.
  - 40 old proxy accounts that an earlier version wrongly counted as owner keys
    ([old_proxies.json](src/dtao_live/old_proxies.json)). This list can only take a link away.
  - The text of the rules speaks of one list (10.9, 10.23), the exchanges. It is frozen; these two lists are what the code has.
- Four files with facts from the chain come with this repository. The first is `owner_trail.json.xz`. For transfers up to block 9,818,417 it says what the
  receiving wallet had mined in the 30 days before and whether it had a UID, so that your installation doesn't have to read all that anew. For
  subnets that changed their owner without a key swap it has what the former owner held and earned, and the 45 wallets linked to him, on 7
  subnets: SN3, 18, 20, 24, 72, 74 and 81. A search from today finds only the wallets of the present owner. The entries name subnet, wallet and
  block, so they can be checked on the chain. What came after that block, your installation works out itself, owner changes too.
  - It knows only the address that got the alpha. If the same wallet mined with another of its swapped keys, that transfer doesn't count as
    miner pay. We looked at the 1,542 transfers to an address that came after its coldkey had been swapped. It may concern 4 of them, all on
    SN51, of 0.02 to 1.08 alpha.
  - For later blocks all addresses of a wallet are asked, but not an old one that does nothing except mine again after its swap.
  - For later blocks the test looks at the hotkeys the wallet owns at the transfer. After a hotkey swap on all subnets at once, or when a wallet gave
    up a hotkey, the old one is no longer on that list. If the wallet's only rewards of the 30 days before came with it, the answer is "no miner".
    No such case after a hotkey swap up to block 9,826,168. Hotkeys that were given up aren't stored, so we couldn't count those.
- The second file is `day_rows.json.xz`: what each owner side earned, paid out and locked on each day from 28 May to 28 August 2026. It is for
  installations from before release 0.2.19, which had deleted these days. A new installation works out its days itself. It takes from this
  file only what former owners had in the days from 28 May to 30 June, on 8 subnets: SN3, 18, 20, 24, 39, 72, 74 and 81.
- The third file is `trend_days.json.xz`: the values of the checks of each subnet at the end of each day from 14 August to 28 December 2026,
  as the site worked them out. They fill the card Alignment trends and are in no score. Every later day comes from the scores of your
  installation. `trends = false` in `config/config.toml` switches this off.
- The fourth file is `old_takes.json.gz`: for days from 30 June to 5 October 2026 on SN4, 8, 23, 34, 51 and 100, how much alpha some wallets of the owner side
  got as validators, with the wrong amount that versions before 0.2.19 stored and the right one. It sets such days right. A newer installation
  has the right amounts already.
- Owner cut lock looks at the window and the 30 days before it, but never further back than 28 May 2026, when locks came to the chain. Alpha
  kept before that is old stock: a lock of it counts in Owner alpha lock, not here.
- An address that is used again after its coldkey was swapped counts as part of the new key's wallet: for the owner's alpha, for miner pay and
  for the line of 10%. In the search for links it doesn't yet. An owner who pays the old address then isn't seen as paying the new key.
- A miner that an owner pays again and again is a payment router only if it got 10% or more of what reached the subnet's miners in the
  180 days up to the newest list, from one reading a day. Days on which more than 1% of the miners' alpha has no known
  owner are left out of that share. The site keeps routers it found earlier; a new installation doesn't know one whose large part lies further
  back. Then this wallet is missing in your list, and values with Tracing on can differ from those of the site. A miner whose key was swapped in between counts with each key by itself.
- The lists that some links need are continued by the service: who registered soon after its first TAO every five minutes, who earned 10% or
  more of the miners' alpha with each new day. So a link by the second one can come about a day late. They don't decide what is miner pay.
- Rootless Docker and Docker with user namespaces are not supported: `docker/dtao.sh` stops and says so. The way without containers
  ([INSTALL.md](INSTALL.md#without-containers)) is open to you.
- After an upgrade of the chain, the scores go on by the rules this version knows. Events of a new kind don't count until there is a new
  version, so a score can be wrong until then. The log names such events.
- This is information about public chain data, not investment advice.

## A wrong link or a wrong number

https://dtao.today/report, or [an issue here](https://github.com/dtao-today/dtao-live/issues). Say which subnet, which wallet and
which transaction. A fix changes a rule for every subnet, never one wallet by hand.

## Licence

[Apache License 2.0](LICENSE), see also [NOTICE](NOTICE). The names dtao.today and "dTao Today" and the site's design are not
covered by it.
