"""Phase 5D.3.1 remediation tests: error metadata, budget wording, parity, concurrency, A-E."""

from __future__ import annotations

import asyncio
from decimal import Decimal
from uuid import UUID, uuid4

import httpx
from cryptography.fernet import Fernet
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.agent.constraints import extract_constraints, merge_constraints
from app.agent.contracts import ToolCallRequest
from app.agent.events import (
    ErrorEvent,
    OrderPlacedEvent,
    OrderPreviewEvent,
    ToolCallErrorEvent,
    ToolCallResultEvent,
)
from app.agent.mcp_client import McpToolClient, McpTransportError
from app.agent.orchestrator import GenieOrchestrator
from app.agent.providers.base import ProviderTextDelta, ProviderToolCalls
from app.agent.providers.mock import MockLLMProvider, MockTurnScript
from app.agent.state import ApprovalAction
from app.db import session as db_session
from app.db.base import Base
from app.main import create_app
from app.models import ChatMessage, ChatSession, Dish, DishAllergen, Order, Restaurant
from app.services.agent_store import (
    DatabaseQuotaLimiter,
    SqlAlchemyConversationStore,
    compute_chat_request_hash,
)
from app.services.approval_vault import FernetApprovalVault
from app.services.auth import rate_limiter
from app.services.seed import seed_database


def _setup_env(tmp_path, monkeypatch, name: str):
    db_file = tmp_path / f"{name}.db"
    engine = create_engine(
        f"sqlite:///{db_file.as_posix()}",
        connect_args={"check_same_thread": False},
        future=True,
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    with factory() as db:
        seed_database(db)
    monkeypatch.setattr(db_session, "SessionLocal", factory)
    rate_limiter.reset()
    key = Fernet.generate_key().decode("ascii")
    app = create_app()
    store = SqlAlchemyConversationStore(factory)
    vault = FernetApprovalVault(key=key)
    quota = DatabaseQuotaLimiter(factory, global_rpm=200, global_rpd=1000, user_rpm=100)
    return engine, factory, app, store, vault, quota, key


async def _create_eval_user(app, *, diet="veg", allergens=None, city="Bengaluru", budget=500):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8000"
    ) as client:
        r = await client.post(
            "/api/eval/token",
            json={
                "diet": diet,
                "allergens": allergens or [],
                "city": city,
                "budget": budget,
            },
        )
        assert r.status_code == 200
        tok = r.json()["token"]
        prof = await client.get("/api/profile", headers={"Authorization": f"Bearer {tok}"})
        assert prof.status_code == 200
        return tok, UUID(prof.json()["user_id"])


def _find_open_veg_dishes(
    factory,
    *,
    city="Bengaluru",
    min_price=Decimal("150.00"),
    max_price=Decimal("280.00"),
    count=2,
):
    with factory() as db:
        rows = db.execute(
            select(Dish, Restaurant)
            .join(Restaurant, Dish.restaurant_id == Restaurant.id)
            .where(
                Restaurant.city == city,
                Restaurant.is_open.is_(True),
                Dish.veg_type == "veg",
                Dish.price >= min_price,
                Dish.price <= max_price,
            )
            .order_by(Dish.price.asc(), Dish.id.asc())
        ).all()
        peanut_dish_ids = set(
            db.scalars(
                select(DishAllergen.dish_id).where(DishAllergen.allergen_code == "peanut")
            ).all()
        )
        picked = []
        seen_rest = set()
        for dish, rest in rows:
            if dish.id not in peanut_dish_ids and rest.id not in seen_rest:
                picked.append((dish.id, rest.id, Decimal(str(dish.price)), dish.name))
                seen_rest.add(rest.id)
            if len(picked) >= count:
                break
        assert len(picked) >= count
        return picked


def _build_orch(provider, app, store, vault, quota):
    return GenieOrchestrator(
        provider=provider,
        store=store,
        vault=vault,
        quota=quota,
        asgi_app=app,
        max_tool_iterations=6,
    )


