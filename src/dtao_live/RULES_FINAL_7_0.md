# The rules, version 7.2 (27 Dec 2026)

This file is the authority for the rules. It is valid from release 0.2.9 on.
**New in 7.1: contracts a payment router pays into, 10.8 "Contracts".** In force from release 0.2.14 on.
**New in 7.2: we follow a lock, not the wallet, 10.14 "Locks that move", with 10.10 and 10.15 T9.** In force from release 0.2.15 on.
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
| **P. Paid by owner** (On) | a wallet outside K and C that an owner-side wallet paid, and any wallet it paid in turn (one step; 10.8, 10.12) | no | no | sales, up to the amount paid | new locks, up to the amount paid and not left unlocked |
| **W. Large holders** (On) | any wallet outside K and C whose holding (10.29) is MORE THAN 10% of circulating alpha at the score block; only addresses without a key are out (10.13 L6) | no | unlocked alpha | no | no |
| **B. Backers** (Off and On) | any wallet outside the owner side with alpha locked on the owner's hotkey, no size cut-off | that lock | no | no | no |

- With Tracing off there is no C, P or W. A lock that a controlled wallet holds on the owner's hotkey counts as backing with Tracing off and as the owner side's with Tracing on. Its locks on other hotkeys count with
  Tracing on only, so Owner alpha lock can be higher there.
- A wallet can be in two of P, W, B. It then does both jobs and has ONE row (10.2).
- In no set: a former owner, its keys and the wallets it ran or paid (10.16), and what a payment router or its payout contract pays out to outside wallets (10.8).

## 3. Control signs
The signs are in 10.22. Paying the owner, or sending alpha back to the owner, is never a sign: the receiver can do that alone. The sign is shown on the wallet's row and named in agents.md.

