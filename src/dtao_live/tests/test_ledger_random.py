"""ledger.py against a second model of the rule (ledger_ref.py) on random worlds: two owner wallets, a controlled one, a payment router whose sign is complete from the start or later, a
contract that is linked by the router's first transfer into it and a payout contract behind its payout to the TENTH wallet, two miners, an exchange, the all-zero address and an account without a key. Several events in a block, releasing and permanent locks, coldkey swaps of any wallet, owner changes with
and without the old key keeping the owner hotkey, purchases of wallets that join later, before and after the block from which reward events count. Generator and comparison are the reviewer's."""
import bisect
import math
import random
from collections import defaultdict

import pytest

from dtao_live import ledger as L
from dtao_live.model import Act, Kind, Move, SubnetId

from .ledger_ref import RATE, SPAN, Ledger as Ref

SID=SubnetId(7,0); CUT=8_576_000; POOL=(10_000*10**9, 1_000_000*10**9); U=10**9; TOL=20_000; TENTH=2
LINE={'sold_by_others':'other','sold_by_former_owner':'former','sent_to_exchanges':'exchange'}


def gen(rng):
    Z=L.ZERO
    W=['O','O2','C1','A','B','D','M1','M2','RT','PC','EX','N',Z,'PAL']
    signed=rng.random()<.6; ctrl=['C1']+['RT']*signed; paid=set(); pc=0        # pc: 1 = linked, 2 = payout contract
    cfg=dict(owners=['O','O2'],controlled=ctrl,exchanges=['EX'],zero=[Z],nokey=['PAL'],cutoff=CUT,pool_T=float(POOL[0]),pool_R=POOL[1],routers=['RT']*signed,contracts=['PC'])
    b=rng.choice([8_000_000,8_560_000,8_700_000]); ev=[]; stake=defaultdict(int); lock=defaultdict(float); perm=defaultdict(bool); last={}
    side1={'O','O2'}; side2=set(cfg['owners'])|set(ctrl); alive=set(W); fresh=iter(['NEW1','NEW2','NEW3','NEW4'])
    def now(w):
        l=last.get(w,b); last[w]=b
        if not perm[w] and lock[w]>0 and b>l: lock[w]*=math.exp(-(b-l)/RATE)
    def free(w): now(w); return max(0,math.floor(stake[w]-lock[w]))
    def tick(new=False):
        nonlocal b
        if new or not ev or rng.random()>.35: b+=rng.choice([1,7,300,7200,7200,50_000,120_000])
    def add(t,new=False,**k):
        if new: tick(True)
        ev.append(dict(type=t,block=b,ext=0,idx=len(ev),**k))
    def q(m):
        c=[1,10,37,100,250,400,1000]; m//=U
        return U*rng.choice(c[:max(1,bisect.bisect(c,m))]) if m>0 else 0
    for w in W:
        if rng.random()<.5: ev.append(dict(type='mode',block=b,ext=0,idx=len(ev),w=w,permanent=True)); perm[w]=True
    add('mint',new=True,w='O',amount=rng.choice([1000,5000])*U); stake['O']+=ev[-1]['amount']; add('uid',new=True,w='M1',on=True); add('mint',w='M1',amount=U,reward=True); stake['M1']+=U
    for _ in range(rng.randint(4,30)):
        live=[w for w in W if w in alive]; r=rng.random(); w=rng.choice(live); tick()
        hold=[x for x in live if stake[x]>0 and x not in (Z,'PAL','EX')] or ['O']
        if r<.07: add('mint',w=w,amount=q(1000*U),reward=(w in ('M1','M2','RT') and rng.random()<.7)); stake[w]+=ev[-1]['amount']
        elif r<.12: a=q(1000*U); add('buy',w=w,amount=a,tau=a*8); stake[w]+=a
        elif r<.46:
            s=rng.choice(hold); d=rng.choice([x for x in live if x!=s]); z=rng.random()
            if z<.15 and stake['RT']>0: s,d='RT','PC'
            elif z<.35 and stake['PC']>0: s='PC'; d=rng.choice([x for x in live if x!=s])
            elif z<.45: s='O'; d='RT' if stake['RT']<=0 else 'PC'
            if s not in alive or stake[s]<=0: continue
            now(s); now(d); m=math.floor(stake[s])
            if m<=0: continue
            if s=='RT' and d=='PC' and not pc:             # linked by the router's first transfer into it, also before the router's sign (SN75)
                pc=1; add('join',new=True,w='PC',views=[2],reason='contract'); side2.add('PC'); now(s); now(d)
            f=free(s); a=min(q(m),m) if rng.random()<.7 else m; lk=0.0 if a<=f else float(a-f)
            if lk>lock[s]: continue
            add('transfer',src=s,dst=d,amount=a,lock=lk); stake[s]-=a; lock[s]-=lk; stake[d]+=a; lock[d]+=lk
            if s=='PC' and pc==1 and d not in side2:
                paid.add(d)
                if len(paid)==TENTH: pc=2; add('payout_contract',w='PC',behind=ev[-1]['idx'])
        elif r<.60:
            s=rng.choice(hold); f=free(s)
            if f<=0 or s=='EX': continue
            a=min(q(f),f); add('sell',w=s,amount=a,tau=a*7); stake[s]-=a
        elif r<.68:
            s=rng.choice(hold); f=free(s)
            if f<=0: continue
            a=min(q(f),f); add('lock',w=s,amount=a); lock[s]+=a
        elif r<.74:
            s=rng.choice(hold); now(s); m=math.floor(lock[s])
            if m<=0: continue
            a=min(q(m),m); add('unlock',w=s,amount=a); lock[s]-=a
        elif r<.77:
            s=rng.choice(hold); f=free(s)
            if f<=0: continue
            a=min(q(f),f); add(rng.choice(['burn','take']),w=s,amount=a); stake[s]-=a
        elif r<.80:
            if w=='EX': continue
            now(w); add('mode',w=w,permanent=not perm[w]); perm[w]=not perm[w]
        elif r<.82 and not signed: signed=True; add('join',new=True,w='RT',views=[2],reason='sign'); add('router',w='RT'); ev[-1]['block']=b; side2.add('RT')
        elif r<.84: add('uid',new=True,w=rng.choice([x for x in ['M1','M2','A','RT'] if x in alive] or ['M1']),on=rng.random()<.7)
        elif r<.89:
            c=rng.choice(['C1','A','B','D','N'])
            if c not in alive or c in side1: continue
            if c not in side2: add('join',new=True,w=c,views=[2],reason='sign'); side2.add(c)
        elif r<.93:
            o=rng.choice(['O','O2']); n=rng.choice(['N','A'])
            if o in side1 and n in alive and n not in side1 and o in alive:
                if rng.random()<.3: add('owner_again',new=True,w=o)
                else: add('leave',new=True,w=o,views=[1,2],reason='owner_change'); side1.discard(o); side2.discard(o)
                add('join',w=n,views=[1,2],reason='owner'); ev[-1]['block']=b; side1.add(n); side2.add(n)
        else:
            o=rng.choice(['A','B','D','M2','C1','O2','N']); n=rng.choice(['A','B','D','O2','C1','NEW'])
            if o not in alive or o==n: continue
            oside=o in side1 or o in side2
            if oside or n=='NEW':
                n=next(fresh,None)
                if n is None: continue
                W.append(n)
            elif n not in alive: continue
            tick(True); now(o); now(n)
            add('swap',old=o,new_=n); ev[-1]['new']=ev[-1].pop('new_'); alive.add(n); alive.discard(o)
            stake[n]+=stake[o]; lock[n]+=lock[o]; stake[o]=lock[o]=0; perm[n]=perm[o]
            for sd in (side1,side2):
                if o in sd: sd.discard(o); sd.add(n)
    H=b+rng.choice([1,7200,100_000,400_000])
    return cfg,ev,H


