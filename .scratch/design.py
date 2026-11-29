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
        return "ILLEGAL: " + e.message
    sol = E.solve_bounds(rs, ini, tr, p0, q0)
    return sol["d_min"], sol["d_max"], sol["min_choices"], sol["max_choices"]

# 设计目标：下界 1，上界 3。让最后一笔卖出在任何撤单分配下原单至少成交 1。
candidates = [
  # 期初6, 试单4, p=2,q=4
  ([("cancel",1),("add",3),("sell",3),("add",2),("cancel",2),("sell",4)], 6,4,2,4),
  ([("cancel",2),("add",3),("sell",4),("add",2),("cancel",1),("sell",4)], 6,4,2,4),
  ([("cancel",2),("add",3),("sell",4),("add",2),("cancel",1),("sell",3),("sell",1)], 6,4,2,4),
  ([("cancel",1),("add",2),("sell",3),("add",3),("cancel",2),("sell",5)], 7,4,2,4),
]
for c in candidates:
    print(c[0], "->", trial_case(*c)[:2])
