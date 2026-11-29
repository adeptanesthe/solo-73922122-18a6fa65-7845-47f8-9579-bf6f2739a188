"""引擎单元测试：上下界、非法盘口、边界场景，并与小规模暴力枚举对照。"""

from __future__ import annotations

import itertools
import random

import pytest
from pydantic import BaseModel

from app.engine import (CANCEL, G0, G1, G2, BacktestError, Record,
                        _compositions, replay, run_backtest, solve_bounds,
                        validate_request)


class Req(BaseModel):
    initial_hanging: int
    trial_size: int
    insert_after_record: int
    evaluate_after_record: int
    records: list[dict]


def make(initial, trial, p, q, kinds_qtys):
    return Req(initial_hanging=initial, trial_size=trial,
               insert_after_record=p, evaluate_after_record=q,
               records=[{"kind": k, "qty": v} for k, v in kinds_qtys])


def recs(pairs):
    return [Record(k, v) for k, v in pairs]


def brute_force(records, initial, trial, p0, q0):
    """独立暴力实现：枚举所有撤单代际拆分，收集全部可能的 D 值。"""
    MAX_CAP = 99
    cancels = [k for k, r in enumerate(records) if r.kind == CANCEL]
    options = []
    for k in cancels:
        gens = (G0, G1, G2) if k > q0 else (G0, G1)
        options.append(list(_compositions(
            records[k].qty, [(g, MAX_CAP) for g in gens])))
    deltas = set()
    for combo in itertools.product(*options):
        choices = dict(zip(cancels, combo))
        try:
            o = replay(records, initial, trial, p0, q0, "original", choices)
            r = replay(records, initial, trial, p0, q0, "requeue", choices)
        except RuntimeError:
            continue
        deltas.add(o["trial_filled_lots"] - r["trial_filled_lots"])
    return deltas


# 文档样例（与 app/schemas.py SAMPLE_REQUEST 保持一致）
SAMPLE_PAIRS = [
    ("cancel", 2), ("add", 3), ("sell", 4),
    ("add", 4), ("cancel", 3), ("sell", 6),
]


def test_sample_bounds():
    req = make(8, 4, 2, 4, SAMPLE_PAIRS)
    result = run_backtest(req)
    assert result["summary"]["delta_lots_lower_bound"] == 1
    assert result["summary"]["delta_lots_upper_bound"] == 4
    for bound in ("lower_bound", "upper_bound"):
        w = result[bound]
        o, r = w["original_world"], w["requeue_world"]
        assert o["trial_filled_lots"] - r["trial_filled_lots"] == w["delta_lots"]
        # 两个世界的撤单分配必须完全一致（共用）
        assert o["cancel_allocations"] == r["cancel_allocations"]
        # 所有成交明细累计自洽、账本不越界
        cum_o = sum(f["trial_fill_lots"] for f in o["fill_details"])
        assert cum_o == o["trial_filled_lots"]
        assert all(0 <= t["historical_resting"] <= 20
                   for t in o["book_timeline"])
        # 重挂世界在该样例下始终 0 成交
        assert r["trial_filled_lots"] == 0


def test_sample_manual_trace():
    """手工复算文档样例（下界 1 / 上界 4）。"""
    req = make(8, 4, 2, 4, SAMPLE_PAIRS)
    result = run_backtest(req)
    upper = result["upper_bound"]
    lower = result["lower_bound"]

    # r1 撤单只能落在 G0
    allocs_u = {a["record"]: a["generation_split"]
                for a in upper["shared_cancel_allocation"]}
    assert allocs_u[1] == [{"generation": G0, "lots": 2}]

    # 上界：r5 的 3 手撤单全部砸 G0
    assert allocs_u[5] == [{"generation": G0, "lots": 3}]
    o = upper["original_world"]
    fills_o = {f["record"]: f for f in o["fill_details"]}
    # r6 卖 6：原单前方 G0=2 -> 成交 min(4, 6-2)=4（填满）
    assert fills_o[6]["trial_fill_lots"] == 4
    assert o["trial_filled_lots"] == 4
    assert upper["delta_lots"] == 4

    # 下界：r5 的 3 手撤单全部砸 G1，原单前方 G0=5 -> 成交 min(4,1)=1
    allocs_l = {a["record"]: a["generation_split"]
                for a in lower["shared_cancel_allocation"]}
    assert allocs_l[5] == [{"generation": G1, "lots": 3}]
    assert lower["original_world"]["trial_filled_lots"] == 1
    assert lower["delta_lots"] == 1

    # 重挂事件在 r4 撮合结束后，余单 4 手
    r = lower["requeue_world"]
    rq = next(e for e in r["events"] if e["type"] == "requeue")
    assert rq == {"record": 4, "type": "requeue", "remaining_requeued": 4}


