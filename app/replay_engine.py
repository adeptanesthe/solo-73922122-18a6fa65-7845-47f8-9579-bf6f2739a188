"""现金盘口回放引擎（``POST /replay``）。

在既有的“单价盘口 + 历史记录 + 20 手上限”模型（见 :mod:`app.engine`）之上，
加入**现金账本**与**试买单报撤流程**，用于复盘“撤单确认前后真实会成交多少、
下一笔试买单什么时候还能报”。

建模约定（与需求逐条对应）
--------------------------
* 单一代买价 ``price_cents_per_lot``（每手买价，整数分），期初现金
  ``initial_cash_cents``（整数分）。所有金额均以整数分计算，不做浮点运算。
* 历史盘口沿用 :mod:`app.engine`：``add`` 排队尾且历史挂量不超过 20 手；
  ``sell`` 从历史队首 FIFO **扣足整笔卖量**，超过当前历史挂量则退回请求。
* 每笔历史撤单必须**按挂单块**指定撤几手（``cancels``）。挂单块编号：
  期初挂量为 ``initial``，第 k 条 ``add`` 产生 ``r{k}``。
* 历史记录处理“结束之后”才能执行动作（``actions[].after_record``）：
  ``submit``（报单）、``cancel_request``（申请撤单）、``cancel_confirm``
  （确认撤单）。同一条记录后的动作严格按请求中的提交顺序处理。
* 最多报 5 笔，每笔 1..5 手。**可用现金 >= 手数 × 每手买价**（够付全款）才
  冻结该笔全款并把试单排到队尾；否则拒绝，不冻结、不入队。
* 待撤试单（已申请撤单、尚未确认）继续留在队列里参与撮合，其**余单款**仍冻结。
* 每笔主动卖出按**卖出前的队列顺序**试撮合：历史单与试单共用这笔卖量
  （前面的挂单先吃掉卖量，试单只能吃到超出前序挂量的部分）。与此同时，
  历史盘**另按 FIFO 扣足整笔卖量**（与试单撮合相互独立）。
* 试单成交从**冻结额**扣款（成交手数 × 每手买价转入已花现金）；
  ``cancel_confirm`` 只移除余单并解冻 ``剩余手数 × 每手买价``；
  重复确认不会再次解冻。
* 返回报撤结果、逐笔成交（含卖出前队列快照、历史 FIFO 扣减、试单成交）
  以及各步的可用 / 冻结 / 已花现金。账本恒等式恒成立：
  ``可用 + 冻结 + 已花 == 期初现金``。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional

from .engine import (ADD, CANCEL, SELL, MAX_HISTORICAL, MAX_RECORDS,
                     MAX_TRIAL, BacktestError)

# 一笔回放最多报 5 笔试单
MAX_ORDERS = 5
MAX_ACTIONS = 200

INITIAL_BLOCK = "initial"

SUBMIT = "submit"
CANCEL_REQUEST = "cancel_request"
CANCEL_CONFIRM = "cancel_confirm"

ORDER_OPEN = "open"
ORDER_PENDING = "pending_cancel"
ORDER_FILLED = "filled"
ORDER_CONFIRMED = "confirmed"


# --------------------------------------------------------------------------- #
# 规范化：既接受 Pydantic 模型，也接受普通 dict / 对象
# --------------------------------------------------------------------------- #

def _get(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _as_int(value: Any, label: str, record_index: Optional[int] = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise BacktestError(f"{label}必须是整数", record_index, "invalid_parameter")
    return value


@dataclass(frozen=True)
class CancelAlloc:
    block: str
    lots: int


@dataclass(frozen=True)
class Record:
    kind: str
    qty: int = 0
    cancels: tuple[CancelAlloc, ...] = ()


@dataclass(frozen=True)
class Action:
    type: str
    after_record: int
    index: int
    qty: int = 0
    order_id: Optional[int] = None


def _coerce_records(raw: list[Any]) -> list[Record]:
    records: list[Record] = []
    for i, item in enumerate(raw, start=1):
        kind = _get(item, "kind")
        if kind in (ADD, SELL):
            qty = _as_int(_get(item, "qty"), f"第 {i} 条记录手数", i)
            if qty <= 0:
                raise BacktestError("记录手数必须是正整数", i, "invalid_record")
            if kind == ADD and qty > MAX_HISTORICAL:
                raise BacktestError(
                    f"新增手数不能超过 {MAX_HISTORICAL} 手", i, "invalid_record")
            records.append(Record(kind, qty))
        elif kind == CANCEL:
            raw_cancels = _get(item, "cancels")
            if raw_cancels is None:
                by_block = _get(item, "cancel_by_block")
                if isinstance(by_block, dict):
                    raw_cancels = [{"block": b, "lots": v}
                                   for b, v in by_block.items()]
                elif by_block is not None:
                    raw_cancels = by_block
            if not raw_cancels:
                raise BacktestError(
                    "撤单记录必须按挂单块用 cancels 指定各撤几手",
                    i, "invalid_record")
            allocs: list[CancelAlloc] = []
            for a in raw_cancels:
                block = _get(a, "block")
                lots = _as_int(_get(a, "lots"), f"第 {i} 条撤单手数", i)
                if not isinstance(block, str) or not block:
                    raise BacktestError(
                        "撤单必须给出挂单块编号", i, "invalid_record")
                if lots <= 0:
                    raise BacktestError(
                        "撤单手数必须是正整数", i, "invalid_record")
                allocs.append(CancelAlloc(block, lots))
            records.append(Record(CANCEL, sum(a.lots for a in allocs),
                                  tuple(allocs)))
        else:
            raise BacktestError(f"未知记录类型: {kind!r}", i, "invalid_record")
    if len(records) > MAX_RECORDS:
        raise BacktestError(f"合成记录最多 {MAX_RECORDS} 条", code="invalid_parameter")
    return records


def _coerce_actions(raw: list[Any]) -> list[Action]:
    actions: list[Action] = []
    for i, item in enumerate(raw, start=1):
        kind = _get(item, "type")
        after = _as_int(_get(item, "after_record"), f"第 {i} 个动作的记录序号")
        if after < 1:
            raise BacktestError("动作的 after_record 必须 >= 1", code="invalid_parameter")
        if kind == SUBMIT:
            qty = _as_int(_get(item, "qty"), f"第 {i} 个报单手数")
            if not 1 <= qty <= MAX_TRIAL:
                raise BacktestError(
                    f"每笔报单必须是 1..{MAX_TRIAL} 手", code="invalid_parameter")
            actions.append(Action(kind, after, i, qty=qty))
        elif kind in (CANCEL_REQUEST, CANCEL_CONFIRM):
            order_id = _as_int(_get(item, "order_id"), f"第 {i} 个动作的 order_id")
            if order_id < 1:
                raise BacktestError("order_id 必须是正整数", code="invalid_parameter")
            actions.append(Action(kind, after, i, order_id=order_id))
        else:
            raise BacktestError(f"未知动作类型: {kind!r}", code="invalid_parameter")
    if len(actions) > MAX_ACTIONS:
        raise BacktestError(f"动作最多 {MAX_ACTIONS} 个", code="invalid_parameter")
    return actions


# --------------------------------------------------------------------------- #
# 回放主体
# --------------------------------------------------------------------------- #

@dataclass
class _Block:
    block_id: str
    lots: int


@dataclass
class _Order:
    order_id: int
    qty: int
    remaining: int
    price_cents: int
    filled: int = 0
    status: str = ORDER_OPEN

    @property
    def frozen_cents(self) -> int:
        return self.remaining * self.price_cents


class _Sim:
    """单次回放的可变状态与账务逻辑。"""

    def __init__(self, records: list[Record], actions: list[Action],
                 initial_hanging: int, price_cents: int, initial_cash: int):
        self.records = records
        self.actions = actions
        self.price = price_cents
        self.initial_cash = initial_cash
        self.available = initial_cash
        self.frozen = 0
        self.spent = 0

        self.queue: list[Any] = []          # _Block / _Order，按入队顺序
        if initial_hanging > 0:
            self.queue.append(_Block(INITIAL_BLOCK, initial_hanging))

        self.next_order_id = 1
        self.orders: dict[int, _Order] = {}

        self.actions_by_record: dict[int, list[Action]] = {}
        for a in actions:
            self.actions_by_record.setdefault(a.after_record, []).append(a)

        self.cash_timeline: list[dict[str, Any]] = []
        self.action_log: list[dict[str, Any]] = []
        self.fill_log: list[dict[str, Any]] = []

        self._step = 0

    # -- 账本 ---------------------------------------------------------------- #
    def _snapshot_cash(self) -> dict[str, int]:
        return {
            "available_cents": self.available,
            "frozen_cents": self.frozen,
            "spent_cents": self.spent,
        }

    def _assert_ledger(self) -> None:
        # 内部不变式：可用 + 冻结 + 已花 恒等于期初现金；冻结额恰为未确认试单余量款。
        if self.available < 0 or self.frozen < 0 or self.spent < 0:
            raise RuntimeError("内部错误：现金出现负数")
        if (self.available + self.frozen + self.spent) != self.initial_cash:
            raise RuntimeError("内部错误：可用+冻结+已花 != 期初现金")
        if self.frozen != sum(o.frozen_cents for o in self.orders.values()
                              if o.status != ORDER_CONFIRMED):
            raise RuntimeError("内部错误：冻结额与试单余单不一致")

    def _record_step(self, kind: str, record: int,
                     action: Optional[dict[str, Any]] = None,
                     extra: Optional[dict[str, Any]] = None) -> None:
        self._step += 1
        entry: dict[str, Any] = {
            "step": self._step,
            "kind": kind,
            "record": record,
        }
        if action is not None:
            entry["action"] = action
        if extra:
            entry.update(extra)
        entry.update(self._snapshot_cash())
        self.cash_timeline.append(entry)

    # -- 历史盘 -------------------------------------------------------------- #
    def _historical_total(self) -> int:
        return sum(item.lots for item in self.queue if isinstance(item, _Block))

    def _find_block(self, block_id: str) -> Optional[_Block]:
        for item in self.queue:
            if isinstance(item, _Block) and item.block_id == block_id:
                return item
        return None

    # -- 动作 ---------------------------------------------------------------- #
    def _apply_action(self, action: Action, record_index: int) -> None:
        if action.type == SUBMIT:
            self._do_submit(action, record_index)
        elif action.type == CANCEL_REQUEST:
            self._do_cancel_request(action, record_index)
        else:
            self._do_cancel_confirm(action, record_index)
        self._assert_ledger()

    def _do_submit(self, action: Action, record_index: int) -> None:
        cost = action.qty * self.price
        accepted = self.available >= cost
        # 只有被接受并成功入队的报单才分配 order_id；被拒的报单不占用编号，
        # 这样动作里出现的 order_id 一定指向真实存在的试单。
        order_id: Optional[int] = self.next_order_id if accepted else None
        entry: dict[str, Any] = {
            "action_index": action.index,
            "after_record": record_index,
            "type": SUBMIT,
            "order_id": order_id,
            "qty": action.qty,
            "required_cents": cost,
            "accepted": accepted,
        }
        if accepted:
            assert order_id is not None
            self.next_order_id += 1
            self.available -= cost
            self.frozen += cost
            order = _Order(order_id, action.qty, action.qty, self.price)
            self.orders[order_id] = order
            self.queue.append(order)
            entry["status"] = order.status
        else:
            entry["reject_reason"] = "insufficient_available_cash"
        self.action_log.append(entry)
        self._record_step("action", record_index,
                          {"index": action.index, "type": SUBMIT,
                           "order_id": order_id, "accepted": accepted},
                          {"action_result": entry})

    def _require_order(self, order_id: Optional[int], action: Action,
                       record_index: int) -> _Order:
        order = self.orders.get(order_id) if order_id is not None else None
        if order is None:
            raise BacktestError(
                f"第 {action.index} 个动作引用了不存在的试单 {order_id}"
                f"（可能报单因现金不足被拒）", record_index, "invalid_action")
        return order

    def _do_cancel_request(self, action: Action, record_index: int) -> None:
        order = self._require_order(action.order_id, action, record_index)
        entry: dict[str, Any] = {
            "action_index": action.index,
            "after_record": record_index,
            "type": CANCEL_REQUEST,
            "order_id": order.order_id,
        }
        if order.status == ORDER_CONFIRMED:
            raise BacktestError(
                f"第 {action.index} 个动作申请撤单的试单 {order.order_id} 已确认撤单",
                record_index, "invalid_action")
        if order.status == ORDER_FILLED:
            entry.update({"accepted": False,
                          "reject_reason": "order_already_filled"})
        elif order.status == ORDER_PENDING:
            entry.update({"accepted": True, "status": order.status,
                          "already_pending": True})
        else:
            order.status = ORDER_PENDING
            entry.update({"accepted": True, "status": order.status,
                          "remaining_lots": order.remaining,
                          "frozen_cents": order.frozen_cents})
        self.action_log.append(entry)
        self._record_step("action", record_index,
                          {"index": action.index, "type": CANCEL_REQUEST,
                           "order_id": order.order_id,
                           "accepted": entry["accepted"]},
                          {"action_result": entry})

    def _do_cancel_confirm(self, action: Action, record_index: int) -> None:
        order = self._require_order(action.order_id, action, record_index)
        entry = {
            "action_index": action.index,
            "after_record": record_index,
            "type": CANCEL_CONFIRM,
            "order_id": order.order_id,
        }
        if order.status == ORDER_CONFIRMED:
            # 重复确认：幂等，绝不再解冻
            entry.update({"accepted": True, "already_confirmed": True,
                          "removed_lots": 0, "unfrozen_cents": 0})
        elif order.status == ORDER_FILLED:
            # 待撤期间余单已被后续卖单吃光：没有可移除的余单，也无需再解冻
            entry.update({"accepted": True, "already_filled": True,
                          "removed_lots": 0, "unfrozen_cents": 0})
            order.status = ORDER_CONFIRMED
        elif order.status == ORDER_OPEN:
            raise BacktestError(
                f"第 {action.index} 个动作确认撤单前未对该试单申请撤单",
                record_index, "invalid_action")
        else:  # pending
            removed = order.remaining
            unfrozen = order.frozen_cents
            # 先从队列移除余单，再解冻
            self.queue = [item for item in self.queue if item is not order]
            self.frozen -= unfrozen
            self.available += unfrozen
            order.remaining = 0
            order.status = ORDER_CONFIRMED
            entry.update({"accepted": True, "removed_lots": removed,
                          "unfrozen_cents": unfrozen})
        self.action_log.append(entry)
        self._record_step("action", record_index,
                          {"index": action.index, "type": CANCEL_CONFIRM,
                           "order_id": order.order_id,
                           "accepted": entry["accepted"]},
                          {"action_result": entry})


# --------------------------------------------------------------------------- #
# 记录处理：新增 / 按块撤单 / 主动卖出（试撮合 + 历史 FIFO）
# --------------------------------------------------------------------------- #

def _queue_snapshot(queue: list[Any]) -> list[dict[str, Any]]:
    snap: list[dict[str, Any]] = []
    for pos, item in enumerate(queue):
        if isinstance(item, _Block):
            snap.append({"position": pos, "type": "historical",
                         "block": item.block_id, "lots": item.lots})
        else:
            snap.append({"position": pos, "type": "trial",
                         "order_id": item.order_id,
                         "remaining_lots": item.remaining,
                         "status": item.status})
    return snap


def _simulate(records: list[Record], actions: list[Action],
              initial_hanging: int, price_cents: int,
              initial_cash: int) -> dict[str, Any]:
    sim = _Sim(records, actions, initial_hanging, price_cents, initial_cash)

    # 报单总数上限（含因现金不足被拒的报单尝试）
    submits = [a for a in actions if a.type == SUBMIT]
    if len(submits) > MAX_ORDERS:
        raise BacktestError(
            f"最多报 {MAX_ORDERS} 笔，收到 {len(submits)} 笔", code="invalid_parameter")
    n = len(records)
    for a in actions:
        if a.after_record > n:
            raise BacktestError(
                f"第 {a.index} 个动作的 after_record={a.after_record} 超过记录条数 {n}",
                code="invalid_parameter")

    sim._record_step("initial", 0)

    for k, rec in enumerate(records, start=1):
        if rec.kind == ADD:
            total = sim._historical_total()
            if total + rec.qty > MAX_HISTORICAL:
                raise BacktestError(
                    f"第 {k} 条新增 {rec.qty} 手后历史挂量 {total + rec.qty} "
                    f"手超过 {MAX_HISTORICAL} 手上限", k)
            block = _Block(f"r{k}", rec.qty)
            sim.queue.append(block)
            sim._record_step("record", k, None, {
                "record_type": ADD, "block": block.block_id,
                "lots": rec.qty, "historical_resting_lots": sim._historical_total(),
            })

        elif rec.kind == CANCEL:
            alloc_log: list[dict[str, Any]] = []
            for alloc in rec.cancels:
                block = sim._find_block(alloc.block)
                if block is None:
                    raise BacktestError(
                        f"第 {k} 条撤单引用的挂单块 {alloc.block!r} 不存在"
                        "（可能已被撤光或尚未新增）", k)
                if alloc.lots > block.lots:
                    raise BacktestError(
                        f"第 {k} 条从挂单块 {alloc.block!r} 撤 {alloc.lots} 手，"
                        f"超过该块当前 {block.lots} 手", k)
                block.lots -= alloc.lots
                alloc_log.append({"block": alloc.block, "lots": alloc.lots})
            sim.queue = [it for it in sim.queue
                         if not (isinstance(it, _Block) and it.lots == 0)]
            sim._record_step("record", k, None, {
                "record_type": CANCEL,
                "block_allocation": alloc_log,
                "cancel_lots": rec.qty,
                "historical_resting_lots": sim._historical_total(),
            })

        else:  # SELL
            s = rec.qty
            total_before = sim._historical_total()
            if s > total_before:
                raise BacktestError(
                    f"第 {k} 条主动卖出 {s} 手超过当前历史挂量 {total_before} 手，"
                    "账本将被扣成负数", k)

            snapshot = _queue_snapshot(sim.queue)

            # (1) 试撮合：按卖出前队列顺序，历史挂单与试单共用这一笔卖量。
            pool = s
            trial_fills: list[dict[str, Any]] = []
            for item in sim.queue:
                if pool == 0:
                    break
                if isinstance(item, _Block):
                    pool -= min(item.lots, pool)
                elif item.remaining > 0:
                    fill = min(item.remaining, pool)
                    if fill:
                        order = item
                        order.remaining -= fill
                        order.filled += fill
                        order_frozen = fill * order.price_cents
                        sim.frozen -= order_frozen
                        sim.spent += order_frozen
                        pool -= fill
                        if order.remaining == 0:
                            order.status = ORDER_FILLED
                        trial_fills.append({
                            "order_id": order.order_id,
                            "fill_lots": fill,
                            "order_remaining_lots": order.remaining,
                            "order_status": order.status,
                            "charged_cents": order_frozen,
                        })

            # (2) 历史盘另按 FIFO 扣足整笔卖量（跳过试单）。
            need = s
            consumed: list[dict[str, Any]] = []
            for item in sim.queue:
                if need == 0:
                    break
                if isinstance(item, _Block):
                    take = min(item.lots, need)
                    item.lots -= take
                    need -= take
                    consumed.append({"block": item.block_id, "lots": take})
            sim.queue = [it for it in sim.queue
                         if not (isinstance(it, _Block) and it.lots == 0)
                         and not (isinstance(it, _Order)
                                  and it.status == ORDER_FILLED)]
            if need != 0:
                raise RuntimeError("内部错误：历史 FIFO 未能扣足整笔卖量")

            sim.fill_log.append({
                "record": k,
                "sell_lots": s,
                "historical_before_lots": total_before,
                "queue_before_sell": snapshot,
                "historical_fifo_consumed": consumed,
                "historical_after_lots": sim._historical_total(),
                "trial_fills": trial_fills,
                "sell_pool_left_after_trial_fills": pool,
            })
            sim.frozen = sum(o.frozen_cents for o in sim.orders.values()
                             if o.status != ORDER_CONFIRMED)
            sim._assert_ledger()
            sim._record_step("record", k, None, {
                "record_type": SELL,
                "sell_lots": s,
                "trial_filled_lots": sum(f["fill_lots"] for f in trial_fills),
                "historical_resting_lots": sim._historical_total(),
            })

        # 该条记录结束后的动作，按提交顺序处理
        for action in sim.actions_by_record.get(k, []):
            sim._apply_action(action, k)

    return _assemble(sim)


# --------------------------------------------------------------------------- #
# 结果汇总
# --------------------------------------------------------------------------- #

def _assemble(sim: _Sim) -> dict[str, Any]:
    orders_out: list[dict[str, Any]] = []
    for order_id in sorted(sim.orders):
        order = sim.orders[order_id]
        orders_out.append({
            "order_id": order.order_id,
            "qty": order.qty,
            "filled_lots": order.filled,
            "remaining_lots": order.remaining,
            "status": order.status,
            "spent_cents": order.filled * order.price_cents,
            "frozen_cents": order.frozen_cents,
        })

    submitted = [a for a in sim.action_log if a["type"] == SUBMIT]
    accepted = [a for a in submitted if a["accepted"]]
    rejected = [a for a in submitted if not a["accepted"]]

    total_trial_filled = sum(
        f["fill_lots"] for entry in sim.fill_log for f in entry["trial_fills"])

    return {
        "summary": {
            "price_cents_per_lot": sim.price,
            "submit_attempts": len(submitted),
            "submitted_orders": len(accepted),
            "rejected_orders": len(rejected),
            "filled_orders": sum(1 for o in sim.orders.values()
                                 if o.status == ORDER_FILLED),
            "confirmed_cancels": sum(
                1 for o in sim.orders.values()
                if o.status == ORDER_CONFIRMED),
            "total_trial_filled_lots": total_trial_filled,
            "total_spent_cents": sim.spent,
            "final_available_cents": sim.available,
            "final_frozen_cents": sim.frozen,
            "final_spent_cents": sim.spent,
        },
        "orders": orders_out,
        "action_results": sim.action_log,
        "trial_fills": sim.fill_log,
        "cash_timeline": sim.cash_timeline,
        "final_queue": _queue_snapshot(sim.queue),
    }


# --------------------------------------------------------------------------- #
# 请求校验与对外入口
# --------------------------------------------------------------------------- #

def validate_request(req: Any) -> tuple[list[Record], list[Action], int, int, int]:
    """返回 (records, actions, initial_hanging, price_cents, initial_cash)。"""
    price = _as_int(_get(req, "price_cents_per_lot"), "每手买价")
    if price <= 0:
        raise BacktestError("每手买价必须是正整数（分）", code="invalid_parameter")
    cash = _as_int(_get(req, "initial_cash_cents"), "期初现金")
    if cash < 0:
        raise BacktestError("期初现金不能为负（分）", code="invalid_parameter")
    initial = _as_int(_get(req, "initial_hanging"), "期初挂量")
    if not 0 <= initial <= MAX_HISTORICAL:
        raise BacktestError(
            f"期初挂量必须是 0..{MAX_HISTORICAL} 的整数", code="invalid_parameter")

    records = _coerce_records(_get(req, "records") or [])
    actions = _coerce_actions(_get(req, "actions") or [])
    return records, actions, initial, price, cash


def run_replay(req: Any) -> dict[str, Any]:
    records, actions, initial, price, cash = validate_request(req)
    result = _simulate(records, actions, initial, price, cash)
    result["input_echo"] = {
        "initial_hanging": initial,
        "price_cents_per_lot": price,
        "initial_cash_cents": cash,
        "records": len(records),
        "actions": len(actions),
    }
    return result
