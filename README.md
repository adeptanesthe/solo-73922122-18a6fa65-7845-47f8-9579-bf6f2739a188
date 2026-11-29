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
  engine.py        # /backtest：校验、代际 DFS 求上下界、逐块重放与自洽断言
  replay_engine.py # /replay：现金账本、按块撤单、报撤流程、逐笔成交
  schemas.py       # 请求模型与 /docs 样例
  main.py          # FastAPI 路由与错误处理
tests/             # 含小规模暴力枚举对照、独立参考实现随机对照与 API 端到端
Dockerfile, docker-compose.yml, requirements.txt
```

---

# 现金盘口回放（`POST /replay`）

沿用上面的“单价盘口 + 历史记录 + 20 手上限”约定，另加**现金账本**与
**试买单报撤流程**，用于复盘“撤单确认前后真实成交多少、下一笔试买单何时能报”。

## 规则（与 `app/replay_engine.py` 严格对应）

| 规则 | 说明 |
| --- | --- |
| 金额 | `price_cents_per_lot`（每手买价，整数分）、`initial_cash_cents`（期初现金，整数分）；全程整数分，不做浮点 |
| 历史 `add` | 排队尾，历史挂量不得超过 **20 手**，块编号为 `r{k}`（第 k 条）|
| 历史 `sell` | 历史盘按 FIFO 从队首**扣足整笔卖量**；卖量超过当前历史挂量则请求退回 |
| 历史 `cancel` | **必须按挂单块**用 `cancels: [{block, lots}]` 指定各撤几手；期初块编号 `initial`，第 k 条 `add` 的块为 `r{k}`；块不存在或超量则退回 |
| 动作时机 | `actions[].after_record` 表示“第该条历史记录处理结束后”执行；**同一条记录后的动作按请求中的提交顺序**依次处理 |
| 报单 `submit` | 每笔 1..5 手；**可用现金 >= 手数 × 每手买价**（够付全款）才冻结全款并排队尾；否则拒绝且不冻结、不入队 |
| 待撤 `cancel_request` | 标记为待撤；**待撤试单继续排队撮合**，其**余单款仍冻结** |
| 确认 `cancel_confirm` | 移除余单并解冻 `余量 × 每手买价`；**重复确认幂等，绝不再解冻**；待撤期间余单已被吃光则确认不产生解冻 |
| 主动卖出撮合 | 每笔卖出**按卖出前的队列顺序**试撮合，历史单与试单**共用这一笔卖量**；同时历史盘**另按 FIFO 扣足整笔卖量** |
| 成交扣款 | 试单成交 `x` 手，从冻结额扣 `x × 每手买价` 转入已花现金 |
| 数量上限 | 每回放最多报 **5 笔**（含被拒的报单尝试） |

账本恒等式在每一步都成立：`可用 + 冻结 + 已花 == 期初现金`。

## 启动（Docker Compose）

```bash
docker compose up --build
# 文档与可交互请求页（/replay 与 /backtest 均自带样例）
open http://localhost:8000/docs
```

直接调用样例：

```bash
# 取样例并原样回发
curl -s localhost:8000/replay/sample | curl -s -X POST localhost:8000/replay \
  -H 'Content-Type: application/json' -d @-
