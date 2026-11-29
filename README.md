# 同价撤单重挂成交差异 · 离线回测接口

量化研究员用的离线小服务：给定买价期初挂量和一串有序合成记录，回答

> 如果试买单不在原地等，而是在指定记录后**撤下余单、重新排到队尾**，会少成交几手？

由于历史撤单可以从**任意排位**扣量，撤单怎么分配会改变后续队列结构，因此答案不是一个
定值，而是一个**精确区间**。服务枚举所有合法的撤单分配，返回

* `delta = 原地等待累计成交手数 − 撤单重挂累计成交手数` 的**下界与上界**；
* 每个边界对应的、两种挂法**共用的同一份撤单分配**（可落到具体挂单块）；
* 两个世界各自逐笔成交明细和账本时序，可直接手工复算。

## 撮合规则（与实现严格对应）

| 规则 | 说明 |
| --- | --- |
| 新增 `add` | 历史买单排到队尾；加入后历史挂量不得超过 **20 手**，否则请求退回 |
| 撤单 `cancel` | 可从任意排位扣量；撤销量超过当前历史挂量（扣成负数）则请求退回 |
| 主动卖 `sell` | 历史账本按 FIFO 从队首**扣足整笔卖量**；卖量超过当前历史挂量则请求退回 |
| 试买单 | 1..5 手，在第 `insert_after_record` 条记录**之后**排到队尾 |
| 试单成交 | 卖量 `s`、试单前方历史挂量 `ahead` 时，成交 `min(试单余量, max(0, s − ahead))`；历史账本仍独立 FIFO 扣足整笔 `s` |
| 撤单重挂 | 第 `evaluate_after_record` 条记录**撮合结束后**，撤下试单余单重排队尾；该条之前的成交照计 |
| 共用分配 | 两种挂法对每一笔历史撤单使用完全相同的代际/挂单块分配 |

历史挂单按新增时间划分为三代（撤单分配的自由度等价于在各代之间整数拆分撤销量）：

* **G0**：试单插入之前就在队列里的挂单（含期初挂量，序号 `<= insert_after_record` 的新增）；
* **G1**：试单之后、重挂时刻（含）之前新增的挂单，位于原地试单之后、重挂试单之前；
* **G2**：重挂时刻之后新增的挂单，两种挂法下都在试单之后。

求解器对 `(G0剩余, G1剩余, G2剩余, 原单累计成交, 重挂累计成交)` 做带备忘录的 DFS，
撤单节点枚举所有代际整数拆分；随后用独立的**逐块队列重放**把分配落到具体挂单块，
重放得到的成交差会和 DFS 边界互相断言，不一致即报内部错误。

## 启动（Docker Compose）

```bash
docker compose up --build
# 文档与可交互请求页
open http://localhost:8000/docs
```

`/docs` 里 `POST /backtest` 自带样例，点 **Try it out → Execute** 即可发送。
也可以先取样例再回发：

```bash
curl -s localhost:8000/sample | curl -s -X POST localhost:8000/backtest \
  -H 'Content-Type: application/json' -d @-
```

本地无 Docker 时：

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload
pytest -q
```

## 请求字段

| 字段 | 范围 | 含义 |
| --- | --- | --- |
| `initial_hanging` | 0..20 整数 | 买价期初历史挂量（手） |
| `trial_size` | 1..5 整数 | 试买单手数 |
| `insert_after_record` | 1..n | 试单在该条记录之后入队 |
| `evaluate_after_record` | > insert_after_record，<=n | 该条撮合结束后撤单重挂并对比 |
| `records` | 最多 80 条 | `{kind: add|cancel|sell, qty: 正整数}` 有序记录 |

## 样例与手工复算（期望：下界 1，上界 4）

请求（即 `/sample` 与 `/docs` 内置样例）：

```json
{
  "initial_hanging": 8,
  "trial_size": 4,
  "insert_after_record": 2,
  "evaluate_after_record": 4,
  "records": [
    {"kind": "cancel", "qty": 2},
    {"kind": "add", "qty": 3},
    {"kind": "sell", "qty": 4},
    {"kind": "add", "qty": 4},
    {"kind": "cancel", "qty": 3},
    {"kind": "sell", "qty": 6}
  ]
}
```

时间线（试单 4 手在 r2 之后入队；重挂在 r4 撮合结束后）：

1. r1 撤 2：只有 G0，期初 8 → 6。
2. r2 新增 3（G0）：G0 = 9；随后试单排队尾。
3. r3 卖 4：历史 FIFO 扣 G0 的 4 手，G0 = 5；试单前方 9 手，`4 − 9 < 0`，试单不成交。
4. r4 新增 4（G1）：G0=5、G1=4；撮合结束后重挂世界把试单余单 4 手移到 G1 之后。
5. r5 撤 3 —— 唯一自由变量：
   * **上界分配**：3 手全撤 G0 → G0=2、G1=4。
   * **下界分配**：3 手全撤 G1 → G0=5、G1=1。
6. r6 卖 6：

| 分配 | 原地等待（前方只有 G0） | 撤单重挂（前方 G0+G1） |
| --- | --- | --- |
| 上界：撤 G0×3 | 前方 2，成交 `min(4, 6−2)=4`（填满） | 前方 6，成交 `min(4, 0)=0` |
| 下界：撤 G1×3 | 前方 5，成交 `min(4, 6−5)=1` | 前方 6，成交 0 |

历史账本在 r6 始终 FIFO 扣足 6 手（上界：G0 剩 2 + G1 4；下界：G0 5 + G1 1，均为 6）。

因此 `delta` 下界 = 1 − 0 = **1 手**，上界 = 4 − 0 = **4 手**，与接口返回一致。
响应里每个边界都带：

* `shared_cancel_allocation`：每笔撤单的代际拆分 + 具体挂单块（`initial` / `r1`…）手数；
* `original_world` / `requeue_world`：`fill_details`（每笔卖的前方挂量、历史扣减块、
  试单成交与余量）、`events`（入队/重挂）、`book_timeline`（每条后的历史/试单挂量）。

## 非法盘口

下列情况返回 `400`，并指明出错的记录序号：

* 新增使历史挂量超过 20 手；
* 撤单或主动卖出使历史挂量被扣成负数；
* 两个记录序号不满足 `1 <= insert < evaluate <= n`；
* 期初挂量、试单手数越界（Pydantic 层的字段约束返回 `422`）。

## 目录

```
app/
  engine.py    # 校验、代际 DFS 求上下界、逐块重放与自洽断言
  schemas.py   # 请求模型与 /docs 样例
  main.py      # FastAPI 路由与错误处理
tests/         # 33 个测试：含小规模暴力枚举对照与 API 端到端
Dockerfile, docker-compose.yml, requirements.txt
```
