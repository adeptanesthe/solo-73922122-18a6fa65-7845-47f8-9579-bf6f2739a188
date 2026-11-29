"""现金盘口回放引擎测试：按块撤单、报撤流程、冻结/解冻、历史 FIFO 与共用卖量。"""

from __future__ import annotations

import pytest

from app.replay_engine import BacktestError, run_replay

PRICE = 1000


def req(records, actions, initial_hanging=0, price=PRICE, cash=20000):
    return {
        "initial_hanging": initial_hanging,
        "price_cents_per_lot": price,
        "initial_cash_cents": cash,
        "records": records,
        "actions": actions,
    }


def submit(after, qty):
    return {"type": "submit", "after_record": after, "qty": qty}


def cancel_req(after, oid):
    return {"type": "cancel_request", "after_record": after, "order_id": oid}


def cancel_confirm(after, oid):
    return {"type": "cancel_confirm", "after_record": after, "order_id": oid}


def ts(out):
    """cash_timeline -> (step, avail, frozen, spent) 列表。"""
    return [(t["step"], t["available_cents"], t["frozen_cents"], t["spent_cents"])
            for t in out["cash_timeline"]]


def assert_ledger(out, initial_cash):
    for t in out["cash_timeline"]:
        assert (t["available_cents"] + t["frozen_cents"] + t["spent_cents"]
                == initial_cash)
        assert t["available_cents"] >= 0
        assert t["frozen_cents"] >= 0
        assert t["spent_cents"] >= 0


# --------------------------------------------------------------------------- #
# 报单与冻结
# --------------------------------------------------------------------------- #

def test_submit_freezes_full_amount_and_queues_at_tail():
    out = run_replay(req(
        [{"kind": "add", "qty": 3}],
        [submit(1, 2)],
        initial_hanging=4, cash=10000))
    assert out["summary"]["submitted_orders"] == 1
    order = out["orders"][0]
    assert order["order_id"] == 1
    assert order["qty"] == 2
    assert order["remaining_lots"] == 2
    assert order["frozen_cents"] == 2000
    # 队列：initial(4) -> r1(3) -> 试单
    assert [q["type"] for q in out["final_queue"]] == [
        "historical", "historical", "trial"]
    assert out["final_queue"][-1]["order_id"] == 1
    assert out["summary"]["final_available_cents"] == 8000
    assert out["summary"]["final_frozen_cents"] == 2000
    assert_ledger(out, 10000)


def test_submit_rejected_when_cash_not_enough_for_full_amount():
    # 3 笔各 4 手，每手 1000 = 12000 > 10000；第 3 笔必须被拒
    out = run_replay(req(
        [{"kind": "add", "qty": 1}],
        [submit(1, 4), submit(1, 4), submit(1, 4)],
        cash=10000))
    results = out["action_results"]
    assert [r["accepted"] for r in results] == [True, True, False]
    assert results[2]["order_id"] is None
    assert results[2]["reject_reason"] == "insufficient_available_cash"
    assert out["summary"]["submitted_orders"] == 2
    assert out["summary"]["rejected_orders"] == 1
    assert out["summary"]["final_frozen_cents"] == 8000
    assert out["summary"]["final_available_cents"] == 2000
    assert_ledger(out, 10000)


def test_submit_exactly_uses_available_cash():
    out = run_replay(req([{"kind": "add", "qty": 1}], [submit(1, 5)],
                         cash=5000))
    assert out["summary"]["submitted_orders"] == 1
    assert out["summary"]["final_available_cents"] == 0
    assert out["summary"]["final_frozen_cents"] == 5000


def test_max_five_orders_enforced():
    with pytest.raises(BacktestError):
        run_replay(req(
            [{"kind": "add", "qty": 1}],
            [submit(1, 1) for _ in range(6)],
            cash=100000))
    out = run_replay(req([{"kind": "add", "qty": 1}],
                         [submit(1, 1) for _ in range(5)], cash=100000))
    assert out["summary"]["submit_attempts"] == 5


# --------------------------------------------------------------------------- #
# 历史按块撤单
# --------------------------------------------------------------------------- #

