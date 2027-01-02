# Differences from the backend of dtao.today

The backend of the site, release 0.2.22, has the same code for rules, scores, chain reads, events and the service as this repository,
together with the parts that belong to the site alone. The differences:

- **Installation:** `bootstrap.py` makes the whole past from public sources, and `docker/` runs everything in containers. The
  lists of miners are made on your machine and not shipped.
- **Added:** `sqd.py`, `recompute.py`, `report.py`, the local page, a limit for requests a second (`calls_s`), and the short test
  (`past.py`, `docker/dtao.sh start --short`).
- **The step "days" of `bootstrap.py` works out 210 days,** because Owner cut lock looks 30 days further back since rules 8.1. The site took the days it lacked from a
  file. This repository has the file too (`day_rows.json.xz`), for installations from before; while a new past is made it isn't used.
  For the oldest of these days the program has two more things to do. It works out what miners earned from the new alpha and the weights, where the chain has no payout event yet, and
  the epochs of a subnet with a short tempo (SN1) from the chain's count (`bootstrap.py`: `OldEvents`, `short_epochs`).
- **Left out of 0.2.22:** the unit that starts the file of the large moves every 10 minutes on the host of the site, and a check of that host in `watch.py`. Neither touches a score.
- **Removed:** unused code for manual decisions, since all links come from the rules. Also the page builder and the design of the
  site, and the installer of its host.

## Release 0.2.22, January 2027

No score changes. The rules stay 8.1, and the limits, the settings and the tables of the database stay those of 0.2.21.

- **New: a small file with the large moves of the owners** (`big_moves.py`). For each subnet it lists what the owner side bought, sold, locked, unlocked and sent to an exchange in the last 9 days, if that was
  large enough. Beside the moves stand the scores before each of them and now, and what the checks would be without it (`move_effect.py`).
- **It only reads.** The program takes everything from your database, changes nothing in it and asks no node. No score needs the file.
- **Nothing starts it by itself.** You make the file when you want it (INSTALL.md, "Without containers"). In containers this hasn't been tried.
- **An installation from before:** `git pull`, then `docker/dtao.sh start`. From 0.2.21 there is no new table, and the scores don't wait. From an older version the steps of the releases below apply too.

## Release 0.2.21, January 2027

The rules, the limits and the settings stay those of 0.2.20.

- **Validator take of old days** (`cut_reads.py`, `old_takes.py`). Until block 9,217,506 (5 October 2026) the stake share of some wallets was still in an older map of the chain. Both maps are read now. In this
  repository that was so since 0.2.19; the site's days from 30 June to 5 October on SN4, 8, 23, 34, 51 and 100 had taken such a share as 0. The release has the right amounts (`old_takes.json.gz`), compares each with what is stored and
  sets it right at the start. Owner cut and Owner cut lock over 180 days with Tracing on change by it, on SN34 by about half a point, on the others by less. On the site no score changed.
  An installation made with 0.2.19 or later has the right amounts already. When a stored amount is neither the wrong nor the right one, the subnet stays as it is, and the log names it.
- **The past days of the trends are exact now** (`trend_days.json.xz`). Some holdings had been worked out back from later days; now they are read from the chain at each day. Rug risk and Owner alpha lock move on most subnets,
  mostly a little. The score of a past day moves by more than 1 point on SN31, 49, 61, 73, 90, 96, 106 and 110, between 25 August and 21 November 2026. Today's scores don't change by it.
- **How old the numbers were:** a graph on the status page, up to 90 days back (`lag.py`), for prices and scores, with the median and the longest age in each step of 6 hours. It is worked out from the log of the files the
  service wrote, once an hour, and begins where that log begins. An hour that isn't known is a gap.
- **An installation from before:** `git pull`, then `docker/dtao.sh start`. There is one new small table, and the scores don't wait. From a version before 0.2.20 the steps of 0.2.19 below apply too.

## Release 0.2.20, January 2027

The rules, the limits, the settings and the tables of the database stay those of 0.2.19.

- **"Not due" and "0% cut" count as known.** A check in this state has a grade but no number. 0.2.19 took it for a missing value and went on showing the last older number.
  No score was affected (`held.py`). The log now says when an Owner cut lock is shown in another state than the one just worked out.
- **No score is stored with an Owner cut lock of older rules** while the values are made again after an update (`cycle.py`).
- **Alignment trends: days that lack their Owner cut lock are filled in** (`trends.py`). A day whose score was made before rules 8.1 gets its Owner cut lock worked out by today's rule, from the
  chain values stored on your machine. They are kept for two to three days only. A day that is older stays a gap. A value that is there never changes, and no node is asked.
