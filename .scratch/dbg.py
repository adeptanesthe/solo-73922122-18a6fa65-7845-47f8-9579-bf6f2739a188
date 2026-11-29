import sys
sys.path.insert(0, "/workspace")
from app.engine import *
from app.schemas import BacktestRequest
req = BacktestRequest(initial_hanging=10, trial_size=5,
    insert_after_record=3, evaluate_after_record=6,
    records=[{"kind":k,"qty":v} for k,v in [
        ("cancel",2),("add",4),("sell",6),("cancel",3),
        ("add",2),("sell",4),("sell",1)]])
records, initial, trial, p0, q0 = validate_request(req)
sol = solve_bounds(records, initial, trial, p0, q0)
print("dmin,dmax =", sol["d_min"], sol["d_max"])
print("min choices:", sol["min_choices"])
o = replay(records, initial, trial, p0, q0, "original", sol["min_choices"])
r = replay(records, initial, trial, p0, q0, "requeue", sol["min_choices"])
print("replay fills:", o["trial_filled_lots"], r["trial_filled_lots"])
for f in o["fill_details"]: print("O", f["record"], "ahead",f["ahead_lots"],"fill",f["trial_fill_lots"])
for f in r["fill_details"]: print("R", f["record"], "ahead",f["ahead_lots"],"fill",f["trial_fill_lots"])
