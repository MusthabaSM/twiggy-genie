"""Phase 5D.3 checkout preview, cart mutation, high-value boundaries, and recovery tests."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID

import httpx
import pytest
from cryptography.fernet import Fernet
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.agent.contracts import ToolCallRequest
from app.agent.events import (
    ErrorEvent,
    ExtraApprovalRequiredEvent,
    OrderPlacedEvent,
    OrderPreviewEvent,
)
from app.agent.orchestrator import GenieOrchestrator
from app.agent.providers.mock import MockLLMProvider, MockTurnScript
from app.agent.state import ApprovalAction
from app.db import session as db_session
from app.db.base import Base
from app.main import create_app
from app.models import ChatSession, Dish, Order, Restaurant, UserAllergen, UserProfile
from app.services.agent_store import DatabaseQuotaLimiter, SqlAlchemyConversationStore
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


def test_preview_ui_safe_fields_and_cart_rest_mutations(tmp_path, monkeypatch) -> None:
    engine, factory, app, store, vault, quota, _key = _setup_env(tmp_path, monkeypatch, "p5d3_cart")
    try:

        async def _run() -> None:
            async with app.router.lifespan_context(app):
                tok, uid = await _create_eval_user(
                    app, diet="veg", allergens=["peanut"], budget=600
                )
                headers = {"Authorization": f"Bearer {tok}"}

                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8000"
                ) as client:
                    # Pick one open Bengaluru veg non-peanut dish.
                    with factory() as db:
                        dish_row = db.execute(
                            select(Dish.id, Dish.restaurant_id, Dish.price)
                            .join(Restaurant, Dish.restaurant_id == Restaurant.id)
                            .where(
                                Restaurant.city == "Bengaluru",
                                Restaurant.is_open.is_(True),
                                Dish.veg_type == "veg",
                                Dish.price <= 280,
                            )
                            .limit(1)
                        ).first()
                        assert dish_row is not None
                        dish_id, rest_id, unit_price = dish_row

                        other_dish = db.execute(
                            select(Dish.id)
                            .join(Restaurant, Dish.restaurant_id == Restaurant.id)
                            .where(
                                Restaurant.city == "Bengaluru",
                                Restaurant.is_open.is_(True),
                                Restaurant.id != rest_id,
                                Dish.veg_type == "veg",
                                Dish.price <= 200,
                            )
                            .limit(1)
                        ).scalar_one()

                    # Add item via REST.
                    add_r = await client.post(
                        "/api/cart/items",
                        headers=headers,
                        json={"mode": "increment", "dish_id": dish_id, "quantity": 1},
                    )
                    assert add_r.status_code == 200
                    assert add_r.json()["cart"]["version"] == 1

                    # Cross-restaurant add rejected; original cart preserved.
                    cross_r = await client.post(
                        "/api/cart/items",
                        headers=headers,
                        json={"mode": "increment", "dish_id": other_dish, "quantity": 1},
                    )
                    assert cross_r.status_code == 409
                    assert cross_r.json()["error"]["code"] == "CROSS_RESTAURANT_CART"

                    # Increment qty -> version 2.
                    inc_r = await client.patch(
                        f"/api/cart/items/{dish_id}", headers=headers, json={"quantity": 2}
                    )
                    assert inc_r.status_code == 200
                    assert inc_r.json()["cart"]["version"] == 2
                    assert Decimal(inc_r.json()["cart"]["total"]) == unit_price * 2

                    # Budget violation on excessive quantity preserves qty 2.
                    over_r = await client.patch(
                        f"/api/cart/items/{dish_id}", headers=headers, json={"quantity": 5}
                    )
                    assert over_r.status_code == 409
                    assert over_r.json()["error"]["code"] == "BUDGET_EXCEEDED"
                    cur = await client.get("/api/cart", headers=headers)
                    assert cur.json()["items"][0]["quantity"] == 2

                    # Decrease to 1.
                    dec_r = await client.patch(
                        f"/api/cart/items/{dish_id}", headers=headers, json={"quantity": 1}
                    )
                    assert dec_r.status_code == 200
                    assert dec_r.json()["cart"]["items"][0]["quantity"] == 1

                    # Preview via orchestrator/MCP emits UI-safe fields and saves preview.
                    provider = MockLLMProvider(
                        scripts=[
                            MockTurnScript(
                                events=(
                                    __import__(
                                        "app.agent.providers.base", fromlist=["ProviderToolCalls"]
                                    ).ProviderToolCalls(
                                        calls=(
                                            ToolCallRequest(
                                                call_id="prev1",
                                                name="preview_order",
                                                arguments={},
                                            ),
                                        )
                                    ),
                                )
                            )
                        ]
                    )
                    orch = GenieOrchestrator(
                        provider=provider, store=store, vault=vault, quota=quota, asgi_app=app
                    )
                    prev_evs = [
                        ev
                        async for ev in orch.run_turn(
                            user_id=uid,
                            bearer_token=tok,
                            user_message="Preview my order",
                        )
                    ]
                    conv_id = prev_evs[0].conversation_id
                    preview_ev = next(ev for ev in prev_evs if isinstance(ev, OrderPreviewEvent))
                    assert preview_ev.city == "Bengaluru"
                    assert preview_ev.uses_city_fallback is True
                    assert preview_ev.effective_budget == Decimal("600.00")
                    assert preview_ev.remaining_budget == Decimal("600.00") - unit_price
                    dumped = str(preview_ev.model_dump(mode="json"))
                    assert "confirmation_id" not in dumped
                    assert "extra_approval_token" not in dumped

                    # Zero orders after preview!
                    orders_after_prev = await client.get("/api/orders", headers=headers)
                    assert orders_after_prev.json()["orders"] == []

                    # Persisted structured_payload includes UI-safe order_preview without secrets.
                    detail = store.get_session_detail_safe(user_id=uid, conversation_id=conv_id)
                    saved_preview = detail["messages"][-1]["structured_payload"]["order_preview"]
                    assert saved_preview["restaurant_id"] == rest_id
                    assert "confirmation_id" not in str(saved_preview)
                    assert "extra_approval_token" not in str(saved_preview)

                    # Cart REST clear works cleanly.
                    clr_r = await client.post(
                        "/api/cart/items", headers=headers, json={"mode": "clear"}
                    )
                    assert clr_r.status_code == 200
                    assert clr_r.json()["cart"]["is_empty"] is True

                    # Confirm without active cart / invalidated preview fails safely.
                    stale_evs = [
                        ev
                        async for ev in orch.run_turn(
                            user_id=uid,
                            bearer_token=tok,
                            conversation_id=conv_id,
                            approval_action=ApprovalAction(
                                type="confirm_order", preview_ref=preview_ev.preview.preview_ref
                            ),
                        )
                    ]
                    err = next(ev for ev in stale_evs if isinstance(ev, ErrorEvent))
                    assert err.code == "CART_MODIFIED"

                    # Zero orders persisted.
                    with factory() as db:
                        assert db.query(Order).count() == 0

        asyncio.run(_run())
    finally:
        engine.dispose()


@pytest.mark.parametrize(
    ("target_total", "expects_extra"),
    [
        (Decimal("1999.99"), False),
        (Decimal("2000.00"), False),
        (Decimal("2000.01"), True),
        (Decimal("2001.00"), True),
    ],
)
def test_exact_high_value_approval_boundaries(
    tmp_path, monkeypatch, target_total: Decimal, expects_extra: bool
) -> None:
    engine, factory, app, store, vault, quota, key = _setup_env(
        tmp_path, monkeypatch, f"p5d3_hv_{str(target_total).replace('.', '_')}"
    )
    try:

        async def _run() -> None:
            async with app.router.lifespan_context(app):
                tok, uid = await _create_eval_user(
                    app, diet="veg", allergens=[], city="Bengaluru", budget=5000
                )
                with factory() as db, db.begin():
                    dish = db.execute(
                        select(Dish)
                        .join(Restaurant, Dish.restaurant_id == Restaurant.id)
                        .where(
                            Restaurant.city == "Bengaluru",
                            Restaurant.is_open.is_(True),
                            Dish.veg_type == "veg",
                        )
                        .limit(1)
                    ).scalar_one()
                    dish.price = target_total
                    dish_id = dish.id

                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8000"
                ) as client:
                    add_r = await client.post(
                        "/api/cart/items",
                        headers={"Authorization": f"Bearer {tok}"},
                        json={"mode": "set", "dish_id": dish_id, "quantity": 1},
                    )
                    assert add_r.status_code == 200
                    assert Decimal(add_r.json()["cart"]["total"]) == target_total

                from app.agent.providers.base import ProviderToolCalls

                provider = MockLLMProvider(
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
                        )
                    ]
                )
                orch = GenieOrchestrator(
                    provider=provider, store=store, vault=vault, quota=quota, asgi_app=app
                )
                prev_evs = [
                    ev
                    async for ev in orch.run_turn(
                        user_id=uid, bearer_token=tok, user_message="Preview my order"
                    )
                ]
                conv_id = prev_evs[0].conversation_id
                prev_ev = next(ev for ev in prev_evs if isinstance(ev, OrderPreviewEvent))
                assert prev_ev.preview.requires_extra_approval is expects_extra
                assert prev_ev.total == target_total

                # Stage 1 approval.
                s1_evs = [
                    ev
                    async for ev in orch.run_turn(
                        user_id=uid,
                        bearer_token=tok,
                        conversation_id=conv_id,
                        approval_action=ApprovalAction(
                            type="confirm_order", preview_ref=prev_ev.preview.preview_ref
                        ),
                    )
                ]

                if not expects_extra:
                    placed = next(ev for ev in s1_evs if isinstance(ev, OrderPlacedEvent))
                    assert placed.total == target_total
                    assert placed.extra_approval_confirmed is False
                    with factory() as db:
                        assert db.query(Order).count() == 1
                    # Replay rejected even on fresh store/vault (simulates app restart!).
                    store2 = SqlAlchemyConversationStore(factory)
                    vault2 = FernetApprovalVault(key=key)
                    orch2 = GenieOrchestrator(
                        provider=provider, store=store2, vault=vault2, quota=quota, asgi_app=app
                    )
                    replay_evs = [
                        ev
                        async for ev in orch2.run_turn(
                            user_id=uid,
                            bearer_token=tok,
                            conversation_id=conv_id,
                            approval_action=ApprovalAction(
                                type="confirm_order", preview_ref=prev_ev.preview.preview_ref
                            ),
                        )
                    ]
                    assert any(isinstance(ev, ErrorEvent) for ev in replay_evs)
                    with factory() as db:
                        assert db.query(Order).count() == 1
                else:
                    # High-value: Stage 1 creates ZERO orders & advances to AWAITING_EXTRA_APPROVAL.
                    assert any(isinstance(ev, ExtraApprovalRequiredEvent) for ev in s1_evs)
                    assert not any(isinstance(ev, OrderPlacedEvent) for ev in s1_evs)
                    with factory() as db:
                        assert db.query(Order).count() == 0

                    # Reusing confirm_order cannot satisfy Stage 2.
                    dup_evs = [
                        ev
                        async for ev in orch.run_turn(
                            user_id=uid,
                            bearer_token=tok,
                            conversation_id=conv_id,
                            approval_action=ApprovalAction(
                                type="confirm_order", preview_ref=prev_ev.preview.preview_ref
                            ),
                        )
                    ]
                    dup_err = next(ev for ev in dup_evs if isinstance(ev, ErrorEvent))
                    assert dup_err.code == "APPROVAL_MISMATCH"
                    with factory() as db:
                        assert db.query(Order).count() == 0

                    # Distinct confirm_high_value places exactly 1 order.
                    s2_evs = [
                        ev
                        async for ev in orch.run_turn(
                            user_id=uid,
                            bearer_token=tok,
                            conversation_id=conv_id,
                            approval_action=ApprovalAction(
                                type="confirm_high_value", preview_ref=prev_ev.preview.preview_ref
                            ),
                        )
                    ]
                    placed = next(ev for ev in s2_evs if isinstance(ev, OrderPlacedEvent))
                    assert placed.total == target_total
                    assert placed.extra_approval_confirmed is True
                    with factory() as db:
                        assert db.query(Order).count() == 1

                    # Replaying confirm_high_value after simulated restart cannot duplicate.
                    orch2 = GenieOrchestrator(
                        provider=provider,
                        store=SqlAlchemyConversationStore(factory),
                        vault=FernetApprovalVault(key=key),
                        quota=quota,
                        asgi_app=app,
                    )
                    rep_evs = [
                        ev
                        async for ev in orch2.run_turn(
                            user_id=uid,
                            bearer_token=tok,
                            conversation_id=conv_id,
                            approval_action=ApprovalAction(
                                type="confirm_high_value", preview_ref=prev_ev.preview.preview_ref
                            ),
                        )
                    ]
                    assert any(isinstance(ev, ErrorEvent) for ev in rep_evs)
                    with factory() as db:
                        assert db.query(Order).count() == 1

        asyncio.run(_run())
    finally:
        engine.dispose()


def test_approval_isolation_expiry_rejection_and_profile_invalidation(
    tmp_path, monkeypatch
) -> None:
    engine, factory, app, store, vault, quota, _key = _setup_env(tmp_path, monkeypatch, "p5d3_sec")
    try:

        async def _run() -> None:
            async with app.router.lifespan_context(app):
                tok_a, uid_a = await _create_eval_user(
                    app, diet="nonveg", allergens=[], city="Bengaluru", budget=5000
                )
                tok_b, uid_b = await _create_eval_user(
                    app, diet="nonveg", allergens=[], city="Bengaluru", budget=5000
                )
                with factory() as db, db.begin():
                    dish = db.execute(
                        select(Dish)
                        .join(Restaurant, Dish.restaurant_id == Restaurant.id)
                        .where(
                            Restaurant.city == "Bengaluru",
                            Restaurant.is_open.is_(True),
                            Dish.veg_type == "nonveg",
                        )
                        .limit(1)
                    ).scalar_one()
                    dish.price = Decimal("2500.00")
                    dish_id = dish.id
                    rest_id = dish.restaurant_id

                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8000"
                ) as client:
                    await client.post(
                        "/api/cart/items",
                        headers={"Authorization": f"Bearer {tok_a}"},
                        json={"mode": "set", "dish_id": dish_id, "quantity": 1},
                    )

                from app.agent.providers.base import ProviderToolCalls

                def _preview_provider():
                    return MockLLMProvider(
                        scripts=[
                            MockTurnScript(
                                events=(
                                    ProviderToolCalls(
                                        calls=(
                                            ToolCallRequest(
                                                call_id="px", name="preview_order", arguments={}
                                            ),
                                        )
                                    ),
                                )
                            )
                        ]
                    )

                # 1. Confirm without preview -> APPROVAL_MISSING.
                orch = GenieOrchestrator(
                    provider=_preview_provider(),
                    store=store,
                    vault=vault,
                    quota=quota,
                    asgi_app=app,
                )
                no_prev = [
                    ev
                    async for ev in orch.run_turn(
                        user_id=uid_a,
                        bearer_token=tok_a,
                        approval_action=ApprovalAction(
                            type="confirm_order",
                            preview_ref=UUID("11111111-1111-1111-1111-111111111111"),
                        ),
                    )
                ]
                assert next(e for e in no_prev if isinstance(e, ErrorEvent)).code == (
                    "APPROVAL_MISSING"
                )

                # 2. Preview -> reject_preview creates zero orders & keeps cart intact.
                p1 = [
                    ev
                    async for ev in orch.run_turn(
                        user_id=uid_a, bearer_token=tok_a, user_message="Preview my order"
                    )
                ]
                conv_a = p1[0].conversation_id
                prev_ref_1 = next(e for e in p1 if isinstance(e, OrderPreviewEvent)).preview
                rej = [
                    ev
                    async for ev in orch.run_turn(
                        user_id=uid_a,
                        bearer_token=tok_a,
                        conversation_id=conv_a,
                        approval_action=ApprovalAction(
                            type="reject_preview", preview_ref=prev_ref_1.preview_ref
                        ),
                    )
                ]
                assert not any(isinstance(e, OrderPlacedEvent) for e in rej)

                # 3. Cross-user & cross-session attempts rejected.
                orch_p2 = GenieOrchestrator(
                    provider=_preview_provider(),
                    store=store,
                    vault=vault,
                    quota=quota,
                    asgi_app=app,
                )
                p2 = [
                    ev
                    async for ev in orch_p2.run_turn(
                        user_id=uid_a,
                        bearer_token=tok_a,
                        conversation_id=conv_a,
                        user_message="Preview my order",
                    )
                ]
                prev_ref_2 = next(e for e in p2 if isinstance(e, OrderPreviewEvent)).preview

                from app.agent.errors import AgentError

                with pytest.raises(AgentError) as cross_user_exc:
                    async for _ in orch_p2.run_turn(
                        user_id=uid_b,
                        bearer_token=tok_b,
                        conversation_id=conv_a,
                        approval_action=ApprovalAction(
                            type="confirm_order", preview_ref=prev_ref_2.preview_ref
                        ),
                    ):
                        pass
                assert cross_user_exc.value.code == "SESSION_NOT_FOUND"

                cross_sess = [
                    ev
                    async for ev in orch_p2.run_turn(
                        user_id=uid_a,
                        bearer_token=tok_a,
                        approval_action=ApprovalAction(
                            type="confirm_order", preview_ref=prev_ref_2.preview_ref
                        ),
                    )
                ]
                assert any(isinstance(e, ErrorEvent) for e in cross_sess)

                # 4. Expired preview rejected.
                with factory() as db, db.begin():
                    sess = db.get(ChatSession, conv_a)
                    assert sess is not None
                    sess.pending_expires_at = datetime.now(UTC) - timedelta(minutes=2)
                exp_evs = [
                    ev
                    async for ev in orch_p2.run_turn(
                        user_id=uid_a,
                        bearer_token=tok_a,
                        conversation_id=conv_a,
                        approval_action=ApprovalAction(
                            type="confirm_order", preview_ref=prev_ref_2.preview_ref
                        ),
                    )
                ]
                assert next(e for e in exp_evs if isinstance(e, ErrorEvent)).code == (
                    "APPROVAL_EXPIRED"
                )

                # 5. Profile diet change invalidates Stage 1 of high-value preview immediately!
                orch_p3 = GenieOrchestrator(
                    provider=_preview_provider(),
                    store=store,
                    vault=vault,
                    quota=quota,
                    asgi_app=app,
                )
                p3 = [
                    ev
                    async for ev in orch_p3.run_turn(
                        user_id=uid_a,
                        bearer_token=tok_a,
                        conversation_id=conv_a,
                        user_message="Preview my order",
                    )
                ]
                prev_ref_3 = next(e for e in p3 if isinstance(e, OrderPreviewEvent)).preview
                with factory() as db, db.begin():
                    prof_row = db.get(UserProfile, uid_a)
                    assert prof_row is not None
                    prof_row.diet = "veg"
                    db.add(UserAllergen(user_id=uid_a, allergen_code="peanut"))
                prof_evs = [
                    ev
                    async for ev in orch_p3.run_turn(
                        user_id=uid_a,
                        bearer_token=tok_a,
                        conversation_id=conv_a,
                        approval_action=ApprovalAction(
                            type="confirm_order", preview_ref=prev_ref_3.preview_ref
                        ),
                    )
                ]
                assert not any(isinstance(e, ExtraApprovalRequiredEvent) for e in prof_evs)
                assert any(isinstance(e, ErrorEvent) for e in prof_evs)

                # 6. Restaurant closed invalidates Stage 1 immediately!
                with factory() as db, db.begin():
                    prof_row = db.get(UserProfile, uid_a)
                    assert prof_row is not None
                    prof_row.diet = "nonveg"
                    db.query(UserAllergen).filter(UserAllergen.user_id == uid_a).delete()
                orch_p4 = GenieOrchestrator(
                    provider=_preview_provider(),
                    store=store,
                    vault=vault,
                    quota=quota,
                    asgi_app=app,
                )
                p4 = [
                    ev
                    async for ev in orch_p4.run_turn(
                        user_id=uid_a,
                        bearer_token=tok_a,
                        conversation_id=conv_a,
                        user_message="Preview my order",
                    )
                ]
                prev_ref_4 = next(e for e in p4 if isinstance(e, OrderPreviewEvent)).preview
                with factory() as db, db.begin():
                    rest_row = db.get(Restaurant, rest_id)
                    assert rest_row is not None
                    rest_row.is_open = False
                closed_evs = [
                    ev
                    async for ev in orch_p4.run_turn(
                        user_id=uid_a,
                        bearer_token=tok_a,
                        conversation_id=conv_a,
                        approval_action=ApprovalAction(
                            type="confirm_order", preview_ref=prev_ref_4.preview_ref
                        ),
                    )
                ]
                assert next(e for e in closed_evs if isinstance(e, ErrorEvent)).code == (
                    "CLOSED_RESTAURANT"
                )

                with factory() as db:
                    assert db.query(Order).count() == 0

        asyncio.run(_run())
    finally:
        engine.dispose()
