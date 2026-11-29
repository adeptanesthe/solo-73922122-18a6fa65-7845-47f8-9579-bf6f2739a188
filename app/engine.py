"""离线回测引擎：同价撤单重挂 vs 原地等待的成交手数上下界。

建模约定（与需求逐条对应）
--------------------------
* 历史挂单按 FIFO 队列管理：新增排到队尾，主动卖出从队首扣足整笔卖量，
  撤单可从任意排位扣量。
* 试买单（1..5 手）在第 p 条记录后排到队尾；第 q 条记录撮合完之后比较两种挂法：
  - original：试单留在原地；
  - requeue ：把试单余单撤下，重新排到当前队尾，q 之前已成交手数照计。
* 主动卖出 s 手时，试单前方的历史挂量为 ahead，试单成交
  ``min(余量, max(0, s - ahead))``；历史账本仍按 FIFO 扣足整笔 s（不超过历史总量）。
* 历史撤单的分配是唯一自由变量，两种挂法共用同一份撤单分配。引擎把历史挂单按
  新增时间划分为三代（G0/G1/G2），撤单分配等价于在各代之间整数拆分撤销量，
  用带备忘录的 DFS 求 D = 原单成交 - 重挂成交 的精确最小值/最大值，并重构出
  达到边界的撤单分配，再用逐块（chunk）队列重放校验，输出可复算明细。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional

MAX_RECORDS = 80
MAX_HISTORICAL = 20
MAX_TRIAL = 5

ADD = "add"
CANCEL = "cancel"
SELL = "sell"

# 三代历史挂单：
# G0：试单插入之前就在队列里的挂单（含期初挂量，以及序号 <= p 的新增）
# G1：试单之后、重挂时刻（含）之前新增的挂单（序号 p+1..q），
#     位于原地试单之后、重挂试单之前
# G2：重挂时刻之后新增的挂单（序号 > q），两种挂法下都在试单之后
G0, G1, G2 = 0, 1, 2


class BacktestError(ValueError):
    """请求级错误：盘口不合法（挂量超限 / 扣成负数 / 参数非法）。"""

    def __init__(self, message: str, record_index: Optional[int] = None,
                 code: str = "invalid_book") -> None:
        super().__init__(message)
        self.message = message
        self.record_index = record_index
        self.code = code


@dataclass(frozen=True)
class Record:
    kind: str
    qty: int


def _coerce_records(raw: list[Any]) -> list[Record]:
    records: list[Record] = []
    for i, item in enumerate(raw, start=1):
        kind = item["kind"] if isinstance(item, dict) else item.kind
        qty = item["qty"] if isinstance(item, dict) else item.qty
        if kind not in (ADD, CANCEL, SELL):
            raise BacktestError(f"未知记录类型: {kind!r}", i, "invalid_record")
        if not isinstance(qty, int) or isinstance(qty, bool) or qty <= 0:
            raise BacktestError("记录手数必须是正整数", i, "invalid_record")
        records.append(Record(kind, qty))
    return records


def validate_request(req: Any) -> tuple[list[Record], int, int, int, int]:
    """参数与盘口合法性预校验，返回 (records, initial, trial_size, p0, q0)。

    p0/q0 为 0 基下标。任何使历史挂量超过 20 手或被扣成负数的记录都会拒绝请求。
    """
    initial = req.initial_hanging
    if not isinstance(initial, int) or not 0 <= initial <= MAX_HISTORICAL:
        raise BacktestError(
            f"期初挂量必须是 0..{MAX_HISTORICAL} 的整数", code="invalid_parameter")
    trial = req.trial_size
    if not isinstance(trial, int) or not 1 <= trial <= MAX_TRIAL:
        raise BacktestError(
            f"试买单手数必须是 1..{MAX_TRIAL} 的整数", code="invalid_parameter")

    records = _coerce_records(req.records)
    n = len(records)
    if n > MAX_RECORDS:
        raise BacktestError(f"合成记录最多 {MAX_RECORDS} 条", code="invalid_parameter")

    p, q = req.insert_after_record, req.evaluate_after_record
    if not (isinstance(p, int) and isinstance(q, int)) or not (1 <= p < q <= n):
        raise BacktestError(
            "需要满足 1 <= insert_after_record < evaluate_after_record <= 记录条数",
            code="invalid_parameter")

    total = initial
    for i, rec in enumerate(records, start=1):
        if rec.kind == ADD:
            if total + rec.qty > MAX_HISTORICAL:
                raise BacktestError(
                    f"第 {i} 条新增 {rec.qty} 手后历史挂量 {total + rec.qty} "
                    f"手超过 {MAX_HISTORICAL} 手上限", i)
            total += rec.qty
        elif rec.kind == CANCEL:
            if rec.qty > total:
                raise BacktestError(
                    f"第 {i} 条撤单 {rec.qty} 手超过当前历史挂量 {total} 手，"
                    "账本将被扣成负数", i)
            total -= rec.qty
        else:  # sell
            if rec.qty > total:
                raise BacktestError(
                    f"第 {i} 条主动卖出 {rec.qty} 手超过当前历史挂量 {total} 手，"
                    "账本将被扣成负数", i)
            total -= rec.qty
    return records, initial, trial, p - 1, q - 1


# --------------------------------------------------------------------------- #
# 代际层面的马尔可夫求解（撤单分配 = 撤销量在 G0/G1/G2 之间的整数拆分）
# 状态 (g0, g1, g2, fa, fb)：各代剩余历史挂量、两种挂法下试单的累计成交量
# 注意必须带累计成交量：仅记余量会把“成交历史不同但余量相同”的路径错误合并，
# 因为目标 D = 原单累计成交 - 重挂累计成交。
# --------------------------------------------------------------------------- #

def _compositions(c: int, parts: list[tuple[int, int]]):
    """枚举把 c 拆到各代的非负整数方案，parts 为 (代编号, 该代上限)。"""
    if not parts:
        if c == 0:
            yield ()
        return
    idx, cap = parts[0]
    if len(parts) == 1:
        if c <= cap:
            yield ((idx, c),)
        return
    for take in range(min(cap, c) + 1):
        for rest in _compositions(c - take, parts[1:]):
            yield ((idx, take),) + rest


def solve_bounds(records: list[Record], initial: int, trial: int,
                 p0: int, q0: int) -> dict[str, Any]:
    n = len(records)
    # memo[k][state] = (min_value, min_choice, max_value, max_choice)
    memo: list[dict[tuple, tuple]] = [dict() for _ in range(n + 1)]

    def eligible_gens(k: int) -> tuple[int, ...]:
        # G2 是第 q 条记录之后才新增的挂单：k>q0 时 G2 才可能存在
        return (G0, G1, G2) if k > q0 else (G0, G1)

    def dfs(k: int, state: tuple[int, int, int, int, int]) -> tuple[int, int]:
        """返回从状态 state（即将处理第 k 条，0 基）出发能取得的 (最小D, 最大D)。"""
        if k == n:
            _g0, _g1, _g2, fa, fb = state
            value = fa - fb  # D = 原单累计成交 - 重挂累计成交
            memo[k][state] = (value, None, value, None)
            return value, value
        cached = memo[k].get(state)
        if cached is not None:
            return cached[0], cached[2]

        g0, g1, g2, fa, fb = state
        rec = records[k]
        best_min: Optional[int] = None
        best_max: Optional[int] = None
        min_choice = max_choice = None

        def consider(choice, nxt):
            nonlocal best_min, best_max, min_choice, max_choice
            lo, hi = dfs(k + 1, nxt)
            if best_min is None or lo < best_min:
                best_min, min_choice = lo, choice
            if best_max is None or hi > best_max:
                best_max, max_choice = hi, choice

        if rec.kind == ADD:
            if k <= p0:
                nxt = (g0 + rec.qty, g1, g2, fa, fb)
            elif k <= q0:
                nxt = (g0, g1 + rec.qty, g2, fa, fb)
            else:
                nxt = (g0, g1, g2 + rec.qty, fa, fb)
            consider(None, nxt)
        elif rec.kind == CANCEL:
            c = rec.qty
            gens = eligible_gens(k)
            caps = [(g, (g0, g1, g2)[g]) for g in gens]
            for split in _compositions(c, caps):
                ng = [g0, g1, g2]
                for g, take in split:
                    ng[g] -= take
                consider(tuple(split), (ng[0], ng[1], ng[2], fa, fb))

        else:  # SELL：历史账本 FIFO 扣足整笔（预校验保证不超历史总量）
            s = rec.qty
            ng = [g0, g1, g2]
            need = s
            for g in (G0, G1, G2):
                take = min(ng[g], need)
                ng[g] -= take
                need -= take
            nfa, nfb = fa, fb
            if k > p0:
                rem_a, rem_b = trial - fa, trial - fb
                if k <= q0:
                    # 共同阶段（试单已入队，且重挂尚未发生；含第 q 条本身）：
                    # 两挂法试单位置相同，前方只有 G0
                    fill = min(rem_a, max(0, s - g0))
                    nfa, nfb = fa + fill, fb + fill
                else:
                    # 分叉阶段：原地试单前方 G0；重挂试单前方 G0+G1
                    add_a = min(rem_a, max(0, s - g0))
                    add_b = min(rem_b, max(0, s - (g0 + g1)))
                    nfa, nfb = fa + add_a, fb + add_b
            consider(None, (ng[0], ng[1], ng[2], nfa, nfb))

        memo[k][state] = (best_min, min_choice, best_max, max_choice)
        return best_min, best_max

    initial_state = (initial, 0, 0, 0, 0)
    d_min, d_max = dfs(0, initial_state)

    def walk(want_min: bool) -> dict[int, tuple[tuple[int, int], ...]]:
        """沿备忘录重构达到边界的撤单分配：{记录0基下标: ((代, 手数), ...)}。"""
        choices: dict[int, tuple[tuple[int, int], ...]] = {}
        state = initial_state
        for k in range(n):
            entry = memo[k][state]
            choice = entry[1] if want_min else entry[3]
            rec = records[k]
            if rec.kind == CANCEL:
                if choice is None:  # 理论上不会发生：撤单一定是分支节点
                    raise RuntimeError("内部错误：撤单节点缺少分配方案")
                choices[k] = choice
            state = _apply_choice(records[k], k, state, choice,
                                  p0, q0, trial)
        return choices

    min_choices = walk(True)
    max_choices = walk(False)
    return {
        "d_min": d_min,
        "d_max": d_max,
        "min_choices": min_choices,
        "max_choices": max_choices,
    }


def _apply_choice(rec: Record, k: int,
                  state: tuple[int, int, int, int, int],
                  choice: Optional[tuple[tuple[int, int], ...]],
                  p0: int, q0: int, trial: int
                  ) -> tuple[int, int, int, int, int]:
    g0, g1, g2, fa, fb = state
    if rec.kind == ADD:
        if k <= p0:
            return (g0 + rec.qty, g1, g2, fa, fb)
        if k <= q0:
            return (g0, g1 + rec.qty, g2, fa, fb)
        return (g0, g1, g2 + rec.qty, fa, fb)
    if rec.kind == CANCEL:
        ng = [g0, g1, g2]
        for g, take in choice:
            ng[g] -= take
        return (ng[0], ng[1], ng[2], fa, fb)
    # sell
    s = rec.qty
    ng = [g0, g1, g2]
    need = s
    for g in (G0, G1, G2):
        take = min(ng[g], need)
        ng[g] -= take
        need -= take
    if k <= p0:
        return (ng[0], ng[1], ng[2], fa, fb)
    if k <= q0:
        fill = min(trial - fa, max(0, s - g0))
        return (ng[0], ng[1], ng[2], fa + fill, fb + fill)
    add_a = min(trial - fa, max(0, s - g0))
    add_b = min(trial - fb, max(0, s - (g0 + g1)))
    return (ng[0], ng[1], ng[2], fa + add_a, fb + add_b)


# --------------------------------------------------------------------------- #
# 逐块队列重放：把代际分配落到具体 chunk，产出可复算的撤单分配与成交明细，
# 并独立校验边界值与账本不变量
# --------------------------------------------------------------------------- #

@dataclass
class Chunk:
    cid: str
    gen: int
    qty: int


@dataclass
class Marker:
    rem: int


def _generation_of_add(k: int, p0: int, q0: int) -> int:
    if k <= p0:
        return G0
    if k <= q0:
        return G1
    return G2


def replay(records: list[Record], initial: int, trial: int,
           p0: int, q0: int, world: str,
           choices: dict[int, tuple[tuple[int, int], ...]]) -> dict[str, Any]:
    """world = 'original' | 'requeue'，按给定撤单分配逐块重放整条队列。"""
    queue: list[Any] = [Chunk("initial", G0, initial)] if initial > 0 else []
    marker: Optional[Marker] = None
    inserted = False

    cancel_log: list[dict[str, Any]] = []
    fill_log: list[dict[str, Any]] = []
    event_log: list[dict[str, Any]] = []
    book_timeline: list[dict[str, Any]] = []

    def historical_total() -> int:
        return sum(c.qty for c in queue if isinstance(c, Chunk))

    def marker_index() -> Optional[int]:
        for idx, item in enumerate(queue):
            if isinstance(item, Marker):
                return idx
        return None

    for k, rec in enumerate(records):
        # 试单在第 p 条记录“之后”入队
        if not inserted and k == p0 + 1:
            marker = Marker(trial)
            queue.append(marker)
            inserted = True
            event_log.append({"record": p0 + 1, "type": "trial_inserted",
                              "lots": trial})

        if rec.kind == ADD:
            gen = _generation_of_add(k, p0, q0)
            cid = f"r{k + 1}"
            queue.append(Chunk(cid, gen, rec.qty))

        elif rec.kind == CANCEL:
            need_by_gen = {G0: 0, G1: 0, G2: 0}
            if k in choices:
                for g, take in choices[k]:
                    need_by_gen[g] += take
            else:
                # 求解器未覆盖的撤单（仅理论兜底）：按当时已存在的代 FIFO 落账
                remaining_cancel = rec.qty
                for g in ((G0, G1) if k <= q0 else (G0, G1, G2)):
                    cap = sum(c.qty for c in queue
                              if isinstance(c, Chunk) and c.gen == g)
                    take = min(cap, remaining_cancel)
                    need_by_gen[g] += take
                    remaining_cancel -= take
                if remaining_cancel:
                    raise RuntimeError("内部错误：撤单无法在已存在代内落账")
            alloc: list[dict[str, Any]] = []
            # 同一代内按队列顺序（FIFO）扣减，保证与代际求解的 FIFO 卖出完全一致
            for g in (G0, G1, G2):
                need = need_by_gen[g]
                for target in queue:
                    if need == 0:
                        break
                    if (isinstance(target, Chunk)
                            and target.gen == g and target.qty > 0):
                        take = min(target.qty, need)
                        target.qty -= take
                        need -= take
                        alloc.append({"chunk": target.cid,
                                      "generation": g, "lots": take})
                if need != 0:
                    raise RuntimeError("内部错误：撤单分配无法落到具体挂单")
            queue = [c for c in queue
                     if not (isinstance(c, Chunk) and c.qty == 0)]
            cancel_log.append({
                "record": k + 1,
                "cancel_lots": rec.qty,
                "generation_split": [
                    {"generation": g, "lots": need_by_gen[g]}
                    for g in (G0, G1, G2) if need_by_gen[g] > 0],
                "chunk_allocation": alloc,
            })

        else:  # SELL
            s = rec.qty
            mi = marker_index()
            ahead = (sum(c.qty for idx, c in enumerate(queue)
                         if isinstance(c, Chunk) and (mi is None or idx < mi))
                     if inserted else 0)
            # 历史账本从队首扣足整笔卖量（跳过试单标记）
            need = s
            consumed: list[dict[str, Any]] = []
            for item in queue:
                if need == 0:
                    break
                if isinstance(item, Chunk) and item.qty > 0:
                    take = min(item.qty, need)
                    item.qty -= take
                    need -= take
                    consumed.append({"chunk": item.cid, "lots": take})
            queue = [c for c in queue
                     if not (isinstance(c, Chunk) and c.qty == 0)]
            # 超出试单前方挂量的部分成交试单，最多填满余量
            fill = 0
            if inserted and marker is not None:
                fill = min(marker.rem, max(0, s - ahead))
                marker.rem -= fill
            fill_log.append({
                "record": k + 1,
                "sell_lots": s,
                "ahead_lots": ahead,
                "historical_consumed": consumed,
                "trial_fill_lots": fill,
                "trial_remaining": marker.rem if marker is not None else 0,
                "trial_cumulative_filled":
                    trial - (marker.rem if marker is not None else 0),
            })

        total = historical_total()
        if total < 0 or total > MAX_HISTORICAL:
            raise RuntimeError(f"内部错误：重放后历史挂量非法 ({total})")
        book_timeline.append({"record": k + 1, "historical_resting": total,
                              "trial_resting":
                                  marker.rem if marker is not None else 0})

        # 重挂世界：第 q 条记录撮合结束后撤下余单、重排队尾
        if world == "requeue" and k == q0 and marker is not None:
            mi = marker_index()
            if mi is not None:
                queue.pop(mi)
            event_log.append({"record": q0 + 1, "type": "requeue",
                              "remaining_requeued": marker.rem})
            if marker.rem > 0:
                queue.append(marker)

    filled = trial - (marker.rem if marker is not None else 0)
    return {
        "world": world,
        "trial_filled_lots": filled,
        "trial_remaining_lots": marker.rem if marker is not None else 0,
        "events": event_log,
        "cancel_allocations": cancel_log,
        "fill_details": fill_log,
        "book_timeline": book_timeline,
    }


def run_backtest(req: Any) -> dict[str, Any]:
    records, initial, trial, p0, q0 = validate_request(req)
    solution = solve_bounds(records, initial, trial, p0, q0)

    witnesses = {}
    for bound, key in (("lower", "min_choices"), ("upper", "max_choices")):
        choices = solution[key]
        original = replay(records, initial, trial, p0, q0,
                          "original", choices)
        requeue = replay(records, initial, trial, p0, q0,
                         "requeue", choices)
        d = (original["trial_filled_lots"]
             - requeue["trial_filled_lots"])
        target = solution["d_min"] if bound == "lower" else solution["d_max"]
        if d != target:
            raise RuntimeError(
                f"内部错误：{bound} 重放差值 {d} 与求解值 {target} 不一致")
        witnesses[bound] = {
            "delta_lots": d,
            # 两个世界共用同一撤单分配，重放结果一致，直接采用原单世界的日志
            "shared_cancel_allocation": original["cancel_allocations"],
            "original_world": _strip(original),
            "requeue_world": _strip(requeue),
        }

    return {
        "summary": {
            "initial_hanging_lots": initial,
            "trial_size_lots": trial,
            "insert_after_record": p0 + 1,
            "evaluate_after_record": q0 + 1,
            "records": len(records),
            "delta_lots_lower_bound": solution["d_min"],
            "delta_lots_upper_bound": solution["d_max"],
            "definition": "delta = 原地等待成交手数 - 撤单重挂成交手数",
        },
        "generation_legend": {
            "G0": "试单插入前已在队列的历史挂单（含期初挂量）",
            "G1": f"第 {p0 + 2}..{q0 + 1} 条记录新增的挂单",
            "G2": f"第 {q0 + 2} 条及以后新增的挂单",
        },
        "lower_bound": witnesses["lower"],
        "upper_bound": witnesses["upper"],
    }


def _strip(world_result: dict[str, Any]) -> dict[str, Any]:
    return {
        "trial_filled_lots": world_result["trial_filled_lots"],
        "trial_remaining_lots": world_result["trial_remaining_lots"],
        "events": world_result["events"],
        "cancel_allocations": world_result["cancel_allocations"],
        "fill_details": world_result["fill_details"],
        "book_timeline": world_result["book_timeline"],
    }