def test_error_meta_cleared_on_same_turn_fallback_reload_and_restart(tmp_path, monkeypatch) -> None:
    engine, factory, app, store, vault, quota, key = _setup_env(
        tmp_path, monkeypatch, "err_fallback"
    )
    try:
        dish_id, rest_id, _price, _name = _find_open_veg_dishes(
            factory, max_price=Decimal("220.00"), count=1
        )[0]

        async def _run() -> None:
            async with app.router.lifespan_context(app):
                tok, uid = await _create_eval_user(
                    app, diet="veg", allergens=["peanut"], budget=300
                )
                provider = MockLLMProvider(
                    scripts=[
                        MockTurnScript(
                            events=[
                                ProviderToolCalls(
                                    calls=(
                                        ToolCallRequest(
                                            call_id="c1",
                                            name="add_to_cart",
                                            arguments={
                                                "dish_id": dish_id,
                                                "restaurant_id": rest_id,
                                                "mode": "increment",
                                                "quantity": 5,
                                            },
                                        ),
                                    )
                                )
                            ]
                        ),
                        MockTurnScript(
                            events=[
                                ProviderToolCalls(
                                    calls=(
                                        ToolCallRequest(
                                            call_id="c2",
                                            name="add_to_cart",
                                            arguments={
                                                "dish_id": dish_id,
                                                "restaurant_id": rest_id,
                                                "mode": "increment",
                                                "quantity": 1,
                                            },
                                        ),
                                    )
                                )
                            ]
                        ),
                        MockTurnScript(
                            events=[
                                ProviderTextDelta(
                                    text="I added 1 portion to stay within your budget."
                                )
                            ]
                        ),
                    ]
                )
                orch = _build_orch(provider, app, store, vault, quota)
                events = [
                    ev
                    async for ev in orch.run_turn(
                        user_id=uid,
                        bearer_token=tok,
                        user_message="Add 5 portions under ₹300, or fall back to 1",
                        profile_budget=Decimal("300.00"),
                    )
                ]
                event_summary = [
                    (e.type, getattr(e, "tool_name", None), getattr(e, "error_code", None))
                    for e in events
                ]
                assert any(isinstance(e, ToolCallErrorEvent) for e in events), event_summary
                assert any(
                    isinstance(e, ToolCallResultEvent) and e.tool_name == "add_to_cart"
                    for e in events
                ), event_summary
                conv_id = events[0].conversation_id

                # Reload from store — stale error_meta & unresolved_errors must NOT persist.
                detail = store.get_session_detail_safe(user_id=uid, conversation_id=conv_id)
                assistant = [m for m in detail["messages"] if m["role"] == "assistant"][-1]
                payload = assistant["structured_payload"] or {}
                assert "error_meta" not in payload
                assert "unresolved_errors" not in payload
                tool_activity = payload.get("tool_activity") or []
                assert len(tool_activity) == 2
                assert tool_activity[0]["status"] == "error"
                assert tool_activity[1]["status"] == "success"

                # Simulate process restart with fresh store, vault, and FastAPI app.
                restarted_store = SqlAlchemyConversationStore(factory)
                restarted = restarted_store.get_session_detail_safe(
                    user_id=uid, conversation_id=conv_id
                )
                restarted_assistant = [
                    m for m in restarted["messages"] if m["role"] == "assistant"
                ][-1]
                restarted_payload = restarted_assistant["structured_payload"] or {}
                assert "error_meta" not in restarted_payload
                assert "unresolved_errors" not in restarted_payload
                assert len(restarted_payload.get("tool_activity") or []) == 2

        asyncio.run(_run())
    finally:
        engine.dispose()


