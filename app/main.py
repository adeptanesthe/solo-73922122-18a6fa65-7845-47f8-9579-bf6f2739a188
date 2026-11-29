"""FastAPI 离线回测服务入口。"""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from .engine import BacktestError, run_backtest
from .replay_engine import run_replay
from .schemas import (REPLAY_SAMPLE_REQUEST, SAMPLE_REQUEST, BacktestRequest,
                      ReplayRequest)

app = FastAPI(
    title="同价撤单重挂成交差异回测 / 现金盘口回放",
    version="1.1.0",
    description=(
        "两个离线接口，共用“单价盘口 + 历史记录 + 20 手上限”的建模约定。\n\n"
        "**POST /backtest** — 比较试买单 *原地等待* 与在指定记录后 *撤下余单重排队尾* "
        "两种挂法的累计成交手数差，返回精确上下界。\n\n"
        "**POST /replay** — 现金盘口回放：给定每手买价（整数分）与期初现金，"
        "按挂单块指定每笔历史撤单，并可在任意记录结束后报单 / 申请撤单 / 确认撤单。"
        "返回报撤结果、逐笔成交（卖出前队列、历史 FIFO 扣减、试单成交）"
        "与各步可用 / 冻结 / 已花现金；现金恒等式超限时以 400 退回。"
    ),
)


@app.exception_handler(BacktestError)
async def backtest_error_handler(_request, exc: BacktestError):
    return JSONResponse(
        status_code=400,
        content={
            "error": {
                "code": exc.code,
                "message": exc.message,
                "record_index": exc.record_index,
            }
        },
    )


@app.get("/health", tags=["meta"])
def health():
    return {"status": "ok"}


@app.get("/sample", tags=["meta"])
def sample():
    """可直接 POST 到 /backtest 的样例请求体。"""
    return SAMPLE_REQUEST


@app.post("/backtest", tags=["backtest"])
def backtest(req: BacktestRequest):
    """运行离线回测，返回成交手数差的精确上下界及复算明细。"""
    return run_backtest(req)


@app.get("/replay/sample", tags=["replay"])
def replay_sample():
    """可直接 POST 到 /replay 的现金盘口回放样例请求体。"""
    return REPLAY_SAMPLE_REQUEST


@app.post("/replay", tags=["replay"])
def replay(req: ReplayRequest):
    """现金盘口回放：历史记录 + 按块撤单 + 试单报撤，返回成交与现金账本。"""
    return run_replay(req)
