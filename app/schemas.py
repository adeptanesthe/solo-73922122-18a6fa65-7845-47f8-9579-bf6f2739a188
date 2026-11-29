"""请求 / 响应模型。"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from .engine import MAX_RECORDS, MAX_TRIAL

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
