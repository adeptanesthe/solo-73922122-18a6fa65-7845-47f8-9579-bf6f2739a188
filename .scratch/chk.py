import sys; sys.path.insert(0,"/workspace")
import app.engine as E
class R:
    def __init__(s,h,t,p,q,pairs):
        s.initial_hanging=h;s.trial_size=t;s.insert_after_record=p
        s.evaluate_after_record=q;s.records=[{"kind":k,"qty":v} for k,v in pairs]
pairs=[("add",2),("cancel",1),("add",3),("cancel",2),("sell",4)]
out=E.run_backtest(R(5,4,1,3,pairs))
for b in ("lower_bound","upper_bound"):
    print(b, [(a["record"],[(x["generation"],x["lots"]) for x in a["generation_split"]])
              for a in out[b]["shared_cancel_allocation"]])