def test_historical_cancel_by_block_reduces_only_that_block():
    out = run_replay(req(
        [{"kind": "add", "qty": 3},
         {"kind": "cancel", "cancels": [{"block": "r1", "lots": 1}]}],
        [], initial_hanging=5))
    cancel_rec = out["cash_timeline"][2]  # step1 initial, step2 r1 add, step3 cancel
    assert cancel_rec["record_type"] == "cancel"
    assert cancel_rec["block_allocation"] == [{"block": "r1", "lots": 1}]
    assert cancel_rec["historical_resting_lots"] == 7


def test_historical_cancel_multiple_blocks_sum():
    out = run_replay(req(
        [{"kind": "add", "qty": 4},
         {"kind": "cancel", "cancels": [
             {"block": "initial", "lots": 2},
             {"block": "r1", "lots": 3}]}],
        [], initial_hanging=6))
    snap = out["final_queue"]
    assert snap == [{"position": 0, "type": "historical",
                     "block": "initial", "lots": 4},
                    {"position": 1, "type": "historical",
                     "block": "r1", "lots": 1}]


def test_cancel_unknown_block_rejected():
    with pytest.raises(BacktestError) as ei:
        run_replay(req(
            [{"kind": "cancel", "cancels": [{"block": "r9", "lots": 1}]}],
            [], initial_hanging=5))
    assert ei.value.record_index == 1


def test_cancel_more_than_block_rejected():
    with pytest.raises(BacktestError) as ei:
        run_replay(req(
            [{"kind": "add", "qty": 2},
             {"kind": "cancel", "cancels": [{"block": "r1", "lots": 3}]}],
            [], initial_hanging=0))
    assert ei.value.record_index == 2


def test_cancel_cannot_target_initial_when_none():
    with pytest.raises(BacktestError):
        run_replay(req(
            [{"kind": "add", "qty": 2},
             {"kind": "cancel", "cancels": [{"block": "initial", "lots": 1}]}],
            [], initial_hanging=0))


# --------------------------------------------------------------------------- #
# 历史 FIFO 与试撮合共用卖量
# --------------------------------------------------------------------------- #

def test_sell_fifo_consumes_historical_whole_quantity():
    out = run_replay(req(
        [{"kind": "add", "qty": 3}, {"kind": "sell", "qty": 5}],
        [], initial_hanging=4))
    fill = out["trial_fills"][0]
    assert fill["record"] == 2
    assert fill["historical_fifo_consumed"] == [
        {"block": "initial", "lots": 4}, {"block": "r1", "lots": 1}]
    assert fill["historical_after_lots"] == 2
    assert fill["trial_fills"] == []


def test_sell_before_trial_never_fills_trial():
    # r1 的卖单发生在试单入队之前，绝不能成交试单
    out = run_replay(req(
        [{"kind": "sell", "qty": 5}], [submit(1, 3)],
        initial_hanging=10))
    f1 = out["trial_fills"][0]
    assert f1["trial_fills"] == []
    assert out["orders"][0]["filled_lots"] == 0


def test_trial_fills_only_after_historical_ahead():
    # r1 之后试单 3 手排队尾；r2 再新增 4 手历史（在试单之后）。
    # r3 卖 5：卖出前队列 = 历史 initial 4 + r1 2 + 试单 3 + r2 4
    # 历史前方共 6 手吃掉 5 手卖量，试单吃不到。
    recs = [{"kind": "add", "qty": 2}, {"kind": "add", "qty": 4},
            {"kind": "sell", "qty": 5}]
    out = run_replay(req(recs, [submit(1, 3)], initial_hanging=4))
    # 历史 FIFO 仍扣足 5
    f = out["trial_fills"][-1]
    assert f["record"] == 3
    assert sum(x["lots"] for x in f["historical_fifo_consumed"]) == 5
    assert f["trial_fills"] == []
    assert out["orders"][0]["filled_lots"] == 0


def test_trial_fills_from_excess_sell_quantity():
    # 卖出 8：前方历史 6 手，超出 2 手成交试单
    recs = [{"kind": "add", "qty": 2}, {"kind": "add", "qty": 4},
            {"kind": "sell", "qty": 8}]
    out = run_replay(req(recs, [submit(1, 3)], initial_hanging=4, cash=5000))
    f = out["trial_fills"][-1]
    assert f["trial_fills"][0]["fill_lots"] == 2
    assert out["orders"][0]["filled_lots"] == 2
    assert out["orders"][0]["remaining_lots"] == 1
    assert out["summary"]["total_spent_cents"] == 2000