- **The line under Owner cut lock** in the table is the Owner cut of the window again, "of 61% cut". 0.2.19 had written there what the value judges, "of 36% kept, 60d". Value, grade and score are unchanged.
- **The days of the trends that come with the release are corrected** (`trend_days.json.xz`) on 21 subnets, between 14 August and 24 December 2026. They take the place of the older ones at the first start. No score uses them.
- The log names the days of the last 30 on which clearly more subnets lack a value than on the day before. Without containers, `python -m dtao_live.trends --config FILE` lists the days
  without a value.
- **An installation from before:** `git pull`, then `docker/dtao.sh start`. From 0.2.19 there is no new table, and the scores don't wait. From an older version the steps of 0.2.19 below apply too.

## Release 0.2.19, January 2027

In the scoring code (rule book 8.1):

- **The score goes from 0 to 10** (10.4). Each check has its own table of limits, and the score is the weakest check, as before. 8 to 10 is Aligned, 5 to 7
  Mixed, 0 to 4 At risk. Without locks a subnet has at most a 4; only Rug risk or Owner flow can bring it lower. All limits stand in
  `rules/dc_rules.py`: `LADDER`.
- **Owner cut lock has a new rule** (10.32, `cut_match.py`). A lock counts only for alpha the owner side kept before it, and the owner side has 30 days to lock what it
  keeps. What an unlock or a releasing lock frees is open again. The value looks at the window and the 30 days before it. On many subnets it is another number than before.
  "Not due" is new: nothing is locked yet, and nothing that was kept is 30 days old. Like "0% cut" it isn't judged and doesn't lower the score. The other three checks keep their values.
- **A missing value:** when the value of a check isn't known, a 0 stays only when Rug risk is 80% or more or Owner flow is below −50%. Otherwise the subnet has no score until the value is known.
- **What miners earned on a new day comes from the chain's payout events,** payout by payout, with the wallet that held the UID then. Before, own mining in Owner cut lock used the
  incentive at the start of the day, and Core flow the incentive at four points of it. Days that are stored already stay as they are.
- **The kind of a lock after a coldkey swap,** permanent or releasing, was wrong on two stored days, because a node gave an empty answer (SN66 and SN112). Such an answer isn't
  taken any more, and the service corrects such days at its start.
- **Numbers on the page have up to three decimals** where a value would otherwise seem to have reached a limit that it hasn't, or would show as 0. A value that can't exist yet,
  because the subnet doesn't trade, is a "–".

In the service:

- **Alignment trends:** once a day the service stores one value of each check for each subnet (`trends.py`) and writes them to the folder `trend/`. The site shows them on the
  subnet pages; the local page doesn't. The days from 14 August to 28 December 2026 come with the release. A later day is the first score after midnight UTC, up to 6:00. A day
  without one is a gap. It works for some minutes a day beside the scores and asks no node. `trends = false` switches it off.
- **The limits in `config/limits.toml` have another form:** pairs of grade and limit. The grades themselves are fixed. A line with five numbers, from before, isn't used: the log names it, and the limits of the release count.
- **Days are kept for 212 days** instead of 181.
- **An installation from before:** `git pull`, then `docker/dtao.sh start`. This changes the table of the scores, which takes 0 to 10 now, and makes a small new table. Then:
  - **The scores wait once,** until Owner cut lock of every subnet is worked out by the new rule. On the site that took about 15 minutes. Until then the last scores stay, with their time.
    An Owner cut lock of the older rules is never shown as one of the new. A subnet whose new value can't be made has no score until it can.
  - **The days the older version has deleted come with the release** (`day_rows.json.xz`, 28 May to 28 August 2026). This fits until about 27 February 2027. Later: `docker/dtao.sh remove`, then `start`.
  - **If its past isn't finished yet** (`start` has not come to its end once): `docker/dtao.sh remove`, then `start`. The older version read some kinds of events for 200 days only.
  - **There is no way back** to 0.2.18 on the same database in this repository. If you may want one, copy the database first.
- **Not tested:** the update of an installation in containers, and the 30 more days of the step "days" on the real chain. The step itself is tested on a small made-up chain. The miners' part and the
  epochs of SN1 agree with values that we had read from the chain for some of these days.

## Release 0.2.18, December 2026

The rules are those of 0.2.17. In the scoring code:

- **The price of a registration or a commitment is in neither flow,** as before. The chain published runtime 605, which wrote it down as gamma that came
  in, together with a payment to an account of the chain's own. Runtime 606 took that back before it was in force on the main network. If it
  returns in this form, this version is ready: it leaves such a pair out of Owner flow and Core flow (`events.py`: `_burns`). Tested with made-up
  events only, because there is no real block with one.
