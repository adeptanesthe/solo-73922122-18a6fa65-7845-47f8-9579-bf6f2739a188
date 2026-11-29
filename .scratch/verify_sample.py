import sys, json
sys.path.insert(0, "/workspace")
import app.engine as E
from app.schemas import BacktestRequest
pairs = [("cancel",2),("add",3),("sell",4),("add",4),("cancel",3),("sell",6)]
req = BacktestRequest(initial_hanging=8, trial_size=4,
    insert_after_record=2, evaluate_after_record=4,
    records=[{"kind":k,"qty":v} for k,v in pairs])
out = E.run_backtest(req)
for b in ("lower_bound","upper_bound"):
    w = out[b]
    print("==== ", b, "delta=", w["delta_lots"])
    print("cancel:", json.dumps(w["shared_cancel_allocation"], ensure_ascii=False))
    for world in ("original_world","requeue_world"):
        print(" ", world)
        for f in w[world]["fill_details"]:
            print("   rec",f["record"],"sell",f["sell_lots"],"ahead",f["ahead_lots"],
                  "hist",f["historical_consumed"],"trial_fill",f["trial_fill_lots"],
                  "rem",f["trial_remaining"])
