import sys, itertools
sys.path.insert(0, "/workspace")
from app.engine import (G0, G1, G2, Record, _compositions, replay,
                        solve_bounds, validate_request)
from app.schemas import BacktestRequest

cases = {
 "sample": (10,5,3,6,[("cancel",2),("add",4),("sell",6),("cancel",3),("add",2),("sell",4),("sell",1)]),
 "bf0": (8,4,3,6,[("cancel",2),("add",3),("sell",4),("cancel",2),("add",1),("sell",3),("sell",1)]),
 "bf1": (5,3,2,4,[("add",2),("cancel",1),("sell",3),("cancel",2),("add",2),("sell",2)]),
 "bf2": (7,5,2,5,[("cancel",3),("sell",2),("add",4),("cancel",2),("sell",4),("add",1),("sell",2)]),
 "bf3": (3,2,1,3,[("add",1),("sell",1),("cancel",1),("sell",2)]),
 "bf4": (4,3,3,5,[("cancel",1),("cancel",1),("add",2),("sell",2),("cancel",1),("add",1),("sell",1)]),
 "fullfill": (4,3,1,3,[("sell",4),("add",2),("sell",1)]),
 "zero": (0,2,1,3,[("add",4),("sell",3),("add",1),("sell",2)]),
 "five": (1,5,1,2,[("sell",1),("add",3)]),
 "g2": (6,4,2,4,[("cancel",2),("add",3),("sell",4),("add",2),("cancel",2),("sell",3)]),
 "nosell": (5,2,2,4,[("cancel",1),("add",3),("cancel",2),("add",1)]),
}
for name,(h,t,p,q,pairs) in cases.items():
    try:
        req = BacktestRequest(initial_hanging=h, trial_size=t,
            insert_after_record=p, evaluate_after_record=q,
            records=[{"kind":k,"qty":v} for k,v in pairs])
        rs, ini, tr, p0, q0 = validate_request(req)
        sol = solve_bounds(rs, ini, tr, p0, q0)
        print(name, "OK  bounds =", sol["d_min"], sol["d_max"])
    except Exception as e:
        print(name, "ILLEGAL:", getattr(e, "message", e))
