"""请求 / 响应模型。"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, model_validator

from .engine import MAX_RECORDS, MAX_TRIAL
from .replay_engine import MAX_ACTIONS, MAX_ORDERS

SAMPLE_REQUEST = {
    # 期望结果：delta 下界 1 手、上界 4 手（README 有完整手工复算）
    "initial_hanging": 8,
    "trial_size": 4,
    "insert_after_record": 2,
    "evaluate_after_record": 4,
    "records": [
        {"kind": "cancel", "qty": 2},   # 1: 撤 2（G0：期初挂单）
        {"kind": "add", "qty": 3},      # 2: 新增 3（G0，在试单之前）；之后试单 4 手排队尾
        {"kind": "sell", "qty": 4},     # 3: 卖 4，FIFO 扣历史，试单不成交
        {"kind": "add", "qty": 4},      # 4: 新增 4（G1）；本条结束后比较两种挂法
        {"kind": "cancel", "qty": 3},   # 5: 撤 3，可在 G0/G1 间分配（唯一自由变量）
        {"kind": "sell", "qty": 6},     # 6: 卖 6，两种挂法成交开始分叉
    ],
}


class RecordIn(BaseModel):
    kind: Literal["add", "cancel", "sell"] = Field(
        description="add=新增挂单（排队尾），cancel=撤单（任意排位），sell=主动卖出（FIFO 吃队首）")
    qty: int = Field(gt=0, description="正整数手数")


class BacktestRequest(BaseModel):
    initial_hanging: int = Field(
        ge=0, le=20, description="买价上的期初历史挂量（手，0..20）")
    trial_size: int = Field(
        ge=1, le=MAX_TRIAL, description="试买单手数（1..5）")
    insert_after_record: int = Field(
        ge=1, description="试单在该条记录之后排到队尾（记录序号，从 1 开始）")
    evaluate_after_record: int = Field(
        ge=1, description="该条记录撮合结束后执行撤单重挂并对比（记录序号，从 1 开始）")
    records: list[RecordIn] = Field(
        max_length=MAX_RECORDS,
        description=f"有序合成记录，最多 {MAX_RECORDS} 条")

    model_config = {
        "json_schema_extra": {"examples": [SAMPLE_REQUEST]}
    }

# --------------------------------------------------------------------------- #
# 现金盘口回放（POST /replay）
# --------------------------------------------------------------------------- #

REPLAY_SAMPLE_REQUEST = {
    # 手工复算见 README「现金回放样例」：1 笔试单被拒、2 笔成交、2 笔确认撤单，
    # 期末 可用 6000 分 / 冻结 3000 分 / 已花 1000 分（期初 10000 分）。
    "initial_hanging": 8,
    "price_cents_per_lot": 1000,
    "initial_cash_cents": 10000,
    "records": [
        {"kind": "add", "qty": 4},                          # 1: 新挂单块 r1
        {"kind": "sell", "qty": 6},                         # 2: 卖 6，历史 FIFO
        {"kind": "add", "qty": 2},                          # 3: 新挂单块 r3
        {"kind": "cancel", "cancels": [                     # 4: 按块撤期初 2 手
            {"block": "initial", "lots": 2}]},
        {"kind": "sell", "qty": 3},                         # 5
        {"kind": "sell", "qty": 2},                         # 6: 试单 2 吃到 1 手
    ],
    "actions": [
        {"type": "submit", "after_record": 1, "qty": 4},        # 动作 1 -> 试单 1
        {"type": "submit", "after_record": 1, "qty": 5},        # 动作 2 -> 试单 2
        {"type": "submit", "after_record": 1, "qty": 2},        # 动作 3 -> 现金不足被拒
        {"type": "cancel_request", "after_record": 3,
         "order_id": 1},                                         # 动作 4
        {"type": "cancel_confirm", "after_record": 4,
         "order_id": 1},                                         # 动作 5，解冻 4000
        {"type": "cancel_confirm", "after_record": 4,
         "order_id": 1},                                         # 动作 6，重复确认不再解冻
        {"type": "submit", "after_record": 4, "qty": 3},        # 动作 7 -> 试单 3
        {"type": "cancel_request", "after_record": 5,
         "order_id": 2},                                         # 动作 8
        {"type": "cancel_confirm", "after_record": 6,
         "order_id": 2},                                         # 动作 9，r6 已成交 1 手
    ],
}


class HistoricalCancelIn(BaseModel):
    block: str = Field(
        description="挂单块编号：期初挂量为 initial，第 k 条 add 产生 r{k}")
    lots: int = Field(gt=0, description="从该块撤走的手数（正整数）")


class HistoricalRecordIn(BaseModel):
    kind: Literal["add", "sell", "cancel"] = Field(
        description="add=新增挂单（排队尾，历史挂量 <=20）; "
                    "sell=主动卖出（历史 FIFO 扣足整笔，先按队列顺序试撮合）; "
                    "cancel=按挂单块撤单（必须用 cancels 指定）")
    qty: int | None = Field(
        default=None,
        description="add/sell 的手数（正整数）；cancel 可省略，由 cancels 求和")
    cancels: list[HistoricalCancelIn] | None = Field(
        default=None,
        description="仅 cancel 使用：按挂单块指定各撤几手")

    @model_validator(mode="after")
    def _check_shape(self):
        if self.kind in ("add", "sell"):
            if self.qty is None or self.qty <= 0:
                raise ValueError(f"{self.kind} 记录必须给出正整数的 qty")
            if self.cancels:
                raise ValueError(f"{self.kind} 记录不应带 cancels")
        else:  # cancel
            if not self.cancels:
                raise ValueError("cancel 记录必须用 cancels 按挂单块指定撤几手")
            if self.qty is not None:
                raise ValueError("cancel 记录请勿给出 qty，手数由 cancels 求和")
        return self


class ReplayActionIn(BaseModel):
    type: Literal["submit", "cancel_request", "cancel_confirm"] = Field(
        description="submit=报单; cancel_request=申请撤单; cancel_confirm=确认撤单")
    after_record: int = Field(
        ge=1, description="在该条历史记录处理结束后执行该动作（记录序号从 1 开始）")
    qty: int | None = Field(
        default=None, ge=1, le=MAX_TRIAL,
        description="仅 submit 使用：1..5 手")
    order_id: int | None = Field(
        default=None, ge=1, description="cancel_request/cancel_confirm 使用的试单编号")

    @model_validator(mode="after")
    def _check_shape(self):
        if self.type == "submit":
            if self.qty is None:
                raise ValueError("submit 动作必须给出 qty（1..5 手）")
            if self.order_id is not None:
                raise ValueError("submit 动作不应带 order_id（编号由服务端分配）")
        else:
            if self.order_id is None:
                raise ValueError(f"{self.type} 动作必须给出 order_id")
            if self.qty is not None:
                raise ValueError(f"{self.type} 动作不应带 qty")
        return self


class ReplayRequest(BaseModel):
    initial_hanging: int = Field(
        ge=0, le=20, description="买价上的期初历史挂量（手，0..20）")
    price_cents_per_lot: int = Field(
        gt=0, description="每手买价（整数分，> 0）")
    initial_cash_cents: int = Field(
        ge=0, description="期初现金（整数分，>= 0）")
    records: list[HistoricalRecordIn] = Field(
        max_length=MAX_RECORDS,
        description=f"有序历史记录，最多 {MAX_RECORDS} 条")
    actions: list[ReplayActionIn] = Field(
        default_factory=list, max_length=MAX_ACTIONS,
        description=f"报单/撤单动作，最多 {MAX_ACTIONS} 个；同条记录后按提交顺序处理")

    model_config = {
        "json_schema_extra": {"examples": [REPLAY_SAMPLE_REQUEST]}
    }