def feed(view,cfg,ev,stake,H,linked=None):
    again={}
    moves=defaultdict(list); acts=[]; gone=[]; rek=[]; terms=defaultdict(list); uid=defaultdict(list); rew=defaultdict(list)
    side=set(cfg['owners'])|(set(cfg['controlled']) if view==2 else set()); open_={w:0 for w in side}; coll={w:0 for w in cfg['routers']}; cons={}
    for e in ev:
        b,i,t=e['block'],e['idx'],e['type']
        if t=='sell': moves[e['w']].append(Move(SID,b,i,e['w'],None,Kind.SELL,e['amount'],e['tau']))
        elif t=='buy': moves[e['w']].append(Move(SID,b,i,e['w'],None,Kind.BUY,e['amount'],e['tau']))
        elif t=='transfer':
            moves[e['src']].append(Move(SID,b,i,e['src'],None,Kind.XFER_OUT,e['amount'],None,e['dst'])); moves[e['dst']].append(Move(SID,b,i,e['dst'],None,Kind.XFER_IN,e['amount'],None,e['src']))
            if e.get('lock'): acts.append(Act(b,i,'move',e['src'],float(e['lock']),e['dst']))
        elif t=='lock': acts.append(Act(b,i,'add',e['w'],float(e['amount'])))
        elif t=='unlock': acts.append(Act(b,i,'unlock',e['w'],float(e['amount'])))
        elif t=='mode': acts.append(Act(b,i,'mode',e['w'],1 if e['permanent'] else 0))
        elif t in ('burn','take'): gone.append(L.Gone(b,i,e['w'],e['amount']))
        elif t=='uid': uid[e['w']].append((b,e.get('on',True)))
        elif t=='mint' and e.get('reward'): rew[e['w']].append((b,e['amount']))
        elif t=='join' and view in e.get('views',[1,2]) and e['w'] not in side: side.add(e['w']); open_[e['w']]=b
        elif t=='leave' and view in e.get('views',[1,2]) and e['w'] in side:
            side.discard(e['w']); terms[e['w']].append(L.Term(open_.pop(e['w']),b,e.get('reason')=='owner_change'))
        elif t=='owner_again' and e['w'] in side: terms[e['w']].append(L.Term(open_[e['w']],b,True)); open_[e['w']]=b; again[e['w']]=b
        elif t=='router': coll[e['w']]=b
        elif t=='payout_contract': cons[e['w']]=(b,e['behind'])
        elif t=='swap':
            rek.append(L.Rekeyed(b,i,e['old'],e['new'])); acts.append(Act(b,i,'swap',e['old'],0.0,e['new']))
            if e['old'] in side:
                side.discard(e['old']); terms[e['old']].append(L.Term(open_.pop(e['old']),b))
                if e['new'] not in side: side.add(e['new']); open_[e['new']]=b
            if e['old'] in coll: coll.setdefault(e['new'],b)
    for w,s in open_.items(): terms[w].append(L.Term(s))
    swaps=sorted((x.block,x.idx,x.old,x.new) for x in rek)
    def at(w,b):
        for bb,_,o,n in swaps:
            if bb<=b and w==o: w=n
        return w
    def had_uid(ck,b):
        me=at(ck,b); on=False
        for w,l in uid.items():
            st=False
            for bb,o in l:
                if bb<=b: st=o
            on=on or (st and at(w,b)==me)
        return on
    def mined(ck,b):
        if b<cfg['cutoff']: return None
        me=at(ck,b)
        return sum(q for w,l in rew.items() if at(w,b)==me for bb,q in l if b-SPAN<=bb<=b-1)
    return L.Feed(block=H,linked=dict(terms) if linked is None else linked,contracts=cons,moves=lambda ck: moves.get(ck,()),terms=dict(terms),again=again,routers=coll,exchanges=set(cfg['exchanges']),acts=sorted(acts,key=lambda a:(a.block,a.idx)),
                  gone=gone,rekeyed=rek,keyless=lambda ck: ck in cfg['nokey'],had_uid=had_uid,mined=mined,pool=lambda b: POOL,stake=lambda ck,b: stake.get((ck,b+1)))


