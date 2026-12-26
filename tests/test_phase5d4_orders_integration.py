"""Phase 5D.4 order history, lifecycle, tracking, cancellation & Genie/MCP integration tests."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from decimal import Decimal
from uuid import UUID

import httpx
from cryptography.fernet import Fernet
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.agent.constraints import is_cancel_order_intent, is_track_intent
from app.agent.events import OrderPlacedEvent
from app.agent.orchestrator import GenieOrchestrator
from app.agent.providers.base import ProviderTextDelta, ProviderToolCalls
from app.agent.providers.mock import MockLLMProvider, MockTurnScript
from app.agent.state import ApprovalAction
from app.core.auth import authenticate_access_token
from app.core.config import settings
from app.db import session as db_session
from app.db.base import Base
from app.main import create_app
from app.models import ChatMessage, Dish, DishAllergen, Order, Restaurant
from app.schemas.cart import CartMutationInput
from app.schemas.checkout import PlaceOrderInput
from app.services.agent_store import DatabaseQuotaLimiter, SqlAlchemyConversationStore
from app.services.approval_vault import FernetApprovalVault
from app.services.auth import rate_limiter
from app.services.cart import add_to_cart
from app.services.checkout import place_order, preview_order
from app.services.orders import cancel_order, get_database_now, list_orders, track_order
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
    return engine, factory, app, store, vault, quota


async def _create_eval_user(app, *, city="Bengaluru", budget=5000):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8000"
    ) as client:
        r = await client.post(
            "/api/eval/token",
            json={"diet": "veg", "allergens": ["peanut"], "city": city, "budget": budget},
        )
        assert r.status_code == 200
        tok = r.json()["token"]
        prof = await client.get("/api/profile", headers={"Authorization": f"Bearer {tok}"})
        assert prof.status_code == 200
        return tok, UUID(prof.json()["user_id"])


def _pick_veg_dish(factory):
    with factory() as db:
        peanuts = set(
            db.scalars(
                select(DishAllergen.dish_id).where(DishAllergen.allergen_code == "peanut")
            ).all()
        )
        rows = db.execute(
            select(Dish, Restaurant)
            .join(Restaurant, Dish.restaurant_id == Restaurant.id)
            .where(
                Restaurant.city == "Bengaluru",
                Restaurant.is_open.is_(True),
                Dish.veg_type == "veg",
                Dish.price >= Decimal("150.00"),
                Dish.price <= Decimal("350.00"),
            )
            .order_by(Dish.price.asc(), Dish.id.asc())
        ).all()
        for dish, rest in rows:
            if dish.id not in peanuts:
                return dish.id, rest.id, Decimal(str(dish.price)), dish.name, rest.name
    raise AssertionError("No veg dish found")


def _place_order_direct(factory, token: str, dish_id: str, quantity: int = 1) -> UUID:
    with factory() as db:
        user = authenticate_access_token(token, db)
        add_to_cart(db, user, CartMutationInput(dish_id=dish_id, quantity=quantity, mode="set"))
        db.commit()
        prev = preview_order(db, user)
        db.commit()
        placed = place_order(db, user, PlaceOrderInput(confirmation_id=str(prev.confirmation_id)))
        db.commit()
        return UUID(str(placed.order_id))


def test_order_history_lifecycle_immutability_and_cancellation_boundaries(tmp_path, monkeypatch):
    engine, factory, app, _, _, _ = _setup_env(tmp_path, monkeypatch, "orders_lifecycle")
    try:

        async def _run():
            async with app.router.lifespan_context(app):
                tok_a, _ = await _create_eval_user(app)
                tok_b, _ = await _create_eval_user(app)
                dish_id, _, orig_price, orig_dish_name, _ = _pick_veg_dish(factory)

                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8000"
                ) as client:
                    # Empty history
                    r_empty = await client.get(
                        "/api/orders", headers={"Authorization": f"Bearer {tok_a}"}
                    )
                    assert r_empty.status_code == 200
                    assert r_empty.json() == {"orders": [], "total": 0}

                    # Invalid UUID -> 422
                    r_bad = await client.get(
                        "/api/orders/not-a-uuid", headers={"Authorization": f"Bearer {tok_a}"}
                    )
                    assert r_bad.status_code == 422
                    assert r_bad.json()["error"]["code"] == "INVALID_ORDER_ID"

                    # Reason > 250 chars -> 422
                    oid_1 = _place_order_direct(factory, tok_a, dish_id, quantity=1)
                    r_long = await client.post(
                        f"/api/orders/{oid_1}/cancel",
                        json={"reason": "x" * 251},
                        headers={"Authorization": f"Bearer {tok_a}"},
                    )
                    assert r_long.status_code == 422

                    # Cross-user view & cancel -> identical 404 ORDER_NOT_FOUND
                    r_fb = await client.get(
                        f"/api/orders/{oid_1}", headers={"Authorization": f"Bearer {tok_b}"}
                    )
                    assert r_fb.status_code == 404
                    assert r_fb.json()["error"]["code"] == "ORDER_NOT_FOUND"
                    r_cb = await client.post(
                        f"/api/orders/{oid_1}/cancel",
                        headers={"Authorization": f"Bearer {tok_b}"},
                    )
                    assert r_cb.status_code == 404
                    assert r_cb.json()["error"]["code"] == "ORDER_NOT_FOUND"

                # Mutate dish name/price after checkout -> historical snapshot stays intact!
                with factory() as db, db.begin():
                    d = db.get(Dish, dish_id)
                    assert d is not None
                    d.name = "Renamed Later Dish"
                    d.price = Decimal("999.00")

                with factory() as db:
                    user_a = authenticate_access_token(tok_a, db)
                    base_now = get_database_now(db)
                    t0 = track_order(db, user_a, oid_1, now=base_now)
                    assert t0.status == "PLACED"
                    assert t0.can_cancel is True
                    assert t0.items[0].dish_name == orig_dish_name
                    assert t0.items[0].unit_price == orig_price
                    assert len(t0.timeline) == 1

                    # Delayed jump directly past OUT_FOR_DELIVERY inserts intermediate rows once.
                    t_deliv = track_order(
                        db,
                        user_a,
                        oid_1,
                        now=base_now
                        + timedelta(seconds=settings.order_stage_seconds_delivered + 5),
                    )
                    assert t_deliv.status == "DELIVERED"
                    assert t_deliv.is_terminal is True
                    assert t_deliv.can_cancel is False
                    assert [e.status for e in t_deliv.timeline] == [
                        "PLACED",
                        "ACCEPTED",
                        "PREPARING",
                        "OUT_FOR_DELIVERY",
                        "DELIVERED",
                    ]
                    # Backward clock never regresses or duplicates events.
                    t_back = track_order(db, user_a, oid_1, now=base_now)
                    assert t_back.status == "DELIVERED"
                    assert len(t_back.timeline) == 5

                    # Place second order and test PREPARING boundary blocks cancellation.
                    oid_2 = _place_order_direct(factory, tok_a, dish_id, quantity=1)
                    try:
                        cancel_order(
                            db,
                            user_a,
                            oid_2,
                            reason="Too late",
                            now=base_now
                            + timedelta(seconds=settings.order_stage_seconds_preparing + 2),
                        )
                        raise AssertionError("Expected CANCELLATION_NOT_ELIGIBLE")
                    except Exception as exc:
                        assert getattr(exc, "code", None) == "CANCELLATION_NOT_ELIGIBLE"

                    # Place third order and cancel during ACCEPTED window.
                    oid_3 = _place_order_direct(factory, tok_a, dish_id, quantity=1)
                    t_acc = track_order(
                        db,
                        user_a,
                        oid_3,
                        now=base_now + timedelta(seconds=settings.order_stage_seconds_accepted + 2),
                    )
                    assert t_acc.status == "ACCEPTED"
                    assert t_acc.can_cancel is True
                    cancelled = cancel_order(
                        db,
                        user_a,
                        oid_3,
                        reason="Changed plans",
                        now=base_now + timedelta(seconds=settings.order_stage_seconds_accepted + 5),
                    )
                    assert cancelled.status == "CANCELLED"
                    assert "no payment" in cancelled.refund_note.lower()
                    assert cancelled.reason == "Changed plans"

                    # Duplicate cancel -> ALREADY_CANCELLED
                    try:
                        cancel_order(db, user_a, oid_3, reason="Again")
                        raise AssertionError("Expected ALREADY_CANCELLED")
                    except Exception as exc:
                        assert getattr(exc, "code", None) == "ALREADY_CANCELLED"

                    listed = list_orders(db, user_a)
                    assert listed.total == 3
                    assert {o.status for o in listed.orders} == {
                        "DELIVERED",
                        "PREPARING",
                        "CANCELLED",
                    }

        asyncio.run(_run())
    finally:
        engine.dispose()


def test_genie_conversational_order_intents_and_persisted_tracking_links(tmp_path, monkeypatch):
    from app.agent.contracts import ToolCallRequest

    # Intent guards: eligibility questions must NEVER authorize cancellation!
    assert is_track_intent("Where is my order?") is True
    assert is_track_intent("Track my latest order.") is True
    assert is_track_intent("Has the restaurant accepted it?") is True
    assert is_track_intent("Can I still cancel it?") is True
    assert is_track_intent("What happened to my previous order?") is True
    assert is_cancel_order_intent("Can I still cancel it?") is False
    assert is_cancel_order_intent("Should I cancel my order?") is False
    assert is_cancel_order_intent("Don't cancel my order") is False
    assert is_cancel_order_intent("Cancel my latest order.") is True

    engine, factory, app, store, vault, quota = _setup_env(tmp_path, monkeypatch, "orders_genie")
    try:

        async def _run():
            async with app.router.lifespan_context(app):
                tok, uid = await _create_eval_user(app)
                dish_id, _, _, _, _ = _pick_veg_dish(factory)

                # Ambiguous multi-order / no active_order_id asks clarification & never cancels!
                orch_clar = GenieOrchestrator(
                    provider=MockLLMProvider(),
                    store=store,
                    vault=vault,
                    quota=quota,
                    asgi_app=app,
                )
                clar_texts = []
                async for ev in orch_clar.run_turn(
                    user_id=uid,
                    bearer_token=tok,
                    user_message="Cancel my latest order.",
                    profile_budget=Decimal("5000.00"),
                ):
                    if hasattr(ev, "text"):
                        clar_texts.append(ev.text)
                assert any("don't have any orders yet" in t.lower() for t in clar_texts)

                # Preview -> approval -> persisted placed_order -> track -> eligibility -> cancel
                with factory() as db:
                    user = authenticate_access_token(tok, db)
                    add_to_cart(
                        db,
                        user,
                        CartMutationInput(dish_id=dish_id, quantity=1, mode="set"),
                    )
                    db.commit()

                prev_provider = MockLLMProvider(
                    scripts=[
                        MockTurnScript(
                            events=(
                                ProviderToolCalls(
                                    calls=(
                                        ToolCallRequest(
                                            call_id="p1", name="preview_order", arguments={}
                                        ),
                                    )
                                ),
                            )
                        ),
                        MockTurnScript(events=(ProviderTextDelta(text="Preview ready."),)),
                    ]
                )
                orch = GenieOrchestrator(
                    provider=prev_provider,
                    store=store,
                    vault=vault,
                    quota=quota,
                    asgi_app=app,
                )
                conv_id = None
                preview_ref = None
                async for ev in orch.run_turn(
                    user_id=uid,
                    bearer_token=tok,
                    user_message="Preview my order",
                    profile_budget=Decimal("5000.00"),
                ):
                    conv_id = ev.conversation_id
                    if getattr(ev, "type", None) == "order_preview":
                        preview_ref = ev.preview.preview_ref
                assert conv_id is not None and preview_ref is not None

                placed_oid = None
                async for ev in orch.run_turn(
                    user_id=uid,
                    bearer_token=tok,
                    conversation_id=conv_id,
                    approval_action=ApprovalAction(type="confirm_order", preview_ref=preview_ref),
                    profile_budget=Decimal("5000.00"),
                ):
                    if isinstance(ev, OrderPlacedEvent):
                        placed_oid = ev.order_id
                assert placed_oid is not None

                # "Can I still cancel it?" MUST NOT cancel!
                elig_txt = ""
                async for ev in orch.run_turn(
                    user_id=uid,
                    bearer_token=tok,
                    conversation_id=conv_id,
                    user_message="Can I still cancel it?",
                    profile_budget=Decimal("5000.00"),
                ):
                    if hasattr(ev, "text"):
                        elig_txt += ev.text
                assert "yes, you can still cancel" in elig_txt.lower()
                with factory() as db:
                    assert db.get(Order, placed_oid).status == "PLACED"

                # "Has the restaurant accepted it?" tracks read-only via /mcp.
                track_txt = ""
                async for ev in orch.run_turn(
                    user_id=uid,
                    bearer_token=tok,
                    conversation_id=conv_id,
                    user_message="Has the restaurant accepted it?",
                    profile_budget=Decimal("5000.00"),
                ):
                    if hasattr(ev, "text"):
                        track_txt += ev.text
                assert "currently placed" in track_txt.lower()
                assert "PLACED" not in track_txt

                # Persisted structured_payload carries placed_order + tracked_order (no secrets).
                with factory() as db:
                    msgs = list(
                        db.scalars(
                            select(ChatMessage)
                            .where(ChatMessage.session_id == conv_id)
                            .order_by(ChatMessage.seq.asc())
                        )
                    )
                payloads = [m.structured_payload for m in msgs if m.structured_payload]
                assert any(
                    p.get("placed_order", {}).get("order_id") == str(placed_oid) for p in payloads
                )
                assert any(
                    p.get("tracked_order", {}).get("order_id") == str(placed_oid) for p in payloads
                )
                assert "confirmation_id" not in str(payloads)
                assert "extra_approval_token" not in str(payloads)

                # Explicit affirmative "Cancel my latest order." cancels cleanly.
                async for _ in orch.run_turn(
                    user_id=uid,
                    bearer_token=tok,
                    conversation_id=conv_id,
                    user_message="Cancel my latest order.",
                    profile_budget=Decimal("5000.00"),
                ):
                    pass
                with factory() as db:
                    assert db.get(Order, placed_oid).status == "CANCELLED"

        asyncio.run(_run())
    finally:
        engine.dispose()
