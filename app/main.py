"""FastAPI 离线回测服务入口。"""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from .engine import BacktestError, run_backtest
from .schemas import SAMPLE_REQUEST, BacktestRequest

app = FastAPI(
    title="同价撤单重挂成交差异回测",
    version="1.0.0",
    description=(
        "给定买价期初挂量与最多 80 条有序合成记录，比较试买单 **原地等待** 与 "
        "在指定记录后 **撤下余单重排队尾** 两种挂法的累计成交手数差。\n\n"
        "- 历史新增排队尾，历史挂量上限 20 手；试买单 1..5 手。\n"
        "- 主动卖出从历史队首扣足整笔卖量；超过试单前方挂量的部分成交试单。\n"
        "- 历史撤单可从任意排位扣量，两种挂法共用同一份撤单分配；"
        "接口枚举全部合法分配，返回成交差（原单 - 重挂）的精确上下界，"
        "并附可复算的撤单分配与逐笔成交明细。\n"
        "- 历史挂量超 20 手或被扣成负数时以 400 退回请求。"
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
