import sys, itertools
sys.path.insert(0, "/workspace")
import app.engine as E

class R:
    def __init__(self, h, t, p, q, pairs):
        self.initial_hanging=h; self.trial_size=t
        self.insert_after_record=p; self.evaluate_after_record=q
        self.records=[{"kind":k,"qty":v} for k,v in pairs]

def brute(records, initial, trial, p0, q0):
    cancels=[k for k,r in enumerate(records) if r.kind==E.CANCEL]
    opts=[]
    for k in cancels:
        gens=(E.G0,E.G1,E.G2) if k>q0 else (E.G0,E.G1)
        opts.append(list(E._compositions(records[k].qty,[(g,99) for g in gens])))
    ds=set()
    for combo in itertools.product(*opts):
        ch=dict(zip(cancels,combo))
        try:
            o=E.replay(records,initial,trial,p0,q0,"original",ch)
            r=E.replay(records,initial,trial,p0,q0,"requeue",ch)
        except RuntimeError:
            continue
        ds.add(o["trial_filled_lots"]-r["trial_filled_lots"])
    return ds

# 场景 A：q（r3）本身就是一笔卖出 -> 两世界在 r3 的成交必须完全相同
pairsA = [("add",3),("sell",5),("sell",2),("add",2),("sell",2)]
# 期初4; r1 add3=7(试单在r1后); r2 sell5 历史7->2, 试单前方7不成交;
# r3 sell2(q): 共同位置, 历史2->0, 前方2 不成交; 重挂在r3后; r4 add2 G2; r5 sell3
rsA=[E.Record(k,v) for k,v in pairsA]
solA=E.solve_bounds(rsA,4,3,0,2)
outA=E.run_backtest(R(4,3,1,3,pairsA))
for b in ("lower_bound","upper_bound"):
    w=outA[b]
    fo={f["record"]:f["trial_fill_lots"] for f in w["original_world"]["fill_details"]}
    fr={f["record"]:f["trial_fill_lots"] for f in w["requeue_world"]["fill_details"]}
    assert fo[3]==fr[3], (fo,fr)   # q 这笔卖出，两世界一致
bA=brute(rsA,4,3,0,2)
print("A bounds:", solA["d_min"], solA["d_max"], "brute:", bA, "r3 fills O/R:",
      [f["trial_fill_lots"] for f in outA["upper_bound"]["original_world"]["fill_details"] if f["record"]==3],
      [f["trial_fill_lots"] for f in outA["upper_bound"]["requeue_world"]["fill_details"] if f["record"]==3])
assert (solA["d_min"],solA["d_max"])==(min(bA),max(bA))

# 场景 B：q（r3）本身是撤单，撤单可分配到 G1
pairsB=[("add",2),("cancel",1),("add",3),("cancel",2),("sell",4)]
rsB=[E.Record(k,v) for k,v in pairsB]
solB=E.solve_bounds(rsB,5,4,0,2)
bB=brute(rsB,5,4,0,2)
print("B bounds:", solB["d_min"], solB["d_max"], "brute:", bB)
assert (solB["d_min"],solB["d_max"])==(min(bB),max(bB))
print("timing assertions OK")
