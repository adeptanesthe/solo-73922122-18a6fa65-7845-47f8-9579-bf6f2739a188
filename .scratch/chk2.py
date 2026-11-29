import sys, itertools; sys.path.insert(0,"/workspace")
import app.engine as E
class R:
    def __init__(s,h,t,p,q,pairs):
        s.initial_hanging=h;s.trial_size=t;s.insert_after_record=p
        s.evaluate_after_record=q;s.records=[{"kind":k,"qty":v} for k,v in pairs]
# 期初5; r1 add2(G0)->7, 试单在r1后; r2 add3(G1)->10; r3 cancel2(q本身, 可G0/G1);
# r4 sell4。p=1,q=3
pairs=[("add",2),("add",3),("cancel",2),("sell",4)]
out=E.run_backtest(R(5,4,1,3,pairs))
rs=[E.Record(k,v) for k,v in pairs]
# brute
cancels=[k for k,r in enumerate(rs) if r.kind==E.CANCEL]
opts=[list(E._compositions(rs[k].qty,[(g,99) for g in ((E.G0,E.G1,E.G2) if k>2 else (E.G0,E.G1))])) for k in cancels]
ds=set()
for combo in itertools.product(*opts):
    ch=dict(zip(cancels,combo))
    try:
        o=E.replay(rs,5,4,0,2,"original",ch); r=E.replay(rs,5,4,0,2,"requeue",ch)
    except RuntimeError: continue
    ds.add(o["trial_filled_lots"]-r["trial_filled_lots"])
print("engine:", out["summary"]["delta_lots_lower_bound"], out["summary"]["delta_lots_upper_bound"], "brute:", ds)
for b in ("lower_bound","upper_bound"):
    print(b, [(a["record"],[(x["generation"],x["lots"]) for x in a["generation_split"]])
              for a in out[b]["shared_cancel_allocation"]])