def test_multiple_trials_share_sell_quantity_in_queue_order():
    # 试单1、试单2（各 3 手）都在 r1 之后入队，队列里都在历史块 r2 之前。
    # 卖 10：历史前方 initial4+r1 1 =5 手，试单1 吃 3（填满），试单2 吃 2（余 1）。
    recs = [{"kind": "add", "qty": 1}, {"kind": "add", "qty": 5},
            {"kind": "sell", "qty": 10}]
    out = run_replay(req(recs, [submit(1, 3), submit(1, 3)],
                         initial_hanging=4, cash=10000))
    f = out["trial_fills"][-1]
    assert [(x["order_id"], x["fill_lots"]) for x in f["trial_fills"]] == [
        (1, 3), (2, 2)]
    assert out["orders"][0]["status"] == "filled"
    assert out["orders"][1]["remaining_lots"] == 1
    assert out["summary"]["total_spent_cents"] == 5000


def test_multiple_trials_partial_second():
    # 卖 6：历史前方 initial4+r1 1 =5 先吃，试单1 吃 1（余 2），试单2 吃 0
    recs = [{"kind": "add", "qty": 1}, {"kind": "add", "qty": 5},
            {"kind": "sell", "qty": 6}]
    out = run_replay(req(recs, [submit(1, 3), submit(1, 3)],
                         initial_hanging=4, cash=10000))
    f = out["trial_fills"][-1]
    assert [(x["order_id"], x["fill_lots"]) for x in f["trial_fills"]] == [(1, 1)]
    assert out["orders"][0]["filled_lots"] == 1
    assert out["orders"][1]["filled_lots"] == 0


def test_sell_exceeding_historical_book_rejected():
    with pytest.raises(BacktestError) as ei:
        run_replay(req([{"kind": "sell", "qty": 9}], [], initial_hanging=8))
    assert ei.value.record_index == 1


def test_sell_of_zero_historical_with_trial_rejected():
    # 历史挂量为 0 时不能主动卖出（即使试单在队列里），保持历史账本口径
    with pytest.raises(BacktestError):
        run_replay(req([{"kind": "sell", "qty": 1}], [submit(1, 1)],
                       initial_hanging=0))


# --------------------------------------------------------------------------- #
# 撤单流程：待撤继续成交、确认只解冻余单、重复确认幂等
# --------------------------------------------------------------------------- #

def test_pending_cancel_order_continues_to_match():
    # 试单 5 手，r1 卖 2（历史先吃 2，试单不受影响），申请撤单后再卖 4：
    # 试单仍参与撮合，成交 4，余 1。
    recs = [{"kind": "add", "qty": 2}, {"kind": "sell", "qty": 2},
            {"kind": "add", "qty": 5}, {"kind": "sell", "qty": 4}]
    out = run_replay(req(
        recs,
        [submit(1, 5), cancel_req(2, 1)],
        initial_hanging=0, price=500, cash=10000))
    assert out["orders"][0]["filled_lots"] == 4
    assert out["orders"][0]["remaining_lots"] == 1
    assert out["orders"][0]["status"] == "pending_cancel"
    # 待撤期间余单款 500 仍冻结
    assert out["summary"]["final_frozen_cents"] == 500
    assert out["summary"]["final_spent_cents"] == 2000


def test_confirm_removes_remainder_and_unfreezes_only_remainder():
    recs = [{"kind": "add", "qty": 2}, {"kind": "sell", "qty": 2},
            {"kind": "add", "qty": 5}, {"kind": "sell", "qty": 4}]
    out = run_replay(req(
        recs,
        [submit(1, 5), cancel_req(2, 1), cancel_confirm(4, 1)],
        initial_hanging=0, price=500, cash=10000))
    confirm = out["action_results"][-1]
    assert confirm["removed_lots"] == 1
    assert confirm["unfrozen_cents"] == 500
    assert out["summary"]["final_frozen_cents"] == 0
    assert out["summary"]["final_available_cents"] == 8000
    assert out["summary"]["final_spent_cents"] == 2000
    assert_ledger(out, 10000)


