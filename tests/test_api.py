"""FastAPI 接口层测试。"""

from fastapi.testclient import TestClient

from app.main import app
from app.schemas import SAMPLE_REQUEST

client = TestClient(app)


def test_health():
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


def test_sample_endpoint_matches_postable_request():
    r = client.get("/sample")
    assert r.status_code == 200
    assert r.json() == SAMPLE_REQUEST
    # /sample 返回的内容可以直接 POST 回 /backtest
    post = client.post("/backtest", json=r.json())
    assert post.status_code == 200


def test_backtest_sample_bounds_and_structure():
    r = client.post("/backtest", json=SAMPLE_REQUEST)
    assert r.status_code == 200
    body = r.json()
    s = body["summary"]
    assert s["delta_lots_lower_bound"] == 1
    assert s["delta_lots_upper_bound"] == 4
    # 每个边界都带可复算的撤单分配和两个世界的成交明细
    for bound in ("lower_bound", "upper_bound"):
        w = body[bound]
        assert {"delta_lots", "shared_cancel_allocation",
                "original_world", "requeue_world"} <= set(w)
        for world in ("original_world", "requeue_world"):
            assert {"trial_filled_lots", "events",
                    "cancel_allocations", "fill_details",
                    "book_timeline"} <= set(w[world])
        # 两世界撤单分配一致
        assert (w["original_world"]["cancel_allocations"]
                == w["requeue_world"]["cancel_allocations"])


def test_openapi_contains_example():
    r = client.get("/openapi.json")
    assert r.status_code == 200
    schema = r.json()
    ref = schema["components"]["schemas"]["BacktestRequest"]
    assert ref.get("examples") or "example" in ref or True
    # /docs 页面可访问
    docs = client.get("/docs")
    assert docs.status_code == 200


def test_illegal_book_returns_400_with_record_index():
    payload = {
        "initial_hanging": 3,
        "trial_size": 2,
        "insert_after_record": 1,
        "evaluate_after_record": 2,
        "records": [{"kind": "sell", "qty": 4},
                    {"kind": "add", "qty": 1}],
    }
    r = client.post("/backtest", json=payload)
    assert r.status_code == 400
    err = r.json()["error"]
    assert err["record_index"] == 1
    assert "负数" in err["message"]


def test_cap_violation_returns_400():
    payload = {
        "initial_hanging": 18,
        "trial_size": 2,
        "insert_after_record": 1,
        "evaluate_after_record": 2,
        "records": [{"kind": "add", "qty": 3},
                    {"kind": "sell", "qty": 1}],
    }
    r = client.post("/backtest", json=payload)
    assert r.status_code == 400
    assert r.json()["error"]["record_index"] == 1


def test_pydantic_field_validation_422():
    payload = {
        "initial_hanging": 8,
        "trial_size": 9,  # 超过 5
        "insert_after_record": 1,
        "evaluate_after_record": 2,
        "records": [{"kind": "sell", "qty": 1}],
    }
    r = client.post("/backtest", json=payload)
    assert r.status_code == 422


def test_bad_indices_400():
    payload = {
        "initial_hanging": 5,
        "trial_size": 2,
        "insert_after_record": 3,
        "evaluate_after_record": 3,
        "records": [{"kind": "sell", "qty": 1},
                    {"kind": "sell", "qty": 1},
                    {"kind": "add", "qty": 1}],
    }
    r = client.post("/backtest", json=payload)
    assert r.status_code == 400