@pytest.mark.parametrize("pairs,initial,trial,p,q", [
    # 文档样例
    (SAMPLE_PAIRS, 8, 4, 2, 4),
    ([("cancel", 2), ("add", 3), ("sell", 4), ("cancel", 2),
      ("add", 1), ("sell", 3), ("sell", 1)], 8, 4, 3, 6),
    ([("add", 1), ("sell", 1), ("cancel", 1), ("sell", 2)],
     3, 2, 1, 3),
    ([("cancel", 1), ("cancel", 1), ("add", 2), ("sell", 2),
      ("cancel", 1), ("add", 1), ("sell", 1)], 4, 3, 3, 5),
    ([("add", 2), ("cancel", 1), ("sell", 3), ("cancel", 2),
      ("add", 2), ("sell", 2)], 5, 3, 2, 4),
    # q 之后还有撤单（G2 存在）
    ([("cancel", 1), ("add", 2), ("sell", 1), ("add", 1),
      ("cancel", 1), ("add", 2), ("sell", 3)], 4, 3, 2, 4),
])
def test_bounds_match_brute_force(pairs, initial, trial, p, q):
    rs = recs(pairs)
    p0, q0 = p - 1, q - 1
    sol = solve_bounds(rs, initial, trial, p0, q0)
    deltas = brute_force(rs, initial, trial, p0, q0)
    assert deltas, "暴力枚举至少应有一种合法分配"
    assert sol["d_min"] == min(deltas)
    assert sol["d_max"] == max(deltas)
    out = run_backtest(make(initial, trial, p, q, pairs))
    assert out["summary"]["delta_lots_lower_bound"] == min(deltas)
    assert out["summary"]["delta_lots_upper_bound"] == max(deltas)


def test_delta_always_nonnegative_and_ordered():
    """原单位置永远不比重挂更靠后：D 非负，且上界 >= 下界（随机合法盘口）。"""
    rng = random.Random(42)
    for _ in range(60):
        n = rng.randint(4, 12)
        total = rng.randint(0, 12)
        initial = total
        pairs = []
        for _ in range(n):
            kind = rng.choice(["add", "cancel", "sell"])
            if kind == "add":
                cap = 20 - total
                if cap <= 0:
                    kind = rng.choice(["cancel", "sell"])
                else:
                    v = rng.randint(1, cap)
                    total += v
                    pairs.append(("add", v))
                    continue
            if total == 0:
                pairs.append(("add", 1))
                total += 1
                continue
            v = rng.randint(1, total)
            total -= v
            pairs.append((kind, v))
        p = rng.randint(1, n - 1)
        q = rng.randint(p + 1, n)
        trial = rng.randint(1, 5)
        rs = recs(pairs)
        sol = solve_bounds(rs, initial, trial, p - 1, q - 1)
        assert 0 <= sol["d_min"] <= sol["d_max"]
        # 暴力对照（小例）
        deltas = brute_force(rs, initial, trial, p - 1, q - 1)
        assert sol["d_min"] == min(deltas)
        assert sol["d_max"] == max(deltas)


def test_trial_fully_filled_before_q():
    # 期初 G0=4，试单 3 手在 r1 之后入队。
    # r2 卖 4：历史 FIFO 把 G0 4 手扣空；试单前方 4 -> 超出 0，不成交。
    # r3 新增 3（G1，在试单之后）；r4 卖 3：试单前方 G0=0 -> 成交 min(3,3)=3 填满，
    # 历史账本同时从 G1 扣足 3 手（合法）。
    req = make(4, 3, 1, 3, [
        ("sell", 4), ("add", 3), ("sell", 3),
    ])
    out = run_backtest(req)
    w = out["lower_bound"]
    fills = {f["record"]: f["trial_fill_lots"]
             for f in w["original_world"]["fill_details"]}
    # r1 卖 4 发生在试单入队之前，明细里试单成交为 0
    assert fills[1] == 0
    assert fills[3] == 3
    # 重挂在 r3 撮合结束后发生，此时余单已为 0
    rq = [e for e in w["requeue_world"]["events"] if e["type"] == "requeue"]
    assert rq and rq[0]["remaining_requeued"] == 0
    assert out["summary"]["delta_lots_lower_bound"] == 0
    assert out["summary"]["delta_lots_upper_bound"] == 0


def test_trial_exhausted_no_remaining_to_requeue():
    # 试单在 q 之前被全部成交：余单 0，重挂事件记录 0，两世界成交相同 D=0
    req = make(2, 3, 1, 3, [
        ("sell", 2), ("add", 3), ("sell", 3),
    ])
    out = run_backtest(req)
    # r1 卖 2：G0 扣空，试单前方 2 -> 超出 0，不成交；
    # r3 卖 3：试单前方 0（G0 空，G1 的 3 手在试单之后）-> 成交 min(3,3)=3 填满
    w = out["lower_bound"]
    assert w["original_world"]["trial_filled_lots"] == 3
    rq = [e for e in w["requeue_world"]["events"] if e["type"] == "requeue"]
    assert rq and rq[0]["remaining_requeued"] == 0
    assert out["summary"]["delta_lots_lower_bound"] == 0
    assert out["summary"]["delta_lots_upper_bound"] == 0


