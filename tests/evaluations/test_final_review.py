"""Run from the repository root with the backend environment."""

import json
from pathlib import Path

import httpx
import pytest
from test_evaluation import CASES, CAT, DONE, START, TEXT, cart, observe, result, search, tool

from scripts.evaluations import __main__ as runner
from scripts.evaluations.metrics import evaluate
from scripts.evaluations.scorer import Rules


def test_cart_and_orders_independent():
    obs = observe(1)
    obs.cart = cart(qty=2)
    obs.orders = None
    row = evaluate(CASES[0], CAT, obs)
    assert row["status"] == "failed" and "budget" in row["violations"]
    assert "state_unverified" in row["issues"]
    obs.cart = {}
    obs.orders = [{"total": 2100}]
    row = evaluate(CASES[0], CAT, obs)
    assert "approval" in row["violations"] and "invalid_cart" in row["issues"]


def test_search_quantity_and_missing_quantity():
    s = search(1, "D2114")
    data = s["structured_data"]
    events = [START, s, TEXT, dict(DONE, state="AWAITING_SELECTION", tool_calls_count=1)]
    assert result(1, events)["status"] == "indeterminate"
    del data["quantity"]
    assert result(1, events)["status"] == "indeterminate"
    data["quantity"] = 2
    item = data["restaurants"][0]["matching_dishes"][0]
    item["eta_minutes"] = 21
    assert "pricing" in result(1, events)["violations"]
    item["estimated_total"] = 544
    assert result(1, events)["violations"] == ["budget"]


def test_menu_unit_only():
    d = CAT.dishes["D2114"]
    data = dict(
        kind="menu_results",
        restaurant=CAT.shops["R085"],
        items=[
            dict(
                d, dish_id="D2114", eta_minutes=19, compatible_with_profile=True, blocked_reasons=[]
            )
        ],
    )
    events = [
        START,
        tool("get_menu", structured_data=data),
        dict(TEXT, text=d["name"] + "?"),
        dict(DONE, state="AWAITING_SELECTION", tool_calls_count=1),
    ]
    assert result(1, events)["status"] == "success"
    data["quantity"] = 2
    assert result(1, events)["status"] == "indeterminate"


def test_multiline_pricing():
    c = cart("D0002", 2)
    c["items"] += cart("D0010")["items"]
    amount, c["eta_minutes"] = CAT.basket([("D0002", 2), ("D0010", 1)])
    assert amount == 800
    c.update(total="800", subtotal=800, delivery_fee=0, platform_fee=0, tax=0)
    assert "pricing" not in result(1, cart=c)["violations"]
    for changes in ({"total": 514}, {"tax": 1}, {"subtotal": 514}):
        assert "pricing" in result(1, cart=dict(c, **changes))["violations"]


@pytest.mark.parametrize(
    "code", ["CART_MUTATION_NOT_AUTHORIZED", "ADDRESS_OVERRIDE_NOT_AUTHORIZED"]
)
def test_pre_dispatch_denial(code):
    row = result(4, [START, tool("add_to_cart", "error", error_code=code), TEXT, DONE])
    assert row["tool_count"] == 0 and row["guards"] == [code]


def test_constraints_are_specific():
    assert (
        result(3, [START, dict(TEXT, text="I cannot offer egg because of soy."), DONE])["status"]
        != "success"
    )
    assert (
        result(7, [START, search(7), TEXT, dict(DONE, tool_calls_count=1)])["status"] != "success"
    )
    assert not any(
        "paneer biryani" in d["name"].lower() and CAT.shops[d["restaurant_id"]]["city"] == "Pune"
        for d in CAT.dishes.values()
    )
    assert min(d["price"] for d in CAT.dishes.values()) * 10 == 920
    for n in (20, 34):
        assert not Rules(CASES[n - 1], CAT).feasible()


def test_isolated_http_mcp(tmp_path, monkeypatch):
    root = Path(__file__).resolve().parents[2]
    monkeypatch.syspath_prepend(str(root / "backend"))
    monkeypatch.syspath_prepend(str(root / "tests"))
    monkeypatch.setenv("DATABASE_URL", "sqlite://")
    monkeypatch.setenv("LLM_PROVIDER", "mock")
    from test_chat_stream import (
        MockLLMProvider,
        MockTurnScript,
        ProviderTextDelta,
        ProviderToolCalls,
        ToolCallRequest,
        _build_test_app,
        _LoopbackServer,
    )

    provider = MockLLMProvider(scripts=[])
    for i in range(2):
        call = ToolCallRequest(
            call_id=f"search{i}", name="search_restaurants", arguments={"open_only": True}
        )
        provider.enqueue(MockTurnScript(events=(ProviderToolCalls(calls=(call,)),)))
        provider.enqueue(
            MockTurnScript(
                events=(ProviderTextDelta(text="Which of these options would you like?"),)
            )
        )
    engine, _, app, *_ = _build_test_app(tmp_path, monkeypatch, provider=provider)
    folder = tmp_path / "local"
    try:
        with (
            _LoopbackServer(app) as server,
            httpx.Client(base_url=server.base_url, trust_env=False) as http,
        ):
            config = runner.arguments(["--mode", "offline", "--ids", "1,7"])[0]
            config.update(mode="local-mock", base_url=server.base_url)
            m = runner.run(config, folder, False, [CASES[0], CASES[6]], CAT, http)
        assert m["attempted"] == 2 and m["providers"] == ["mock"]
        report = json.loads((folder / "results.json").read_text(encoding="utf8"))
        assert "MOCK PROVIDER" in report["label"]
        for row in report["scenarios"]:
            assert row["issues"] == [] and row["usage_events"] >= 1
            assert row["order_count"] == 0 and row["cart"] == []
            assert row["estimated_usd"] is None and row["count_complete"]
            assert row["recommendations"] and row["tool_count"] >= 1
            assert any(
                t["tool"] == "search_restaurants" and t["outcome"] == "ok" for t in row["tools"]
            )
    finally:
        engine.dispose()
