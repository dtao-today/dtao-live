# Installing dtao-live

**Not proven yet:** the scoring code is that of release 0.2.22 of the backend of https://dtao.today. The short test ran through twice, on
26 December 2026 with the code of 0.2.13 and on 28 December with that of 0.2.15, both times without containers. The steps for the whole past ran one by one, partly with helper scripts
([below](#the-whole-past-so-far)). In one go, with this version, or in containers nothing has been run yet, and some times below are
estimates. Reports are welcome, with the last lines of the log:
https://github.com/dtao-today/dtao-live/issues

It runs on your machine alone: your own database, your own files, no account and no key from us, nothing uploaded, no port open to
the outside.

## What you need

- **Machine:** Linux with Docker and its compose plugin (2.24.4 or later), 4 processor cores, 12 GB of memory. Rootless Docker and
  user namespaces are not supported.
- **Disk:** 60 GB free, better an SSD. About 20 GB are used after the start. It grows with every block (an estimate: 1 to 2 GB a
  month).
- **Chain, present:** a second node, because the free archive node refuses too many requests for this (tried on 28 December 2026: no values). The
  settings name the free public node for the present; no account is needed. Better a node of your own. Following the chain takes about 2 requests a second.
- **Chain, past:** an **archive node**, about 270,000 requests. The public one slows down after a while (measured: 0.4 to 1.6 a
  second for old blocks), so it takes 2 to 8 days. With an archive node of your own or a paid one: 5 to 15 hours.
- **Chain, meanwhile:** the chain goes on while the past is fetched. The last step takes these blocks from SQD too, up to about 4
  hours ago. The service reads the rest from the node, with 2 requests a block: about 3,000.
- **Events, past:** the free SQD portal, 2.7 GB in 2 to 7 hours. It is busy at times. Then the program waits, shows it, and after
  30 minutes takes the missing blocks from the archive node.

## A short test first

    docker/dtao.sh plan --short
    docker/dtao.sh start --short

This goes through every step of a real start: image, database, events, prices, miners, wallets, days, first scores, check, the
service that follows the chain, the page. It works on the subnets that were registered in the last 14 days (`DTAO_SHORT_DAYS` in
`.env`, 10 to 45), because their whole life lies inside that time. All others are left out.

- **It needs** about 14,000 requests to the archive node (800 for each day, 4,000 for the rest), under 1 GB for files and database.
  Keep 10 GB free.
- **Time with a paid archive node or your own:** about an hour, when SQD is not busy. Measured: 80 minutes, 39 of them waiting for SQD (our own
  run below).
- **Time with the free public nodes:** about 5 hours. Measured on 28 December 2026 with version 0.2.15 from this repository, without containers: 4 hours
  55 minutes for the past of 7 subnets, 23 of them for the events from SQD, with 10,267 requests. The last step stopped at
  first, because the free archive node refused requests. With the two free nodes and the changes of 0.2.16 it read 846 missing blocks and made the first
  values of all 7 subnets in 13 minutes, on the evening of the same day. The service followed the chain for 25 minutes, each value online 46 to 100 seconds after its block.
- **When the archive node doesn't answer for 10 minutes,** a value of the open day that the present node no longer has is taken from the nearest block we have. The
  log says how many and for which subnets, and the daily check reads them again. In that run it was 498 values of three subnets, for Owner cut lock and Core flow.
- **When SQD is busy,** it takes longer. A short test never takes the events from the archive node, because that would be 200,000 requests.
- **Our own run** (26 December 2026, version 0.2.13, before there was the step "locks"; 14 days, 6 requests a second to a paid archive node): 80 minutes to the first scores and 12,240
  requests, with one crash (`kill -9`) on the way. Then the service followed the chain for about 25 minutes, each score online about a
  minute after its block. 8 subnets, 4 of them trading. The report compared 6 of them with dtao.today at the same block: all values
  and the 3 linked wallets it could compare were equal, except the price change named [below](#compare-with-dtaotoday). In the other 2 the owner's
  key was older than the test.
- **It is marked as a short test** on the page, in `live.json`, on the status page, in the log and in the report.
- **It shows the values of the checks, but no score:** a subnet gets its first score 60 days after its trading began, here as on
  the site.
- **It never shows a number it can't know.** A linked wallet is found by who paid it first. When an owner's key existed before the
  first block of the test, the values of that subnet are "not known". When a wallet linked to the owner did, those with tracing
  are. "Existed" means: its account, a proxy on it or alpha it staked was on the chain. An account that was emptied and removed
  before, and came back later, can't be seen.
- **It stays a test.** `start` without `--short` refuses on its data. For the real installation: `docker/dtao.sh remove`, then
  `docker/dtao.sh start`. To have both, use two folders with two names (`DTAO_PROJECT`, `DTAO_PORT`).

| It proves | It does not prove |
|---|---|
| that everything runs on your machine, one step after the other, and goes on after a stop or a crash | time, memory and disk of the whole past |
| that your nodes and SQD answer what the program asks | that the archive node bears 270,000 requests |
| the values and linked wallets of the newest subnets: `docker/dtao.sh report` compares them with dtao.today at the same block | the values of older subnets, and windows of a whole 30 or 180 days |

## Start, in containers

    git clone https://github.com/dtao-today/dtao-live.git && cd dtao-live
    cp .env.example .env          # then edit it: your nodes, a new folder on a big disk, limits, port
    docker/dtao.sh plan           # requests, hours and disk for your settings
    docker/dtao.sh start

`start` does everything: it builds the image, makes the database, fetches the past, works out the links and the first scores,
then keeps running. Lines show how far it is and how long it still takes. It takes long, so use `tmux` or `screen`.

**Stopped, crashed or out of patience: type `docker/dtao.sh start` again. It goes on where it was.**

A database that can't be made shows after 10 minutes at the latest. Then `docker/dtao.sh remove` and start again.

The steps, as you see them:

| Step | What | Requests |
|---|---|---|
| events | 143 million events since block 4,880,000, into files, then into the database | SQD |
| prices, pools | one price a day, two pool reads a day | 3,000 |
| miners | who earned miner rewards on each of 180 days, and whose they were | 12,000 |
| wallets | the first search for linked wallets, from an empty list | 86,000 |
| days | what every owner earned, locked and sold on each of 210 days: the window of 180 days, and 30 days before it for Owner cut lock | 146,000 |
| locks | what was locked of the alpha in each transfer, since the first lock of the chain | 20,000 |
| first, check | the last day; then: no gap, random blocks equal to the node, no hole | 1,100 |
| later | the events since the last day | SQD |

At the end you have the page http://127.0.0.1:8080 with all subnets and the wallets behind each number, the JSON files it reads
(`/live.json`, `/sn/51.json`) and the status of the service (`/status/`), with a graph of how old its numbers were, up to 90 days back. On a server, look at it through
`ssh -L 8080:127.0.0.1:8080 yourserver`.

## The whole past, so far

On 27 December 2026 we made the whole past up to block 9,810,209, without containers, with 15 requests a second to a paid archive node. This
is no proof that `start` does it in one go:

| Step | How it ran | Time | Requests |
|---|---|---|---|
| events | files of earlier downloads from SQD, the rest that day; helper scripts with the program's functions | 1 h to load | |
| prices | the program | 6 min | 2,000 |
| pools | a helper script, one read an hour instead of two a day | 10 min | 9,300 |
| miners | the days by a helper over 8 connections, the lists by the program | 28 min | 12,400 |
| wallets | the program; for the second half a helper asked over 8 connections. One stop on the way | 1 h 42 min | 80,600 |
| days | the program, one connection. 178 of 179 days with the code before rules 7.2 | 3 h 15 min | 113,000 |
| locks | the program | 17 min | 20,900 |
| first, check | the program. "first" was cut off once by our own limit for the disk, and "check" stopped once at an error of its own, which is corrected (CHANGES.md) | 16 min | 1,700 |
| later | the program | 2 min | 100 |

- Twice we stopped "days" and corrected the program: the installation had no values for days before block 9,319,004, and too little for days
  before block 8,765,683 (CHANGES.md). The run in the table is the one after that.
- After that run, one value of 424 days on 7 subnets was worked out again with the code of this version (CHANGES.md, "The owner's hotkey").
- **The rules 8.1 need 30 days more than this run had** (release 0.2.19). So the step "days" begins 210 days back, and the step "events" has every kind of event for 230 days
  instead of 200. The numbers above and the sizes on this page are those of the shorter run. Days before 29 June 2026 haven't been made with this program yet. For some
  of their values it has steps of its own, because the chain had no event for them or kept them elsewhere (CHANGES.md).
- Then the service ran on this past for some hours. On 28 December we compared it with a copy of the site's own history at the same block
  (9,818,309), both with rules 7.2: 145 subnets in 4 views each, 580 views. **All 580 have the same score, also in every check.** In 120 of them
  that is no score on both sides, because the subnet is new. Rug risk, Owner flow and Owner alpha lock showed the same figures everywhere. Owner
  cut lock differed on SN58 alone, in its two 180-day views (62.0% here and 65.2% there with tracing, 65.0% and 68.9% without), because the
  site's stored old days lack part of the validator take there. Core flow, which has no grade, differed as shown in 209 views, by at most 1.3
  percentage points, mostly because the site read old days at fewer points.

## Compare with dtao.today

    docker/dtao.sh report

It scores the same block as the live file of https://dtao.today and writes every difference into `report.txt`: scores, values,
linked wallets. It reads the site's `live.json` and its live subnet files; both are described in https://dtao.today/agents.md,
section 1. Only when the subnet files can't be read it takes the wallets from the site's `data/alignment.json`, as long as that
file has some. Differences you can expect:

- wallets linked a few minutes before or after the site's file was made ("younger than the site's file", "whose file is newer"),
- a miner that one of the two lists of miners has and the other not: both are made at different blocks,
- Owner cut lock and Core flow by up to an hour of rewards, when `rewards_per_epoch` in `config/config.toml` is off or not there: then both are
  worked out once an hour, on the site after every epoch (Core flow of SN140 differed by about 2.7 TAO in an early test). Since 0.2.16 it is
  on in a new installation,
- Owner cut lock and Core flow of windows that reach back before 1 January 2027: what miners earned on a day is taken from the chain's payout
  events since release 0.2.19. The site keeps its older days as they were made, from the incentive at one to four points of the day; a new
  installation takes the events for every day that has them. For the days before the first of them it takes the miners' part of the new alpha,
- Core flow of windows that reach back before 14 December 2026: the site read those old days at one to three points, a new
  installation takes the payouts. It matters where a subnet changed its payouts within such a day (SN136 in an earlier test of 20 days:
  12 TAO here, 6 there),
- one controlled wallet of SN94 "only here" (5Ekb6dxT...): the earlier key of a wallet that both have (5CUo48Vu...). It was swapped
  in May 2026, before the 180 days begin, and holds nothing, so no value differs.

Anything else is worth a report: https://dtao.today/report.

## Every day

    docker/dtao.sh status         what runs, the newest lines of the log
    docker/dtao.sh check          is everything there
    docker/dtao.sh recompute 51   one subnet again, chain values read afresh
    docker/dtao.sh stop           stops and keeps the data; `start` goes on
    docker/dtao.sh remove         deletes the containers, volumes and image of this installation, and nothing else

`report`, `recompute` and `facts` stop the service for their time and start it again, also when they fail. They work once `start`
has come to its end.

After a stop it catches up by itself: a day offline takes 14,400 requests. After some weeks `remove` and `start` can be quicker.

**After an upgrade of the chain** the scores go on by the rules this version knows. The same holds for an event it doesn't know: it is
stored as it came, and no score counts it until a new version of the program reads it. Only a block whose events can't be read at all
holds up the scores until there is a new version. In each case the log says so, and Telegram too, when you have set it up. Then look here
whether there is a new version. With `DTAO_SECOND_NODE` in `.env`, the first 600 blocks after an upgrade are also compared with that node.
**The daily check** stops nothing either. When it finds a difference, it says so, reads the blocks again and is repeated every hour until
it is clean. What you stop yourself with `docker/dtao.sh service hold scores "why"` stays so until `docker/dtao.sh service release scores`.

**The lists of miners** that some links need are continued by the service; there is nothing to do. `docker/dtao.sh facts` makes them
again from the chain, should you ever doubt them.

**Update to a new version:** `git pull`, then `docker/dtao.sh start`, at any time of day: a daily run that was cut off goes on where it was.
Your data stays; new tables are made at the start. If a
version says that links must be worked out anew: `remove`, then `start`. **From a version before 0.2.19 update before 27 February 2027:** Owner cut lock
needs days that the older versions delete. Later the file with these days no longer reaches far enough: then `remove` and `start`.

## Without containers

You need Python 3.12 and Postgres 14 or later with a local socket.

1. Make the cluster with `initdb --data-checksums`. Set `listen_addresses = ''` and `wal_level = replica`.
2. Run `docker/init-db.sh` as the user postgres, with the path of `roles.sql` in it.
3. Let your user sign in as `dtao_writer` and `dtao_migrate`. `docker/pg_hba.conf` shows the lines.

The same as commands, for a database of your own in the folder `/big/dtao`, run in the folder of this repository. Every user of the
machine who can reach `/big/dtao/run` can then sign in, so keep that folder to yourself:

    mkdir -p /big/dtao/run && chmod 700 /big/dtao/run
    initdb --data-checksums --auth-local=trust --auth-host=reject -U postgres -D /big/dtao/db
    printf "listen_addresses = ''\nwal_level = replica\nport = 5434\nunix_socket_directories = '/big/dtao/run'\n" >> /big/dtao/db/postgresql.conf
    pg_ctl -D /big/dtao/db -l /big/dtao/db.log -w start
    sed "s#< /roles.sql#< src/dtao_live/deploy/roles.sql#" docker/init-db.sh | PGHOST=/big/dtao/run PGPORT=5434 bash

Then the program and its settings:

    mkdir -p config && cp src/dtao_live/deploy/config.example.toml config/config.toml

Edit `config/config.toml`:

    dsn = "dbname=dtao user=dtao_writer host=/big/dtao/run port=5434"
    data_dir = "/big/dtao/work"          # and publish_dir, status_dir, secrets_dir: folders of your own

And run it:

    python3.12 -m venv .venv
    .venv/bin/pip install --require-hashes -r src/dtao_live/deploy/requirements.lock
    export PYTHONPATH=src:rules DTAO_FACTS=$PWD/facts
    .venv/bin/python -m dtao_live.bootstrap run --config config/config.toml
    .venv/bin/python -m dtao_live.service once --deep --config config/config.toml
    .venv/bin/python -m dtao_live.service run --config config/config.toml
    .venv/bin/python viewer/serve.py PUBLISH_DIR 8080 STATUS_DIR

For the short test write `bootstrap run --short 14` in place of `bootstrap run`; the other lines stay as they are. `bootstrap plan --short 14`
shows before that what it needs. When `once` ends with code 1, an answer didn't come: type it again, it goes on from there.

**The large moves of the owner sides as one file,** when you want them: type this whenever you need a new one.

    .venv/bin/python -m dtao_live.big_moves "dbname=dtao user=dtao_read host=/big/dtao/run port=5434" moves.json

It reads the database and changes nothing in it. What stands in the file is at the top of `src/dtao_live/big_moves.py`. With a file that is less than 40 minutes old
it says "next time" while the service works on an hour or a day, and leaves the file as it is: then type it again a little later.

## Settings

`.env` has what most people need.

- An address with a key in it: put it in single quotes, and keep `.env` to yourself.
- `config/` can be read by you and your group only, and so can the files you put into `config/secrets/`.
- `config/config.toml` is made from `.env` once. Delete it after a change in `.env`.
- Everything else, with its range and reason: `src/dtao_live/settings.py`.
- **Other limits of the grades:** `cp src/dtao_live/deploy/limits.example.toml config/limits.toml` and write the ones you want into it, as pairs of grade and limit.
  A file from before 0.2.19 has five numbers in a line: that form isn't used any more. Copy the example again.
  `docker/dtao.sh check` prints the limits it would use and names a mistake; then `docker/dtao.sh restart`. Stored scores are graded again from
  their values. With a mistake in the file the last good limits stay, and the log names the line. Your scores then differ from those of
  dtao.today: `live.json` says so with a mark behind the version of the rules (`8.1-3fa2`), and `docker/dtao.sh report` lists the grades that differ. `recompute` without a config file uses the limits of the release.
- Off by default: the TAO price in dollars (from TaoMarketCap), and what needs an account of your own: messages by Telegram, a
  check-in address, uploading the files to a Vercel Blob store. `uploads_month` is our own limit for that: 2,000,000 uploads a month, at most
  about 10 dollars, downloads come on top. Write a lower one into `config/config.toml`, above the first `[[endpoints]]`, if you want to pay less.

## Your own node

- On the same machine, listening on 127.0.0.1: `DTAO_HOST_NETWORK=1` and `DTAO_OWN_NODE=ws://127.0.0.1:9944`.
- Otherwise: `DTAO_OWN_NODE=ws://host.docker.internal:9944`, and the node must accept connections from the Docker network.

A normal (not archive) node is enough for the present. Say in `DTAO_OWN_NODE_KEEPS` how many blocks of old state it has.