def test_no_sell_after_trial():
    req = make(5, 2, 2, 4, [
        ("cancel", 1), ("add", 3), ("cancel", 2), ("add", 1),
    ])
    out = run_backtest(req)
    assert out["summary"]["delta_lots_lower_bound"] == 0
    assert out["summary"]["delta_lots_upper_bound"] == 0
    assert out["lower_bound"]["original_world"]["trial_filled_lots"] == 0


def test_zero_initial_hanging():
    # 期初 0：r1 新增 4（G0，在试单前）；试单在 r1 之后入队
    # r2 卖 3 不碰试单（G0 剩 1）；r3 新增 1（G1，在试单后）；
    # r4 卖 2：历史先扣 G0 的 1 手，再扣 G1 的 1 手；试单前方 1 -> 成交 min(2,1)=1
    req = make(0, 2, 1, 3, [
        ("add", 4), ("sell", 3), ("add", 1), ("sell", 2),
    ])
    out = run_backtest(req)
    o = out["upper_bound"]["original_world"]
    fills = {f["record"]: f["trial_fill_lots"] for f in o["fill_details"]}
    assert fills[2] == 0
    assert fills[4] == 1


def test_trial_size_five_full_fill_via_excess():
    # 期初 G0=1，r1 卖 1：历史扣 1；r2 卖 5：前方 0 -> 试单成交 5（填满）
    req = make(1, 5, 1, 2, [("sell", 1), ("sell", 5)])
    # r2 卖 5 时历史挂量为 0 -> 非法。改为先在试单后补历史量供账本扣减：
    req = make(1, 5, 1, 3, [
        ("sell", 1), ("add", 5), ("sell", 5),
    ])
    out = run_backtest(req)
    w = out["upper_bound"]
    # r3：历史 FIFO 扣 G1 的 5 手（试单之后的挂单），试单前方 G0=0 -> 成交 5
    fills = {f["record"]: f["trial_fill_lots"]
             for f in w["original_world"]["fill_details"]}
    assert fills[3] == 5
    assert w["original_world"]["trial_filled_lots"] == 5
    assert w["delta_lots"] == 0


def test_q_record_itself_is_a_sell_worlds_match_on_that_fill():
    # q（r3）本身就是主动卖出：重挂发生在 r3 撮合结束之后，
    # 因此两世界在 r3 上的试单成交必须相同，差异只能从 r3 之后产生。
    pairs = [("add", 3), ("sell", 5), ("sell", 2), ("add", 2), ("sell", 2)]
    req = make(4, 3, 1, 3, pairs)
    out = run_backtest(req)
    for bound in ("lower_bound", "upper_bound"):
        w = out[bound]
        fo = {f["record"]: f["trial_fill_lots"]
              for f in w["original_world"]["fill_details"]}
        fr = {f["record"]: f["trial_fill_lots"]
              for f in w["requeue_world"]["fill_details"]}
        assert fo[3] == fr[3]
        # 重挂事件挂在 r3 之后
        assert any(e["type"] == "requeue" and e["record"] == 3
                   for e in w["requeue_world"]["events"])
    # 暴力对照
    rs = recs(pairs)
    deltas = brute_force(rs, 4, 3, 0, 2)
    assert out["summary"]["delta_lots_lower_bound"] == min(deltas)
    assert out["summary"]["delta_lots_upper_bound"] == max(deltas)


def test_q_record_itself_is_a_cancel_can_hit_g1():
    # q（r3）本身是撤单：此时 G1 已存在（r2 的新增在试单之后），撤单可落到 G1。
    # 期初 5；r1 增 2（G0，试单在其后入队）；r2 增 3（G1）；
    # r3 撤 2（q 本身，G0/G1 均可）；r4、r5 各卖 4，制造两种挂法的成交分叉。
    pairs = [("add", 2), ("add", 3), ("cancel", 2),
             ("sell", 4), ("sell", 4)]
    req = make(5, 4, 1, 3, pairs)
    out = run_backtest(req)
    rs = recs(pairs)
    deltas = brute_force(rs, 5, 4, 0, 2)
    assert out["summary"]["delta_lots_lower_bound"] == min(deltas) == 1
    assert out["summary"]["delta_lots_upper_bound"] == max(deltas) == 3
    for bound in ("lower_bound", "upper_bound"):
        # r3 的撤单明细必须出现，且代际拆分总和 = 2
        alloc = [a for a in out[bound]["shared_cancel_allocation"]
                 if a["record"] == 3][0]
        assert sum(x["lots"] for x in alloc["generation_split"]) == 2
    # 下界撤 G1（保住原地试单前方的 G0，使原单少吃），上界撤 G0
    low = [x for a in out["lower_bound"]["shared_cancel_allocation"]
           if a["record"] == 3 for x in a["generation_split"]]
    up = [x for a in out["upper_bound"]["shared_cancel_allocation"]
          if a["record"] == 3 for x in a["generation_split"]]
    assert low == [{"generation": G1, "lots": 2}]
    assert up == [{"generation": G0, "lots": 2}]