def test_error_meta_failure_then_failure_and_multiple_independent_tools(
    tmp_path, monkeypatch
) -> None:
    engine, factory, app, store, vault, quota, _key = _setup_env(tmp_path, monkeypatch, "err_multi")
    try:
        dish_id, rest_id, _price, _name = _find_open_veg_dishes(
            factory, max_price=Decimal("220.00"), count=1
        )[0]

        async def _run() -> None:
            async with app.router.lifespan_context(app):
                tok, uid = await _create_eval_user(
                    app, diet="veg", allergens=["peanut"], budget=300
                )

                # Case 1: Failure followed by another failure on the same tool -> latest kept.
                p_fail_fail = MockLLMProvider(
                    scripts=[
                        MockTurnScript(
                            events=[
                                ProviderToolCalls(
                                    calls=(
                                        ToolCallRequest(
                                            call_id="f1",
                                            name="add_to_cart",
                                            arguments={
                                                "dish_id": dish_id,
                                                "restaurant_id": rest_id,
                                                "mode": "increment",
                                                "quantity": 6,
                                            },
                                        ),
                                    )
                                )
                            ]
                        ),
                        MockTurnScript(
                            events=[
                                ProviderToolCalls(
                                    calls=(
                                        ToolCallRequest(
                                            call_id="f2",
                                            name="add_to_cart",
                                            arguments={
                                                "dish_id": "D9999",
                                                "mode": "increment",
                                                "quantity": 1,
                                            },
                                        ),
                                    )
                                )
                            ]
                        ),
                        MockTurnScript(events=[ProviderTextDelta(text="Could not add either.")]),
                    ]
                )
                orch1 = _build_orch(p_fail_fail, app, store, vault, quota)
                ev1 = [
                    ev
                    async for ev in orch1.run_turn(
                        user_id=uid,
                        bearer_token=tok,
                        user_message="Add 6 portions or dish D9999",
                        profile_budget=Decimal("300.00"),
                    )
                ]
                d1 = store.get_session_detail_safe(
                    user_id=uid, conversation_id=ev1[0].conversation_id
                )
                a1 = [m for m in d1["messages"] if m["role"] == "assistant"][-1]
                p1 = a1["structured_payload"]
                assert p1["error_meta"]["tool_name"] == "add_to_cart"
                assert p1["error_meta"]["code"] == "NOT_FOUND"
                assert len(p1["unresolved_errors"]) == 1

                # Case 2: Multiple independent failures, one resolved -> unrelated error kept.
                p_partial = MockLLMProvider(
                    scripts=[
                        MockTurnScript(
                            events=[
                                ProviderToolCalls(
                                    calls=(
                                        ToolCallRequest(
                                            call_id="m1",
                                            name="get_menu",
                                            arguments={"restaurant_id": "R999"},
                                        ),
                                        ToolCallRequest(
                                            call_id="m2",
                                            name="add_to_cart",
                                            arguments={
                                                "dish_id": dish_id,
                                                "restaurant_id": rest_id,
                                                "mode": "increment",
                                                "quantity": 5,
                                            },
                                        ),
                                    )
                                )
                            ]
                        ),
                        MockTurnScript(
                            events=[
                                ProviderToolCalls(
                                    calls=(
                                        ToolCallRequest(
                                            call_id="m3",
                                            name="add_to_cart",
                                            arguments={
                                                "dish_id": dish_id,
                                                "restaurant_id": rest_id,
                                                "mode": "increment",
                                                "quantity": 1,
                                            },
                                        ),
                                    )
                                )
                            ]
                        ),
                        MockTurnScript(
                            events=[
                                ProviderTextDelta(
                                    text="Added 1 portion, but menu R999 was not found."
                                )
                            ]
                        ),
                    ]
                )
                orch2 = _build_orch(p_partial, app, store, vault, quota)
                ev2 = [
                    ev
                    async for ev in orch2.run_turn(
                        user_id=uid,
                        bearer_token=tok,
                        user_message="Check R999 menu and add 5 or 1 portion",
                        profile_budget=Decimal("300.00"),
                    )
                ]
                d2 = store.get_session_detail_safe(
                    user_id=uid, conversation_id=ev2[0].conversation_id
                )
                a2 = [m for m in d2["messages"] if m["role"] == "assistant"][-1]
                p2 = a2["structured_payload"]
                assert [e["tool_name"] for e in p2["unresolved_errors"]] == ["get_menu"]
                assert p2["error_meta"]["tool_name"] == "get_menu"
                assert len(p2["tool_activity"]) == 3

                # Case 3: Two independent unresolved tool failures -> both retained.
                p_both = MockLLMProvider(
                    scripts=[
                        MockTurnScript(
                            events=[
                                ProviderToolCalls(
                                    calls=(
                                        ToolCallRequest(
                                            call_id="b1",
                                            name="get_menu",
                                            arguments={"restaurant_id": "R999"},
                                        ),
                                        ToolCallRequest(
                                            call_id="b2",
                                            name="add_to_cart",
                                            arguments={
                                                "dish_id": "D9999",
                                                "mode": "increment",
                                                "quantity": 1,
                                            },
                                        ),
                                    )
                                )
                            ]
                        ),
                        MockTurnScript(events=[ProviderTextDelta(text="Both lookups failed.")]),
                    ]
                )
                orch3 = _build_orch(p_both, app, store, vault, quota)
                ev3 = [
                    ev
                    async for ev in orch3.run_turn(
                        user_id=uid,
                        bearer_token=tok,
                        user_message="Check R999 and add D9999",
                        profile_budget=Decimal("300.00"),
                    )
                ]
                d3 = store.get_session_detail_safe(
                    user_id=uid, conversation_id=ev3[0].conversation_id
                )
                a3 = [m for m in d3["messages"] if m["role"] == "assistant"][-1]
                p3 = a3["structured_payload"]
                assert [e["tool_name"] for e in p3["unresolved_errors"]] == [
                    "get_menu",
                    "add_to_cart",
                ]

        asyncio.run(_run())
    finally:
        engine.dispose()


