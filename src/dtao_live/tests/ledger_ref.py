"""A second model of the ledger of the owner's alpha (RULES 10.3), written from the text of the rule alone. test_ledger_random.py runs both on random lists of events.
One subnet, one view per run (1 = Tracing off, 2 = on). Alpha in whole rao (int); lock parts are float (the chain's release is continuous); tau float.
Events are dicts, taken in the order (block, ext, idx). join, leave, router, uid and owner_again hold from the start of their block: put them first in it.
  mint      w, amount [,reward=True]      mining, staking reward, alpha from off the trail (reward=True makes the wallet a miner)
  buy       w, amount, tau                pool purchase
  sell      w, amount, tau                pool sale or swap to another subnet
  transfer  src, dst, amount [,lock=x] [,pool_T, pool_R]   lock = part of the amount that moved as lock (chain: free first)
  burn / take  w, amount                  burned; collateral the chain took
  lock / unlock  w, amount
  mode      w, permanent=True/False       kind of the wallet's lock (default: releasing)
  uid       w, on=True/False
  join / leave  w, views=[1,2] [,reason='owner_change']
  owner_again   w                         owner change without a swap, but w still holds today's owner hotkey (10.16)
  router    w                             the sign of a payment router is complete (its join is an event of its own)
  payout_contract  w                      behind the payout of a contract to its 10th wallet
  swap      old, new                      coldkey swap
Config: owners, controlled (owner side in view 2 at the start), routers (from the start), contracts (every wallet that becomes one), exchanges, nokey, zero, cutoff, pool_T, pool_R"""
import math
from collections import defaultdict
SPAN=216_000; RATE=934_866; DAY=7200; WINDOW=1_296_000
class Ledger:
    def __init__(s, view, cfg):
        s.v=view; s.cfg=cfg
        s.on_side=set(cfg.get('owners',())) | set(cfg.get('controlled',())); s.side=set(s.on_side) if view==2 else set(cfg.get('owners',()))      # on_side: with Tracing on
        s.router=set(cfg.get('routers',())); s.exch=set(cfg.get('exchanges',())); s.nokey=set(cfg.get('nokey',())); s.zero=set(cfg.get('zero',()))
        s.cutoff=cfg.get('cutoff',8_576_000); s.T=cfg.get('pool_T',10_000.0); s.R=cfg.get('pool_R',1_000_000)
        s.stake=defaultdict(int)
        s.ol=defaultdict(float); s.xl=defaultdict(float); s.el=defaultdict(float)
        # ol: lock the owner side made, followed (in a plain owner wallet: simply its lock).
        # xl: other people's own locks. el: parts of an owner's lock that ended (miner, all-zero): not followed
        s.perm=defaultdict(bool); s.last={}; s.rest=defaultdict(float)
        s.held=defaultdict(int); s.tot=defaultdict(lambda: defaultdict(int))
        s.uid=set(); s.rewards=defaultdict(list);
        s.pays=[]
        s.stock=defaultdict(int); s.paid_in=defaultdict(int); s.cons=set(cfg.get('contracts',())); s.con_on=set()
        s.former=set(); s.again={}; s.alias={}; s.stakes={}; s.joins={}
        s.sum=defaultdict(int); s.trades=[]; s.acct_events=[]; s.releases=[]; s.b=0
    # ---- helpers
    def W(s,w):
        while w in s.alias: w=s.alias[w]
        return w
    def own(s,w): return w in s.side
    def on(s,w): return w in s.on_side
    def is_con(s,w): return w in s.con_on                            # from the event after its 10th payout: that payout is judged as before (10.8)
    def is_router(s,w): return w in s.router
    def is_miner(s,w):
        if s.b<s.cutoff: return w in s.uid                               # before the cutoff a UID stands in for the reward
        return any(s.b-SPAN<=b<=s.b-1 for b,q in s.rewards[w])
    def is_pay(s,src,dst):
        """10.3.6: the receiver first, then R or M. The same answer in both views"""
        if dst in s.exch or dst in s.zero or dst in s.nokey: return False
        if s.on(dst) and not s.is_con(dst): return False
        if not s.on(src): return False                                   # only the owner side (Tracing on) and its router pay miners
        if s.is_con(src): return False                                   # what a payout contract pays out is not counted again
        if s.is_router(src) or s.is_con(dst): return True                # R
        return s.is_miner(dst)                                           # M
    def pay(s,src,dst,owners,ended,kind):
        s.pays.append(dict(block=s.b,src=src,dst=dst,owners=owners,ended=ended,kind=kind)); s.sum['pay']+=ended
    def has_account(s,w): return w not in s.side
    def plain(s,w): return w in s.side
    def locks(s,w): return s.ol[w]+s.xl[w]+s.el[w]
    def free(s,w): return s.stake[w]-s.locks(w)
    def poolsale(s,a,e=None):
        T=(e or {}).get('pool_T',s.T); R=(e or {}).get('pool_R',s.R); return T*a/(R+a)
    def touch(s,w,b=None,exact=False):
        """the chain's release of a releasing lock up to block b"""
        b=s.b if b is None else b
        if w in s.exch and not exact: b=b//DAY*DAY                       # an owner's lock at an exchange is read at the daily points (and when a lock arrives or leaves there)
        l=s.last.get(w,b)
        if b<=l: s.last.setdefault(w,s.b); return
        s.last[w]=b
        if s.perm[w] or s.locks(w)<=0: return
        f,d=1-math.exp(-(b-l)/RATE),s.ol[w]
        for k in (s.ol,s.xl,s.el): k[w]-=k[w]*f
        d-=s.ol[w]                                                        # what left the lock, so that lock and releases add up: else a rao can go missing at the end of a lock
        s._release(w,d,b)
    def _release(s,w,d,b=None):
        if d<=0 or s.plain(w): return
        whole=int(s.rest[w]+d); s.rest[w]+=d-whole
        if whole<=0: return
        b=s.b if b is None else b
        s.releases.append(dict(block=b,wallet=w,alpha=whole))
        if w in s.exch:
            s.sum['to_exchange']+=whole; s.acct_events.append(dict(block=b,wallet=w,alpha=whole,tau=s.poolsale(whole),kind='exchange',exchange=w,acct=False)); return
        s.held[w]+=whole; s.tot[w]['released']+=whole
    def end(s,w,q): s.sum['ended']+=q; s.tot[w]['ended']+=q
    def take_lock(s,w,amount):
        """which parts of w's lock go: -> (ol, el, xl)"""
        order=('xl','el','ol') if s.plain(w) else ('ol','el','xl')
        out={}
        for k in order:
            d=getattr(s,k); y=min(d[w],amount); d[w]-=y; amount-=y; out[k]=y
        return out['ol'],out['el'],out['xl']
    # ---- arrival of the owner's alpha at dst: o_free for `held`, o_lock inside an owner's lock (already lying at dst as `ol`)
    def arrive(s,src,dst,o_free,o_lock,e):
        if o_free+o_lock<=0: return
        s.tot[dst]['in']+=o_free+o_lock
        if s.own(dst): s.sum['home']+=o_free+o_lock; s.tot[src]['home']+=o_free+o_lock; return
        if dst in s.zero: s.sum['ended']+=o_free+o_lock; s.el[dst]+=s._cut(dst,1.0); return
        if dst in s.exch:
            if o_free:
                v=s.poolsale(o_free,e); s.sum['to_exchange']+=o_free; s.tot[src]['to_exchange']+=o_free
                s.acct_events.append(dict(block=s.b,wallet=src,alpha=o_free,tau=v,kind='exchange',exchange=dst,acct=not s.plain(src)))
            return
        lim=(o_free+o_lock) if s.is_pay(src,dst) else 0
        if lim: s.pay(src,dst,o_free+o_lock,lim,'contract_in' if s.is_con(dst) else 'router' if s.is_router(src) else 'miner'); s.end(dst,lim)
        if lim and o_lock: s.el[dst]+=s._cut(dst,1.0)
        s.held[dst]+=o_free if not lim else 0
    def _cut(s,dst,share):
        """that share of the lock that just arrived is not followed any more"""
        y=s._came*share; s.ol[dst]-=y; s._came-=y; return y
    # ---- events
    def ev_mint(s,e):
        w=s.W(e['w']); s.stake[w]+=e['amount']
        if e.get('reward'): s.rewards[w].append((s.b,e['amount']))
    def ev_buy(s,e):
        w=s.W(e['w']); s.stake[w]+=e['amount']; s.trades.append(dict(block=s.b,wallet=w,kind='buy',alpha=e['amount'],tau=e['tau'],o=0,own_then=s.plain(w)))
        fin=s.final_W(w)
        if fin in s.final_side and not s.plain(w) and s.b>=s.final_again.get(fin,0) and any(s.b<j<s.b+WINDOW for j in s.final_joins.get(fin,())):
            # every purchase that ever was a plus = made in the 1,296,000 blocks before it joined. 10.16: before the change its buys do not count, so they are no plus
            s.held[w]+=e['amount']; s.sum['left']+=e['amount']; s.tot[w]['in']+=e['amount']; s.tot[w]['bought_in']+=e['amount']
    def ev_sell(s,e):
        w=s.W(e['w']); s.touch(w); q=e['amount']; assert q<=s.free(w)+1,('sell above balance',e); s.stake[w]-=q; o=0
        if w in s.cons and not s.is_con(w): s.stock[w]=max(0,s.stock[w]-q)      # what it sold is not in it any more
        if s.has_account(w):
            o=min(q,s.held[w]); s.held[w]-=o; s.sum['sold']+=o; s.tot[w]['sold']+=o
        s.trades.append(dict(block=s.b,wallet=w,kind='sell',alpha=q,tau=e['tau'],o=o,own_then=s.plain(w)))
    def ev_transfer(s,e):
        a,b=s.W(e['src']),s.W(e['dst']); q=e['amount']; lk=float(e.get('lock',0))
        if a==b: return                                                  # C9
        s.touch(a,exact=bool(lk)); s.touch(b,exact=bool(lk))
        assert q-lk<=s.free(a)+1 and lk<=s.locks(a)+1,('transfer above holdings',e)
        olm,elm,xlm=s.take_lock(a,lk) if lk else (0,0,0)
        s.stake[a]-=q; s.stake[b]+=q
        pa,pb=s.plain(a),s.plain(b)
        s.xl[b]+=xlm
        s.ol[b]+=olm; s.el[b]+=elm                                       # a lock that ended as pay is nobody's of the owner side, also when it comes back (10.14, 6)
        s._came=olm
        if b in s.nokey and not s.is_con(a):                                                 # 10.15 T7: changes no account; an owner's lock that went along lies there
            if a in s.cons: s.stock[a]=max(0,s.stock[a]-q)               # but it is not in a contract any more
            s.sum['left']+=round(olm) if pa else 0; return
        part_in=q if pa else min(round(olm),q)+min(q-min(round(olm),q),s.held[a])       # the owner's part of this transfer: with Tracing off by the sender's account
        if b in s.cons and not s.is_con(b) and (s.on(a) or a in s.ever): s.stock[b]+=part_in
        if a in s.cons and not s.is_con(a): s.stock[a]=max(0,s.stock[a]-q)              # that alpha first
        if s.is_con(a):                                                  # what it pays out is not counted again, and other depositors' alpha is not followed (10.8)
            if s.on(b) and not s.is_con(b):                              # a return: off the payouts, at most what was counted when it went in
                undo=min(q,s.paid_in[a]); s.paid_in[a]-=undo
                if undo: s.pay(a,b,0,-undo,'return')
            y=olm if not pb else 0; s.ol[b]-=y; s.el[b]+=y; ours=min(round(olm),q)
            if not pa: gone=min(q-ours,s.held[a]); s.held[a]-=gone; s.tot[a]['passed_on']+=gone+ours; s.sum['let_go']+=gone+ours          # it is not in it any more
            return
        if pa and pb and s.is_con(b):                                    # Tracing on: an owner-side wallet sends into the payout contract
            s.sum['left']+=q; s.sum['ended']+=q; s.paid_in[b]+=q; y=olm; s.ol[b]-=y; s.el[b]+=y
            s.pay(a,b,q,q,'contract_in'); return
        if pa and pb: return
        if pa:
            ours=min(round(olm),q); s.sum['left']+=q; s.arrive(a,b,q-ours,ours,e); return
        ours=min(round(olm),q); part=min(q-ours,s.held[a]); s.held[a]-=part; s.tot[a]['passed_on']+=part+ours
        s.arrive(a,b,part,ours,e)
    def ev_payout_contract(s,e):
        """10.8: the block of its 10th payout. What owner-side wallets sent in before, less what it sent out since, counts as sent into it now"""
        c=s.W(e['w']); s.touch(c); st=s.stock[c]; s.stock[c]=0; s.con_on.add(c)
        lk=min(st,round(s.ol[c])); s.ol[c]-=min(lk,s.ol[c]); s.el[c]+=lk         # the owner's lock that lies in it first
        if s.v==1: free=min(st-lk,s.held[c]); st=lk+free; s.held[c]-=free; s.tot[c]['ended']+=st        # Tracing off: out of its account
        else: s.sum['left']+=st
        s.sum['ended']+=st; s.paid_in[c]+=st
        if st: s.pay('stock',c,st,st,'contract_stock')
    def ev_burn(s,e):
        w=s.W(e['w']); s.touch(w); q=e['amount']; s.stake[w]-=q
        if s.has_account(w): o=min(q,s.held[w]); s.held[w]-=o; s.sum['ended']+=o; s.tot[w]['ended']+=o
    ev_take=ev_burn
    def ev_lock(s,e):
        w=s.W(e['w']); s.touch(w); q=e['amount']; assert q<=s.free(w)+1
        if s.plain(w): s.ol[w]+=q
        else: s.xl[w]+=q                                                 # counts nowhere
    def ev_unlock(s,e):
        w=s.W(e['w']); s.touch(w); olm,elm,xlm=s.take_lock(w,float(e['amount'])); s._release(w,olm)
    def ev_mode(s,e):
        w=s.W(e['w']); s.touch(w); s.perm[w]=bool(e['permanent'])
    def ev_uid(s,e):
        w=s.W(e['w']); (s.uid.add if e.get('on',True) else s.uid.discard)(w)
    def ev_join(s,e):
        w=s.W(e['w'])
        if 2 in e.get('views',[1,2]): s.on_side.add(w)
        if s.v not in e.get('views',[1,2]) or w in s.side: return
        s.touch(w); s.side.add(w); s.joins.setdefault(w,[]).append(s.b)
        h=s.held[w]+round(s.ol[w]); s.held[w]=0; s.sum['home']+=h; s.tot[w]['home']+=h
    def ev_leave(s,e):
        w=s.W(e['w']); s.touch(w); s.stakes[(e['w'],s.b)]=s.stake[w]
        if 2 in e.get('views',[1,2]): s.on_side.discard(w)
        if s.v not in e.get('views',[1,2]) or w not in s.side: return
        s.side.discard(w)
        if e.get('reason')=='owner_change': s.former.add(w)
        s.held[w]=max(s.stake[w]-round(s.ol[w]),0); s.sum['left']+=max(s.stake[w],round(s.ol[w])); s.tot[w]['in']+=s.held[w]
    def ev_owner_again(s,e):
        w=s.W(e['w']); s.again[w]=s.b
    def ev_router(s,e): s.router.add(s.W(e['w']))
    def ev_swap(s,e):
        o,n=s.W(e['old']),s.W(e['new'])
        if o==n: return
        s.touch(o); s.touch(n); was=s.own(n)                                    # a key that is the owner's already stays that: all its trades are its own (10.3.2, 10.14)
        if s.own(o) and not s.own(n): s.ev_join(dict(w=n))                       # the buyer's key joins; its trades of the window count by its final class (10.14)
        if s.own(n) and not s.own(o): s.ev_join(dict(w=o))                       # 10.17: the old key's history carries on in the wallet
        for d in (s.stake,s.ol,s.xl,s.el,s.held,s.rest): d[n]+=d[o]; d[o]=0
        for k,v in s.tot[o].items(): s.tot[n][k]+=v
        s.joins.setdefault(n,[]).extend(s.joins.pop(o,[]))
        s.rewards[n]+=s.rewards[o]; s.perm[n]=s.perm[o]
        for st in (s.uid,s.former,s.router):
            if o in st and not (st is s.former and was): st.add(n)
        if o in s.again and not was: s.again[n]=s.again[o]
        if o in s.on_side: s.on_side.add(n)
        s.on_side.discard(o); s.side.discard(o); s.alias[o]=n
    def _other_before(s,w):
        for t in s.trades+s.acct_events:
            if s.W(t['wallet'])==w: t['other_before_swap']=True
    def final_W(s,w):
        while w in s.final_alias: w=s.final_alias[w]
        return w
    def run(s,events,H=None):
        s.H=H if H is not None else max(e['block'] for e in events)
        s.final_side,s.final_alias,s.final_joins,s.final_again=set(),{},{},{}
        if not s.cfg.get('_pass1'):                                      # who is owner side at the score block: a first walk
            p=Ledger(s.v,{**s.cfg,'_pass1':True}).run(events,H); s.final_side=set(p.side); s.final_alias=dict(p.alias); s.final_joins={p.W(w):v for w,v in p.joins.items()}; s.final_again={p.W(w):v for w,v in p.again.items()}
        s.ever=set(s.router)|{e['w'] for e in events if e['type']=='router'}     # the router by its final class
        for e in sorted(events,key=lambda e:(e['block'],e.get('ext',0),e.get('idx',0))):
            s.b=e['block']; getattr(s,'ev_'+e['type'])(e)
        s.b=H if H is not None else s.b
        for w in list(s.ol): s.touch(w)
        return s
    # ---- results
    def line(s,w): return 'former' if w in s.former else 'other'
    def counted(s,ws=0):
        """Counted trades of the window [ws, H]: (block, wallet, line, alpha, tau signed)."""
        out=[]
        for t in s.trades:
            if t['block']<ws: continue
            w=s.W(t['wallet']); sell=t['kind']=='sell'
            by_account=(t['alpha'] if t['own_then'] else t['o']) if sell else 0
            if s.own(w) and t['block']<s.again.get(w,0):                 # 10.16: before the change it counts as a former owner's wallet; its buys do not count
                if by_account: out.append((t['block'],w,'former',by_account,-t['tau']*by_account/t['alpha']))
            elif s.own(w) and t.get('other_before_swap'):
                if by_account: out.append((t['block'],w,s.line(w),by_account,-t['tau']*by_account/t['alpha']))
            elif s.own(w): out.append((t['block'],w,'own',t['alpha'],-t['tau'] if sell else t['tau']))        # owner side at H: all its trades
            elif by_account: out.append((t['block'],w,s.line(w),by_account,-t['tau']*by_account/t['alpha']))
        for t in s.acct_events:
            if t['block']<ws: continue
            w=s.W(t['wallet'])
            out.append((t['block'],w,'exchange',t['alpha'],-t['tau']))
        return sorted(out)
    def accounts(s):
        ws=set(s.held)|set(s.ol)
        return {w:dict(held=s.held[w],owner_lock=round(s.ol[w]),**dict(s.tot[w])) for w in sorted(ws) if s.has_account(w) and (s.held[w] or round(s.ol[w]) or s.tot[w])}
    def sumline(s,tol=0):
        held=sum(v for w,v in s.held.items() if s.has_account(w)); locks=sum(round(v) for w,v in s.ol.items() if not s.plain(w) and w not in s.zero)
        d=dict(left=s.sum['left'],sold=s.sum['sold'],to_exchange=s.sum['to_exchange'],ended=s.sum['ended'],home=s.sum['home'],let_go=s.sum['let_go'],held=held,in_owner_locks=locks)
        d['rest']=d['left']-(d['sold']+d['to_exchange']+d['ended']+d['home']+d['let_go']+held+locks); d['ok']=abs(d['rest'])<=tol; return d