def test_duplicate_confirm_does_not_unfreeze_twice():
    recs = [{"kind": "add", "qty": 2}]
    out = run_replay(req(
        recs,
        [submit(1, 5), cancel_req(1, 1), cancel_confirm(1, 1),
         cancel_confirm(1, 1)],
        initial_hanging=0, price=500, cash=10000))
    confirms = [r for r in out["action_results"]
                if r["type"] == "cancel_confirm"]
    assert confirms[0]["unfrozen_cents"] == 2500
    assert confirms[1]["already_confirmed"] is True
    assert confirms[1]["unfrozen_cents"] == 0
    assert out["summary"]["final_available_cents"] == 10000
    assert out["summary"]["final_frozen_cents"] == 0


def test_cancel_request_before_confirm_required():
    with pytest.raises(BacktestError) as ei:
        run_replay(req([{"kind": "add", "qty": 2}],
                       [submit(1, 1), cancel_confirm(1, 1)],
                       initial_hanging=0, cash=5000))
    assert ei.value.code == "invalid_action"


def test_confirm_after_fully_filled_is_noop():
    # 试单 2 手被卖单吃光后确认撤单：无余单、无解冻
    # r2 在试单之后新增，形成“试单身后的历史”，使 r4 的卖量能越过试单。
    recs = [{"kind": "add", "qty": 2}, {"kind": "add", "qty": 4},
            {"kind": "sell", "qty": 4}, {"kind": "sell", "qty": 4}]
    out = run_replay(req(
        recs,
        [submit(1, 2), cancel_req(1, 1), cancel_confirm(4, 1)],
        initial_hanging=4, price=1000, cash=5000))
    confirm = out["action_results"][-1]
    assert out["orders"][0]["status"] == "confirmed"
    assert out["orders"][0]["filled_lots"] == 2
    assert confirm["removed_lots"] == 0
    assert confirm["unfrozen_cents"] == 0
    assert out["summary"]["final_spent_cents"] == 2000
    assert out["summary"]["final_available_cents"] == 3000


def test_confirm_ids_advance_after_fill():
    # 试单被申请撤单后部分成交，再确认：只解冻剩余 4 手对应款项
    out = run_replay(req(
        [{"kind": "add", "qty": 1}, {"kind": "add", "qty": 8},
         {"kind": "sell", "qty": 3}],
        [submit(1, 5), cancel_req(2, 1), cancel_confirm(3, 1)],
        initial_hanging=1, price=700, cash=10000))
    # r3 卖 3：卖出前队列 initial1 + r1 1 + 试单5 + r2 8。
    # 前方历史 2 手吃掉 2，剩 1 手成交试单 -> 试单成交 1，余 4。
    assert out["orders"][0]["filled_lots"] == 1
    confirm = out["action_results"][-1]
    assert confirm["removed_lots"] == 4
    assert confirm["unfrozen_cents"] == 2800
    assert out["summary"]["final_spent_cents"] == 700
    assert out["summary"]["final_available_cents"] == 9300


def test_cash_freed_by_confirm_lets_next_order_in():
    # 现金刚好够 1 笔 5 手，确认撤单解冻后能再报 1 笔
    out = run_replay(req(
        [{"kind": "add", "qty": 4}],
        [submit(1, 5),              # 冻结 5000，可用 0
         cancel_req(1, 1),
         submit(1, 3),              # 可用 0 -> 被拒
         cancel_confirm(1, 1),      # 解冻 5000
         submit(1, 3)],             # 现在可用 5000 -> 成功
        initial_hanging=0, price=1000, cash=5000))
    assert [r["accepted"] for r in out["action_results"]
            if r["type"] == "submit"] == [True, False, True]
    assert out["summary"]["submitted_orders"] == 2
    assert out["summary"]["final_available_cents"] == 2000
    assert out["summary"]["final_frozen_cents"] == 3000


# --------------------------------------------------------------------------- #
# 动作时序
# --------------------------------------------------------------------------- #

def test_actions_run_in_submission_order_after_record():
    # 同一记录后：先报单，再申请撤单，再确认撤单 —— 按提交顺序
    out = run_replay(req(
        [{"kind": "add", "qty": 1}],
        [submit(1, 2), cancel_req(1, 1), cancel_confirm(1, 1)],
        initial_hanging=0, cash=5000))
    types = [r["type"] for r in out["action_results"]]
    assert types == ["submit", "cancel_request", "cancel_confirm"]
    assert out["summary"]["final_available_cents"] == 5000