def test_budget_language_strict_under_inclusive_and_profile_override(tmp_path, monkeypatch) -> None:
    strict = extract_constraints("Find something spicy under ₹300")
    assert strict.budget == Decimal("299.99")
    assert strict.requested_budget == Decimal("300.00")
    assert strict.budget_strict_under is True

    merged_strict = merge_constraints({}, strict, profile_budget=Decimal("500.00"))
    assert merged_strict["budget"] == "299.99"
    assert merged_strict["requested_budget"] == "300.00"
    assert merged_strict["budget_strict_under"] is True

    incl = extract_constraints("Budget up to ₹300")
    assert incl.budget == Decimal("300.00")
    assert incl.requested_budget == Decimal("300.00")
    assert incl.budget_strict_under is False

    merged_incl = merge_constraints({}, incl, profile_budget=Decimal("500.00"))
    assert merged_incl["budget"] == "300.00"
    assert merged_incl["requested_budget"] == "300.00"
    assert merged_incl["budget_strict_under"] is False

    # Tighter profile cap overrides "under ₹300" truthfully without claiming "under ₹300".
    merged_capped = merge_constraints({}, strict, profile_budget=Decimal("250.00"))
    assert merged_capped["budget"] == "250.00"
    assert merged_capped["requested_budget"] == "250.00"
    assert merged_capped["budget_strict_under"] is False

    engine, factory, app, store, vault, quota, _key = _setup_env(
        tmp_path, monkeypatch, "budget_lang"
    )
    try:
        dish_id, rest_id, _price, _name = _find_open_veg_dishes(
            factory, max_price=Decimal("290.00"), count=1
        )[0]

        async def _run() -> None:
            async with app.router.lifespan_context(app):
                tok, uid = await _create_eval_user(
                    app, diet="veg", allergens=["peanut"], budget=500
                )
                provider = MockLLMProvider(
                    scripts=[
                        MockTurnScript(
                            events=[
                                ProviderToolCalls(
                                    calls=(
                                        ToolCallRequest(
                                            call_id="b_err",
                                            name="add_to_cart",
                                            arguments={
                                                "dish_id": dish_id,
                                                "restaurant_id": rest_id,
                                                "mode": "increment",
                                                "quantity": 5,
                                            },
                                        ),
                                    )
                                )
                            ]
                        ),
                        MockTurnScript(events=[ProviderTextDelta(text="That exceeds your limit.")]),
                    ]
                )
                orch = _build_orch(provider, app, store, vault, quota)
                events = [
                    ev
                    async for ev in orch.run_turn(
                        user_id=uid,
                        bearer_token=tok,
                        user_message="Add 5 portions under ₹300",
                        profile_budget=Decimal("500.00"),
                    )
                ]
                err_ev = next(e for e in events if isinstance(e, ToolCallErrorEvent))
                assert err_ev.error_code == "BUDGET_EXCEEDED"
                assert err_ev.details is not None
                assert err_ev.details["budget"] == "299.99"
                assert err_ev.details["requested_budget"] == "300.00"
                assert err_ev.details["budget_strict_under"] is True

        asyncio.run(_run())
    finally:
        engine.dispose()