## 4. Definitions for the engine
1. **Owner alpha lock** (Off and On) = (alpha locked by the owner side on any hotkey + alpha locked by anyone else on the subnet owner hotkey) ÷ circulating alpha (10.29). Permanent locks count in full, releasing locks at
   what is still locked at the block (the chain's `UnlockRate`, 934,866 blocks). A lock pledged in a buy-long is still a lock (10.21).
2. **Rug risk** = how far the price would fall if the counted wallets sold all their unlocked alpha at once. Off: K. On: K + C + W. Unlocked = stake + collateral of longs at the score block − the wallet's own locks on that subnet, pledged
   ones included, − its miner deposit (10.30), floored at 0. Formula with and without open longs: 10.27. Every holder at the score block is tested for W.
3. **Owner flow** (10.25) and **Owner cut lock**: Off = K. On = K + C (all trades; all locks) + P (sales up to the amount paid; new locks by 10.10). Gamma is part of Owner flow: gamma that comes in counts as a purchase, gamma sent to other
   subnets as a sale. It is not part of the Owner cut (10.15 T6).
4. **Owner cut** (net) = subnet owner cut + payment router mining + validator take + other mining of the owner side + old locks released − payouts to outside miners (a router's payouts to outside wallets and into its payout contract, less what the contract sent back) − recycled, floored at 0 for the score. The card on the page shows the plain sum of its rows, which can be below 0. **Owner cut lock** = new locks ÷ that net alpha, at
   most 100%. Off counts K only: no router mining and no controlled miners; a router's payouts count for the part that alpha of the owner's wallets paid for.
5. A missing input is never replaced: 10.24.
6. The file also has the Tracing-on score without the large holders that the owner did not pay (information only).
7. Every number a page shows is an amount that counts (section 5).

## 5. Display: every number shown is an amount that counts
| Group in the wallet table | Locked | Unlocked | Traded |
|---|---|---|---|
| Owner's wallets, Controlled by owner | its locks on any hotkey | its unlocked alpha | its net buys and sales in the window |
| Paid by owner | its lock on the owner's hotkey, only when it backs | its unlocked alpha, only when it is a large holder | its sales that count |
| Large holders | its lock on the owner's hotkey, only when it backs | its unlocked alpha | dash |
| Backers | its lock on the owner's hotkey | dash | dash |

A dash means that no check counts the number. It never means zero and never "not measured". New locks of paid wallets count in Owner cut lock and are shown on the Owner cut card.

## 6. Limits
1. **The owner can keep a new wallet out of "controlled":** some alpha from elsewhere before the sign is complete, and a first TAO from elsewhere. It is then at most a paid wallet: its sales count, its holdings do not.
2. **Splitting is free.** A holding split into wallets of 10% or less that the owner does not control is not in Rug risk. agents.md, section 8, says so.
3. **Selling is followed one step:** the owner side, the wallets it paid, and the wallets those passed the alpha on to.
4. **Anyone can cross the 10% line on purpose,** by buying or by sending alpha to a wallet just under it. The owner cannot prevent it. The score with Tracing off does not move; the file has the score without such wallets (section 4, 6).
5. **A lock by anyone on the owner's hotkey** lifts Owner alpha lock, with Tracing off too.
6. **Releasing locks** count at what is still locked; about 20.6% frees in 30 days. A permanent lock can be switched to releasing at any time.
7. **Rug risk is a worst case,** all counted unlocked alpha sold at once, not a forecast. Trading fees, interest due since the last charge, and a close that the chain refuses because the collateral does not pay, are not modelled.
8. **Routers.** We cannot tell whether the wallets a router pays are outside miners or the owner's own.
9. **Two caps.** A paid wallet that also holds alpha from elsewhere can make the total counted reach twice the alpha paid (10.13 L2).
10. **Other owners** can end a link by sending the wallet alpha or TAO: together more than 10% of the alpha and TAO it got from this owner's side and other owners, and at least 1 TAO (10.22).
11. **A link is drawn from transfers.** It does not prove who holds the key. TAO history begins at block 4,880,000.
12. **Split of new alpha, old days.** On 41 single days between blocks 9,493,409 and 9,695,009, on 27 subnets, the block of a change is not known. Those days carry the split they started with (10.31).
13. **Miners.** A wallet the owner funded through an exchange cannot be seen as the owner's. When an owner pays the first registration of a stranger whose wallet never had TAO before, that wallet looks like the owner's own (10.22 sign 2).
14. **Split routers.** An owner who splits a payment router into wallets that each earn less than 10% of the alpha that reaches miners stays below sign 3 of 10.22. A big miner that traded on another owner's subnet before its sign was complete is not linked as a payment router; it is then paid by owner, and its holding is in Rug risk only above 10% of circulating alpha.
15. **Miners are listed now and then.** Which wallets registered on a subnet soon after their first TAO, and which miners earn 10% or more of the alpha that reaches miners, is a list that each installation makes from the chain (`bootstrap facts`, once a month), up to one block. A wallet that registers later, or a miner that grows
    above 10% later, is found with the next list; until then signs 2 (b) and 3 do not link it. For registrations before block 8,420,610 only keys still registered when we read them are known.
16. **Teams with several owner accounts.** A team that owns several subnets under different owner accounts is not seen as one owner.
17. **First block.** The first block is the cheapest moment to buy, so a purchase there can lift Owner flow a lot on a small pool.
18. **Paid wallets under the line.** A paid wallet that holds 10% or less of circulating alpha is not in Rug risk: alpha the owner sent it and that it has not sold is not counted there.
19. **Payout contracts (10.8).** (a) We can't tell miners from other receivers: some of what a router or its contract pays out may go to wallets of the owner. It counts as sold in Core flow, which is shown but not graded. (b) Ten small payouts are
    enough to make a payout contract; this is no cheaper than paying hidden wallets from the router. (c) Other depositors' alpha counts in Rug risk of the owner; that is fair only where the owner side's keys can release it. We show the proof we
    have and don't decide by it. (d) The owner's own alpha is counted as sold on entry, also when it is only moved and held. (e) A trading or pool contract a router sold through would count as a payout contract; no case today. (f) The contract's own
    sales are sales of an owner-side wallet; its payees are in no set. (g) At the 10th wallet the earlier days are made again once, as for any new link. (h) A contract that was removed from the chain before we could read it is not known to us; it
    counts as a plain wallet. (i) A controlled wallet whose sign was made and no longer shows stays linked (10.22). A new installation doesn't find such a link, so there the two can differ. (j) Our
    host keeps a status once it is made. A new installation works it out from the chain as of that block, with the lists of its release; in rare cases (a corrected list of large miners,
    a contract that was not in our list yet when the status was made, an owner key whose first block the chain doesn't say, a former owner hotkey whose holder no event names) the two can differ.
20. **Locks that move (10.14).** (a) An old lock that the owner pays to its own miner, that the miner unlocks and the owner locks again, counts as new: a payout ends our hold on that lock.
    (b) When the chain itself takes a part of a pledged lock (`LendingBuyLongLockReduced`; none so far), that part counts as released, and a new lock after it counts as new. (c) A block in which several wallets of a subnet send locked alpha to each other in a circle may
    not say who got which lock. Then the owner side whose lock it was has no Owner cut lock on that subnet; no other subnet is touched. No such block so far.

## 7.
No rule.

## 8.
No rule.

## 9. Older control signs
Gone: one rule set for every wallet, old and new. All signs are in 10.22, and every link is recalculated by them.

## 10. The rules in detail
The test for any rule: a reader must be able to trace a number from the page to the chain using only what the wallet table shows. A rule that fails this test is not added.

### 10.1 The rule (one paragraph)
We score only what anyone can check on chain. With Tracing off we count the owner's wallets: how much alpha they locked, plus alpha anyone else locked on the owner's hotkey (Owner alpha lock); how far the price would fall if they sold all
their unlocked alpha (Rug risk); what their net buying or selling would do to the price in today's pool (Owner flow); and how much of the owner's cut they locked (Owner cut lock). Tracing on adds three things. Wallets the owner controls count like the owner's own, in
every check. Rug risk also counts the unlocked alpha of every large holder: any other wallet with more than 10% of circulating alpha, whoever owns it. And for wallets the owner paid, and a wallet they passed that alpha on to, their sales
count in Owner flow and their new locks in Owner cut lock, up to the amount paid.

### 10.2 Scope and names
1. Set W is called "Large holders".
2. **Every wallet is listed once**. Its one row shows what it adds to each check.
3. **Pass-on: one step, no time window**. A payment links only from the payer's first receipt on (10.15 T2).
4. A wallet the owner controls is a payer like the owner's wallets: wallets it pays are "paid by owner" (payouts of routers and payouts to miners excepted).

### 10.3 "Amount paid" (the cap on a paid wallet's sales and new locks)
1. Counted in ALPHA, as the chain moved it: sales count up to the alpha the owner side sent the wallet.
2. **Net of returns**: alpha the wallet sent back to the owner side is taken off. A wallet that returned everything is not paid.
3. Alpha sent to an exchange is a payment like any other (10.9).
4. **Miner and router payouts are not payments.** Whether the receiver was a miner is read at the block of the payment.
5. **New locks of a paid wallet:** 10.10.

### 10.4 Grades
| Grade | Owner alpha lock | Rug risk | Owner cut lock | Owner flow |
|---|---|---|---|---|
| 5 | 15% or more | under 5% | 90% or more | −1% or better |
| 4 | 10% or more | under 10% | 75% or more | −2% or better |
| 3 | 5% or more | under 15% | 50% or more | −3% or better |
| 2 | 3% or more | under 25% | 25% or more | −5% or better |
| 1 | 1% or more | under 50% | under 25% | −10% or better |
| 0 | otherwise | otherwise | not possible | otherwise |

The score is the weakest check. Grades use unrounded values (10.13 L9). On the 180-day view Owner flow is graded on the net of an average month (10.25). Core flow is shown the same way and is not graded.
Display: the lines under "Owner flow" and "Core flow" read "price effect 30d" and "price effect monthly". On the 180-day view the TAO in the table is a month of the total too (from 30 trading days on), and so are the rows of the cards.

### 10.5 Statements the methodology must carry
- Rug risk is an estimate: how deep the price would dive if the owner side and every large holder sold all their unlocked alpha at once.
- Splitting a holding into wallets of 10% or less keeps it out of Rug risk.

### 10.6 No special cases in "paid by owner"
- **No money test.** A transfer for which TAO came back is NOT a sale by the owner. The receiver is an ordinary paid wallet: its later sales count up to the alpha paid.
- **No list of funds.** A fund the owner sent alpha to is a paid wallet like any other.
- **The cap is in alpha.** Tags show the amount in alpha.

### 10.7
No rule.

### 10.8 Routers, feeders and recycling
Self-mining is judged by what happens to the mined alpha, not only by who earns it.
- **Payment router** (name and hint: "Collects miner rewards and passes them on to the miners.") = a wallet that meets sign 3 of 10.22, whatever other sign it has, and its later swapped keys. Contracts: below.
  Its mining is "Payment router mining", its payouts to outside wallets and to its payout contract are "Paid out to miners" and come off the net Owner cut, its balance counts in Rug risk, its own sales in Owner flow, and its payees are not "paid by owner".
- **Contracts.** A contract (an account with `Contracts.ContractInfoOf`) that a payment router of the subnet pays into is on the owner side by that alone, from the router's first transfer into it and while the router is linked. Its whole
  balance counts in Rug risk. Once it has sent alpha to 10 or more different outside wallets it is a payout contract, for its whole life: alpha the router sends into it is "Paid out to miners" at that moment, and alpha another owner-side wallet
  sends into it counts as sold at that moment. Alpha it sends back to an owner-side wallet first undoes what that wallet had put in; the rest comes off "Paid out to miners". Other depositors' alpha, and what the contract pays to others, are not
  followed. Until the 10th wallet it is a wallet of the owner side like any other. Whether it is a payout contract is judged at the payout to its 10th outside wallet, with the owner side as the chain shows it up to
  that block; what changes later doesn't undo it: the status is stored with the block of that payout and stays. Never an exchange, an owner key or a wallet paid by other owners.
  - *When it is judged* goes before the other details when they clash. A payee linked after that block still counts among the 10; a payee that was owner side at its payout doesn't count, also when its link ends later. This is a stated exception
    to "whole life" (10.15 T11), as the block at which a sign is made. Accepted gap: an owner who pays 10 wallets of his own that are not linked yet.
  - *Is it a contract:* read at the block of the router's first transfer into it. When that state can't be read, 10.24 holds: no link until it is read.
  - *Outside, for the 10 wallets:* every wallet that is not an owner key and not linked by something that stands without this contract's alpha. The search starts from the chain alone, never from stored links. An owner key of
    which the chain doesn't say since when it is one counts as outside. Once it is a payout contract, links
    that rest only on its alpha end, the earliest ones too: its alpha is a payout, as a router's is in sign 2 of 10.22.
  - *A return* undoes the latest deposit of that same wallet that is not yet undone, then the one before. The undo is entered at the block of the return, with the TAO value at which that deposit was counted as sold (a part of a deposit: its share
    of that value). What goes beyond the wallet's own open deposits comes off "Paid out to miners" at the block of the return, at that block's value.
  - *Two payout contracts on one subnet:* a move between them is nothing, and neither is the other's outside wallet. Each counts its own 10 wallets. A contract that is still an ordinary wallet of the owner side is like any other such wallet to it.
  - *A wallet that swapped its key* is one wallet, with all its keys (10.17), among the 10 and for returns.
- **A controlled wallet that mines without sign 3** is the owner's own miner: its mining is self-mining, and alpha it sends is a payment.
- **A wallet that passes mined alpha on but has no control sign** is an ordinary miner (a pool): its rewards are miner rewards, its payees are not "paid by owner", and nothing of it is on the owner side.
- **Custody counts.** Alpha held by a router, or by the contract behind one, counts in Rug risk like any controlled wallet. "Custody for users" is no exception.
- **Router caveat.** "We cannot tell whether the wallets a router pays are outside miners or the owner's own." It stands in the hint and in the limits.
- **Recycled.** Alpha the owner side recycles or burns in the period is not kept: line "Recycled" in the Owner cut block, off the net. It earns no credit as a lock. The Self-mines flag stays.
- **Kept.** A self-miner that keeps its rewards: the alpha counts in Rug risk and the share in Owner cut.
- **Self-mining, no size cut-off.** Every wallet on the owner side is tracked for miner rewards, on every reward mechanism of the subnet, however small. Not counted: rewards the chain withholds from the owner's own hotkey. A wallet the
  owner only paid is not owner side; its mining is its own. Routers: 10.20.
- **Depth.** At most three hops below the owner's wallets: a wallet the owner controls -> a wallet it paid -> ONE wallet that one passed the alpha on to. What the pass-on wallet does next is not followed.
- **Pass-on, stated exactly.** Who can make a wallet count, by the payer's own class: (a) the payer is owner side: the receiver is PAID by owner (miner and router payouts excepted); (b) the payer is itself paid by the owner side (net of returns above
  zero): the receiver is a PASS-ON wallet, for at most the owner alpha the payer received, first in first out, one step; (c) the payer is neither: the receiver is not linked. Payees of a paid wallet are capped, never dropped.

### 10.9 Nothing but the text
The engine implements the rules of this file and nothing else. A classification, list, threshold or exemption that is not written here does not act.
- **No known-entity rules.** No list of desks, custodians, funds or staking services changes any class or number. One list of facts acts, and only as 10.23 says: exchange wallets. Names may be shown as labels.
- **A transfer of alpha out of an owner-side wallet is a payment,** also to an exchange: the receiver is a paid wallet. Its sales count in Owner flow when they reach the pool, up to the alpha paid; one pass-on step, capped.
- **No small-amount limits for payments.** Every payment counts, however small. A wallet is "not paid" only when it returned to the owner side at least what it received. A payment is a miner payout only if the receiver was a registered miner on that subnet at
  the block of the payment. (The control signs have their own thresholds: 10.22.)

### 10.10 Paid-wallet lock credit
For a paid (or pass-on) wallet, per window. All holdings and locks "at the end" are read at one block, the one at which the locks at the window end are read.
- x = what the wallet holds unlocked at the end, without alpha bought on loan = stake + collateral − repay (10.29) − all its locks, pledged ones included − its miner deposit (10.30); never below 0.
- free paid alpha = alpha received from the owner side, net of returns (pass-on: the capped part), − what of it arrived locked, over the wallet's whole life (10.14); never below 0.
- cap = free paid alpha − x; never below 0.
- s = what is still locked at the end OF THE LOCK IT HAD AT THE WINDOW START (a permanent lock: all of it; a releasing lock: its start amount after the chain's decay over the window; 0 if it had none). The part of that lock which the owner side made is not in s: it counts at the owner side.
- newly locked = the alpha it locked inside the window (its lock top-ups), less what of it was sent on: a lock stops counting here once it leaves.
- **credit = min(s + newly locked, cap) − min(s, cap).** With no earlier lock, credit = min(newly locked, cap); an earlier lock uses the cap first; credit is never above the cap and never below 0.
- What its own locks released counts as kept, as for the owner's wallets, but at most up to the free paid alpha. It does not reduce the credit. So for a wallet linked only by locked alpha, its own locks and releases don't count.
- No credit when the lock was moved, unlocked or changed kind in the window: 10.15 T9.
Worked case (SN105, 180d, wallet 5GhAxPyw, 18 Dec 2026): received 139,772 α, holds 10,096 α unlocked -> cap 129,676; no lock at the start; locked 100,000 in the window; 69,216 released, 30,784 still locked. Credit = min(100,000, 129,676) =
100,000; kept + 69,216. Wallet 5F9LSSxr: cap 27,705, locked 27,738 -> credit 27,705.

### 10.11
No rule.

### 10.12 Paid by a paid wallet
- **"Paid" means the payer sent it alpha or TAO**, at both steps. What COUNTS is always capped by the alpha received; a wallet that got only TAO counts nothing (cap 0).
- **Any wallet that a paid wallet paid, in alpha or in TAO, is itself a paid wallet.** One step: the payer must be a wallet the owner side paid directly, in alpha. Such a wallet is never controlled by this and never adds to Self-mines.
- **A wallet paid only in TAO passes nothing on**, neither through TAO nor through alpha it sends. It is tracked only to list it as a paid miner.
- It counts as a paid wallet counts: sales and new locks up to the ALPHA that reached it through that payer (per payer, first in first out, net of returns). Not in Rug risk unless it is a large holder on its own.
- **Paid directly and by a paid wallet:** a wallet the owner side paid directly, and that did not return all of it, keeps that amount alone as its cap. What a paid wallet sends it uses up the payer's cap and adds nothing.
- **Listing:** a paid row that adds nothing to any check is not listed on the page. Exception: if it earned miner rewards on the subnet inside the window, it is listed under Paid by owner as "paid wallet that mines" with what it mined, as information only.
- Alpha sent to a registered miner is a payout, not a payment (10.3). A TAO transfer to a miner is not a payout of rewards and does make it a paid wallet.
- Case (18 Dec 2026): SN54 5CZckr6K (1 TAO from the paid wallet 5G41MdZM, then registered and mining, no alpha received): paid row, cap 0, miner mark; no Self-mines from it; not in Rug risk.

### 10.13 Clarifications (L1 to L10)
- **L1.** Key changes: 10.17. Forwarding collector: 10.16.
- **Two caps, each at most the alpha paid (L2).** A paid wallet's own sales count up to the alpha it received (net of returns). What it passes on is capped separately by the same amount: its transfers out are taken in block order until that amount is
  used up; transfers to wallets the owner side also pays directly use it up too; the payer's own sales do not. Returns come off the amount from the start.
- **A paid wallet's buys do not offset its counted sales (L3).** Buys count only for the owner side, where all trades count.
- **Missing transfer feed (L4).** Nothing is scored on a partial feed: 10.24.
- **Addresses left out of the large-holder test (L6).** Only addresses that have no private key by construction: the all-zero address and pallet accounts (the 32 bytes start with "modl"). Matched by full key. Nothing else is left out.
- **Grades use unrounded values (L9).** Rounding is for display only.
- **Read scope is not a rule.** The engine may read exactly only the wallets near the 10% line; the test itself is always on exact reads. A wallet the holder list puts at 80% of the line or more is read exactly.

### 10.14 Clarifications of Owner flow and Owner cut lock
- **One lock-credit rule.** Every paid or pass-on wallet's credit is the 10.10 formula, wherever it is computed.
- **Locks that move: we follow the lock, not the wallet.** This decides new locks and old locks released in Owner cut lock.
  1. A lock the owner side made stays its lock wherever it goes with its alpha, through any wallet, linked or not, with Tracing on and off. What is still locked counts as locked; what its holder releases or unlocks is the owner side's own release.
  2. The maker of a lock is the wallet that locked it, by its last key after coldkey swaps. Whether the maker is on the owner side is decided as for everything else: by its class now, for the whole window. A former owner (10.17) is not.
  3. All parts of a holder's lock are of the holder's kind, permanent or releasing. A wallet that never set a kind is releasing, the chain's default.
  4. A lock that comes to the owner side with a transfer is never a new lock. The owner side's own part comes back as it left; a part made by others counts like a lock held at the window start.
  5. When a part of a lock leaves or is unlocked: at a wallet outside the owner side the owner side's part goes first, then other parts that were moved there, then the wallet's own. At an owner-side wallet, parts made by others go first. Older parts go before
     new ones. When a wallet sends alpha several times in one block, its unlocked alpha goes first.
  6. **Payout:** locked alpha that the owner side pays out comes off the new locks and, as any payout, off the kept alpha. Both use one definition, that of Owner cut: what goes to a registered miner (an exact read at that block); from a payment router, what goes to
     any wallet outside the owner side, except one that serves many subnets, or into its contract (10.8). The same holds for locked alpha put into a router's contract, into a router that is not counted (Tracing off) or sent to the all-zero address. From then on its release counts for nobody, in the
     window and after it. When it comes back, the payout is undone: in the same window it is a new lock and kept alpha again, later it comes back as an old lock.
  7. What the owner side unlocked in the window and locked again is not new: it comes off the new locks and the release. The daily release of a releasing lock is not an unlock: alpha that locks
     such a lock up again is a new lock.
  8. **No value** when a move is not known or not read, or when the lock of a wallet that holds a part the owner side made is not the one read from the chain. A lock that became smaller without an event counts as unlocked at the block where that was seen, but not under 7.
- **Controlled wallets count like the owner's wallets: all their trades in the window.**
- **A wallet that changes class is treated by its final class only,** for the whole window.
- **The amount paid is used up over the wallet's life.** Sales before the window use it up, in block order; what is left caps the sales counted in the window.
- **Paid and pass-on wallets are never in Rug risk** (unless a large holder on their own) and never in Owner alpha lock except as backers.
- **Nothing kept** (net owner cut under 1% of new alpha): Owner cut lock shows grade 5, "0% cut", and the share is not graded.
- **Exact inputs.** No holding, feed or reserve is replaced by an older value or by zero. A data run made by hand stops and lists what is missing; the live service follows 10.24.
- **Tracing off counts the owner's wallets, the locks these wallets made, wherever they are, and the backers only.** Any other wallet counting there is a defect.
- **A TAO-only paid miner** (10.12) is a paid row with no pass-on record; that is not an error.
- Numeric tolerances are for float noise only (at most 0.011 alpha); they never decide a class or a grade.

### 10.15 Details of the engine (T1 to T12)
- **T1, pass-on order.** A transfer can pass on only owner alpha that had arrived at the payer by that block (net of returns). Transfers are taken in block order.
- **T2, time order for a paid payer.** A paid wallet's payments link a receiver only from the payer's first receipt of alpha from the owner side on.
- **T3, a check without a value.** The subnet has no score, unless another check is already at grade 0: then the score is 0. A new subnet has no score in any case (10.26). Nothing kept is not a missing value (10.14).
- **T4, recycled.** The Recycled line counts up to the view's gross owner cut, so recycling alone never takes the net below zero. The events' full amount is stored beside it.
- **T5.** Nothing kept: 10.14.
- **T6, gamma.** Gamma paid out is not part of the Owner cut: it is not in the kept alpha that Owner cut lock divides by. It counts in Owner flow.
- **T7, what uses up the pass-on cap.** Only transfers that make their receiver a paid wallet (pass-on receivers, and receivers the owner side also pays directly). The payer's own sales, its payouts to registered miners, its returns to the
  owner side (already off the amount) and transfers to pallet accounts do not.
- **T8, a transfer that ends on another subnet.** It goes through the pool: it is a sale by the sender on the origin subnet. The receiver is not paid by it.
- **T9, locks with events.** Any lock-moved or stake-unlocked event, a reduced pledged lock (`LendingBuyLongLockReduced`), or any change between permanent and releasing, inside the window: no credit, listed. No reconstruction is attempted. The parts of its lock that the
  owner side made are followed all the same (10.14).
- **T10.** Key changes: 10.17. Forwarding collector: 10.16.
- **T11, no time order on the owner side.** The owner's wallets and controlled wallets are owner side for their whole life: every transfer they made is a payment by the owner side, and all their trades in the window count. No start block. One exception: 10.16, a former owner who holds the owner hotkey.
- **T12, returns of a pass-on wallet.** Alpha it sends back to the paid wallet that paid it, or to the owner side, comes off its amount. For a directly paid wallet: alpha sent back to the owner side.
- **Pallet accounts** (no private key) are never paid wallets and never payers.
- **Hand-made lists (M13).** No hand-made list decides a class. The only named wallets are the exchange wallets of 10.23.
- **Owner's wallets (H8, M8).** One owner-side set per subnet. Previous owners and their wallets are in no set (10.16).

### 10.16 Former owners, and the forwarding collector
- Which key changes carry the history on: 10.17.
- **A former owner** (the owner changed with no coldkey swap), its keys and the wallets it ran or paid are in no set. They are not listed and count nothing, unless they are large holders or backers on their own. A display tag "former owner" is
  allowed where such a wallet is listed for another reason.
- **A former owner who still holds today's owner hotkey** is one of the owner's wallets (section 2), but only from the change on. What it did before counts as the act of somebody else. This is the one
  exception to "whole life" in 10.15 T11.
- **Forwarding collector**: gone as a sign.

### 10.17 Key changes
- **When the owner key changes by a coldkey swap on chain, the history carries on:** the old key and the new key are both the owner's for that subnet (balance, locks, trades, payments, control signs), and every wallet linked through the old key
  stays linked. No judgement of "same owner": a sold subnet keeps its history and the buyer takes over the seller's linked wallets.
- **No other tie.** TAO sent from the old key to the new key, a shared proxy, or another subnet that changed owner at the same time prove nothing.
- **A fresh start only when the chain shows no swap:** the subnet slot was registered anew (takeover), or the owner changed with no swap event from the old key to the new key. The earlier
  owner is then a former owner (10.16). The subnet owner cut of the whole window still counts, also what was paid before the change.
- The mechanism of every owner change is read from the chain's events, from a complete read of `ColdkeySwapped` (an old file had missed the swaps of SN31 at block 7,802,370 and SN112 at 9,267,377). A change whose events could not be read is never classed by default: no value until it is read.
- Identity checks may allow float and storage rounding (0.011 alpha; 0.02 tau on sums). No tolerance ever decides a class or a grade.

### 10.18 More details (T-a to T-f)
- **T-a.** The owner's wallets are owner side for their whole life (10.15 T11, with its one exception).
- **T-b.** A coldkey swap of ANY linked wallet carries its link on: the new key takes over the class, the amount paid, the cap used so far and the history of the old key.
- **T-c.** Paid wallets that count nothing are not listed on the page (10.12); the data files have them as a separate list.
- **T-d.** A figure that counts in no check may appear in a reason text only as information and must be worded so; it never enters a cap, a class or a grade.
- **T-e.** For the sign "alpha again and again", alpha came in means alpha the wallet RECEIVED FROM ANOTHER WALLET or BOUGHT. Emission on its own stake or by mining is not an inflow for this test.
- **T-f.** Locks that move are followed in one place (10.14).
- **"Mines"** for the listing of a paid wallet (10.12): it earned miner rewards on the subnet inside the view's window.

### 10.19 Two more details
- **Miner registration look-back (M14).** Now part of sign 2 of 10.22: a registration within 30 days of the first TAO.
- **Self-mines flag (M15).** Computed and shown with Tracing on only.

### 10.20 Payment routers are not self-mining
- The miner rewards of a linked payment router are NOT self-mining: no share in the Self-mines flag, no miner mark on its row or on its group line, and its mined amount is not part of the group's "mined" total.
- In the Owner cut block its rewards stay on their own line "Payment router mining", and what it pays out on "Paid out to miners". The router caveat of 10.8 stays.
- Self-mining = miner rewards of the other owner-side wallets, every mechanism (10.8).

### 10.21 Lending positions
- **Collateral** of a long or buy-long, alpha bought with the loan included, counts in Rug risk as the holder's alpha and as UNLOCKED ("pledged in a long"): the holder can close the position at any time. For the 10% line: 10.29.
- **A lock pledged in a buy-long stays a lock**, in Owner alpha lock (owner side and backers), Owner cut lock and Rug risk. Possible on chain since runtime 601, first block 9,773,892. It then sits in
  `Lending.BuyLongLockedCollateral` and no longer in `Lock`; it is valued like any other lock, permanent or releasing.
- **Positions enter no flow.** A long, buy-long or short is not counted in Owner flow or Core flow: neither its opening trade, nor its interest sales, nor what settles it at close, expiry or default.
- (Limit) Registration history starts at block 8,420,610. A miner UID registered and deregistered before that block is not seen by sign 2 of 10.22; current UIDs keep their registration block.

### 10.22 Which wallets are controlled by the owner (one rule set for every wallet, old and new)
"Owner key" and "the owner's own keys" here are the accounts of set K (section 2).
**One of these signs makes a link:**
1. *Owner alpha again and again.* The owner's own keys sent the wallet alpha of this subnet at least twice, the first and the last of these transfers 30 days or more apart, together worth 1 TAO or more. Alpha of a subnet counts only from the registration block of today's subnet on. The value of a transfer = alpha x
   `SubnetMovingPrice` at the last block before it that is a multiple of 7,200 (one price a day); before the first such price of the registration, at that first price. A transfer to a wallet that was a registered miner of the subnet at that
   block is a miner payout and does not count. No alpha from elsewhere had come in before the transfer that completes the sign. "From elsewhere" = bought, or sent by anybody who is not an owner key, a controlled wallet or a payment router of the
   subnet; rewards are not alpha from elsewhere (10.18 T-e). The rule is the same for transfers of any date.
2. *First TAO.* The first TAO the wallet ever got came from an owner key, and (a) or (b):
   (a) the owner side sent it alpha of the subnet, within 7,200 blocks before or after that TAO, or all TAO the wallet got before its first own sale or transfer of this alpha came from owner keys. The first own sale or transfer is the first one
   of this alpha at all, also one before the owner's first alpha; when there is none yet, all TAO so far counts. A payout by the chain (unstaking, claims) counts as TAO from somebody else, for the first TAO too. Alpha from a payment router does not count here: that is a payout to a miner. A payout that owner keys or controlled wallets send a
   miner directly does count;
   (b) a hotkey of the wallet was registered on this subnet, as a miner or validator (the chain has one registration for both), within 216,000 blocks (30 days) after that TAO (the first registration after it).
   The sign is made at the first moment all of this is true; only what came before counts, and what comes later does not undo it. TAO history begins at block 4,880,000; a wallet already in use then gets no link from this sign.
3. *Payment router.* One key of the wallet earned 10% or more of the alpha that reached miners in 180 days (burned rewards are not in the total: mined alpha ÷ the alpha that reached miners, without what the chain withholds or pays to the owner's
   burn UID; days on which our data does not name every miner are left out, now the last 10 before the list's block; the shares of two keys are not added), and the owner's own keys sent it, over all its keys, alpha of this subnet or TAO at least twice, the first
   and the last 30 days or more apart, worth 1 TAO or more in all (alpha valued as in sign 1). The 180 days end at the block of that list (section 6, no. 15). Up to and including the transfer that completes the sign it had itself bought, sold
   or sent alpha only on this owner's subnets (all subnets with the same owner account, with its swapped keys); receiving does not matter. After a trade elsewhere no later transfer makes the sign. Once made, neither later trades elsewhere nor falling
   below 10% ends the link. Payouts to a miner count here. This sign goes before the others: such a wallet is a payment router, whatever other sign it has.
4. *Key swap.* A coldkey swap of a controlled wallet carries the link to the new key (10.18 T-b).

**A contract needs no sign** (10.8 "Contracts"). Its row is of the kind "Contract", in the group of controlled wallets; its reason is the first transfer of the payment router into it.

**Links are recalculated from the chain** at every search. Later purchases, or alpha from wallets that own no subnet, do not end one. A link ends only when:
- *other owners pay the wallet too.* A wallet can be controlled by one owner only: it counts as the owner's only if 90% or more of what it got from subnet owners, alpha and TAO by value, came from this owner's side (owner keys, controlled
  wallets and payment routers of the subnet). Otherwise it is paid. In numbers: A = every TAO transfer and every transfer of this subnet's alpha from owner keys, wallets controlled on this subnet and its
  payment routers, plus what the owner's account sent as owner of other subnets it has. This owner's transfers count from any time, also from before it owned the subnet; the same holds for the signs. B = alpha of a subnet sent by the account that owned that subnet at that block, and TAO sent by an account that owned any subnet at that block, for all
  other, unrelated subnets together. Owners of subnets that were removed do not count: only subnets that exist today do. Paid when B is more than 10% of A + B and B is 1 TAO or more, alpha and TAO together; or when the wallet is itself the owner account of such a subnet (then always). TAO as it is, from block 4,880,000 on; alpha x slow
  price of its subnet on the day of the transfer, as in sign 1. Payouts to a miner count. All of it to the wallet under all its swapped keys. Anyone else counts nowhere; a former owner of this same subnet counts on neither side.
  No time limits: only the two sums at the block count. B = 0: the rule does nothing. It is then at most "paid by owner" on these subnets and controlled on none; on a subnet it owns it stays the owner's key.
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
- **One published list of facts remains:** 88 exchange wallets (two of them, "TAO.com Swap", are known by a name on chain alone). They carry no control sign, and TAO from them is never the owner's; a payment to them is a payment like any other (10.9). The list of payment routers is gone: sign 3 of 10.22 is the rule.
- agents.md has the list.

### 10.24 When an input cannot be read
- A missing input is never replaced by zero or by an estimate.
- New data come from our own event index and our own nodes. An outside archive only fills history we never had.
- **An old question without an answer** (was the wallet a registered miner then, was it in use at block 4,880,000; a block older than our own nodes keep) changes nothing: the wallet keeps its class, no link is made or ended, no score is held back. It is named on
  the status page and asked again with the hourly search.
- **A new question without an answer**, one our own nodes should answer: the link is "not settled". The score is worked out with each possible answer. All give the same grade: that is the score. They differ, or more than 4 links are open: the score is held back. After 600
  blocks without an answer the payment does not count until it is read.
- **Open longs that do not add up** to the chain's own total (`Lending.LongLiftTotal`), or pledged locks that cannot be read: circulating alpha is not known (10.29). No new market cap, lock %, Rug risk or score there until it is; the price goes on.
- **Held values.** A view that has no new settled score keeps the last one and says of which block it is, for 48 hours at most; Owner cut lock 36 hours. Not held: a new subnet, a subnet whose owner has just changed without a swap, a check that is known to have got worse than the held score.
- **A wallet that gets another class:** the stored days of Owner cut, Owner cut lock and Core flow are worked out again for the new class before the next hourly value. What the chain said about it earlier stays stored, so this needs no old block.
- **A wallet that joins the owner side and whose old days cannot be read**. Until its old days are made again, Owner cut, Owner cut lock and Core flow have no new value with Tracing on, never a value without that wallet. This holds for a newly linked wallet and for one that was
  only paid before; that one counts in its last class until then. With Tracing off they keep their value, unless the wallet is a payment router, or an owner key or a router sent alpha to a newly linked one inside the window. A trade in between brings no value back; the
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
- **Which trades count:** 10.3, 10.8, 10.12 to 10.15, 10.21.
- **Core flow** (shown, not graded) = the same formula with n = the net of all legs: Owner flow, miner rewards, payouts of routers, their transfers into a payout contract included (what the contract pays out is not counted again), payroll (all three −), chain buys (+), root sales (with their sign). T is the pool of the score block, also when the legs end earlier.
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
- It lists open positions of the owner's wallets and, with Tracing on, of controlled wallets, linked payment routers included. Paid wallets, large holders and backers are left out: a long of theirs is their own bet. Bars: longs, shorts and net, in TAO.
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
- **Lock credit of a paid wallet:** repay is not part of what the wallet holds unlocked (10.10).
- **Plain longs** (`LongPositions`) have no repay. The chain has them switched off, none is open. If one opens, circulating alpha of that subnet is not known.

### 10.30 Miner deposit (25 Dec 2026)
- **What it is.** Alpha a wallet put down to register miners: `ColdkeyMinerCollateral[(netuid, coldkey)]`, rao, over all its hotkeys. It is part of the stake and cannot be sold until the miner has earned it free. No row = no deposit.
- **Unlocked alpha** = max(stake − locks not pledged − deposit, 0) + max(collateral − pledged locks, 0). The deposit never comes off the collateral of a long. This holds for Rug risk, for every counted wallet (K, C, W).
- **The 10% line** counts the whole holding, deposit included (10.29).
- **Lock credit of a paid wallet:** the deposit is not part of what the wallet holds unlocked (10.10).
- **Not readable:** Rug risk of the subnet has no value at that block, never 0. The lock credit has none only when the deposit could change it.

### 10.31 Split of new alpha (25 Dec 2026)
- The weights (burn, recycle, owner, validator, miner) of `SubnetEmissionWeights` hold from the first block of the window. Each `SubnetEmissionWeightsSet` event replaces them from the block after it on. The chain has these weights since block 9,319,004. Before that: fixed 18 / 41 / 41, and 0 / 50 / 50 where the owner had switched his
  part off (`OwnerCutEnabled`; SN74 from block 9,270,220 on).
- It holds for the owner's part, the validators' part and the miners' part, so for Owner cut, Owner cut lock and Core flow.
- When the weights at the end of a day do not follow from those at its start and the events between, the day is not measured.
- **Not known** (longs do not add up, pledged locks not read): circulating alpha is not known, never an estimate (10.24).

