import sys
sys.path.insert(0, "/workspace")
import app.engine as E
from app.schemas import BacktestRequest

def run(pairs, h, t, p, q):
    req = BacktestRequest(initial_hanging=h, trial_size=t,
        insert_after_record=p, evaluate_after_record=q,
        records=[{"kind":k,"qty":v} for k,v in pairs])
    rs, ini, tr, p0, q0 = E.validate_request(req)
    sol = E.solve_bounds(rs, ini, tr, p0, q0)
    return sol

base = [("cancel",2),("add",3),("sell",4),("add",4),("cancel",3),("sell",6)]
# 试单改 4 手看是否 (1,3)
for t in (4,5):
    s = run(base, 8, t, 2, 4)
    print("trial",t, (s["d_min"], s["d_max"]), "min",s["min_choices"], "max",s["max_choices"])
# 完整重放验证 t=4
out = E.run_backtest(BacktestRequest(initial_hanging=8, trial_size=4,
    insert_after_record=2, evaluate_after_record=4,
    records=[{"kind":k,"qty":v} for k,v in base]))
import json
print(json.dumps(out["summary"], ensure_ascii=False))
for b in ("lower_bound","upper_bound"):
    w = out[b]
    print(b, w["delta_lots"],
          "O fill", w["original_world"]["trial_filled_lots"],
          "R fill", w["requeue_world"]["trial_filled_lots"])
