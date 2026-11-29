import sys, time
sys.path.insert(0, "/workspace")
import app.engine as E
from app.schemas import BacktestRequest

# 80 条：前段建仓+撤单制造不确定性，q 之后连续卖出触发试单成交
pairs = []
total = 15
# 前 10 条：撤/加交替（合法）
plan = [("cancel",2),("add",3),("cancel",1),("add",2),("cancel",3),
        ("add",4),("cancel",2),("add",1),("cancel",1),("add",2)]
for k,v in plan:
    total += -v if k=="cancel" else v
    pairs.append((k,v))
# 11..40：撤单与新增交替，维持挂量
for _ in range(15):
    pairs.append(("cancel",1)); total-=1
    pairs.append(("add",1)); total+=1
# 41..60：新增补到接近 20
while len(pairs) < 60:
    if total < 20:
        pairs.append(("add",1)); total+=1
    else:
        pairs.append(("cancel",1)); total-=1
# 61..80：卖出为主，间杂新增
while len(pairs) < 80:
    if total >= 2:
        pairs.append(("sell",2)); total-=2
    else:
        pairs.append(("add",2)); total+=2
assert len(pairs)==80
req = BacktestRequest(initial_hanging=15, trial_size=5,
    insert_after_record=10, evaluate_after_record=40,
    records=[{"kind":k,"qty":v} for k,v in pairs])
t0=time.time(); out=E.run_backtest(req); dt=time.time()-t0
s=out["summary"]
print("bounds:", s["delta_lots_lower_bound"], s["delta_lots_upper_bound"], f"{dt:.3f}s")
for b in ("lower_bound","upper_bound"):
    w=out[b]
    print(b, "delta",w["delta_lots"],
          "O",w["original_world"]["trial_filled_lots"],
          "R",w["requeue_world"]["trial_filled_lots"],
          "cancel-records", len(w["shared_cancel_allocation"]))