def test_g1_cancel_allocation_appears_in_detail():
    req = make(8, 4, 2, 4, SAMPLE_PAIRS)
    out = run_backtest(req)
    alloc = [a for a in out["upper_bound"]["shared_cancel_allocation"]
             if a["record"] == 5][0]
    assert sum(x["lots"] for x in alloc["generation_split"]) == 3
    assert sum(c["lots"] for c in alloc["chunk_allocation"]) == 3


def test_g2_generation_after_q():
    """q 之后新增的挂单归入 G2，q 之后的撤单可分配到 G2（暴力对照）。"""
    pairs = [("cancel", 1), ("add", 2), ("sell", 1), ("add", 1),
             ("cancel", 1), ("add", 2), ("cancel", 1), ("sell", 3)]
    req = make(4, 3, 2, 4, pairs)
    out = run_backtest(req)
    # r7 的撤单可能落在 G2
    alloc_records = {
        a["record"]: a["generation_split"]
        for a in out["upper_bound"]["shared_cancel_allocation"]}
    assert 7 in alloc_records
    rs = recs(pairs)
    deltas = brute_force(rs, 4, 3, 1, 3)
    assert out["summary"]["delta_lots_lower_bound"] == min(deltas)
    assert out["summary"]["delta_lots_upper_bound"] == max(deltas)


# --------------------------------------------------------------------------- #
# 非法盘口 / 参数
# --------------------------------------------------------------------------- #

def test_add_exceeds_20_rejected():
    req = make(18, 2, 1, 2, [("add", 3), ("sell", 1)])
    with pytest.raises(BacktestError) as ei:
        validate_request(req)
    assert ei.value.record_index == 1


def test_initial_over_20_rejected():
    req = make(21, 2, 1, 2, [("sell", 1), ("sell", 1)])
    with pytest.raises(BacktestError):
        validate_request(req)


def test_cancel_makes_negative_rejected():
    req = make(3, 2, 2, 3, [("cancel", 2), ("cancel", 2), ("sell", 1)])
    with pytest.raises(BacktestError) as ei:
        validate_request(req)
    assert ei.value.record_index == 2


def test_sell_makes_negative_rejected():
    req = make(3, 2, 1, 2, [("sell", 4), ("add", 1)])
    with pytest.raises(BacktestError) as ei:
        validate_request(req)
    assert ei.value.record_index == 1


def test_bad_indices_rejected():
    base = [("sell", 1), ("sell", 1), ("add", 2)]
    with pytest.raises(BacktestError):
        validate_request(make(3, 2, 2, 2, base))
    with pytest.raises(BacktestError):
        validate_request(make(3, 2, 0, 2, base))
    with pytest.raises(BacktestError):
        validate_request(make(3, 2, 1, 4, base))


def test_trial_size_out_of_range():
    with pytest.raises(BacktestError):
        validate_request(make(3, 6, 1, 2, [("sell", 1), ("sell", 1)]))
    with pytest.raises(BacktestError):
        validate_request(make(3, 0, 1, 2, [("sell", 1), ("sell", 1)]))


def test_non_positive_qty_rejected():
    req = make(3, 2, 1, 2, [{"kind": "sell", "qty": 0},
                            {"kind": "add", "qty": 1}])
    with pytest.raises(BacktestError):
        validate_request(req)


def test_too_many_records_rejected():
    req = Req(initial_hanging=5, trial_size=2, insert_after_record=1,
              evaluate_after_record=80,
              records=[{"kind": "add", "qty": 1}] * 81)
    with pytest.raises(BacktestError):
        validate_request(req)


def test_requeue_worlds_share_identical_allocation():
    req = make(8, 4, 3, 6, [
        ("cancel", 2), ("add", 3), ("sell", 4), ("cancel", 2),
        ("add", 1), ("sell", 3), ("sell", 1),
    ])
    out = run_backtest(req)
    for bound in ("lower_bound", "upper_bound"):
        w = out[bound]
        assert (w["original_world"]["cancel_allocations"]
                == w["requeue_world"]["cancel_allocations"])
        for a in w["shared_cancel_allocation"]:
            assert (sum(c["lots"] for c in a["chunk_allocation"])
                    == a["cancel_lots"])