def close(a,b,tol=TOL): return abs(a-b)<=tol
def both(view,cfg,ev,H):
    R=Ref(view,cfg).run(ev,H); rs=R.sumline()
    racc={w:a['held'] for w,a in R.accounts().items() if a['held']>TOL}
    rs_=[(b,w,l,a) for b,w,l,a,t in R.counted() if l not in('own','exchange')]; rex=defaultdict(int)
    for _b,w,l,a,_t in R.counted():
        if l=='exchange': rex[w]+=a
    try: T=L.walk(feed(view,cfg,ev,R.stakes,H,feed(2,cfg,ev,R.stakes,H).linked))
    except L.Unknown as x: return {'unknown':str(x)},True
    tacc={w:a.held for w,a in T.accounts.items() if a.held>TOL}
    ts_=[(x.block,R.W(x.coldkey),LINE[x.line],x.alpha) for x in T.sales if LINE[x.line]!='exchange']; tex=defaultdict(int)
    for x in T.sales:
        if LINE[x.line]=='exchange': tex[R.W(x.coldkey)]+=x.alpha
    tt=T.totals; ts=dict(left=tt.left,sold=tt.sold,to_exchange=tt.to_exchange,ended=tt.ended,home=tt.home,let_go=tt.let_go,held=tt.held,in_owner_locks=tt.in_locks)
    d={}
    if set(racc)!=set(tacc) or any(not close(racc[w],tacc[w]) for w in racc): d['accounts']=(racc,tacc)
    rs_.sort(); ts_.sort()
    if len(rs_)!=len(ts_) or any(a[:3]!=b[:3] or not close(a[3],b[3]) for a,b in zip(rs_,ts_, strict=False)): d['sales']=(rs_,ts_)
    if any(not close(rex[w],tex[w]) for w in set(rex)|set(tex)): d['exchange']=(dict(rex),dict(tex))
    if any(not close(rs[k],ts[k],3*TOL) for k in ts): d['sum']=({k:rs[k] for k in ts},ts)
    rp,tp=defaultdict(int),defaultdict(int)
    for p in R.pays:
        if p['kind'] not in ('return','router_own'): rp[p['block'],p['kind'] if p['kind']=='router' or p['kind']=='miner' else 'contract']+=p['ended']
    for h in T.trail:
        if h.pay: tp[h.block,h.pay]+=h.ended
    if any(not close(rp[k],tp[k]) for k in rp.keys()|tp.keys()): d['pay']=(dict(rp),dict(tp))
    if abs(tt.rest)>3*TOL: d['t3_rest']=(0,tt.rest)
    if off:={w:a for w,a in T.accounts.items() if abs(a.got-a.held-a.sold-a.passed_on-a.ended-T.locks.get(w,0))>TOL}: d['wallet_sums']=(T.locks,off)
    if abs(rs['rest'])>3*TOL: d['ref_rest']=(rs['rest'],0)
    return d,bool(d)


@pytest.mark.parametrize("seed", range(8))
def test_random_worlds_come_out_as_in_the_second_model(seed):
    rng=random.Random(seed)
    for n in range(100):
        cfg,ev,H=gen(rng)
        if any(e.get('reason')=='contract' for e in ev) and not cfg['routers'] and all(e['type']!='router' for e in ev): continue          # no contract without a router
        for view in (1,2):
            d,bad=both(view,cfg,ev,H); assert not bad,(seed,n,view,d,cfg,ev)