def test_action_after_record_boundary_validation():
    with pytest.raises(BacktestError):
        run_replay(req([{"kind": "add", "qty": 1}],
                       [submit(2, 1)], initial_hanging=0, cash=5000))


def test_submit_after_record_zero_is_schema_level_but_engine_rejects():
    # 引擎层（非 Pydantic）也拒绝 after_record < 1
    with pytest.raises(BacktestError):
        run_replay(req([{"kind": "add", "qty": 1}],
                       [submit(0, 1)], initial_hanging=0, cash=5000))


def test_price_and_cash_validation():
    with pytest.raises(BacktestError):
        run_replay(req([], [], initial_hanging=0, price=0))
    with pytest.raises(BacktestError):
        run_replay(req([], [], initial_hanging=0, cash=-1))


# --------------------------------------------------------------------------- #
# 端到端样例（README 手工复算）
# --------------------------------------------------------------------------- #

SAMPLE = {
    "initial_hanging": 8,
    "price_cents_per_lot": 1000,
    "initial_cash_cents": 10000,
    "records": [
        {"kind": "add", "qty": 4},
        {"kind": "sell", "qty": 6},
        {"kind": "add", "qty": 2},
        {"kind": "cancel", "cancels": [{"block": "initial", "lots": 2}]},
        {"kind": "sell", "qty": 3},
        {"kind": "sell", "qty": 2},
    ],
    "actions": [
        submit(1, 4), submit(1, 5), submit(1, 2),
        cancel_req(3, 1), cancel_confirm(4, 1), cancel_confirm(4, 1),
        submit(4, 3), cancel_req(5, 2), cancel_confirm(6, 2),
    ],
}


def test_sample_replay_manual_trace():
    out = run_replay(SAMPLE)
    s = out["summary"]
    assert s["submitted_orders"] == 3
    assert s["rejected_orders"] == 1
    assert s["total_trial_filled_lots"] == 1
    assert s["total_spent_cents"] == 1000
    assert s["final_available_cents"] == 6000
    assert s["final_frozen_cents"] == 3000
    assert s["final_spent_cents"] == 1000
    assert_ledger(out, 10000)

    orders = {o["order_id"]: o for o in out["orders"]}
    assert orders[1]["status"] == "confirmed"
    assert orders[2]["filled_lots"] == 1
    assert orders[2]["status"] == "confirmed"
    assert orders[3]["remaining_lots"] == 3

    # r6 卖 2：卖出前历史 3（r1 剩 1 + r3 2）；历史 FIFO 扣 2；试单吃 0…
    # 实际：卖出前队列 initial(8)已撤2=6, r1(4)被 r2 卖 6 扣光, r3(2)…
    f6 = [f for f in out["trial_fills"] if f["record"] == 6][0]
    assert f6["trial_fills"][0] == {
        "order_id": 2, "fill_lots": 1, "order_remaining_lots": 4,
        "order_status": "pending_cancel", "charged_cents": 1000}


def test_sample_replay_terminal_queue():
    out = run_replay(SAMPLE)
    # 期末队列只剩试单 3（3 手）及其背后的历史剩余
    trials = [q for q in out["final_queue"] if q["type"] == "trial"]
    assert len(trials) == 1
    assert trials[0]["order_id"] == 3
    assert trials[0]["remaining_lots"] == 3


def test_response_shape():
    out = run_replay(SAMPLE)
    for key in ("summary", "orders", "action_results", "trial_fills",
                "cash_timeline", "final_queue", "input_echo"):
        assert key in out
    for t in out["cash_timeline"]:
        assert {"step", "kind", "record", "available_cents",
                "frozen_cents", "spent_cents"} <= set(t)
    for f in out["trial_fills"]:
        assert {"record", "sell_lots", "queue_before_sell",
                "historical_fifo_consumed", "trial_fills"} <= set(f)


# --------------------------------------------------------------------------- #
# 独立参考实现 + 随机对照
# --------------------------------------------------------------------------- #