def test_rest_cart_mutations_enforce_guardrails_and_invalidate_confirmation(
    tmp_path, monkeypatch
) -> None:
    engine, factory, app, _store, _vault, _quota, _key = _setup_env(
        tmp_path, monkeypatch, "rest_parity"
    )
    try:
        with factory() as db:
            # Find one open veg dish with no peanut allergen under ₹220, one closed restaurant dish,
            # and one nonveg dish to confirm REST cannot bypass any guardrail.
            d1, r1, p1, _ = _find_open_veg_dishes(factory, max_price=Decimal("220.00"), count=1)[0]
            other_open = db.execute(
                select(Dish, Restaurant)
                .join(Restaurant, Dish.restaurant_id == Restaurant.id)
                .where(
                    Restaurant.city == "Bengaluru",
                    Restaurant.is_open.is_(True),
                    Restaurant.id != r1,
                    Dish.veg_type == "veg",
                    Dish.price <= Decimal("200.00"),
                )
            ).first()
            closed_dish = db.execute(
                select(Dish, Restaurant)
                .join(Restaurant, Dish.restaurant_id == Restaurant.id)
                .where(Restaurant.is_open.is_(False))
            ).first()
            nonveg_dish = db.execute(
                select(Dish, Restaurant)
                .join(Restaurant, Dish.restaurant_id == Restaurant.id)
                .where(
                    Restaurant.city == "Bengaluru",
                    Restaurant.is_open.is_(True),
                    Dish.veg_type == "nonveg",
                )
            ).first()
            assert other_open and closed_dish and nonveg_dish
            d_other = other_open[0].id
            d_closed = closed_dish[0].id
            d_nonveg = nonveg_dish[0].id

        async def _run() -> None:
            async with app.router.lifespan_context(app):
                tok, _uid = await _create_eval_user(
                    app, diet="veg", allergens=["peanut"], budget=500
                )
                headers = {"Authorization": f"Bearer {tok}"}

                # Seed cart with tighter order-specific constraints through genuine MCP add_to_cart.
                async with McpToolClient(
                    bearer_token=tok,
                    asgi_app=app,
                    base_url="http://127.0.0.1:8000",
                    timeout_seconds=10.0,
                ) as mcp:
                    res = await mcp.call_tool(
                        "add_to_cart",
                        {
                            "dish_id": d1,
                            "restaurant_id": r1,
                            "mode": "set",
                            "quantity": 1,
                            "budget": "299.99",
                        },
                    )
                    assert res.ok

                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8000"
                ) as client:
                    # Preview creates a valid confirmation bound to cart version 1.
                    prev = await client.post("/api/orders/preview", headers=headers)
                    assert prev.status_code == 200
                    conf_id = prev.json()["confirmation_id"]
                    prev_ver = prev.json()["cart_version"]

                    # PATCH cannot bypass persisted ₹299.99 order budget.
                    over_qty = max(2, int((Decimal("300.00") // p1) + 2))
                    r_budget = await client.patch(
                        f"/api/cart/items/{d1}", json={"quantity": over_qty}, headers=headers
                    )
                    assert r_budget.status_code == 409
                    assert r_budget.json()["error"]["code"] == "BUDGET_EXCEEDED"

                    # PATCH cannot bypass closed restaurant, diet, or single-restaurant rule.
                    r_closed = await client.patch(
                        f"/api/cart/items/{d_closed}", json={"quantity": 1}, headers=headers
                    )
                    assert r_closed.status_code == 409
                    assert r_closed.json()["error"]["code"] == "CLOSED_RESTAURANT"

                    r_diet = await client.patch(
                        f"/api/cart/items/{d_nonveg}", json={"quantity": 1}, headers=headers
                    )
                    assert r_diet.status_code == 409

                    r_cross = await client.post(
                        "/api/cart/items",
                        json={"dish_id": d_other, "mode": "increment", "quantity": 1},
                        headers=headers,
                    )
                    assert r_cross.status_code == 409
                    assert r_cross.json()["error"]["code"] == "CROSS_RESTAURANT_CART"

                    # DELETE bumps Cart.version and invalidates prior confirmation.
                    r_del = await client.delete(f"/api/cart/items/{d1}", headers=headers)
                    assert r_del.status_code == 200
                    assert r_del.json()["cart"]["version"] > prev_ver

                    r_place_stale = await client.post(
                        "/api/orders/place",
                        json={"confirmation_id": conf_id},
                        headers=headers,
                    )
                    assert r_place_stale.status_code == 409

                    # Re-add, preview, clear via POST mode=clear -> confirmation invalidated.
                    r_add2 = await client.post(
                        "/api/cart/items",
                        json={"dish_id": d1, "mode": "set", "quantity": 1},
                        headers=headers,
                    )
                    assert r_add2.status_code == 200
                    prev2 = await client.post("/api/orders/preview", headers=headers)
                    assert prev2.status_code == 200
                    conf_id2 = prev2.json()["confirmation_id"]
                    r_clear = await client.post(
                        "/api/cart/items", json={"mode": "clear"}, headers=headers
                    )
                    assert r_clear.status_code == 200
                    assert r_clear.json()["cart"]["is_empty"] is True
                    r_place_after_clear = await client.post(
                        "/api/orders/place",
                        json={"confirmation_id": conf_id2},
                        headers=headers,
                    )
                    assert r_place_after_clear.status_code == 409

        asyncio.run(_run())
    finally:
        engine.dispose()


def test_controlled_network_failures_scenarios_a_through_e(tmp_path, monkeypatch) -> None:
    engine, factory, app, store, vault, quota, key = _setup_env(tmp_path, monkeypatch, "net_ae")
    try:
        (d1, r1, _p1, _n1), (d2, r2, _p2, _n2) = _find_open_veg_dishes(
            factory, max_price=Decimal("250.00"), count=2
        )

        def _order_count(uid: UUID) -> int:
            with factory() as db:
                return len(db.scalars(select(Order).where(Order.user_id == uid)).all())

        async def _prepare_preview(uid: UUID, tok: str, dish_id: str, rest_id: str):
            async with McpToolClient(
                bearer_token=tok,
                asgi_app=app,
                base_url="http://127.0.0.1:8000",
                timeout_seconds=10.0,
            ) as mcp:
                add_res = await mcp.call_tool(
                    "add_to_cart",
                    {"dish_id": dish_id, "restaurant_id": rest_id, "mode": "set", "quantity": 1},
                )
                assert add_res.ok
            p = MockLLMProvider(
                scripts=[
                    MockTurnScript(
                        events=[
                            ProviderToolCalls(
                                calls=(
                                    ToolCallRequest(
                                        call_id="prev_1", name="preview_order", arguments={}
                                    ),
                                )
                            )
                        ]
                    )
                ]
            )
            orch = _build_orch(p, app, store, vault, quota)
            events = [
                ev
                async for ev in orch.run_turn(
                    user_id=uid,
                    bearer_token=tok,
                    user_message="preview my order",
                    profile_budget=Decimal("500.00"),
                )
            ]
            pev = next(e for e in events if isinstance(e, OrderPreviewEvent))
            return pev.conversation_id, pev.preview.preview_ref, pev.total

        async def _run() -> None:
            async with app.router.lifespan_context(app):
                # Scenario A: Transport failure BEFORE place_order reaches backend -> 0 orders.
                tok_a, uid_a = await _create_eval_user(app, budget=500)
                conv_a, pref_a, _tot_a = await _prepare_preview(uid_a, tok_a, d1, r1)

                class _FailBeforePlaceMcp(McpToolClient):
                    async def call_tool(self, name, arguments, *, tool_call_id=None):
                        if name == "place_order":
                            raise McpTransportError("simulated pre-commit drop")
                        return await super().call_tool(name, arguments, tool_call_id=tool_call_id)

                orch_a = GenieOrchestrator(
                    provider=MockLLMProvider(scripts=[]),
                    mcp_client_factory=lambda tok: _FailBeforePlaceMcp(
                        bearer_token=tok,
                        asgi_app=app,
                        base_url="http://127.0.0.1:8000",
                        timeout_seconds=10.0,
                    ),
                    store=store,
                    vault=vault,
                    quota=quota,
                )
                evs_a = [
                    ev
                    async for ev in orch_a.run_turn(
                        user_id=uid_a,
                        bearer_token=tok_a,
                        conversation_id=conv_a,
                        approval_action=ApprovalAction(type="confirm_order", preview_ref=pref_a),
                        profile_budget=Decimal("500.00"),
                    )
                ]
                assert any(isinstance(e, ErrorEvent) for e in evs_a)
                assert _order_count(uid_a) == 0

                # Scenario B: Real DB commit inside place_order, response lost before return.
                tok_b, uid_b = await _create_eval_user(app, budget=500)
                conv_b, pref_b, _tot_b = await _prepare_preview(uid_b, tok_b, d1, r1)
                req_id_b = f"apr_{uuid4().hex[:12]}"
                req_hash_b = compute_chat_request_hash(
                    conversation_id=conv_b,
                    message=None,
                    approval_action={"type": "confirm_order", "preview_ref": str(pref_b)},
                )
                claim_b = store.claim_request_id(
                    user_id=uid_b,
                    client_request_id=req_id_b,
                    request_hash=req_hash_b,
                    lease_seconds=60.0,
                )
                assert claim_b.outcome == "acquired"
                store.mark_request_mutating(
                    user_id=uid_b,
                    client_request_id=req_id_b,
                    request_hash=req_hash_b,
                    attempt_token=claim_b.attempt_token,
                )

                class _PostCommitDropMcp(McpToolClient):
                    async def call_tool(self, name, arguments, *, tool_call_id=None):
                        res = await super().call_tool(name, arguments, tool_call_id=tool_call_id)
                        if name == "place_order" and res.ok:
                            raise McpTransportError("simulated post-commit drop")
                        return res

                orch_b = GenieOrchestrator(
                    provider=MockLLMProvider(scripts=[]),
                    mcp_client_factory=lambda tok: _PostCommitDropMcp(
                        bearer_token=tok,
                        asgi_app=app,
                        base_url="http://127.0.0.1:8000",
                        timeout_seconds=10.0,
                    ),
                    store=store,
                    vault=vault,
                    quota=quota,
                )
                evs_b = [
                    ev
                    async for ev in orch_b.run_turn(
                        user_id=uid_b,
                        bearer_token=tok_b,
                        conversation_id=conv_b,
                        approval_action=ApprovalAction(type="confirm_order", preview_ref=pref_b),
                        profile_budget=Decimal("500.00"),
                    )
                ]
                assert any(isinstance(e, ErrorEvent) for e in evs_b)
                assert _order_count(uid_b) == 1
                store.finalize_request_id(
                    user_id=uid_b,
                    client_request_id=req_id_b,
                    request_hash=req_hash_b,
                    status="failed_uncertain",
                    attempt_token=claim_b.attempt_token,
                    error_code="REQUEST_OUTCOME_UNCERTAIN",
                    conversation_id=conv_b,
                )
                # Duplicate replay must report uncertain without placing a second order.
                reclaim_b = store.claim_request_id(
                    user_id=uid_b,
                    client_request_id=req_id_b,
                    request_hash=req_hash_b,
                    lease_seconds=60.0,
                )
                assert reclaim_b.outcome == "uncertain"
                assert _order_count(uid_b) == 1

                # Scenario C & D: Interrupted SSE right after order_placed + simulated restart.
                tok_c, uid_c = await _create_eval_user(app, budget=500)
                conv_c, pref_c, _tot_c = await _prepare_preview(uid_c, tok_c, d1, r1)
                orch_c = _build_orch(MockLLMProvider(scripts=[]), app, store, vault, quota)
                gen_c = orch_c.run_turn(
                    user_id=uid_c,
                    bearer_token=tok_c,
                    conversation_id=conv_c,
                    approval_action=ApprovalAction(type="confirm_order", preview_ref=pref_c),
                    profile_budget=Decimal("500.00"),
                )
                placed_ev = None
                async for ev in gen_c:
                    if isinstance(ev, OrderPlacedEvent):
                        placed_ev = ev
                        break  # Simulate SSE drop right after order_placed before done.
                await gen_c.aclose()
                assert placed_ev is not None
                assert _order_count(uid_c) == 1

                # Scenario D: Restarted store sees persisted active_order_id and no pending preview.
                restarted_store = SqlAlchemyConversationStore(factory)
                det_c = restarted_store.get_session_detail_safe(
                    user_id=uid_c, conversation_id=conv_c
                )
                assert det_c["active_order_id"] == str(placed_ev.order_id)
                assert det_c["pending_preview"] is None

                # Confirm a second attempt with the old preview_ref cannot create a duplicate.
                restarted_orch = _build_orch(
                    MockLLMProvider(scripts=[]),
                    app,
                    restarted_store,
                    FernetApprovalVault(key),
                    quota,
                )
                replay_c = [
                    ev
                    async for ev in restarted_orch.run_turn(
                        user_id=uid_c,
                        bearer_token=tok_c,
                        conversation_id=conv_c,
                        approval_action=ApprovalAction(type="confirm_order", preview_ref=pref_c),
                        profile_budget=Decimal("500.00"),
                    )
                ]
                assert any(isinstance(e, ErrorEvent) for e in replay_c)
                assert _order_count(uid_c) == 1

                # Scenario E: Concurrent unrelated order from another restaurant is distinguishable.
                tok_e, uid_e = await _create_eval_user(app, budget=500)
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8000"
                ) as client:
                    hdr = {"Authorization": f"Bearer {tok_e}"}
                    assert (
                        await client.post(
                            "/api/cart/items",
                            json={"dish_id": d2, "mode": "set", "quantity": 1},
                            headers=hdr,
                        )
                    ).status_code == 200
                    pv_other = await client.post("/api/orders/preview", headers=hdr)
                    assert pv_other.status_code == 200
                    pl_other = await client.post(
                        "/api/orders/place",
                        json={"confirmation_id": pv_other.json()["confirmation_id"]},
                        headers=hdr,
                    )
                    assert pl_other.status_code == 201
                    orders_e = (await client.get("/api/orders", headers=hdr)).json()["orders"]
                    assert len(orders_e) == 1
                    assert orders_e[0]["restaurant"]["id"] == r2
                    assert orders_e[0]["restaurant"]["id"] != r1
                    assert _order_count(uid_e) == 1

                # Verify active turn lease blocks overlapping concurrent writes.
                with factory() as db:
                    sess = db.scalar(select(ChatSession).where(ChatSession.id == conv_c))
                    assert sess is not None
                    assert sess.active_turn_id is None
                held_turn = uuid4()
                new_ver = store.acquire_turn_lease(
                    user_id=uid_c,
                    conversation_id=conv_c,
                    turn_id=held_turn,
                    lease_seconds=60.0,
                )
                assert new_ver >= 1
                try:
                    store.acquire_turn_lease(
                        user_id=uid_c,
                        conversation_id=conv_c,
                        turn_id=uuid4(),
                        lease_seconds=60.0,
                    )
                    raise AssertionError("Expected TURN_CONFLICT")
                except Exception as exc:
                    assert getattr(exc, "code", None) == "TURN_CONFLICT"
                store.release_turn_lease_on_error(
                    user_id=uid_c, conversation_id=conv_c, turn_id=held_turn
                )
                with factory() as db:
                    msgs = db.scalars(select(ChatMessage).where(ChatMessage.session_id == conv_c))
                    assert len(list(msgs)) >= 1

        asyncio.run(_run())
    finally:
        engine.dispose()
