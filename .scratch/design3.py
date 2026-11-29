import sys
sys.path.insert(0, "/workspace")
import app.engine as E
from app.schemas import BacktestRequest

def trial_case(pairs, h, t, p, q):
    req = BacktestRequest(initial_hanging=h, trial_size=t,
        insert_after_record=p, evaluate_after_record=q,
        records=[{"kind":k,"qty":v} for k,v in pairs])
    try:
        rs, ini, tr, p0, q0 = E.validate_request(req)
    except E.BacktestError:
        return "ILLEGAL"
    sol = E.solve_bounds(rs, ini, tr, p0, q0)
    return sol["d_min"], sol["d_max"]

# 让最后卖单足够大：即使撤单全砸 G1，原单仍能吃到（G0 薄且卖单 > G0）
candidates = [
  ([("cancel",2),("add",3),("sell",4),("add",3),("cancel",3),("sell",6)], 7,5,2,4),
  ([("cancel",2),("add",3),("sell",4),("add",3),("cancel",3),("sell",7)], 7,5,2,4),
  ([("cancel",1),("add",3),("sell",4),("add",3),("cancel",3),("sell",6)], 7,5,2,4),
  ([("cancel",2),("add",3),("sell",4),("add",3),("cancel",2),("sell",6)], 7,5,2,4),
  ([("cancel",2),("add",3),("sell",4),("add",4),("cancel",3),("sell",6)], 8,5,2,4),
  ([("cancel",2),("add",3),("sell",4),("add",3),("cancel",3),("sell",6),("sell",1)], 7,5,2,4),
]
for c in candidates:
    print(c[0], "h,t=",c[1],c[2], "->", trial_case(*c))
