import sys
sys.path.insert(0, "/workspace")
import app.engine as E
from app.schemas import BacktestRequest
pairs = [("cancel",2),("add",3),("sell",4),("add",2),("cancel",2),("sell",3)]
req = BacktestRequest(initial_hanging=6, trial_size=4,
    insert_after_record=2, evaluate_after_record=4,
    records=[{"kind":k,"qty":v} for k,v in pairs])
records, initial, trial, p0, q0 = E.validate_request(req)
print("p0,q0 =", p0, q0)
sol = E.solve_bounds(records, initial, trial, p0, q0)
print("bounds:", sol["d_min"], sol["d_max"])
print("min_choices:", sol["min_choices"])
state = (initial,0,0,0,0)
for k,rec in enumerate(records):
    ch = sol["min_choices"].get(k)
    state = E._apply_choice(rec, k, state, ch, p0, q0, trial)
    print(k+1, rec.kind, rec.qty, "choice=",ch, "-> state=",state)
o = E.replay(records, initial, trial, p0, q0, "original", sol["min_choices"])
r = E.replay(records, initial, trial, p0, q0, "requeue", sol["min_choices"])
print("replay:", o["trial_filled_lots"], r["trial_filled_lots"])
for f in o["fill_details"]: print("O fill rec", f["record"], f)
for f in r["fill_details"]: print("R fill rec", f["record"], f)
