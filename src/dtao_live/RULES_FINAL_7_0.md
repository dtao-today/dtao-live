# The rules, version 8.1 (31 Dec 2026)

This file is the authority for the rules. It is valid from release 0.2.9 on.
**New in 7.1: contracts a payment router pays into, 10.8 "Contracts".** In force from release 0.2.14 on.
**New in 7.2: we follow a lock, not the wallet, 10.14 "Locks that move", with 10.10 and 10.15 T9.** In force from release 0.2.15 on.
**New in 7.4: we follow the owner's alpha through any number of wallets, and miner pay has one definition for every check, 10.3, with 10.8, 10.10, 10.12 to 10.17.** In force from release 0.2.16 on. Version 7.3 was never in force.
**New in 8.0: the score goes from 0 to 10, with a table of limits for each check, 10.4.** In force from release 0.2.19 on. No value of a check changes.
**New in 8.1: a lock counts for the alpha kept before it, and the owner side has 30 days to lock: Owner cut lock, 10.32.** In force from release 0.2.19 on. Version 8.0 was never in force alone.
**Every section says only what is in force.** The code names the sections (for example "RULES 10.15 T9"), so a number whose rule is gone stays, with one line that says where the rule is now.
The exact chain reads and formulas are in https://dtao.today/agents.md. When the two differ, that is a fault: report it, do not choose.
**Owner means the whole team behind the subnet.** We don't tell apart who in the team holds a wallet, so the group is called "Controlled by owner".
Words: **owner's wallets** = set K of section 2. **Owner key** = one of these accounts itself. **Owner side** = the owner's wallets; with Tracing on also the wallets the owner controls.

## 1. The rule in one paragraph
See 10.1.

## 2. Scope: which wallets count in which check
| Set | Who | Owner alpha lock | Rug risk | Owner flow | Owner cut lock |
|---|---|---|---|---|---|
| **K. Owner's wallets** (Off and On) | the subnet owner coldkey, the coldkey of the owner hotkey, every key these were swapped from or to (10.17), and whoever holds a proxy of type `Any` on an owner account without a key of its own (10.23) | their locks, on any hotkey | unlocked alpha | buys and sells | yes |
| **C. Controlled by owner** (On) | a wallet outside K that carries a control sign (10.22) | as K | as K | as K | as K |
| **A. Wallets with alpha from the owner** (Off and On) | any wallet outside the owner side with an account (10.3) | no | no | its sales of the owner's alpha | no; an owner's lock it holds is followed (10.14) |
| **W. Large holders** (On) | any wallet outside K and C whose holding (10.29) is MORE THAN 10% of circulating alpha at the score block; only addresses without a key are out (10.13 L6) | no | unlocked alpha | no | no |
| **B. Backers** (Off and On) | any wallet outside the owner side with alpha locked on the owner's hotkey, no size cut-off | that lock | no | no | no |

- With Tracing off there is no C or W. One exception: whether a transfer is miner pay is the same in both views, so a wallet that is owner side with Tracing on is no miner with Tracing off either (10.3.6). A lock that a controlled wallet holds on the owner's hotkey counts as backing with Tracing off and as the owner side's with Tracing on. Its locks on other hotkeys count with
  Tracing on only, so Owner alpha lock can be higher there.
- A wallet can be in two of A, W, B. It then does both jobs and has ONE row (10.2).
- A former owner's wallets are in set A from the change on (10.16). In no set: a wallet for what it got as miner pay (10.3.6).

## 3. Control signs
The signs are in 10.22. Paying the owner, or sending alpha back to the owner, is never a sign: the receiver can do that alone. The sign is shown on the wallet's row and named in agents.md.

