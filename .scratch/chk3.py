import sys, itertools; sys.path.insert(0,"/workspace")
import app.engine as E
class R:
    def __init__(s,h,t,p,q,pairs):
        s.initial_hanging=h;s.trial_size=t;s.insert_after_record=p
        s.evaluate_after_record=q;s.records=[{"kind":k,"qty":v} for k,v in pairs]
def brute(rs,h,t,p0,q0):
    cancels=[k for k,r in enumerate(rs) if r.kind==E.CANCEL]
    opts=[list(E._compositions(rs[k].qty,[(g,99) for g in ((E.G0,E.G1,E.G2) if k>q0 else (E.G0,E.G1))])) for k in cancels]
    ds=set()
    for combo in itertools.product(*opts):
        ch=dict(zip(cancels,combo))
        try:
            o=E.replay(rs,h,t,p0,q0,"original",ch); r=E.replay(rs,h,t,p0,q0,"requeue",ch)
        except RuntimeError: continue
        ds.add(o["trial_filled_lots"]-r["trial_filled_lots"])
    return ds
# 期初5; r1 add2=7 试单入队; r2 add3=10(G1); r3 cancel2(q, G0/G1); r4 sell4; r5 sell4
pairs=[("add",2),("add",3),("cancel",2),("sell",4),("sell",4)]
out=E.run_backtest(R(5,4,1,3,pairs))
rs=[E.Record(k,v) for k,v in pairs]
ds=brute(rs,5,4,0,2)
print("engine:", out["summary"]["delta_lots_lower_bound"], out["summary"]["delta_lots_upper_bound"], "brute:", ds)
for b in ("lower_bound","upper_bound"):
    w=out[b]
    print(b, "delta",w["delta_lots"],
          [(a["record"],[(x["generation"],x["lots"]) for x in a["generation_split"]])
           for a in w["shared_cancel_allocation"]])