```

或把下面的样例请求保存为 `sample.json` 再
`curl -s -X POST localhost:8000/replay -H 'Content-Type: application/json' -d @sample.json`。

## 样例与手工复算

请求（即 `/replay/sample` 与 `/docs` 内置样例）：

```json
{
  "initial_hanging": 8,
  "price_cents_per_lot": 1000,
  "initial_cash_cents": 10000,
  "records": [
    {"kind": "add", "qty": 4},
    {"kind": "sell", "qty": 6},
    {"kind": "add", "qty": 2},
    {"kind": "cancel", "cancels": [{"block": "initial", "lots": 2}]},
    {"kind": "sell", "qty": 3},
    {"kind": "sell", "qty": 2}
  ],
  "actions": [
    {"type": "submit", "after_record": 1, "qty": 4},
    {"type": "submit", "after_record": 1, "qty": 5},
    {"type": "submit", "after_record": 1, "qty": 2},
    {"type": "cancel_request", "after_record": 3, "order_id": 1},
    {"type": "cancel_confirm", "after_record": 4, "order_id": 1},
    {"type": "cancel_confirm", "after_record": 4, "order_id": 1},
    {"type": "submit", "after_record": 4, "qty": 3},
    {"type": "cancel_request", "after_record": 5, "order_id": 2},
    {"type": "cancel_confirm", "after_record": 6, "order_id": 2}
  ]
}
```

时间线（每手 1000 分，期初 10000 分）：

1. **r1 新增 4**（块 `r1`）。记录结束后三笔报单按提交顺序：
   * 动作 1 报 4 手 → 冻结 4000，可用 6000；
   * 动作 2 报 5 手 → 冻结 5000，可用 1000；
   * 动作 3 报 2 手需 2000 > 可用 1000 → **被拒**，不冻结不入队。
2. **r2 卖 6**：卖出前队列 `initial(8) + r1(4) + 试单1(4) + 试单2(5)`；
   历史前方 12 手先吃掉 6 手卖量，试单 0 成交。历史 FIFO 把 `initial` 扣到 2。
3. **r3 新增 2**（块 `r3`，排在两笔试单之后）。动作 4 对试单 1 申请撤单 → 待撤，冻结 4000 不变。
4. **r4 撤 `initial` 2 手**（`initial` 2→0）。记录后：
   * 动作 5 确认撤单：移除试单 1 余单 4 手，解冻 4000，可用 1000→5000；
   * 动作 6 重复确认：**已确认，解冻 0**；
   * 动作 7 报 3 手 → 冻结 3000，可用 2000。
5. **r5 卖 3**：卖出前队列 `r1(4) + 试单2(5) + r3(2) + 试单3(3)`；
   `r1` 4 手吃掉全部 3 手卖量，试单 0 成交；历史 FIFO 把 `r1` 扣到 1。
   动作 8 对试单 2 申请撤单 → 待撤。
6. **r6 卖 2**：卖出前队列 `r1(1) + 试单2(5) + r3(2) + 试单3(3)`；
   `r1` 1 手吃掉 1 手，余 1 手**成交待撤中的试单 2**（成交 1 手、余 4 手，扣款 1000）。
   历史 FIFO 另扣 `r1` 1 + `r3` 1 = 2 手。动作 9 确认试单 2：移除余单 4 手，解冻 4000。

期末核对：

| 项目 | 数值 |
| --- | --- |
| 报单尝试 / 成功 / 被拒 | 4 / 3 / 1 |
| 试单累计成交 | 1 手（试单 2 在 r6 成交 1 手）|
| 已花 | 1 × 1000 = **1000 分** |
| 期末冻结 | 试单 3 余 3 手 → **3000 分** |
| 期末可用 | 10000 − 1000 − 3000 = **6000 分** |

要点：试单 1 被确认撤单（0 成交），试单 2 **待撤期间仍继续成交**并在确认时只解冻余单，
重复确认不再解冻，试单 3 仍在队列中冻结全款。

每笔 `trial_fills` 带 `queue_before_sell`（卖出前队列快照）、
`historical_fifo_consumed`（历史 FIFO 扣减块）与 `trial_fills`（各试单成交），
`cash_timeline` 记录初始、每条记录、每个动作后的可用 / 冻结 / 已花现金，可直接复算。

## 请求字段

| 字段 | 范围 | 含义 |
| --- | --- | --- |
| `initial_hanging` | 0..20 整数 | 买价期初历史挂量（手）|
| `price_cents_per_lot` | > 0 整数 | 每手买价（分）|
| `initial_cash_cents` | >= 0 整数 | 期初现金（分）|
| `records` | 最多 80 条 | `add`/`sell` 带 `qty`；`cancel` 带 `cancels: [{block, lots}]` |
| `actions` | 最多 200 个 | `{type: submit\|cancel_request\|cancel_confirm, after_record, qty?, order_id?}` |

`submit` 只需 `qty`（1..5），`order_id` 由服务端按成功报单依次分配（1 起）；
`cancel_request` / `cancel_confirm` 只需 `order_id`。动作字段缺失或越界由 Pydantic
返回 `422`；块不存在 / 撤超量 / 卖出扣成负数 / 引用未知试单等返回 `400` 并给记录序号。