## 4. Definitions for the engine
1. **Owner alpha lock** (Off and On) = (alpha locked by the owner side on any hotkey + alpha locked by anyone else on the subnet owner hotkey) ÷ circulating alpha (10.29). Permanent locks count in full, releasing locks at
   what is still locked at the block (the chain's `UnlockRate`, 934,866 blocks). A lock pledged in a buy-long is still a lock (10.21).
2. **Rug risk** = how far the price would fall if the counted wallets sold all their unlocked alpha at once. Off: K. On: K + C + W. Unlocked = stake + collateral of longs at the score block − the wallet's own locks on that subnet, pledged
   ones included, − its miner deposit (10.30), floored at 0. Formula with and without open longs: 10.27. Every holder at the score block is tested for W.
3. **Owner flow** (10.25): Off = K + A. On = K + C (all trades) + A. A counts with its sales of the owner's alpha (10.3). **Owner cut lock**: Off = K, On = K + C: their locks, wherever these lie (10.14); across an owner change without a swap: 10.17. Gamma is part of Owner flow: gamma that comes in counts as a purchase, gamma sent to other
   subnets as a sale. It is not part of the Owner cut (10.15 T6).
4. **Owner cut** (net) = subnet owner cut + payment router mining + validator take + other mining of the owner side + old locks released − miner pay (10.3.6; what a payout contract sent back is taken off again, 10.8) − recycled. The card on the page shows the plain sum of its rows, which can be below 0. **Owner cut lock** = of the alpha the owner side kept in the window and the 30 days before it, the share it has locked: 10.32. The Owner cut is of the window alone. Off counts K only: no router mining and no controlled miners; miner pay sent by a controlled wallet or a payment router counts for the owner's part by its account (10.3.6).
5. A missing input is never replaced: 10.24.
6. The file also has the Tracing-on score without the large holders that have no account (information only).
7. Every number a page shows is an amount that counts (section 5).

## 5. Display: every number shown is an amount that counts
| Group in the wallet table | Locked | Unlocked | Traded |
|---|---|---|---|
| Owner's wallets, Controlled by owner | its locks on any hotkey | its unlocked alpha | its net buys and sales in the window |
| Wallets with alpha from the owner | its lock on the owner's hotkey, only when it backs | its unlocked alpha, only when it is a large holder | its sales of the owner's alpha |
| Large holders | its lock on the owner's hotkey, only when it backs | its unlocked alpha | dash |
| Backers | its lock on the owner's hotkey | dash | dash |

A dash means that no check counts the number. It never means zero and never "not measured".

## 6. Limits
1. **The owner can keep a new wallet out of "controlled":** some alpha from elsewhere before the sign is complete, and a first TAO from elsewhere. It is then a wallet with alpha from the owner: its sales of that alpha count, its holdings do not.
2. **Splitting is free.** A holding split into wallets of 10% or less that the owner does not control is not in Rug risk. agents.md, section 8, says so.
3. **Selling is followed to the end of the trail** (10.3). It ends at a listed exchange and at a miner the owner side or its router pays.
4. **Anyone can cross the 10% line on purpose,** by buying or by sending alpha to a wallet just under it. The owner cannot prevent it. The score with Tracing off does not move; the file has the score without such wallets (section 4, 6).
5. **A lock by anyone on the owner's hotkey** lifts Owner alpha lock, with Tracing off too.
6. **Releasing locks** count at what is still locked; about 20.6% frees in 30 days. A permanent lock can be switched to releasing at any time.
7. **Rug risk is a worst case,** all counted unlocked alpha sold at once, not a forecast. Trading fees, interest due since the last charge, and a close that the chain refuses because the collateral does not pay, are not modelled.
8. **Routers.** We cannot tell whether the wallets a router pays are outside miners or the owner's own.
9. No entry.
10. **Other owners** can end a link by sending the wallet alpha or TAO: together more than 10% of the alpha and TAO it got from this owner's side and other owners, and at least 1 TAO (10.22). When a link ends this way, the wallet counts as never linked: its mining and fees are no longer kept alpha, its locks no longer the owner's, its holding no longer in Rug risk; only alpha it got from the owner stays followed.
11. **A link is drawn from transfers.** It does not prove who holds the key. TAO history begins at block 4,880,000.
12. **Split of new alpha, old days.** On 41 single days between blocks 9,493,409 and 9,695,009, on 27 subnets, the block of a change is not known. Those days carry the split they started with (10.31).
13. **Miners.** A wallet the owner funded through an exchange cannot be seen as the owner's. When an owner pays the first registration of a stranger whose wallet never had TAO before, that wallet looks like the owner's own (10.22 sign 2); pay the owner sends it is then no miner pay, in either view: it is followed (10.3.6).
14. **Split routers.** An owner who splits a payment router into wallets that each earn less than 10% of the alpha that reaches miners stays below sign 3 of 10.22. A big miner that traded on another owner's subnet before its sign was complete is not linked as a payment router; it is then a wallet with alpha from the owner, and its holding is in Rug risk only above 10% of circulating alpha. The other way round: a big independent miner (10% or more of the miner alpha) that the owner pays by hand twice, 30 days apart, and that trades only on this owner's subnets, is linked as his payment router: later pay to it is no miner pay, and with Tracing on its balance, trades and mining count for the owner.
15. **Miners are listed once a day.** Which wallets registered on a subnet soon after their first TAO, and which miners earn 10% or more of the alpha that reaches miners, is a list that each installation makes from the chain, up to one block. The service continues the lists once a day. A wallet that registers later, or a miner that grows
    above 10% later, is found with the next list; until then signs 2 (b) and 3 do not link it. For registrations before block 8,420,610 only keys still registered when we read them are known.
16. **Teams with several owner accounts.** A team that owns several subnets under different owner accounts is not seen as one owner.
17. **First block.** The first block is the cheapest moment to buy, so a purchase there can lift Owner flow a lot on a small pool.
18. **Wallets with alpha from the owner under the line.** One that holds 10% or less of circulating alpha is not in Rug risk: free alpha from the owner that waits there is in no check until it is sold.
19. **Payout contracts (10.8).** (a) We can't tell miners from other receivers: some of what a router or its contract pays out may go to wallets of the owner. It counts as sold in Core flow, which is shown but not graded. (b) Ten small payouts are
    enough to make a payout contract; this is no cheaper than paying hidden wallets from the router. (c) Other depositors' alpha counts in Rug risk of the owner; that is fair only where the owner side's keys can release it. We show the proof we
    have and don't decide by it. (d) No entry. (e) A trading or pool contract a router sold through would count as a payout contract; no case today. (f) The contract's own
    sales are sales of an owner-side wallet; its payees are in no set. (g) It is a payout contract from the payout to its 10th wallet on; nothing earlier is changed. (h) A contract that was removed from the chain before we could read it is not known to us; it
    counts as a plain wallet. (i) A controlled wallet whose sign was made and no longer shows stays linked (10.22). A new installation doesn't find such a link, so there the two can differ. (j) Our
    host keeps a status once it is made. A new installation works it out from the chain as of that block, with the lists of its release; in rare cases (a corrected list of large miners,
    a contract that was not in our list yet when the status was made, an owner key whose first block the chain doesn't say, a former owner hotkey whose holder no event names) the two can differ.
    (k) **Alpha from the owner that another wallet puts into a payout contract** is not followed out of it: it is no miner pay, since the sender is not owner side, and when the contract pays it out it counts nowhere, in either view. With Tracing off it stands on the sum line as "let go by a payout contract";
    with Tracing on it stands there as "came home" at the contract and then leaves it uncounted.
20. **Locks that move (10.14).** (a) An old lock that the owner pays to its own miner, that the miner unlocks and the owner locks again, counts as new: a payout ends our hold on that lock.
    (b) When the chain itself takes a part of a pledged lock (`LendingBuyLongLockReduced`; none so far), that part counts as unlocked in Owner cut lock (10.32). (c) A block in which several wallets of a subnet send locked alpha to each other in a circle may
    not say who got which lock. Then the owner side whose lock it was has no Owner cut lock on that subnet; no other subnet is touched. No such block so far.
21. **Alpha from the owner (10.3).** (a) **A friend or a buyer:** we cannot tell them apart. A buyer's later sale of the owner's alpha counts for the owner. (b) **A wallet where many people's alpha is mixed** (a vault, a desk, an exchange that is not on the list) gives the owner clean alpha back: others carry the
    owner's alpha away, and the debit comes when, and if, they sell. (c) **A listed exchange:** a deposit counts in full once, also when the alpha is stock for a listing and is never sold; after its window it is gone from the score, though the alpha may still be the owner's. (d) **Miner pay has no limit of amount and is never in Owner flow.** Whatever the owner side sends a miner, and whatever goes out through a payment router or into a payout contract, counts as sold in Core flow, which is shown and not graded. An owner can make a miner of his own: one registration and one miner reward from a validator he runs, ready after one epoch, on most subnets about 72 minutes. Or he runs the payment router (limit 8). Then any amount of his alpha goes out this way, and Owner flow, Owner cut lock and Rug risk read clean; Owner alpha lock can't be made up this way. A reader still sees it: in Core flow as "Miner rewards, paid by the owner", in Owner cut as "Paid out to miners", and payment by payment, with the receiver, on the tracing page. (e) **Kept alpha:** miner pay comes off the kept alpha, so the same owner can read "0% cut", grade 10, in Owner cut lock. Alpha that a miner sends back to the owner side is not added to the kept alpha again, and paid out once more it comes off again; it then shows as unlocked alpha of the owner side in Rug risk, and locked again it counts as a new lock. (f) **A payment router with Tracing on:** what it buys counts as a buy of the owner side in Owner flow, and what it pays out never as a sale there, also when it pays out alpha the owner put in or alpha it bought. **A new payment router:** its sign needs two payments of the owner 30 days apart. Until then it is a miner like any other: what the owner sends it is miner pay if the chain paid it a reward in the 30 days before, and that alpha counts once more when the router pays it out (10.3.6). What it got from the owner without a reward in the 30 days before is followed, also through its payouts before the sign. (g) **Miner pay before block 8,576,000** goes by the UID alone: our reward events do not reach further back. (h) **An owner change to a second key of one's own:** the
    trail goes on, but Rug risk and Owner alpha lock stop counting the old wallets that day, and what they mine or earn in fees after the change is no longer kept alpha. (i) **Waiting:** a window is a window. (j) **TAO through an exchange** to a wallet that buys and sells on its own is not seen. (k) **Longs and shorts** of the owner side enter no flow, from the opening trade to a default (10.21). (l) **Sell first,
    pay later,** and its quiet form: a partner who holds stock gives the owner clean alpha for the owner's and never sells. The owner's alpha then waits at the partner, and the clean alpha is not followed. (m) **A payout contract:** alpha sent into it is miner pay at that moment, whoever gets it later (19 (a)); what lies in it is in Rug risk with Tracing on only (10.8). (n) **The buyer of a subnet** is charged with the seller's later sales and with what the seller's locks release; locks
    the buyer made before he became owner do not count in Owner cut lock (they count in Owner alpha lock). (o) **In a wallet that also has alpha of its own,** the owner's alpha counts as the first to leave: its sales count as the owner's until that amount is used up, also when it meant to sell its own.
    (p) **A wallet that makes a market with alpha from the owner** counts with its sales only; its buys do not offset them (10.13 L3). (q) **Pay for work that is not miner pay:** a miner paid by hand whom the chain paid no miner reward in the 30 days before; a miner's second wallet; a validator. Alpha sent to them stays the owner's alpha and its sale counts in Owner flow. Where the chain burns the miners' rewards there is no way around this: no reward, so no miner, and no payment router, since a router is a miner that earned 10% of the miner alpha. Pay by hand can't be told from any other payment there. (r) **A buy that is paid out:** an owner who buys alpha in the pool and pays it to miners keeps the plus of the buy in Owner flow, and the payout is no minus there. With a miner of his own (d) he can so set a plus against counted sales of his alpha by other wallets. The buy is real TAO into the pool; the payout shows in Core flow. (s) **A link that ends:** the wallet then counts as never linked, for miner pay too. An owner who gets the link of a wallet ended (10.22, the 90% test) so turns his earlier transfers to it into miner pay, if the chain paid it a miner reward in the 30 days before each; that is the miner of his own of (d), made afterwards. A sale of that alpha that counted in Owner flow then counts no more, so a grade that was shown can rise afterwards.

## 7.
No rule.

## 8.
No rule.

## 9. Older control signs
Gone: one rule set for every wallet, old and new. All signs are in 10.22, and every link is recalculated by them.

## 10. The rules in detail
The test for any rule: a reader must be able to trace a number from the page to the chain using only what the site shows: its cards, the wallet table and the tracing page. A rule that fails this test is not added.

### 10.1 The rule (one paragraph)
We score only what anyone can check on chain. With Tracing off we count the owner's wallets: how much alpha they locked, plus alpha anyone else locked on the owner's hotkey (Owner alpha lock); how far the price would fall if they sold all
their unlocked alpha (Rug risk); what their net buying or selling would do to the price in today's pool (Owner flow); and how much of the alpha they kept they have locked (Owner cut lock). Alpha that leaves them is followed through any number of wallets: its sales count in Owner flow, and a lock the owner made stays its lock (Owner cut lock). What the owner side pays a miner, and what its payment router pays out, is miner pay: it counts as sold when it is sent, in Core flow, and comes off the owner's cut (10.3.6). Tracing on adds two things. Wallets the owner controls count like the
owner's own, in every check. Rug risk also counts the unlocked alpha of every large holder: any other wallet with more than 10% of circulating alpha, whoever owns it.

### 10.2 Scope and names
1. Set W is called "Large holders".
2. **Every wallet is listed once**. Its one row shows what it adds to each check.
3. No rule.
4. A wallet the owner controls is a sender like the owner's wallets: alpha that leaves it is the owner's alpha, from the block it joined (10.3).

### 10.3 Alpha from the owner
**The principle.** Alpha that was in the owner's wallets stays "alpha from the owner", whoever holds it, until it is sold or burned; when it is sold, that is the owner's sale. A lock the owner made stays the owner's lock wherever it goes, in Owner cut lock (10.14).
**Miner pay is the one other end.** What the owner side pays a miner, and what the subnet's payment router pays out, is miner pay in full: it counts as sold when it is sent, in Core flow, and the trail ends there (10.3.6).
Words: **free** = not locked. **Other wallet** = a wallet outside the owner side that has an account. The rules file and agents.md use "wallet with alpha from the owner" for it.

**10.3.1 The account**
- One account per (subnet, wallet). A wallet = a coldkey with all its swapped keys (10.17), over all its hotkeys. A move of alpha inside one wallet changes no account.
- It holds one amount, `held`, in rao: alpha from the owner in this wallet that is not inside a lock the owner side made. Totals: `in`, `sold`, `to_exchange`, `passed_on`, `ended`, `home`.
- Locks the owner side made are followed by 10.14 (lock parts); they are not in `held`. What such a lock releases in another wallet goes into `held`.
- The account changes by events only, in the order block, extrinsic index, event index. No balance read changes it. No later event on chain re-labels an earlier one. Two stated exceptions: a wallet whose link ended counts as never linked (10.3.2); a join adds the purchases of the 1,296,000 blocks before it to the account (below). A list or a read that arrives later (exchange list, a reward event, a sign found late) is used for all blocks from the next calculation on.
- An owner-side wallet has no account: all it holds is the owner's.
- **A purchase before a join.** A wallet that is owner side at the score block counts with all its trades of the window (10.14), also those from before it joined. So every purchase it made in the 1,296,000 blocks before it joined, a swap from another subnet included, goes into its account at the block of the purchase and stays there, with no time limit. In its account that alpha leaves first, like alpha from the owner, until the wallet joins; from then on all it holds is the owner's (10.3.2).
- **One source.** The ledger is the only source for the sales of the owner's alpha in Owner flow, for "Paid out to miners" in the kept alpha, and for the leg "Miner rewards, paid by the owner" of Core flow. In that leg a payment router's payouts stand in full in both views, from its transfers (10.25); with Tracing off the ledger gives the owner's part of them for the kept alpha. Every alpha that left the owner side is in exactly one place: held, in an owner's lock, sold, sent to an exchange, miner pay, burned or taken, back home, or let go by a payout contract (10.8).

**10.3.2 Start, join, leave**
- **Start.** A transfer carries its whole amount as the owner's alpha only if the sender was owner side at that block (for a controlled wallet: by the signs and sums of 10.22 as they stood at that block). One stated exception: a wallet whose link ended without an owner change counts as never linked, so a transfer it made while the link stood carries only the owner's part too (Leave). From any other sender it carries only the owner's part by the sender's account (10.3.3).
- **Join.** A wallet that joins the owner side (a sign completed, a coldkey swap to it, a proxy of type `Any`) is owner side from that block. Its account is closed into `home`. What it sent before stays as it was counted, but for alpha it bought in the 1,296,000 blocks before (10.3.1). A wallet controlled by today's owner is owner side at the earliest from the block at which the key it is linked through became one of the owner's wallets; before that block it is another wallet. So it joins at the later
  of that block and the block its sign was complete. After a coldkey swap the seller's controlled wallets keep their earlier block, since old and new key are one wallet (10.17); wallets the buyer's key controlled before count from the swap. This is for the trail and the account only: the trades of the
  window of a wallet that is owner side at the score block still count by its final class (10.14).
- **Leave.** At an owner change without a coldkey swap the former owner's wallets, and the wallets it controlled, become other wallets at that block, each with an account of all it holds outside the owner's locks; locks they made while they were owner side stay the owner's locks (10.16). A wallet whose link
  ended without an owner change (the 90% test, the wallet it rests on, a proxy removed) is treated as another wallet from the start: its account holds only alpha from the owner.
- **Coldkey swap.** Old and new key are one wallet from the swap on (10.17). The buyer's key was a different wallet before.
- **Subnet number registered anew.** The ledger starts at the registration block of today's subnet.
- **Every trade counts once.** For a wallet that is owner side at the score block, all its trades in the window count as the owner side's own trades (10.14), and the events of an account it once had are not counted beside them; the account still goes down with
  what leaves. Its exchange deposits stay counted. For every other wallet, a sale counts by its account at that block; while a former owner's wallet was owner side, its account was all it held. Sales a former owner's wallet made in the window before the change stand on "Alpha sold by the former owner". A wallet whose link ended counts by its account only, on "Owner's alpha sold by other wallets".

**10.3.3 Events at another wallet w**

| Event | What the ledger does |
|---|---|
| Alpha from the owner arrives | Tests in this order: (1) w is a listed exchange: 10.3.5; (2) the transfer is miner pay (10.3.6): it ends, `ended` at the sender when the sender has an account; (3) else `held` goes up by the part that is not inside an owner's lock. The owner's lock that comes along: 10.14 |
| Something leaves w (sale, swap to another subnet, transfer, burn) | Free alpha leaves first on chain; of a lock that moves along, the owner's part goes first (10.14, 5). Of the rest, the owner's part = min(that amount, `held`). Sale: `sold`, τ = τ of the sale × owner's part ÷ amount sold. To an owner-side wallet: `home`. To another wallet: arrival there, also when that wallet is a miner (the sender is not owner side, so it is no miner pay). One exception, with Tracing off: w is owner side with Tracing on (a controlled wallet, a payment router) and the transfer is miner pay: the owner's part of it is miner pay, `ended` (10.3.6). Burn: `ended` |
| An owner's lock in w decays or is unlocked | As 10.14: the owner's release; the amount goes into `held` |
| w locks, unlocks, buys, mines, earns staking rewards, receives other alpha | Nothing. One exception: a purchase before a join (10.3.1) |

- **Collateral and miner deposit** stay in `held`. Collateral the chain takes (default or liquidation) leaves like any outflow, the owner's part first: `ended`, counted nowhere (10.21). These are the four events `LongDefaulted`, `LongExpired`, `BuyLongDefaulted`, `BuyLongExpired`. Interest charges are not among them. And the part of a pledged lock of the owner that the chain takes (`LendingBuyLongLockReduced`): a release for Owner cut lock (limit 20 (b)), `ended` for the trail.
- **Alpha sent to an account without a key** (pallet accounts) changes no account (10.15 T7). Only the all-zero address and a burn or recycle event end it.
- **A burn by another wallet** is `ended`.
- **The sum line** per subnet: left the owner side = sold + sent to exchanges + ended (miner pay, burned, taken by the chain) + came home + held + inside the owner's locks + let go by a payout contract. An owner's lock that goes to an account without a key counts as left. Every purchase that went into an account counts on the left side too.

**10.3.4 Sold, not sold, ends**

| Case | Result | Reason | How the chain shows it |
|---|---|---|---|
| Pool sale by any wallet | **SOLD** at that block | The pool pays | `StakeRemoved`, `LimitOrders.OrderExecuted`; τ as emitted |
| Swap or move to another subnet | **SOLD** on the origin subnet (10.15 T8) | It goes through the pool | the stake events of one extrinsic |
| Free alpha sent to a **listed exchange wallet** | **Counted as sold** at that block, once and for good | Inside, all customers' alpha is one balance | the list of 88 (10.23) |
| Any other wallet with other alpha: a person, a fund, a desk, a contract that no payment router pays into, an exchange that is not on the list | **NOT SOLD**; followed, the owner's alpha first | One rule; no test that can be made or prevented by hand | 10.3.3 |
| Private (OTC) deal, free alpha | **NOT SOLD** at the deal; the buyer's sale counts | The chain shows no payment for sure (10.6) | `StakeTransferred`; TAO going back is shown, never used |
| Private (OTC) deal, alpha in the owner's lock | **NOT SOLD**; the lock is followed in any wallet, an exchange included | The liquidity the definition calls good | lock read before and after (10.14) |
| Collateral, miner deposit | **NOT SOLD**, held | The wallet still has it | `Lending.*`, 10.30 |
| Burned, recycled, sent to the all-zero address | **ENDS** | Nobody has it | the event |
| Sent to a **miner** (a wallet the chain paid a miner reward in the 30 days before) by a wallet that is owner side with Tracing on; with Tracing off the owner's part, when a controlled wallet sent it | **MINER PAY**, in full: counted as sold at that block in Core flow; ends | Miners are paid by the chain and by the owner | 10.3.6 |
| Paid out by a payment router to a wallet outside the owner side, or sent into its payout contract | **MINER PAY**, in full, whoever receives it (Tracing off: the owner's part for the kept alpha; in Core flow in full, 10.25) | Its receivers are the miners it pays | 10.3.6, 10.8 |
| Sent by the owner side to any other wallet: no miner reward in the 30 days before, with or without a UID | **NOT SOLD**; followed | Nothing on chain says it is a miner | 10.3.6 |
| Sent to a miner by a wallet that is owner side in neither view and is no payment router | **NOT SOLD**; followed like any transfer | Only the owner side pays miners for the owner | 10.3.3 |
| Back to an owner-side wallet | **HOME**; nothing counts | The owner has it again | `StakeTransferred` |

**10.3.5 The exchange, exactly**
- Value = what one pool sale of that amount would have paid at that block: T × a ÷ (R + a), with the pool of the block before (`SubnetTAO` and `SubnetAlphaIn` at block b − 1; several deposits in one block are each valued on that same pool).
- Nothing that comes out of a listed exchange wallet is alpha from the owner, and nothing undoes a deposit. Alpha an exchange sends to an owner-side wallet is the owner's, like any alpha there.
- A wallet on the list is an exchange for its whole life.
- An owner's lock at an exchange wallet is followed. What it releases there counts as sold at the daily point (every 7,200 blocks) at which it is read, at the pool-sale value of that block.

**10.3.6 Miner pay, exactly**
- **One definition for every check, card and view.** A transfer of alpha at block b is miner pay if the receiver test lets it through and R or M holds. Nothing else is miner pay.
- **Judged at block b.** Who is owner side, who is a payment router (its sign complete, sign 3 of 10.22: at the owner's transfer that completes it or, when the 10% came later, at the block of the first list that shows them), which contract is a payout contract (10.8) and who is a miner is taken from what the chain shows up to that transfer, the transfer itself included. Nothing later changes the answer: not a sign completed later (a sign that was complete then and is found late is used for all blocks, 10.3.1), not a registration or a reward, not what the receiver does with the alpha. The stated exceptions of 10.3.1 hold here too: a wallet whose link ended without an owner change counts as never linked, as everywhere (10.3.2), so that every installation works out the same answer from the chain. A transfer to such a wallet is then judged by M like a transfer to any other wallet, and what it sent is no miner pay: it carries the owner's part by its account and is followed (10.3.2; limit 21 (s)).
- **The receiver first.** Never miner pay is a transfer to: a listed exchange wallet (10.3.5); the all-zero address (burned); an account without a key (10.3.3); a wallet that is owner side with Tracing on, a payout contract excepted (`home` with Tracing on, followed with Tracing off).
- **R.** The sender is a payment router of the subnet; or the receiver is its payout contract and the sender is owner side with Tracing on. It is miner pay whoever receives it, also when the router pays out alpha the owner put in or alpha it bought. The sign's block decides for the owner's alpha only; a router's own rewards and their payout count by its final class for the whole window (10.8).
- **M.** The sender is owner side with Tracing on, and the receiver is a miner at block b: the wallet got at least one miner reward on this subnet in the blocks b − 216,000 to b − 1. A miner reward is a reward event of an epoch, on any mechanism, for a hotkey the wallet owned at the block of that epoch; validator dividends, and rewards the chain withheld or burned, are none. The amount doesn't matter, and no UID at block b is asked. The wallet is the coldkey with all its swapped keys. Before block 8,576,000, the first block whose 216,000 blocks before all have complete reward events, a UID at block b stands in for the reward. From that block on a reward event that can't be read counts as none.
- **Tracing off and on** give the same answer; they differ in the amount only. With Tracing on the whole transfer is miner pay. With Tracing off the whole transfer is miner pay when one of the owner's wallets sent it; when a controlled wallet or a payment router sent it, which is another wallet there, the owner's part by its account is (the owner's alpha leaves first), and the rest is not the owner's alpha. That part is for the kept alpha and the trail, and for a controlled wallet in Core flow too; a payment router's payouts count in Core flow in full in both views (10.25).
- **In full.** There is no limit of amount and no test of what the miner earned. Miner pay counts as sold at the block it is sent: in Core flow, at the τ value the chain's event gives the transfer, on the leg "Miner rewards, paid by the owner"; never in Owner flow. It comes off the kept alpha as "Paid out to miners". It ends the trail (`ended`): what the receiver does with it later counts nowhere.
- **Not miner pay,** so the alpha stays the owner's and is followed: a transfer by the owner side to a wallet without a miner reward in those blocks, for example a validator, a wallet with a UID and no miner reward, a miner's second wallet, a miner whose rewards the chain burns; and a transfer to a miner from a wallet that is neither owner side with Tracing on nor a payment router.
- **Locked alpha** that is miner pay ends in full with the payment: it comes off the new locks too, and its release counts for nobody (10.14, 6).
- **Sent on or sent back.** Miner pay stays counted whatever the receiver does with it. Alpha a miner sends to an owner-side wallet is the owner's again, like any alpha that wallet receives: it is no undone payout, it is not added to the kept alpha again, and its later sale counts in Owner flow. The one stated exception: what a payout contract sends back comes off "Paid out to miners", at most the amount counted when it went in (10.8).
- **Counted twice, stated.** Four cases, and no other, put the same alpha in two legs of Core flow. (1) A miner that joins the owner side later: the payout stays, and its trades of the window count by its final class (10.14), so its sales of that alpha count in Owner flow too. (2) Miner pay that is sent back to the owner side and sold there, or paid out again; in either view when it comes back to one of the owner's wallets, with Tracing on also to a controlled one. (3) A payment router before its sign is complete is a miner like any other: what the owner side sends it then is miner pay by M, and when it pays that alpha out it is miner pay once more, by R (Tracing on, and in Core flow in both views). (4) Alpha that went into a payout contract as miner pay and that the contract itself sells in the pool: with Tracing on that is a sale of an owner-side wallet (limit 19 (f)).
- "Registered miner" in the control signs (10.22) is a test of its own, a UID at the block of the transfer; it does not decide what is miner pay.

**10.3.7 The lines of Owner flow**
- "Owner side bought"; "Owner side sold"; "Owner's alpha sold by other wallets"; "Alpha sold by the former owner" (only when there is one, 10.16); "Sent to exchanges, counted as sold"; then Gamma.

### 10.4 Grades
| Grade | Rug risk | Owner flow | Owner alpha lock | Owner cut lock |
|---|---|---|---|---|
| 10 | under 3% | 0% or better | 20% or more | 95% or more, or nothing kept |
| 9 | under 5% | −1% or better | 15% or more | 90% or more |
| 8 | under 10% | −3% or better | 10% or more | 75% or more |
| 7 | under 15% | −5% or better | 5% or more | 50% or more |
| 6 | under 20% | not possible | not possible | not possible |
| 5 | under 25% | −10% or better | 3% or more | 25% or more |
| 4 | under 33% | −15% or better | everything below | everything below |
| 3 | under 50% | −20% or better | not possible | not possible |
| 2 | under 66% | −30% or better | not possible | not possible |
| 1 | under 80% | −50% or better | not possible | not possible |
| 0 | otherwise | otherwise | not possible | not possible |

The score is the weakest check. **8 to 10 is Aligned, 5 to 7 Mixed, 0 to 4 At risk.** So without locks a subnet has at most a 4, and only Rug risk or Owner flow can bring it below 4.

**These are the built-in limits. The host can set others.** For each check the limits of its grades go from the lowest to the highest, each one stricter than the one before. The grades themselves, the 4 of the two locks and the three groups are fixed. Everything that shows or uses a limit takes the ones in force: the grades, the colours, the gauges, the hints, the methodology. live.json names them.
**One score, one set of limits.** Every score carries the version of the rules, and with other limits than the built-in ones a short mark of them ("8.1-3fa2"). A value does not depend on the limits. So a stored score with other limits is graded again from its stored values when it is used: the grades of the four checks first, then the score, and in the same way the score without unlinked large holders. A score graded again was tested for open links with the limits it was made with (10.24); it stands until the next scoring, which asks again with the limits in force. When a check without a value could now decide the score, there is no score until the next one is worked out (10.15 T3). A stored result without a score stays without one until the next scoring. Owner cut lock of the rules before 8.1 is another number: it is never graded or shown as one of 8.1. After the update every value is worked out again before the first new score.
**A set of limits that can't be used** (a grade or a limit is missing, has the wrong sign or is out of order) is not used: the last good ones stay in force.

Grades use unrounded values (10.13 L9). A flow of less than 0.000000001% is what is left of a sum of floats that is 0, and is 0. On the 180-day view Owner flow is graded on the net of an average month (10.25). Core flow is shown the same way and is not graded.
Display: the lines under "Owner flow" and "Core flow" read "price impact 30d" and "price impact monthly". On the 180-day view the TAO in the table is a month of the total too (from 30 trading days on), and so are the rows of the cards.

### 10.5 Statements the methodology must carry
- Rug risk is an estimate: how deep the price would dive if the owner side and every large holder sold all their unlocked alpha at once.
- Splitting a holding into wallets of 10% or less keeps it out of Rug risk.

### 10.6 No special cases for wallets with alpha from the owner
- **No money test.** A transfer for which TAO came back is NOT a sale by the owner. The receiver is an ordinary wallet with alpha from the owner: its later sales of that alpha count.
- **No list of funds.** A fund the owner sent alpha to is a wallet with alpha from the owner like any other.
- **The account is in alpha.** Tags show the amount in alpha.

### 10.7
No rule.

### 10.8 Routers, feeders and recycling
Self-mining is judged by what happens to the mined alpha, not only by who earns it.
- **Payment router** (name and hint: "Collects miner rewards and passes them on to the miners.") = a wallet that meets sign 3 of 10.22, whatever other sign it has, and its later swapped keys. Contracts: below.
  Its mining is "Payment router mining", its payouts to outside wallets and to its payout contract are "Paid out to miners" and come off the net Owner cut, its balance counts in Rug risk, its own sales and buys in Owner flow. What it pays out is miner pay in full, whoever receives it (10.3.6). Its mining, its rewards in Core flow and its payouts have one start: all count by its final class for the whole window (10.14), as before, also for the days before its sign was complete. Only the owner's alpha is judged at the block: what the owner side sent it before the sign is miner pay by M or followed in its account, and the followed part it passed on before the sign stays followed and is no miner pay, in Core flow too. A wallet that was owner side by another sign before its router sign had no account then: everything it sent out in that time was the owner's alpha and stays followed in full, but for what it paid a miner, which is miner pay by M. Its mining of that time then stands in the kept alpha without a payout against it: strict against the owner, and stated. What it sends to an owner-side wallet is no payout: nothing comes off the kept alpha and Core flow has no entry for it. With Tracing off it is another wallet with an account like any other, and the owner's part of what it pays out is miner pay (10.3.6). Once its sign is complete, alpha the owner's wallets send it is followed in that account, never miner pay.
- **Contracts.** A contract (an account with `Contracts.ContractInfoOf`) that a payment router of the subnet pays into is on the owner side by that alone, from the router's first transfer into it and while the router is linked. Its whole
  balance counts in Rug risk. Once it has sent alpha to 10 or more different outside wallets it is a payout contract, from the block of that 10th payout on and for good: alpha the router or any other owner-side wallet sends into it from then on is "Paid out to miners" at that moment (miner pay, 10.3.6), and what the contract pays out afterwards is not counted again. What owner-side wallets sent into it before, the router by its final class among them, less what it sent out or sold since (that alpha first; what it sent to an account without a key lowers this stock too, though it changes no account, 10.15 T7), counts as sent into it at that block; with Tracing off the owner's part of it, by the senders' accounts. What went in and out before, the 10th payout included, is judged as for any owner-side wallet and is not changed. Alpha it sends back to an owner-side wallet comes off "Paid out to miners", at most the amount counted when it went in. Other depositors' alpha, and what the contract pays to
  others, are not followed. Until the 10th wallet it is a wallet of the owner side like any other. Whether it is a payout contract is judged at the payout to its 10th outside wallet, with the owner side as the chain shows it up to
  that block; what changes later doesn't undo it: the status is stored with the block of that payout and stays. Never an exchange, an owner key or a wallet that other owners pay too (the 90% test of 10.22).
  - *When it is judged* goes before the other details when they clash. A payee linked after that block still counts among the 10; a payee that was owner side at its payout doesn't count, also when its link ends later. This is a stated exception
    to "a wallet whose link ended counts as never linked" (10.3.2), as the block at which a sign is made. Accepted gap: an owner who pays 10 wallets of his own that are not linked yet.
  - *Is it a contract:* read at the block of the router's first transfer into it. When that state can't be read, 10.24 holds: no link until it is read.
  - *Outside, for the 10 wallets:* every wallet that is not an owner key and not linked by something that stands without this contract's alpha. The search starts from the chain alone, never from stored links. An owner key of
    which the chain doesn't say since when it is one counts as outside. Once it is a payout contract, links
    that rest only on its alpha end, the earliest ones too: its alpha is a payout, as a router's is in sign 2 of 10.22.
  - *Two payout contracts on one subnet:* a move between them is nothing. Neither is the other's outside wallet. Each counts its own 10 wallets. A contract that is still an ordinary wallet of the owner side is like any other such wallet to it.
  - *A wallet that swapped its key* is one wallet, with all its keys (10.17), among the 10.
- **A controlled wallet that mines without sign 3** is the owner's own miner: its mining is self-mining, and alpha it sends is the owner's alpha.
- **A wallet that passes mined alpha on but has no control sign** is an ordinary miner (a pool): its rewards are miner rewards, and nothing of it is on the owner side. What the owner side sends it is miner pay if it got a miner reward in the 30 days before (10.3.6); else it is the owner's alpha, followed as in any wallet.
- **Custody counts.** Alpha held by a router, or by the contract behind one, counts in Rug risk like any controlled wallet. "Custody for users" is no exception.
- **Router caveat.** "We cannot tell whether the wallets a router pays are outside miners or the owner's own." It stands in the hint and in the limits.
- **Recycled.** Alpha the owner side recycles or burns in the period is not kept: line "Recycled" in the Owner cut block, off the net. It earns no credit as a lock. The Self-mines flag stays.
- **Kept.** A self-miner that keeps its rewards: the alpha counts in Rug risk and the share in Owner cut.
- **Self-mining, no size cut-off.** Every wallet on the owner side is tracked for miner rewards, on every reward mechanism of the subnet, however small. Not counted: rewards the chain withholds from the owner's own hotkey. A wallet that only got alpha from the owner is not owner side; its mining is its own. Routers: 10.20.

### 10.9 Nothing but the text
The engine implements the rules of this file and nothing else. A classification, list, threshold or exemption that is not written here does not act.
- **No known-entity rules.** No list of desks, custodians, funds or staking services changes any class or number. One list of facts acts, and only as 10.23 says: exchange wallets. Names may be shown as labels.
- **A transfer of alpha out of an owner-side wallet starts a trail** (10.3). Free alpha sent to a listed exchange wallet counts as sold at that block.
- **No small-amount limits:** every transfer is followed, however small. Miner pay: 10.3. (The control signs have their own thresholds: 10.22.)

### 10.10 Locks of other wallets
A lock that a wallet outside the owner side makes itself is no lock of the owner: it counts in Owner alpha lock only as backing, when it lies on the owner's hotkey (section 2, B), and nowhere else. Like any lock it is not unlocked alpha in Rug risk (section 4, 2).

### 10.11
No rule.

### 10.12
No rule. A row on the page can carry the flag "wallet with alpha from the owner that mines"; it counts nothing by that.

### 10.13 Clarifications (L1 to L10)
- **L1.** Key changes: 10.17. Forwarding collector: 10.16.
- **L2.** No rule.
- **The buys of a wallet with alpha from the owner do not offset its counted sales (L3).** Buys count only for the owner side, where all trades count.
- **Missing transfer feed (L4).** Nothing is scored on a partial feed: 10.24.
- **Addresses left out of the large-holder test (L6).** Only addresses that have no private key by construction: the all-zero address and pallet accounts (the 32 bytes start with "modl"). Matched by full key. Nothing else is left out.
- **Grades use unrounded values (L9).** Rounding is for display only.
- **Read scope is not a rule.** The engine may read exactly only the wallets near the 10% line; the test itself is always on exact reads. A wallet the holder list puts at 80% of the line or more is read exactly.

### 10.14 Clarifications of Owner flow and Owner cut lock
- **Locks that move: we follow the lock, not the wallet.** This decides whose locks count in Owner cut lock, and the new locks and released locks in the card Owner cut.
  1. A lock the owner side made stays its lock wherever it goes with its alpha, through any wallet, linked or not, with Tracing on and off. What is still locked counts as locked; what its holder releases or unlocks is the owner side's own release.
  2. The maker of a lock is the wallet that locked it, by its last key after coldkey swaps. The maker counts as owner side if it is owner side now. Across an owner change without a swap: only if it was owner side at the block of the lock, so a former owner's lock made in its time counts (10.16, 10.17), and a lock that today's
     owner made before that change is not a new lock; it counts in Owner alpha lock as any lock of the owner side. A wallet whose link ended without an owner change is no maker of the owner side, for the whole window.
  3. All parts of a holder's lock are of the holder's kind, permanent or releasing. A wallet that never set a kind is releasing, the chain's default.
  4. A lock that comes to the owner side with a transfer is never a new lock. The owner side's own part comes back as it left; a part made by others counts like a lock held at the window start.
  5. When a part of a lock leaves or is unlocked: at a wallet outside the owner side the owner side's part goes first, then other parts that were moved there, then the wallet's own. At an owner-side wallet, parts made by others go first. Older parts go before
     new ones. When a wallet sends alpha several times in one block, its unlocked alpha goes first.
  6. **Payout:** locked alpha that is miner pay (10.3.6) comes off the new locks and, as any miner pay, off the kept alpha. The same holds for locked alpha sent to the all-zero address: it comes off the new locks, and off the kept alpha as recycled (10.8). From then on its release counts for nobody, in the
     window and after it. When it comes back to the owner side, the payout is not undone: the lock comes back as a part made by others (4).
  7. What opened and is locked again within 30 days is no new lock: 10.32 (d).
  8. **No value** when a move is not known or not read, or when the lock of a wallet that holds a part the owner side made is not the one read from the chain. A lock that became smaller without an event counts as unlocked at the block where that was seen.
- **Controlled wallets count like the owner's wallets: all their trades in the window.**
- **A wallet that changes class is treated by its final class only,** for the whole window. Alpha such a wallet bought before it joined is followed from the purchase (10.3.1). For a wallet that is owner side at the score block, the events of an account it once had are not counted beside its own trades. For every other wallet a sale counts by its account at that block; while a former owner's wallet was owner side, its account was all it held.
- **The account runs over the wallet's life:** sales before the window use it up.
- **Wallets with alpha from the owner are never in Rug risk** (unless a large holder on their own) and never in Owner alpha lock except as backers.
- **Nothing kept** (what the owner side kept in the period of 10.32 is under 1% of the new alpha of that period): Owner cut lock has grade 10 and shows "0% cut"; the share is not graded.
- **Exact inputs.** No holding, feed or reserve is replaced by an older value or by zero. A data run made by hand stops and lists what is missing; the live service follows 10.24.
- **Tracing off counts the owner's wallets, the locks these wallets made, wherever they are, the sales of alpha that left these wallets (10.3), and the backers.** Any other wallet counting there is a defect. The miner pay test alone uses the links (10.3.6).

- Numeric tolerances are for float noise only (at most 0.011 alpha); they never decide a class or a grade.

### 10.15 Details of the engine (T1 to T12)
- **T1, T2.** No rule.
- **T3, a check without a value.** The subnet has no score, unless another check is already at grade 0: then the score is 0. Only Rug risk and Owner flow can be at 0. A new subnet has no score in any case (10.26). Nothing kept is not a missing value (10.14).
- **T4, recycled.** The Recycled line counts up to the view's gross owner cut, so recycling alone never takes the net below zero. The events' full amount is stored beside it.
- **T5.** Nothing kept: 10.14.
- **T6, gamma.** Gamma paid out is not part of the Owner cut: it is not in the kept alpha that Owner cut lock divides by. It counts in Owner flow.
- **T7.** Alpha sent to an account without a key changes no account.
- **T8, a transfer that ends on another subnet.** It goes through the pool: it is a sale by the sender on the origin subnet. Nothing arrives in the receiver's account by it. On the destination subnet it is a purchase by the wallet that receives the alpha: a buy of the owner side only if that wallet is owner side.
- **T9.** The parts of a wallet's lock that the owner side made are followed through every lock event (10.14).
- **T10.** Key changes: 10.17. Forwarding collector: 10.16.
- **T11.** A wallet that is owner side at the score block counts with all its trades in the window (10.14). A transfer starts a trail with its whole amount only if the sender was owner side at that block (10.3). The exception of 10.16 stays.
- **T12.** No rule.
- **Pallet accounts** (no private key) have no account.
- **Hand-made lists.** No hand-made list decides a class. The only named wallets are the exchange wallets of 10.23.
- **Owner's wallets.** One owner-side set per subnet. Previous owners and their wallets are in set A (10.16).

### 10.16 Former owners, and the forwarding collector
- Which key changes carry the history on: 10.17.
- **A former owner.** At an owner change without a coldkey swap the former owner's wallets, and the wallets it controlled, leave the owner side (10.3): each has an account of all it holds at that block outside the owner's locks. Their sales count in Owner flow on their own line; their rows carry the tag "former owner". Locks
  they made as owner side stay followed (10.14). In Rug risk and Owner alpha lock they count only as large holders or backers.
- **A former owner who still holds today's owner hotkey** is one of the owner's wallets (section 2), but only from the change on. Before the change it counts as a former owner's wallet: its sales of that
  time stand on the line "Alpha sold by the former owner", its buys do not count. This is the one exception to "final class" (10.14).
- **Forwarding collector**: gone as a sign.

### 10.17 Key changes
- **When the owner key changes by a coldkey swap on chain, the history carries on:** the old key and the new key are both the owner's for that subnet (balance, locks, trades, payments, control signs), and every wallet linked through the old key
  stays linked. No judgement of "same owner": a sold subnet keeps its history and the buyer takes over the seller's linked wallets.
- **No other tie.** TAO sent from the old key to the new key, a shared proxy, or another subnet that changed owner at the same time prove nothing.
- **A subnet slot registered anew starts fresh:** the ledger begins at that registration. When the owner changed with no swap event from the old key to the new key, the earlier owner is a former owner (10.16): the trail of its alpha goes on. The subnet owner cut of the whole window still counts, also what was
  paid before the change. Owner cut lock goes, above and below the line, by who was owner side at each block: before the change the former owner's kept alpha (cut, fees, own mining, less payouts and burns) and the locks it made; after it the new owner's. What the former owner's locks release counts at any time (10.14).
- The mechanism of every owner change is read from the chain's events, from a complete read of `ColdkeySwapped`. A change whose events could not be read is never classed by default: no value until it is read.
- Identity checks may allow float and storage rounding (0.011 alpha; 0.02 tau on sums). No tolerance ever decides a class or a grade.

### 10.18 More details (T-a to T-f)
- **T-a.** A wallet that is owner side at the score block counts with all its trades in the window (10.15 T11, with its one exception). For a trail it is owner side only from the block it joined (10.3).
- **T-b.** A coldkey swap of ANY linked wallet carries its link on: the new key takes over the class, the account and the history of the old key.
- **T-c.** Listed on the page is a wallet that adds to Owner flow or holds an owner's lock, in the view. Those under 1% of the check's counted amount stand in one line with their sums. All rows are in the file.
- **T-d.** A figure that counts in no check may appear in a reason text only as information and must be worded so; it never enters an account, a class or a grade.
- **T-e.** For the sign "alpha again and again", alpha came in means alpha the wallet RECEIVED FROM ANOTHER WALLET or BOUGHT. Emission on its own stake or by mining is not an inflow for this test.
- **T-f.** Locks that move are followed in one place (10.14).
- **"Mines"** as a flag of a row (10.12): it earned miner rewards on the subnet inside the view's window.

### 10.19 Two more details
- **Miner registration look-back.** Now part of sign 2 of 10.22: a registration within 30 days of the first TAO.
- **Self-mines flag.** Computed and shown with Tracing on only.

### 10.20 Payment routers are not self-mining
- The miner rewards of a linked payment router are NOT self-mining: no share in the Self-mines flag, no miner mark on its row or on its group line, and its mined amount is not part of the group's "mined" total.
- In the Owner cut block its rewards stay on their own line "Payment router mining", and what it pays out on "Paid out to miners". The router caveat of 10.8 stays.
- Self-mining = miner rewards of the other owner-side wallets, every mechanism (10.8).

### 10.21 Lending positions
- **Collateral** of a long or buy-long, alpha bought with the loan included, counts in Rug risk as the holder's alpha and as UNLOCKED ("pledged in a long"): the holder can close the position at any time. For the 10% line: 10.29.
- **A lock pledged in a buy-long stays a lock**, in Owner alpha lock (owner side and backers), Owner cut lock and Rug risk. Possible on chain since runtime 601, first block 9,773,892. It then sits in
  `Lending.BuyLongLockedCollateral` and no longer in `Lock`; it is valued like any other lock, permanent or releasing.
- **Positions enter no flow.** A long, buy-long or short is not counted in Owner flow or Core flow: neither its opening trade, nor its interest sales, nor what settles it at close, expiry or default. Collateral the chain takes ends the owner's alpha in that wallet's account, the owner's part first; it counts nowhere (10.3).
- (Limit) Registration history starts at block 8,420,610. A miner UID registered and deregistered before that block is not seen by sign 2 of 10.22; current UIDs keep their registration block.

### 10.22 Which wallets are controlled by the owner (one rule set for every wallet, old and new)
"Owner key" and "the owner's own keys" here are the accounts of set K (section 2).
**One of these signs makes a link:**
1. *Owner alpha again and again.* The owner's own keys sent the wallet alpha of this subnet at least twice, the first and the last of these transfers 30 days or more apart, together worth 1 TAO or more. Alpha of a subnet counts only from the registration block of today's subnet on. The value of a transfer = alpha x
   `SubnetMovingPrice` at the last block before it that is a multiple of 7,200 (one price a day); before the first such price of the registration, at that first price. A transfer to a wallet that was a registered miner of the subnet at that
   block does not count. No alpha from elsewhere had come in before the transfer that completes the sign. "From elsewhere" = bought, or sent by anybody who is not an owner key, a controlled wallet or a payment router of the
   subnet; rewards are not alpha from elsewhere (10.18 T-e). The rule is the same for transfers of any date.
2. *First TAO.* The first TAO the wallet ever got came from an owner key, and (a) or (b):
   (a) the owner side sent it alpha of the subnet, within 7,200 blocks before or after that TAO, or all TAO the wallet got before its first own sale or transfer of this alpha came from owner keys. The first own sale or transfer is the first one
   of this alpha at all, also one before the owner's first alpha; when there is none yet, all TAO so far counts. A payout by the chain (unstaking, claims) counts as TAO from somebody else, for the first TAO too. Alpha from a payment router does not count here. Alpha that owner keys or controlled wallets send a
   registered miner directly does count;
   (b) a hotkey of the wallet was registered on this subnet, as a miner or validator (the chain has one registration for both), within 216,000 blocks (30 days) after that TAO (the first registration after it).
   The sign is made at the first moment all of this is true; only what came before counts, and what comes later does not undo it. TAO history begins at block 4,880,000; a wallet already in use then gets no link from this sign.
3. *Payment router.* One key of the wallet earned 10% or more of the alpha that reached miners in 180 days (burned rewards are not in the total: mined alpha ÷ the alpha that reached miners, without what the chain withholds or pays to the owner's
   burn UID; days on which more than 1% of the miners' alpha has no known owner are left out; the shares of two keys are not added), and the owner's own keys sent it, over all its keys, alpha of this subnet or TAO at least twice, the first
   and the last 30 days or more apart, worth 1 TAO or more in all (alpha valued as in sign 1). The 180 days end at the block of the newest list and move on with it day by day (section 6, no. 15). Up to and including the transfer that completes the sign it had itself bought, sold
   or sent alpha only on this owner's subnets (all subnets with the same owner account, with its swapped keys); receiving does not matter. After a trade elsewhere no later transfer makes the sign. Once made, neither later trades elsewhere nor falling
   below 10% ends the link. Transfers to a registered miner count here. This sign goes before the others: such a wallet is a payment router, whatever other sign it has.
4. *Key swap.* A coldkey swap of a controlled wallet carries the link to the new key (10.18 T-b).

**A contract needs no sign** (10.8 "Contracts"). Its row is of the kind "Contract", in the group of controlled wallets; its reason is the first transfer of the payment router into it.

**Links are recalculated from the chain** at every search. Later purchases, or alpha from wallets that own no subnet, do not end one. A link ends only when:
- *other owners pay the wallet too.* A wallet can be controlled by one owner only: it counts as the owner's only if 90% or more of what it got from subnet owners, alpha and TAO by value, came from this owner's side (owner keys, controlled
  wallets and payment routers of the subnet). Otherwise it is not controlled: it leaves the owner side (10.3). For a trail, owner side at a block is judged by the signs and sums as they stood at that block, except for a wallet whose link ended without an owner change: it counts as never linked, also for what it sent while the link stood (10.3.2). In numbers: A = every TAO transfer and every transfer of this subnet's alpha from owner keys, wallets controlled on this subnet and its
  payment routers, plus what the owner's account sent as owner of other subnets it has. This owner's transfers count from any time, also from before it owned the subnet; the same holds for the signs. B = alpha of a subnet sent by the account that owned that subnet at that block, and TAO sent by an account that owned any subnet at that block, for all
  other, unrelated subnets together. Owners of subnets that were removed do not count: only subnets that exist today do. Not controlled when B is more than 10% of A + B and B is 1 TAO or more, alpha and TAO together; or when the wallet is itself the owner account of such a subnet (then always). TAO as it is, from block 4,880,000 on; alpha x slow
  price of its subnet on the day of the transfer, as in sign 1. Transfers to a registered miner count. All of it to the wallet under all its swapped keys. Anyone else counts nowhere; a former owner of this same subnet counts on neither side.
  No time limits: only the two sums at the block count. B = 0: the rule does nothing. It is then controlled on none of these subnets, and at most a wallet with alpha from their owners; on a subnet it owns it stays the owner's key.
  This test comes after the signs, at every search, and works both ways.
  For this test another owner is only the account that owns the other subnet on chain, with its swapped keys, not the coldkey of its owner hotkey and no proxy, no controlled wallet and no router of theirs: there an owner could name a stranger's wallet as his and so take it off another owner's side. For making
  a link, and for this owner's part of the sum, the wider side counts, because there it only matters who acts for the owner. A former owner counts for what he sent while he had the subnet; subnets with a common owner account are one owner;
- the controlled wallet it rests on is not controlled any more;
- the owner changed without a coldkey swap (10.17);
- it is an exchange wallet: those are never linked as controlled.

### 10.23 Rules only, no wallet set by hand
- **Proxies.** Of the proxies of an owner account one kind counts as the owner's own key: when the owner account is a pure proxy, an account without a key of its own, whoever holds a proxy of type `Any` on it controls it. No other proxy counts. The 40
  owner proxies that an earlier version counted are not counted any more, and what rested on their transfers alone ended with them.
- **No link can be set, refused or reopened by hand.** A fix changes the rules for every subnet.
- **Rules and grades use data of the Bittensor chain only, never of a chain an owner controls**.
- A shown proof that decides nothing is allowed: for a contract, that the account which uploaded its code got its first TAO from an owner key.
- **One published list of facts remains:** 88 exchange wallets (two of them, "TAO.com Swap", are known by a name on chain alone). They carry no control sign, and TAO from them is never the owner's; free alpha from the owner sent to them counts as sold (10.3). A wallet on the list is an exchange for its whole life. The list of payment routers is gone: sign 3 of 10.22 is the rule.
- agents.md has the list.

### 10.24 When an input cannot be read
- A missing input is never replaced by zero or by an estimate.
- New data come from our own event index and our own nodes. An outside archive only fills history we never had.
- **An old question without an answer** (was the wallet a registered miner then, was it in use at block 4,880,000; a block older than our own nodes keep) changes nothing: the wallet keeps its class, no link is made or ended, no score is held back. It is named on
  the status page and asked again with the hourly search. A reward event that cannot be read counts as none, so the wallet is no miner and the alpha is followed, for transfers from block 8,576,000 on; when it is read, the next calculation uses it. Before that block the UID decides (10.3.6). **Not so what a wallet held at the block before it left the owner side (10.3.2).** While that read is missing, the view keeps its last value, with its date, until the read is there.
  It is asked again every hour.
- **A new question without an answer**, one our own nodes should answer: the link is "not settled". The score is worked out with each possible answer. All give the same grade: that is the score. They differ, or more than 4 links are open: the score is held back. After 600
  blocks without an answer the link does not count until it is read.
- **Open longs that do not add up** to the chain's own total (`Lending.LongLiftTotal`), or pledged locks that cannot be read: circulating alpha is not known (10.29). No new market cap, lock %, Rug risk or score there until it is; the price goes on.
- **Held values.** A view that has no new settled score keeps the last one and says of which block it is, until there is a new one. Not held: a new subnet, a subnet whose owner has just changed without a swap, except while only the balance named above is missing (what a wallet held at the block before it left the owner side), a check that is known to have got worse than the held score.
- **A wallet that gets another class:** the stored days of Owner cut, Owner cut lock and Core flow are worked out again for the new class before the next hourly value. Across an owner change without a swap: 10.17. The stored days take miner pay from the ledger (10.3.1), per view; days stored with an earlier test are worked out again; before block 8,576,000 only the reward is replaced by the UID (10.3.6). What the chain said about it earlier stays stored, so this needs no old block.
- **A wallet that joins the owner side and whose old days cannot be read**. Until its old days are made again, Owner cut, Owner cut lock and Core flow have no new value with Tracing on, never a value without that wallet. This holds for a newly linked wallet and for one that only had alpha from the owner before; that one counts in its last class until then. With Tracing off they keep their value, unless the wallet is a payment router, or an owner key or a router sent alpha to a newly linked one inside the window. A trade in between brings no value back; the
  next hourly calculation asks again.
- Once a day Owner cut lock and Core flow are worked out a second time, as a check, from our own nodes as well. The values shown come from the hourly calculation and do not wait for it.
- One subnet without a value never holds up the others.
- "Days" that could be read but not made again, because another read they need has no answer, are treated in the same way.

### 10.25 Owner flow and Core flow: the net flow in today's pool
- **The net.** All counted trades of the window are added up in TAO: purchases +, sales −. n = this net.
- **The pool.** T = TAO in the pool at the score block, the same pool as in Rug risk.
- **The value** is what one trade of the net flow would do to the price in that pool:
  net purchase (n >= 0), n TAO go in: 100 x ((1 + n / T)^2 − 1);
  net sale (n < 0, s = −n), alpha worth s TAO at the price of the score block is sold: 100 x ((T / (T + s))^2 − 1).
  A net sale has the same form as Rug risk (u = s / price gives R / (R + u) = T / (T + s)), so the value never reaches −100% and needs no edge rule.
- **Per month.** The 180-day view is graded on the net of an average month: n x 30 / days first, then the formula; days = trading days in the window. The month is not the value of the window divided by 6. With fewer than 30 trading days nothing is converted: the
  plain net counts. The 30-day view is always the plain net.
- **Rows** are shown in TAO only and add up to the net; only the net has a %. In the 180-day view the rows are per month too.
- **What it is not.** It compares past flows with the pool of the score block. It moves when the pool changes, even without new trades: past sales look small when the pool has grown a lot since, and large when it has shrunk. The trading fee of about 0.05% is left out.
- No counted trade = 0%. If the pool is not known, the check has no value.
- **Which trades count:** 10.3, 10.8, 10.13 to 10.15, 10.21.
- **Core flow** (shown, not graded) = the same formula with n = the net of all legs: Owner flow; miner rewards paid by the chain; miner rewards paid by the owner, which is miner pay (10.3.6) at the τ value of each transfer, transfers into a payout contract included and what the contract pays out not counted again (these two −); chain buys (+); root sales (with their sign). Miner rewards paid by the chain are the rewards of wallets that are neither owner side in the view nor a payment router: an owner-side wallet's rewards count when it sells them (Owner flow) or pays them out (miner pay). A payment router's rewards are left out in both views, and in this leg its payouts count in full in both views, but for the owner's alpha that passed through it before its sign and is followed (10.8); the owner's part of 10.3.6 with Tracing off is for the kept alpha. With Tracing off a router's own pool sale of its rewards is in no leg. No alpha is in two legs: miner pay is never in Owner flow, and alpha that is followed is never in the miner legs; the stated exceptions are the four cases of 10.3.6. T is the pool of the score block, also when the legs end earlier.
- **One Owner flow.** In the live values the Owner flow inside Core flow is the Owner flow of the same score, so both cards show the same number.
- **End block of Core flow, live values.** Miner rewards run to the hourly block. When something after it was added (a trade, transfer, lock or burn of a wallet that counts, chain buys, root baskets), the other parts and the days run to the score block; else all
  of it ends at the hourly block. The month and "Outside buying needed" use these days.
- **Miner rewards of all mechanisms.** The split of a mechanism is its entry in `MechanismEmissionSplit` ÷ 65,535; an even split when the list does not have one entry per mechanism. P = the sum of the splits of the mechanisms that have any `Incentive`: one
  without it pays nobody, and its part is not counted as sold. With more than two mechanisms there is no rule yet: Core flow, Owner cut and Owner cut lock have no value.
- **Root sales.** Before block 8,765,683 (runtime spec 441): what the chain sold for root in every block, `SubnetRootSellTao`. From that block on: the net flow of the root baskets through the pool, buys − sales and claims.

- **Window of a younger subnet.** For a subnet younger than the window, the window begins with the block in which trading was switched on, so a purchase in that block counts. That is the block of the owner's start call,
  `FirstEmissionBlockNumber` − 1. Only the trades of Owner flow, gamma included, begin there; the days of the window and the windows of all other checks stay as they are.

### 10.26 New subnets
"New" lasts 60 days from the START OF TRADING, not from the registration. The checks show their values; there is no overall score.

### 10.27 Open longs in Rug risk
- **Lent alpha is not circulating**. The alpha that open longs and buy-longs took out of the pool (`lifted_alpha`) is owed back to the pool and held by nobody. The full formula of circulating alpha is in 10.29.
- **Rug risk closes the open longs of the counted wallets first,** all of them together. With T = TAO and R = alpha in the pool, L = TAO their longs borrowed (`lifted_tao`), A = alpha lent with it (`lifted_alpha`), U = their unlocked alpha (the whole collateral
  less the pledged locks included, 10.21):
  a = R x L / (T − L), the alpha that must be sold to pay back L; never more than U. When L is T or more, a = U.
  Rug risk = 1 − R x (R + a + A) / (R + U + A)^2. Closing alone moves the price by R / (R + a + A) − 1. Without open longs this is 1 − (R / (R + U))^2.
- LIMIT: section 6, 7.

### 10.28 Owner longs and shorts, a card that is not graded
- It lists open positions of the owner's wallets and, with Tracing on, of controlled wallets, linked payment routers included. Wallets with alpha from the owner, large holders and backers are left out: a long of theirs is their own bet. Bars: longs, shorts and net, in TAO.
- Long: the TAO borrowed, `lifted_tao` of `Lending.LongPositions` and `Lending.BuyLongPositions`. Short: `proceeds` of `Lending.Positions`, the TAO its sale paid at the opening; it does not move with the price.
- Opened at `opened_at`. A coldkey swap moves the position to the new key and keeps that block.
- When the positions cannot be read, the card keeps the values of the last read and names their block; without a read since the service started it says that they are not available.

### 10.29 Circulating alpha, and alpha bought with borrowed TAO
- **Principle.** The holder's own alpha is spot, also when it is pledged in a long. Alpha bought with the loan is not: it must be sold to close the long, so it is counted as nobody's.
- **repay of one open buy-long** = min(R x L / (T − L), free). L = `lifted_tao`; R, T = `SubnetAlphaIn`, `SubnetTAO` at the block; free = collateral − the lock pledged in it, at the amount still locked at the block, never below 0. All of free when L >= T. Whole rao, rounded
  down. Each buy-long alone on the pool as it is, then added up.
- **Circulating alpha** = `SubnetAlphaOut` − burned − `SubnetProtocolAlpha` − sum of `lifted_alpha` − sum of repay. One number for market cap, Owner alpha lock, the 10% line and every other % of circulating. Locked alpha is part of it.
- **Holding for the 10% line** = stake + collateral − repay, against that circulating alpha.
- **Rug risk does not take repay off:** the whole collateral counts, less the pledged lock, and the loans of all counted wallets are closed together (10.27).

- **Plain longs** (`LongPositions`) have no repay. The chain has them switched off, none is open. If one opens, circulating alpha of that subnet is not known.

### 10.30 Miner deposit (25 Dec 2026)
- **What it is.** Alpha a wallet put down to register miners: `ColdkeyMinerCollateral[(netuid, coldkey)]`, rao, over all its hotkeys. It is part of the stake and cannot be sold until the miner has earned it free. No row = no deposit.
- **Unlocked alpha** = max(stake − locks not pledged − deposit, 0) + max(collateral − pledged locks, 0). The deposit never comes off the collateral of a long. This holds for Rug risk, for every counted wallet (K, C, W).
- **The 10% line** counts the whole holding, deposit included (10.29).

- **Not readable:** Rug risk of the subnet has no value at that block, never 0.

### 10.31 Split of new alpha (25 Dec 2026)
- The weights (burn, recycle, owner, validator, miner) of `SubnetEmissionWeights` hold from the first block of the window. Each `SubnetEmissionWeightsSet` event replaces them from the block after it on. The chain has these weights since block 9,319,004. Before that: fixed 18 / 41 / 41, and 0 / 50 / 50 where the owner had switched his
  part off (`OwnerCutEnabled`; SN74 from block 9,270,220 on).
- It holds for the owner's part, the validators' part and the miners' part, so for Owner cut, Owner cut lock and Core flow.
- When the weights at the end of a day do not follow from those at its start and the events between, the day is not measured.
- **Not known** (longs do not add up, pledged locks not read): circulating alpha is not known, never an estimate (10.24).

### 10.32 Owner cut lock (rules 8.1)
**Owner cut lock** = of the alpha the owner side kept in the period, the share it has locked. Period: the window and the 30 days before it. Only locks of the owner side count (the owner's keys; with Tracing on also the wallets it controls). Backers' locks count in Owner alpha lock, not here.
(a) **A lock counts for alpha kept before it.** A new lock covers the newest kept alpha that is not covered yet, of its own day and the days before, back to the start of the period. What is left of the lock is a lock of old stock: it counts in Owner alpha lock and in Rug risk, not here, and gives no credit for alpha kept later.
(b) **30 days to lock.** Kept alpha of the last 30 days that is not covered is not due: it is left out. Covered alpha counts from the day it is covered.
(c) **What opens is open again.** Alpha that leaves a lock of the owner side comes off that lock's old stock first, then off the oldest day it covers; that day loses the cover and the kept alpha. The opened alpha is kept alpha of the day it opened. Unlocked by the owner side: due at once. Released by a releasing lock: due after 30 days, like any kept alpha. A release takes the lock in the same order as an unlock: old stock first, then the oldest covered day. So a lock holds only what is still locked, and a later unlock, release or miner pay can open only that.
(d) **Alpha that opened less than 30 days ago and is locked again is no new lock.** A lock first takes back what opened less than 30 days ago, the newest opened first: the old cover and its kept alpha are back on their day, old stock is old stock again, and the opened alpha is gone from the kept alpha of the day it opened. Only what is left of the lock is a new lock (a). What is not locked again before it is 30 days old stays open kept alpha of the day it opened for good: no later lock covers it.
Late cut can still be covered by a later lock. Alpha that opened and was not locked again in time can't: it counts as uncovered until its day leaves the period.
(e) **A lock that moves.** A lock that changes wallets inside the owner side is no event. A lock that leaves the owner side still locked (sold or sent on with its lock) keeps its cover, as 10.14. **What its holder unlocks there is an unlock of the owner side, and what it releases there is a release of the owner side (c). The same for the locks a former owner made while it was the owner (10.17).** A lock that arrives already locked is no new lock: all of it is old stock.
(f) **Miner pay out of a lock.** The part that was cover: the days it covered lose that cover and that kept alpha, oldest first, and the pay is left out of the day's kept alpha. The part that was old stock lowers the day's kept alpha like any miner pay.
Value = covered ÷ (covered + uncovered and due), in %. **0% cut:** as before, when what the owner side kept in the period (plain sum, days below 0 and all miner pay included, plus what is open of the alpha that opened in the period) is under 1% of the new alpha of the period. **Nothing due yet:** when nothing is covered and nothing is due; not judged, like 0% cut.

**Rows.**
One row per day point d (7,200 blocks, the host's day parts, the grid that ends at the last day point before the score) and per state (Tracing on; Tracing off with K only, as today). **The matching starts at S = the latest of: 210 day points before the score day T (the first row is T − 209), the day point after block 8,283,809 (first row ends at block 8,291,009), the subnet's first day. One start for both windows. It is made anew for every score; nothing is carried from one score to the next.**
Per row: k_d = cut + validator take + own mining + router mining − miner pay − recycled (may be below 0); a_d = new alpha; and the lock events of the day of the owner side: made (m), unlocked (u), released by decay (r), paid out as miner pay or sent to the all-zero address (p). Moves of (e) are no events. **Whose events:** the events of every lock the owner side made, wherever it lies now: with a wallet of the side, with a holder outside it (e), or with a former owner for the locks it made as owner. Switching a lock between releasing and permanent is no event. A lock that got smaller without an event, and a lock the chain itself takes (for example a pledged one), count as unlocked at the block where it is seen (due at once).
**m is the gross amount of the day's lock events.** A release is never taken off it. What was unlocked or paid out today of alpha locked today comes off m. If the walk has only the change of the locked amount: m = change + released + unlocked + paid out of that day.
**Everything is counted in blocks.** A day is 7,200 blocks, 30 days are 216,000, 210 days are 1,512,000; H is the block up to which the score has read the rows and lock events: the last block of the last row (at most about an hour behind the newest prices). Age is always counted from H. The rows used are the day parts whose last block is less than 1,512,000 blocks before H (and after block 8,283,809, and of this subnet); S is the first of them. Rows off the 7,200 grid are taken as they are: what counts is the last block of a row and the block of an event, never the number of rows.
**Before S nothing is read.** No row and no lock event from before the first row is used, and nothing is carried from one score to the next. A lock from before S is old stock. So alpha that was unlocked or released before S and is locked again inside the rows is a new lock.
**What a lock is.** The chain has one locked amount per wallet. Here **lock i = all that the owner side locked on day i** (one lock per day and state; what was taken back on that day lies in it too). Each wallet's amount is a list of parts, one per day it locked, as lock_walk.py keeps them today (`Part.row`). **When a wallet unlocks or pays out alpha (u, p), the parts leave in today's order of lock_walk.py (`rank`, `take`). In a wallet of the owner side: other people's parts first (parts the side did not make, and parts that were miner pay), then the side's own; in each group parts from before the window first, then by the block at which they came to the wallet. With a holder outside the side: the parts the owner side made first, then other parts that came with a transfer, then the rest; inside each group the same order. A release (r) takes every part of the wallet by the same share, as lock_walk.py does.** A part that came from outside the side, and a part from before S, is old stock of no day. From the part of day i the amount comes off lock i as the order below says (stock_i first, then cover_i).
**Matching, in the order of the rows.**
State: `lots[j]` = open (uncovered) kept alpha of day j. `kept[j]`, `cov[j]`. Per lock i: `stock_i`; `cover_i` = list of [day j, amount], oldest first. `opened` = stack of pieces {day d it opened, amount s, day j it covered or none (old stock), kind u or r}, last on top. `open_for_good` = pieces that are 30 days old or more. A lock made before S has stock only: all of it.
```
day d, in this order:
 0. a piece is 30 days old when the block it opened at is 216,000 blocks or more before the block of the lock event that would take it back.
    From then on it is on `open_for_good`: nothing takes it back or covers it any more.
    A release opened at the last block of its day, so a lock during the 30th day after that day still takes it back; a lock on the 31st day does not.
 1. losses of the day from locks of EARLIER days. First the unlocks and payouts (u, p), in the order of the chain's events (block, then index
    in the block). Then the day's release (r): it has no event of its own; it stands after all u and p of the day and before the day's locks, and
    the block it opened at is the last block of its day. Each of amount t from lock i:
      x = min(t, stock_i): stock_i −= x.                 u, r: push {d, x, i, none, kind} on `opened`.
      the rest off cover_i, oldest day j first, s each:  cov[j] −= s; kept[j] −= s.
                                                         u, r: push {d, s, i, j, kind} on `opened`.
                                                         p:    paycov += s.
 2. k = k_d + paycov.                                    # (f): pay out of cover is not taken off twice
      k > 0: kept[d] += k; lots[d] += k.
      k < 0: take −k off the lots, newest day first (lots[j] and kept[j] fall); what is left is dropped.
 3. the lock of day d: each amount locked today (m, gross, less what was unlocked or paid out today of alpha locked today), in the order of the chain's events:
      first take back from `opened`, last on top first, as far as the amount reaches, s each:
          piece of cover (j given): cov[j] += s; kept[j] += s; [j, s] into cover_d, the lock that holds it now, in day order.
          piece of old stock (also from before S): stock_d of the lock that holds it now += s.
          the piece shrinks by s; an empty piece is dropped.
      then the rest x covers the lots, newest day first (days ≤ d): lots[j] −= s; cov[j] += s; [j, s] into cover_d. What is left of x is stock_d.
 4. a release of today out of the lock of day d (its own day) is applied now, as r in step 1.
```
A lock of day d may cover the kept alpha of day d. Losses come before locks on the same day, so what is opened and locked on one day is netted, whichever wallet of the side does it. Alpha taken back goes into the lock that holds it now (the lock of day d), as on the chain, not back into the lock it left.
**Two losses on one day:** the piece of the later event lies on top and is taken back first; the pieces of the day's release lie above those of its unlocks. **One lock, one pool:** lock i is one pool, also when its alpha lies in several wallets of which one releases and one does not: whatever leaves a part of day i comes off stock_i first, then off the oldest day of cover_i.
**Check at every score:** Σ over the locks of (stock_i + cover_i) + the parts from before S and from outside = what the chain still has locked for the owner side. A difference is a fault: no value.
**Value at score day T, window W (30 or 180 day points).**
```
in blocks; H = score block, e(d) = last block of row d, D = 7,200
P     = rows d from S on with e(d) > H − (W + 30) × D            (at a day point T: T − W − 30 < d ≤ T)
due   = rows of P with e(d) ≤ H − 30 × D                         (at a day point: d ≤ T − 30)
C     = Σ over P of cov[d]
U     = Σ over due of (kept[d] − cov[d])
        + Σ of the pieces on `opened` and `open_for_good` that opened on a day of P: kind u always; kind r when its day is due
keptP = Σ over P of k_d (plain, with all miner pay) + Σ of the pieces on `opened` and `open_for_good` that opened on a day of P
if keptP < 1% of Σ over P of a_d:   "0% cut"            top grade
elif C + U = 0:                     "nothing due yet"   not judged, graded like 0% cut
else:                               value = 100 × C ÷ (C + U)
```
**Between two day points.**
The running day is a row as it stands; it is never due. A day is due when its last block is 30 days old or more. A day leaves the period when its last block is W + 30 days old or more.
**Edges.**
- **Young subnet:** S is its first day. In its first 30 days nothing uncovered is due. No score before 60 days of trading anyway (10.26).
- **Before 28 May:** no rows. Alpha kept then is old stock.
- **A wallet linked later, or a link that ended:** by its class at the score block for the whole 210 days (10.14, T11); the matching is made anew for every score anyway.
- **Owner change without a swap:** as 10.17, by who was owner side at each block, for kept alpha and for lock events.
- **Auto-lock:** each day's cut is covered on its day. That is 100% with a permanent lock. **A releasing lock frees alpha every day, and that alpha counts as kept again:** a daily locker with a releasing lock stands under 100% unless it locks the release again, and of a day's locks only what is more than the release still open that is less than 30 days old counts as new.
- **A check input not read** (a row without kept alpha, a lock event not read): no value, as 10.14 point 8.
- **The host keeps 210 day points** of rows and all lock events since 28 May.