def _reference(req_dict):
    """从规则出发的独立小实现（不调用引擎内部函数），用于随机对照。"""
    price = req_dict["price_cents_per_lot"]
    cash = req_dict["initial_cash_cents"]
    avail, frozen, spent = cash, 0, 0
    q = []
    if req_dict["initial_hanging"] > 0:
        q.append(["hist", "initial", req_dict["initial_hanging"]])
    orders = {}
    timeline = []
    fills = []
    nid = 1
    n = len(req_dict["records"])
    by_rec = {}
    for a in req_dict["actions"]:
        by_rec.setdefault(a["after_record"], []).append(a)

    def snap():
        timeline.append((avail, frozen, spent))

    def do(a):
        nonlocal avail, frozen, spent, nid
        if a["type"] == "submit":
            cost = a["qty"] * price
            if avail >= cost:
                oid = nid
                nid += 1
                avail -= cost
                frozen += cost
                orders[oid] = {"qty": a["qty"], "rem": a["qty"],
                               "filled": 0, "status": "open"}
                q.append(["trial", oid])
            # else rejected
        elif a["type"] == "cancel_request":
            o = orders[a["order_id"]]
            if o["status"] == "open":
                o["status"] = "pending_cancel"
        else:  # confirm
            o = orders[a["order_id"]]
            if o["status"] == "pending_cancel":
                rem = o["rem"]
                unfreeze = rem * price
                for i, item in enumerate(q):
                    if item[0] == "trial" and item[1] == a["order_id"]:
                        q.pop(i)
                        break
                frozen -= unfreeze
                avail += unfreeze
                o["rem"] = 0
                o["status"] = "confirmed"
            elif o["status"] == "filled":
                o["status"] = "confirmed"
            # confirmed -> no-op
        snap()

    snap()
    for k, rec in enumerate(req_dict["records"], start=1):
        if rec["kind"] == "add":
            q.append(["hist", f"r{k}", rec["qty"]])
        elif rec["kind"] == "cancel":
            for c in rec["cancels"]:
                for item in q:
                    if item[0] == "hist" and item[1] == c["block"]:
                        item[2] -= c["lots"]
                        break
            q = [it for it in q if not (it[0] == "hist" and it[2] == 0)]
        else:
            s = rec["qty"]
            assert s <= sum(it[2] for it in q if it[0] == "hist")
            pool = s
            this = []
            for item in q:
                if pool == 0:
                    break
                if item[0] == "hist":
                    pool -= min(item[2], pool)
                else:
                    o = orders[item[1]]
                    f = min(o["rem"], pool)
                    if f:
                        o["rem"] -= f
                        o["filled"] += f
                        frozen -= f * price
                        spent += f * price
                        pool -= f
                        if o["rem"] == 0:
                            o["status"] = "filled"
                        this.append((item[1], f))
            need = s
            for item in q:
                if need == 0:
                    break
                if item[0] == "hist":
                    take = min(item[2], need)
                    item[2] -= take
                    need -= take
            q = [it for it in q if not (it[0] == "hist" and it[2] == 0)]
            fills.append(((k, tuple(this))))
        snap()
        for a in by_rec.get(k, []):
            do(a)
    return {
        "timeline": timeline,
        "fills": fills,
        "avail": avail,
        "frozen": frozen,
        "spent": spent,
        "orders": orders,
    }


import random


