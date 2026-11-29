import sys, time, random
sys.path.insert(0, "/workspace")
import app.engine as E
from app.schemas import BacktestRequest

rng = random.Random(7)
def gen_book(n):
    total = rng.randint(5, 15)
    initial = total
    pairs = []
    while len(pairs) < n:
        kind = rng.choice(["add", "cancel", "sell"])
        if kind == "add":
            cap = 20 - total
            if cap <= 0:
                continue
            v = rng.randint(1, cap); total += v
        else:
            if total == 0:
                continue
            v = rng.randint(1, total); total -= v
        pairs.append((kind, v))
    return initial, pairs

for seed_extra in range(5):
    n = 80
    initial, pairs = gen_book(n)
    p, q = 40, 60
    req = BacktestRequest(initial_hanging=initial, trial_size=rng.randint(1,5),
        insert_after_record=p, evaluate_after_record=q,
        records=[{"kind":k,"qty":v} for k,v in pairs])
    t0 = time.time()
    out = E.run_backtest(req)
    dt = time.time() - t0
    s = out["summary"]
    print(f"case{seed_extra} init={initial} bounds=({s['delta_lots_lower_bound']},"
          f"{s['delta_lots_upper_bound']}) time={dt:.3f}s")

# 极端：全部撤单（最大分支因子）
pairs = []
total = 20; pairs.append(("add", 0) if False else ("cancel", 0) if False else None)
pairs = []
total = 20
# 先造 20 手挂量，再交替撤/补，保证合法
pairs.append(("cancel", 5)); total -= 5
pairs.append(("add", 5)); total += 5
while len(pairs) < 78:
    pairs.append(("cancel", 1)); total -= 1
    pairs.append(("add", 1)); total += 1
pairs = pairs[:80]
req = BacktestRequest(initial_hanging=20, trial_size=5,
    insert_after_record=10, evaluate_after_record=40,
    records=[{"kind":k,"qty":v} for k,v in pairs])
t0=time.time(); out = E.run_backtest(req); dt=time.time()-t0
print("cancel-heavy 80 records:", out["summary"]["delta_lots_lower_bound"],
      out["summary"]["delta_lots_upper_bound"], f"{dt:.3f}s")
