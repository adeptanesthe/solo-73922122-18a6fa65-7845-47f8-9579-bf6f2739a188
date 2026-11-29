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
    except E.BacktestError as e:
        return "ILLEGAL"
    sol = E.solve_bounds(rs, ini, tr, p0, q0)
    return sol["d_min"], sol["d_max"]

# 目标 (1,3)：撤单量大、G1 厚，最后一笔卖 4
candidates = [
  ([("cancel",2),("add",4),("sell",4),("add",3),("cancel",3),("sell",4)], 8,4,2,4),
  ([("cancel",2),("add",4),("sell",4),("add",3),("cancel",3),("sell",5)], 8,5,2,4),
  ([("cancel",1),("add",4),("sell",3),("add",3),("cancel",3),("sell",5)], 8,5,2,4),
  ([("cancel",2),("add",4),("sell",3),("add",3),("cancel",3),("sell",5)], 8,5,2,4),
  ([("cancel",2),("add",3),("sell",3),("add",3),("cancel",3),("sell",5)], 7,5,2,4),
  ([("cancel",2),("add",3),("sell",3),("add",3),("cancel",2),("sell",5)], 7,5,2,4),
]
for c in candidates:
    print(c[0], "h,t=",c[1],c[2], "->", trial_case(*c))
