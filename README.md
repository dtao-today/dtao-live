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
sold there, and it can pass to a new lead with its lock.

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
| **Rug risk** | How far would the price fall if the owner side and every holder above 10% sold all unlocked alpha at once? |
| **Owner flow** | What do the owner side's net purchases or sales in the window do to the price in today's pool? |
| **Owner alpha lock** | How much of the circulating alpha has the owner locked, together with what others locked on the owner's hotkey? |
| **Owner cut lock** | How much of the alpha the owner earned in the window did the owner lock again? |

Each check gets a grade from 0 to 5. The score is the weakest one. Every score exists for 30 and for 180 days, and in two views:
with "tracing" (wallets linked to the owner count too) or for the owner's keys alone.

## Run it

**State (December 2026):** the scoring code is that of release 0.2.15 of the backend of dtao.today ([CHANGES.md](CHANGES.md)).
The short test ran through once, on 26 December 2026 with the code of 0.2.13 ([what came out](INSTALL.md#a-short-test-first)). The
steps for the whole past ran one by one on 27 December, some of them with helper scripts and parts of them with earlier code
([what ran how](INSTALL.md#the-whole-past-so-far)). In one go, with this version, or in containers nothing has been run yet.
[Reports](https://github.com/dtao-today/dtao-live/issues) are welcome.

[INSTALL.md](INSTALL.md): one command on a machine with Docker. It needs no file and no key from us. The past comes from the free
[SQD](https://sqd.dev) portal and an archive node, and every link comes out of the rules. That takes hours to days, so there is a
**short test** first: `docker/dtao.sh start --short` goes through every step. It takes about an hour with a paid archive node or your own,
and an estimated 5 to 6 hours with the free public one, longer when SQD is busy ([what we measured](INSTALL.md#a-short-test-first)). It
shows the values of the checks for the newest subnets alone; new subnets have no score yet. Then:

- **Your scores against ours**, at the same block, with every difference named: `docker/dtao.sh report`
- **One subnet again**, chain values read afresh: `docker/dtao.sh recompute 51`
- **Without a database**, Owner alpha lock and Rug risk of one block, in a minute, from a public archive node:

      PYTHONPATH=src:rules python -m dtao_live.recompute 51 --node wss://archive.chain.opentensor.ai:443 --wallets wallets.json --block 9784347

  `wallets.json` lists the linked wallets, for example `[["5C...", "controlled"], ["5D...", "paid"]]`. The site's page of a
  subnet shows them. The owner's keys are read from the chain.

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
| Grades and the weakest check (10.4) | `rules/dc_rules.py`: `check_grade`, `grade`; `score.py`: `final_grade` |
| Owner alpha lock (4.1) | `score.py`: `lock_check`; what a releasing lock still holds: `rules/dc_rules.py`: `lock_now` |
| Rug risk (4.2, 10.27) | `score.py`: `rug_check`, `rug_pct`, `large_holders`; finding all holders near 10%: `holders.py` |
| Owner cut and its lock (4.4, 10.8, 10.10, 10.14) | `cut.py`: `owner_cut_lock`, `owner_locks`, `paid_lock_rows`, `mined_parts`, `take_parts`; each day's parts: `cut_days.py` |
| Owner flow (10.25) | `score.py`: `flow_check`, `net_pct` |
| Core flow (10.25), shown but not graded | `cut.py`: `core_flow` |
| Sales of paid wallets, up to the amount paid (10.3, 10.12) | `score.py`: `paid_ledger`, `paid_sales` |
| Circulating alpha (10.29) | `model.py`: `circulating_of` |
| Who is an owner key (10.17, 10.23) | `detect.py`: `detect_live`; `swapped_keys.py`; former owners: `former_owner.py` |
| Contracts a payment router pays into (10.8) | `payout_status.py`: from when on a contract counts; `contracts.py`: `flows`, what comes back from it |
| Locks that move with their alpha (10.14) | `lock_moves.py` |
| Signs that the owner controls a wallet (10.22) | `signs.py`: `repeat_transfers`, `first_tao`, `payment_router`; together: `detect_signs.py`: `controlled`, `routers_of` |
| When a wallet belongs to another owner (10.22) | `detect_signs.py`: `shared` |
| Who was paid by the owner, and miner payouts (10.9, 10.12) | `detect.py`: `detect_live` |
| What happens when an input can't be read (10.24) | `score.py`: `Missing`; `held.py` |
| From events to purchases, sales and transfers | `db/codec.py`, `events.py` |

## Limits

- The score describes behaviour. It doesn't show what an owner intends.
- Core flow, shown but not graded, counts everything paid to outside miners as sold, even if they still hold it. This is our own
  choice, not a standard: an owner could secretly run miners that hold their pay, and Core flow would look too good.
- A link is drawn from transfers. It doesn't prove who holds a key. Section 6 of the rules lists what the checks can't see.
- An owner account can be a pure proxy, an account without a key of its own. Whoever holds a proxy of type Any on it then counts as
  an owner key. Only who holds one today is looked at. Somebody who held it earlier, while the account already owned the subnet, is
  not found. On 26 December 2026 those were two wallets, on SN65 and SN111. Neither had alpha there or ever sent TAO, so no value
  is different. Holders on an owner account that was swapped away since are not looked at either (SN52, one wallet, the same).
- TAO transfers are known from block 4,880,000 on.
- Two lists of accounts are written down in the code:
  - 88 exchange wallets, each with its source ([exchanges.json](src/dtao_live/exchanges.json)). They are never taken as controlled
    by an owner. 86 are labelled by TaoMarketCap. Two only carry the name "TAO.com Swap" on chain, and what they are for is not
    known.
  - 40 old proxy accounts that an earlier version wrongly counted as owner keys
    ([old_proxies.json](src/dtao_live/old_proxies.json)). This list can only take a link away.
  - The text of the rules speaks of one list (10.9, 10.23), the exchanges. It is frozen; these two lists are what the code has.
- A miner that an owner pays again and again is a payment router only if it got 10% or more of what reached the subnet's miners in the
  180 days before the lists were made, from one reading a day. The site keeps routers it found earlier; a new installation doesn't
  know one whose large part lies further back. A miner whose key was swapped in between counts with each key by itself.
- Which wallets are miners is worked out once by the installation. It stays as it was until `docker/dtao.sh facts` runs again
  (INSTALL.md, Once a month).
- After an upgrade of the chain, the scores go on by the rules this version knows. Events of a new kind don't count until there is a new
  version, so a score can be wrong until then. The log names such events.
- This is information about public chain data, not investment advice.

## A wrong link or a wrong number

https://dtao.today/report, or [an issue here](https://github.com/dtao-today/dtao-live/issues). Say which subnet, which wallet and
which transaction. A fix changes a rule for every subnet, never one wallet by hand.

## Licence

[Apache License 2.0](LICENSE), see also [NOTICE](NOTICE). The names dtao.today and "dTao Today" and the site's design are not
covered by it.
