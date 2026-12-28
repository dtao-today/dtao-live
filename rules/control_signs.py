from typing import Any, Dict, Iterable, Optional, Set, Tuple
import blocks as _BK  # noqa: E402

H0 = _BK.H0


Detail = Dict[str, Any]
Sign = Tuple[bool, Detail]

# ================================================================================================================================
# first_tao
# ================================================================================================================================
FT_NEAR_BLOCKS = 7200             # the first TAO is "near" an owner alpha payment within 7,200 blocks


def first_tao(wallet: str, keys: Set[str], alpha_in: Iterable[Tuple[int, str, float]], owner_side: Set[str], owner_keys: Set[str],
              extra_payment_blocks: Iterable[int], tao_in: Iterable[Tuple[int, float, str]], covered: bool, first_move: Optional[int],
              h: int = H0) -> Sign:
    """first_tao sign = the wallet is PAID by the owner side AND T1. T1 = T1_v41 or T1_d4, both below.
      keys                 {wallet, its final key after a swap}
      alpha_in             [(block, sender, alpha)] this subnet's alpha transferred INTO any key (all senders; the owner-side ones are
                           selected here: sender in owner_side and not in keys)
      owner_side           who can pay for the owner of this subnet
      owner_keys           the owner's own keys, with those they were swapped from or to
      extra_payment_blocks more blocks at which it was paid, for the 'near' test
      tao_in               [(block, tau, sender)] Balances.Transfer into any key
      covered              every key covered by the TAO index (complete Balances.Transfer history)
      first_move           block of its first own sale or transfer of the alpha
    T1_v41: first incoming TAO (earliest block) came from an owner key within FT_NEAR_BLOCKS of an owner alpha payment; T1_d4: every TAO
    transfer received at or before the first alpha move (H if never) came from owner keys; both need covered. 'paid' = an owner-side
    alpha payment or a recorded payment block exists."""
    keys = set(keys)
    pays = [(b, s, a) for b, s, a in alpha_in if s in owner_side and s not in keys]
    blocks = sorted({b for b, s, a in pays} | {int(x) for x in extra_payment_blocks})
    ins = sorted((b, amt, fr) for b, amt, fr in tao_in if fr not in keys)
    first = ins[0] if ins else None
    near = first is not None and any(abs(first[0] - p) <= FT_NEAR_BLOCKS for p in blocks)
    t1_v41 = bool(covered and first is not None and first[2] in owner_keys and near)
    lim = first_move if first_move is not None else h
    before = [x for x in ins if x[0] <= lim]
    t1_d4 = bool(covered and before and all(x[2] in owner_keys for x in before))
    t1 = t1_v41 or t1_d4
    paid = bool(pays or blocks)
    return bool(paid and t1), dict(paid=paid, T1=t1, T1_v41=t1_v41, T1_d4=t1_d4, covered=covered,
                                                  first_tao=list(first) if first else None, near_payment=near, first_alpha_move=first_move,
                                                  tao_in_before_move=len(before), owner_payments=len(pays))
