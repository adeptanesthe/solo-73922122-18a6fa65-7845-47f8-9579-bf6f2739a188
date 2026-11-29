"""现金盘口回放接口层测试。"""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.main import app
from app.schemas import REPLAY_SAMPLE_REQUEST

client = TestClient(app)


def test_health_unchanged():
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


def test_replay_sample_endpoint_is_postable():
    r = client.get("/replay/sample")
    assert r.status_code == 200
    assert r.json() == REPLAY_SAMPLE_REQUEST
    post = client.post("/replay", json=r.json())
    assert post.status_code == 200


def test_replay_sample_summary():
    r = client.post("/replay", json=REPLAY_SAMPLE_REQUEST)
    assert r.status_code == 200
    body = r.json()
    s = body["summary"]
    assert s["submitted_orders"] == 3
    assert s["rejected_orders"] == 1
    assert s["total_trial_filled_lots"] == 1
    assert s["final_available_cents"] == 6000
    assert s["final_frozen_cents"] == 3000
    assert s["final_spent_cents"] == 1000
    for t in body["cash_timeline"]:
        assert (t["available_cents"] + t["frozen_cents"] + t["spent_cents"]
                == REPLAY_SAMPLE_REQUEST["initial_cash_cents"])


def test_replay_response_structure():
    r = client.post("/replay", json=REPLAY_SAMPLE_REQUEST)
    body = r.json()
    for key in ("summary", "orders", "action_results", "trial_fills",
                "cash_timeline", "final_queue", "input_echo"):
        assert key in body
    for o in body["orders"]:
        assert {"order_id", "qty", "filled_lots", "remaining_lots",
                "status", "spent_cents", "frozen_cents"} <= set(o)
    for f in body["trial_fills"]:
        assert {"record", "sell_lots", "queue_before_sell",
                "historical_fifo_consumed", "trial_fills"} <= set(f)


def test_replay_illegal_block_returns_400_with_record_index():
    payload = {
        "initial_hanging": 5,
        "price_cents_per_lot": 1000,
        "initial_cash_cents": 10000,
        "records": [
            {"kind": "cancel", "cancels": [{"block": "r1", "lots": 1}]},
        ],
        "actions": [],
    }
    r = client.post("/replay", json=payload)
    assert r.status_code == 400
    err = r.json()["error"]
    assert err["record_index"] == 1
    assert err["code"] == "invalid_book"


def test_replay_cap_violation_returns_400():
    payload = {
        "initial_hanging": 18,
        "price_cents_per_lot": 1000,
        "initial_cash_cents": 10000,
        "records": [{"kind": "add", "qty": 3}],
        "actions": [],
    }
    r = client.post("/replay", json=payload)
    assert r.status_code == 400
    assert r.json()["error"]["record_index"] == 1


def test_replay_unknown_order_action_returns_400():
    payload = {
        "initial_hanging": 5,
        "price_cents_per_lot": 1000,
        "initial_cash_cents": 10000,
        "records": [{"kind": "add", "qty": 1}],
        "actions": [{"type": "cancel_request", "after_record": 1,
                     "order_id": 3}],
    }
    r = client.post("/replay", json=payload)
    assert r.status_code == 400
    assert r.json()["error"]["code"] == "invalid_action"


def test_replay_pydantic_422_cases():
    base = {
        "initial_hanging": 5,
        "price_cents_per_lot": 1000,
        "initial_cash_cents": 10000,
        "records": [{"kind": "add", "qty": 1}],
        "actions": [],
    }
    cases = [
        {**base, "price_cents_per_lot": 0},                     # 价格非正
        {**base, "initial_cash_cents": -1},                     # 现金为负
        {**base, "initial_hanging": 21},                        # 期初超上限
        {**base, "records": [{"kind": "cancel", "qty": 1}]},    # 撤单缺 cancels
        {**base, "records": [{"kind": "cancel", "cancels": []}]},
        {**base, "records": [{"kind": "add", "qty": 0}]},
        {**base, "actions": [{"type": "submit", "after_record": 1,
                              "qty": 9}]},                       # 手数越界
        {**base, "actions": [{"type": "submit", "after_record": 1}]},  # 缺 qty
        {**base, "actions": [{"type": "cancel_confirm",
                              "after_record": 1}]},              # 缺 order_id
        {**base, "actions": [{"type": "bogus", "after_record": 1}]},
        {**base, "actions": [{"type": "submit", "after_record": 0,
                              "qty": 1}]},
    ]
    for payload in cases:
        r = client.post("/replay", json=payload)
        assert r.status_code == 422, payload


def test_replay_openapi_includes_replay_schema_and_sample():
    r = client.get("/openapi.json")
    assert r.status_code == 200
    schema = r.json()
    assert "ReplayRequest" in schema["components"]["schemas"]
    ref = schema["components"]["schemas"]["ReplayRequest"]
    assert ref.get("examples")
    docs = client.get("/docs")
    assert docs.status_code == 200


def test_backtest_endpoint_still_works():
    # 新接口不应破坏原有接口
    from app.schemas import SAMPLE_REQUEST
    r = client.post("/backtest", json=SAMPLE_REQUEST)
    assert r.status_code == 200
    assert r.json()["summary"]["delta_lots_lower_bound"] == 1