- **A new installation would read these payments too,** from SQD (`sqd.py`) and from the archive node where SQD is silent (`bootstrap.py`). SQD writes
  payments in gamma as this code expects: one real block was compared. The site has no need of that, because it stores every event as it comes.
  **There is nothing to do for this now.** Only if the chain ever writes such burns down, and an older version has read blocks with them as the past of
  your installation: `docker/dtao.sh remove`, then `start`.

In the service:

- **All numbers of a page from one block, on the site.** Scores, subnet pages and wallet pages of a block go up as one set (`file_sets.py`), and
  `prices.json` names the set when all of it is online. So an open page changes all its numbers at once. When a file can't be uploaded, the last whole
  set stays, with its time. **This works on the site only:** it needs the page builder, which isn't part of this repository. Here `live.json` is new with
  every score and the file of a subnet at most every 5 minutes, so on the local page the wallets can be older than the table. Each file names its block.
- **New settings:** `file_sets` (`true`) switches the sets off with `false`; without the page builder it changes nothing. `uploads_month` (2,000,000) is
  the limit of uploads to a Vercel Blob store, at most about 10 dollars a month, downloads come on top. It was 1,000,000 under the name `blob_puts_month`. A lower number under
  the old name still counts. **If you upload, this can cost more than before:** set a lower limit if you don't want that. Without uploads it does nothing.
- **An update at any time of day.** A daily run that is cut off goes on where it was. Tested with the package of the site: after hard stops in the middle
  of the daily run no value and no score differed from a run without a stop. In containers this hasn't been tried.
- **A day's numbers no longer depend on a restart:** after one, the stake of a payment router at the start of the day could be missing in the stored day.
  No value differed through it in our test.
- **When the chain is taken back** and goes on from an earlier block, the message "no new finalized block" ends as soon as new blocks come. Before, it
  stayed until the chain had passed the highest block the service knew.
- **At most 900 values in one question to a node.** Nodes since runtime 604 refuse more than 1,000.
- **`prices.json` says when the scores are paused,** and why (`hold`). It also names new files when no new prices could be read.
- **An installation from before:** `git pull`, then `docker/dtao.sh start`. There is no new table, and nothing is worked out anew.

## Release 0.2.17, December 2026

In the scoring code:

- **New limits for Owner flow** (rule book 7.5, 10.4): a 5 from −1%, a 4 from −3%, a 3 from −5%, a 2 from −10%, a 1 from −15%, else 0. Before:
  −1, −2, −3, −5 and −10%. The other three checks keep theirs. On 29 December 2026 this made 33 of 460 scores better by one, on 17 subnets.
- **All limits of the grades stand in one table** (`rules/dc_rules.py`, `LADDER`). You can set others in `config/limits.toml` (INSTALL.md, Settings).
  `live.json` names those in force under `limits`.
- **Stored scores are graded again** from their stored values when the limits change (`regrade.py`). So a value, its grade and the limits always agree.
- **A last known score has no end any more.** Before, one made with older rules ended after 48 hours. Now it stays, with its date, until there is a new one.
- **Every difference between two ways to work out the same value is written down** in a new table (`value_diff.py`): the hours against the daily check,
  an epoch against the hour. Without containers, `python -m dtao_live.value_diff open --config FILE` lists those without a cause yet.
- **Stored values of Owner cut lock and Core flow say which rules made them** (`value_mark.py`). After a change of the rules no new score uses older ones:
  the last scores stay, with their date, until every value is made again. This release needs no such wait, because 7.5 works out the values as 7.4 did.
- **An installation from before:** `git pull`, then `docker/dtao.sh start`. It makes the new table, and the stored scores follow the new limits at once.

## Release 0.2.16, December 2026

In the scoring code:

