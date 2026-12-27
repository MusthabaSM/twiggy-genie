"""Search remediation regressions with a seeded local catalogue and scripted model."""

import pytest
from fastapi.testclient import TestClient
from test_chat_stream import _build_test_app, _parse_sse_frames
from test_independent_agent_support import add, answer, call, scenario
from test_independent_agent_support import independent_db as independent_db
from test_independent_agent_support import lab as lab

from app.agent.providers.base import ProviderTextDelta, ProviderToolCalls
from app.agent.providers.mock import MockLLMProvider, MockTurnScript
from app.agent.search_intent import named_dish, restrict_result


def calls_started(events):
    return [event for event in events if event.type == "tool_call_start"]


@pytest.mark.parametrize(
    "request_text",
    [
        "Add two plates of pumpkin ramen under ₹500 without peanuts.",
        "Could I get pumpkin ramen for two within ₹499.99, without peanuts?",
        "I'd like to order two portions of pumpkin ramen under ₹500 without peanuts.",
    ],
)
@scenario
async def test_exact_miss_blocks_model_substitutions(lab, request_text):
    await lab.login()
    events = await lab.turn(
        request_text,
        MockTurnScript(
            events=(
                ProviderTextDelta(text="I found a different dish for you!"),
                ProviderToolCalls(
                    calls=(
                        call("search_restaurants", query="dosa", quantity=1),
                        call("search_restaurants"),
                        add(),
                    )
                ),
            )
        ),
    )
    started = calls_started(events)
    assert [event.tool_name for event in started] == ["search_restaurants"]
    assert started[0].sanitized_args["query"] == "pumpkin ramen"
    assert started[0].sanitized_args["quantity"] == 2
    assert "peanut" in started[0].sanitized_args["exclude_allergens"]
    assert events[-1].state == "AWAITING_CLARIFICATION"
    assert "pumpkin ramen" in answer(events) and "alternatives" in answer(events)
    assert "different dish" not in answer(events)
    assert lab.row().display_context_json["options"] == []
    assert (await lab.cart())["is_empty"]


@scenario
async def test_affirmative_followup_keeps_original_alternative_search_constraints(lab):
    await lab.login(budget=550)
    await lab.turn(
        "Find pumpkin ramen for two under ₹600 without peanuts",
        call("search_restaurants", cuisine="South Indian", max_spice_level=3),
    )
    events = await lab.turn(
        "Yes, please",
        (
            call(
                "search_restaurants",
                query="pumpkin ramen",
                quantity=1,
                max_spice_level=5,
            ),
            add(),
        ),
        "Here are more options.",
    )
    (search,) = calls_started(events)
    assert search.tool_name == "search_restaurants"
    assert search.sanitized_args.get("query") is None
    assert search.sanitized_args["quantity"] == 2
    assert search.sanitized_args["budget"] == "550.00"
    assert search.sanitized_args["cuisine"] == "South Indian"
    assert search.sanitized_args["max_spice_level"] == 3
    assert search.sanitized_args["exclude_allergens"] == ["peanut"]
    assert (await lab.cart())["is_empty"]


@pytest.mark.parametrize(
    "request_text",
    [
        "Order 10 masala dosas below ₹500.",
        "Could I get ten plates of masala dosa within ₹500?",
        "Find ten portions of vegetarian food within ₹500.",
        "Can I get 10 masala dosas within ₹500?",
    ],
)
@scenario
async def test_no_match_uses_mcp_quantity_and_effective_budget(lab, request_text):
    await lab.login(budget=400)
    events = await lab.turn(
        request_text,
        call("search_restaurants", quantity=1),
        "We can offer 10 plates at ₹350, or try with a larger budget.",
    )
    rendered = answer(events)
    assert calls_started(events)[0].sanitized_args["quantity"] == 10
    assert "10 portions" in rendered and "₹400.00 budget" in rendered
    assert "No open options" in rendered and "?" in rendered
    assert "₹350" not in rendered and "larger budget" not in rendered
    assert (await lab.cart())["is_empty"]


@pytest.mark.parametrize("quantity", [1, 2])
@scenario
async def test_only_relevant_earlier_allergen_filtered_options_survive(lab, quantity):
    await lab.login(budget=1200, diet="nonveg")
    events = await lab.turn(
        "Find South Indian food without peanuts",
        call("search_restaurants", query="dosa"),
        call("search_restaurants", query="phantom dosa", quantity=quantity),
        "Nothing matches.",
    )
    first, last = [event for event in events if event.type == "tool_call_result"]
    assert first.structured_data["restaurants"]
    options = lab.row().display_context_json["options"]
    if quantity == 1:
        assert options
        assert all("peanut" not in option["allergens"] for option in options)
        assert events[-1].state == "AWAITING_SELECTION"
        assert last.structured_data is None
        assert "narrower search" in answer(events)
        assert "allergen exclusions include peanut" in answer(events)
        assert options[0]["dish_id"] in answer(events)
    else:
        assert options == []
        assert events[-1].state == "AWAITING_CLARIFICATION"
        assert "narrower search" not in answer(events)


def test_saved_allergen_conflict_name_is_not_an_explanation(tmp_path, monkeypatch):
    model = MockLLMProvider()
    engine, _, app, _, _, _, _ = _build_test_app(tmp_path, monkeypatch, provider=model)
    try:
        model.enqueue(
            MockTurnScript(
                events=(
                    ProviderTextDelta(text="Here are your egg fried rice alternatives."),
                    ProviderToolCalls(calls=(call("search_restaurants", query="fried rice"),)),
                )
            )
        )
        with TestClient(app) as client:
            login = client.post(
                "/api/eval/token",
                json={"city": "Bengaluru", "diet": "nonveg", "allergens": ["egg"]},
            )
            assert login.status_code == 200
            response = client.post(
                "/api/chat/stream",
                headers={"Authorization": f"Bearer {login.json()['token']}"},
                json={"message": "I want egg fried rice"},
            )
            assert response.status_code == 200
            frames = _parse_sse_frames(response.text)
        text = "".join(frame["data"]["text"] for frame in frames if frame["event"] == "text_delta")
        assert "No open options for egg fried rice" in text
        assert "saved allergen exclusions include egg" in text
        assert "catalogue tags" in text and "guaranteed" not in text
        assert "Here are your egg fried rice alternatives" not in text
        assert "Would you like me to look for alternatives" in text
    finally:
        engine.dispose()


@pytest.mark.parametrize(
    "request_text",
    [
        "Add the first one",
        "Yes, please",
        "Show my cart",
        "Find vegetarian food",
        "Find masala dosa or similar options",
        "Order masala dosa from the usual restaurant",
        "Show me food without eggs",
    ],
)
def test_contextual_and_discovery_requests_are_not_pinned(request_text):
    assert named_dish(request_text) is None


def test_restaurant_name_match_does_not_verify_unrelated_dishes():
    result = {
        "restaurants": [
            {"name": "Pumpkin Ramen Cafe", "matching_dishes": [{"name": "Tofu Salad"}]},
        ],
        "total": 1,
    }
    filtered = restrict_result(result, "pumpkin ramen")
    assert filtered["restaurants"] == [] and filtered["total"] == 0
    assert result["restaurants"]