def _random_case(rng):
    n = rng.randint(2, 8)
    initial = rng.randint(0, 8)
    total = initial
    records = []
    for k in range(n):
        choices = ["add", "sell", "cancel"]
        kind = rng.choice(choices)
        if kind == "add" and total >= 20:
            kind = "sell" if total > 0 else "cancel"
        if kind == "add":
            cap = 20 - total
            qty = rng.randint(1, max(1, min(cap, 5)))
            total += qty
            records.append({"kind": "add", "qty": qty})
        elif kind == "sell":
            if total == 0:
                records.append({"kind": "add", "qty": 1})
                total += 1
                continue
            qty = rng.randint(1, total)
            total -= qty
            records.append({"kind": "sell", "qty": qty})
        else:
            if total == 0:
                records.append({"kind": "add", "qty": 1})
                total += 1
                continue
            # 撤单：随机挑现存块
            blocks = []
            if initial > 0:
                pass  # 只在本轮无法准确追踪余量，简化：撤到 r{k}
            # 记录里只有 add 产生块；这里用已出现的 add 块与 initial
            avail_blocks = []
            if initial > 0:
                avail_blocks.append("initial")
            for j, r in enumerate(records, start=1):
                if r["kind"] == "add":
                    avail_blocks.append(f"r{j}")
            if not avail_blocks:
                records.append({"kind": "sell", "qty": 1})
                total -= 1
                continue
            # 用一个块撤 1 手；若该块已不存在引擎会 400，参考实现也 400，跳过
            blk = rng.choice(avail_blocks)
            records.append({"kind": "cancel",
                            "cancels": [{"block": blk, "lots": 1}]})
            total -= 1

    # 动作：随机 submit/request/confirm，after_record 随机
    actions = []
    created = 0
    for _ in range(rng.randint(0, 6)):
        after = rng.randint(1, n)
        t = rng.choice(["submit", "submit", "request", "confirm"])
        if t == "submit" and created < 5:
            qty = rng.randint(1, 5)
            actions.append({"type": "submit", "after_record": after, "qty": qty})
            created += 1
        elif t == "request" and created >= 1:
            actions.append({"type": "cancel_request", "after_record": after,
                            "order_id": rng.randint(1, created)})
        elif t == "confirm" and created >= 1:
            actions.append({"type": "cancel_confirm", "after_record": after,
                            "order_id": rng.randint(1, created)})
    return {
        "initial_hanging": initial,
        "price_cents_per_lot": rng.choice([100, 500, 700, 1000, 3333]),
        "initial_cash_cents": rng.choice([0, 1000, 5000, 10000, 30000]),
        "records": records,
        "actions": actions,
    }


def test_random_cases_match_independent_reference():
    rng = random.Random(20261129)
    checked = 0
    for _ in range(400):
        case = _random_case(rng)
        try:
            out = run_replay(case)
        except BacktestError:
            continue
        # 参考实现遇到 reference 不支持的非法动作（如 confirm 已确认）会抛
        try:
            ref = _reference(case)
        except (BacktestError, AssertionError, KeyError):
            continue
        checked += 1
        timeline = [(t["available_cents"], t["frozen_cents"], t["spent_cents"])
                    for t in out["cash_timeline"]]
        if len(timeline) != len(ref["timeline"]):
            # 引擎 step 数应与参考一致（initial + 每条记录 + 每动作）
            assert False, (case, timeline, ref["timeline"])
        assert timeline == ref["timeline"], case
        got_fills = []
        for f in out["trial_fills"]:
            fills = [(x["order_id"], x["fill_lots"]) for x in f["trial_fills"]]
            got_fills.append((f["record"], tuple(fills)))
        assert got_fills == ref["fills"], case
        assert out["summary"]["final_available_cents"] == ref["avail"]
        assert out["summary"]["final_frozen_cents"] == ref["frozen"]
        assert out["summary"]["final_spent_cents"] == ref["spent"]
    assert checked > 100, f"only {checked} cases compared"


def test_filled_order_leaves_queue():
    out = run_replay(req(
        [{"kind": "add", "qty": 2}, {"kind": "add", "qty": 5},
         {"kind": "sell", "qty": 6}],
        [submit(1, 2)], initial_hanging=2, price=100, cash=10000))
    assert out["orders"][0]["status"] == "filled"
    assert all(not (q["type"] == "trial" and q["status"] == "filled")
               for q in out["final_queue"])
    # 卖出前快照里试单仍在，卖出后因成交填满而移出
    f = out["trial_fills"][-1]
    assert any(q["type"] == "trial" for q in f["queue_before_sell"])
    assert all(not (q["type"] == "trial" and q["status"] == "filled")
               for q in out["final_queue"])


def test_ledger_holds_when_pending_order_fills_then_confirms():
    # 待撤单继续成交 -> 成交扣冻结 -> 确认解冻余量，全程账本守恒
    out = run_replay(req(
        [{"kind": "add", "qty": 1}, {"kind": "add", "qty": 8},
         {"kind": "sell", "qty": 3}, {"kind": "sell", "qty": 2}],
        [submit(1, 5), cancel_req(2, 1), cancel_confirm(4, 1)],
        initial_hanging=1, price=700, cash=10000))
    assert_ledger(out, 10000)
    assert out["orders"][0]["status"] == "confirmed"