- **The owner's alpha is followed** (rule book 7.4, 10.3). Alpha that leaves the owner's wallets is still the owner's alpha in any wallet, however
  many there are in between, until it is sold or burned. Its sale counts in Owner flow, now in both views. Before, only wallets the owner paid
  and one wallet after them counted, up to the amount paid, and only with tracing.
  - Free alpha sent to one of the 88 listed exchange wallets counts as sold at that block.
  - **Miner pay has one definition for every check** (10.3.6). What the owner side pays a miner counts as sold when it is sent, in Core flow, in full and
    whatever the amount. It comes off the owner's cut and is never in Owner flow; what the miner does with it later counts nowhere. A miner is a wallet
    the chain paid a miner reward in the 216,000 blocks before the payment. Before, a registration was enough.
  - All that a payment router pays out to wallets outside the owner side, and all that the owner side sends into its payout contract, is miner pay,
    whoever receives it. Only what goes to a listed exchange isn't: that counts as sold in Owner flow. A payout contract counts as one from the payout to its 10th wallet on; before, its whole past was made again.
  - In a wallet with other alpha, the owner's leaves first.
  - Alpha that a wallet bought in the 180 days before it became the owner's or was linked to him is followed too, because its purchase counts for the owner.
  - A lock that another wallet makes itself no longer counts in Owner cut lock. A lock the owner made is followed as before.
  - After an owner change without a coldkey swap, the former owner's wallets are followed too: their sales count on the line "Alpha sold by the former owner".
  - The Owner flow card has these lines: "Owner side bought", "Owner side sold", "Owner's alpha sold by other wallets", "Alpha sold by the former owner", "Sent to exchanges, counted as sold", "Gamma in", "Gamma out".
  - Rug risk and Owner alpha lock keep their rules.

- **One wallet from a key swap on** (10.3.2). When an address is used again after its coldkey was swapped, what it does counts for the new key: its
  sales and transfers, the test for miner pay and the line of 10% in Rug risk. Before the swap both were two wallets. It moved Owner flow on
  three subnets, by less than 0.03 points.
- **The validator take of a hotkey that earns only between two reads of a day** was missing in Owner cut. The hotkeys are now looked for at every epoch too.
- **A lock that seemed lost** because its transfer was missing is put right when the transfer turns up later.
- **Two swaps of a key,** away and back or twice in one block, are followed in the order of the chain.
- **Values in another form.** At the start and after each upgrade of the chain, the program asks the chain for the form of every value it reads. One
  that is gone or has changed is refused, with a message, and never taken for 0.
- **When two nodes name different blocks,** a public node is asked which chain is the right one (`witness_url`, "" switches it off).
- **A score that can't be worked out anew stays,** with the block it is from, until there is a new one. Before, it went after 48 hours, and Owner cut
  lock after 36.

In the installation, which the site doesn't use:

- **The last step, "once",** gave up when a free node refused requests, and it ended without an error when there were no values. Now it waits and
  goes on, and says when there is nothing to show yet. `docker/dtao.sh start` tries it again after 5 minutes.
- **The lists of miners** are continued by the service, the registrations every five minutes and the shares with each new day. Until now you had to run `docker/dtao.sh facts` once a month; it is no longer needed.
- **A read that has its own time limit** ended up waiting 15 minutes when a free node refused requests. It keeps its limit now. "once" ends
  with a message when it has come no closer to the chain for an hour.
- **The log** says once a minute that a node refuses requests, with the count, and no longer hundreds of times. `docker/dtao.sh plan --short`
  counts with the pace the free archive node really gave.
- **The price change of a subnet before its trading** was missing here (SN142). It is worked out from the prices the installation has read.
- **A miner's key that was swapped away twice:** a registration between the two swaps is found now. No such key existed up to block 9,800,492.
- **Without Docker** `docker/dtao.sh` says what to install.
- **Owner cut lock and Core flow** are worked out with the first score after each epoch, as on the site, and no longer once an hour. It costs about 3%
  more requests. An installation from before: write `rewards_per_epoch = true` above the first `[[endpoints]]` in `config/config.toml`, then
  `docker/dtao.sh restart`.
- **The settings name a second free node** for the present. The free archive node refuses too many requests for both.

- **New files:** `trail/<number>-<version>.json` has the whole trail of the owner's alpha on a subnet, with every transfer, sale and account
  (`trail_file.py`). `publish_trail = false` switches it off. `live.json` has the name of each subnet from the chain (`subnet_names`).
- **The hint of Owner alpha lock in `live.json`** (`show.h`) lacked its last three figures here: the owner side's locked share of circulating alpha, and
  how much of its lock and of the backers' lock is releasing. It has them now, as on the site.
- **An owner change without a key swap, before the installation:** the first search now also looks at the block before the change. Else the former
  owner's wallets would be missing: Owner cut lock would have no value, and some of his sales would not be shown.
- **The settings file for an installation without containers** names the free node for the present too, as `.env.example` does.
- **`owner_trail.json.xz`** (8 MB) comes with the repository: facts from the chain about old transfers, see Limits in the README.
- **An installation from before** gets its new tables with `docker/dtao.sh start`. Days it already has keep the validator take as 0.2.15 read it. To
  have them made anew: `docker/dtao.sh remove`, then `start`. The site corrects its own old days with two files, `pool_hours.zip` and
  `old_data.json.xz`. They are not here, because a new installation reads these days itself and has nothing to correct.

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
