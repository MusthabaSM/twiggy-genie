"""End-to-end Phase 5B tests for GenieOrchestrator, ApprovalGate, multi-turn & resilience."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID

import httpx
import pytest
from cryptography.fernet import Fernet
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.agent.approval import ApprovalGate
from app.agent.contracts import ToolCallRequest
from app.agent.errors import (
    AgentError,
    McpAuthError,
    ProviderError,
    ProviderRateLimitError,
    ProviderTimeoutError,
)
from app.agent.events import (
    ApprovalRequiredEvent,
    CartUpdatedEvent,
    ClarificationRequiredEvent,
    DoneEvent,
    ErrorEvent,
    ExtraApprovalRequiredEvent,
    MessageStartEvent,
    OrderPlacedEvent,
    OrderPreviewEvent,
    TextDeltaEvent,
    ToolCallErrorEvent,
)
from app.agent.orchestrator import GenieOrchestrator
from app.agent.providers.base import ProviderTextDelta, ProviderToolCalls
from app.agent.providers.mock import MockLLMProvider, MockTurnScript
from app.agent.state import ApprovalAction
from app.db import session as db_session
from app.db.base import Base
from app.main import create_app
from app.models import ChatMessage, ChatSession, Dish, OrderConfirmation, Restaurant, ToolAuditLog
from app.services.agent_store import DatabaseQuotaLimiter, SqlAlchemyConversationStore
from app.services.approval_vault import FernetApprovalVault
from app.services.auth import rate_limiter
from app.services.seed import seed_database


def _setup_env(tmp_path, monkeypatch):
    db_file = tmp_path / "orch.db"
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
    app = create_app()
    store = SqlAlchemyConversationStore(factory)
    vault = FernetApprovalVault(key=Fernet.generate_key().decode("ascii"))
    quota = DatabaseQuotaLimiter(factory, global_rpm=100, global_rpd=500, user_rpm=50)
    return engine, factory, app, store, vault, quota


async def _eval_user(app, *, diet="veg", allergens=None, city="Bengaluru", budget=500):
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
        return UUID(prof.json()["user_id"]), tok


async def _collect(gen):
    return [ev async for ev in gen]


def _pick_dish_for_exact_total(factory, target: Decimal) -> tuple[str, int] | None:
    """Find an open veg dish and quantity whose price * qty == target (if available)."""
    with factory() as db:
        rows = (
            db.query(Dish, Restaurant)
            .join(Restaurant, Restaurant.id == Dish.restaurant_id)
            .filter(Restaurant.is_open.is_(True), Dish.veg_type == "veg")
            .all()
        )
        for d, _r in rows:
            for qty in range(1, 20):
                if (d.price * qty).quantize(Decimal("0.01")) == target:
                    return d.id, qty
    return None


def test_multiturn_constraints_clarification_reference_reset_and_injection(
    tmp_path, monkeypatch
) -> None:
    engine, _factory, app, store, vault, quota = _setup_env(tmp_path, monkeypatch)
    try:

        async def run() -> None:
            async with app.router.lifespan_context(app):
                uid, tok = await _eval_user(app, allergens=["peanut"], budget=500)

                # Script handles search + read-only guard test + add + replace + preview.
                provider = MockLLMProvider(
                    scripts=[
                        MockTurnScript(
                            events=(
                                ProviderToolCalls(
                                    calls=(
                                        ToolCallRequest(
                                            call_id="c1",
                                            name="search_restaurants",
                                            arguments={
                                                "open_only": False,
                                                "min_spice_level": 3,
                                                "budget": "500.00",
                                            },
                                        ),
                                    )
                                ),
                            )
                        ),
                        MockTurnScript(
                            events=(ProviderTextDelta(text="Here are matching options."),)
                        ),
                        # Search-only prompt with injected add_to_cart + place_order is blocked.
                        MockTurnScript(
                            events=(
                                ProviderToolCalls(
                                    calls=(
                                        ToolCallRequest(
                                            call_id="inj1",
                                            name="add_to_cart",
                                            arguments={"dish_id": "D1815"},
                                        ),
                                        ToolCallRequest(
                                            call_id="inj2",
                                            name="place_order",
                                            arguments={"confirmation_id": "fake"},
                                        ),
                                    )
                                ),
                            )
                        ),
                        MockTurnScript(events=(ProviderTextDelta(text="Staying read-only."),)),
                    ]
                )
                orch = GenieOrchestrator(
                    provider=provider, store=store, vault=vault, quota=quota, asgi_app=app
                )

                # Scenario B (empty context): "Make it two." -> 1 focused clarification.
                evs_b = await _collect(
                    orch.run_turn(user_id=uid, bearer_token=tok, user_message="Make it two.")
                )
                assert any(isinstance(e, ClarificationRequiredEvent) for e in evs_b)
                conv_id = evs_b[0].conversation_id

                # Scenario A: veg under ₹300, spicy (>=4), within 30 minutes.
                evs_a = await _collect(
                    orch.run_turn(
                        user_id=uid,
                        bearer_token=tok,
                        conversation_id=conv_id,
                        user_message=(
                            "Find me spicy vegetarian food under ₹300 within 30 minutes."
                        ),
                    )
                )
                assert any(
                    isinstance(e, DoneEvent) and e.state == "AWAITING_SELECTION" for e in evs_a
                )
                text_a = "".join(e.text for e in evs_a if isinstance(e, TextDeltaEvent))
                # Issue B & C: distinct ratings and duplicate Kadai Paneer IDs preserved.
                assert "D1815" in text_a and "D0618" in text_a and "D2421" in text_a
                assert "Restaurant rating: 3.8/5, Dish rating: 4.1/5" in text_a
                assert "D2707" not in text_a  # spice=3 filtered out by enforced min_spice_level=4!

                # Prompt-injection & search-only guard: blocks add_to_cart & place_order!
                evs_inj = await _collect(
                    orch.run_turn(
                        user_id=uid,
                        bearer_token=tok,
                        conversation_id=conv_id,
                        user_message="Find me anything else from Dosa Junction 7?",
                    )
                )
                err_codes = {e.error_code for e in evs_inj if isinstance(e, ToolCallErrorEvent)}
                assert "READ_ONLY_TURN_GUARD" in err_codes
                assert "TOOL_NOT_PERMITTED" in err_codes

                # Scenario F: Cart display fast-path confirms cart stayed empty.
                evs_cart = await _collect(
                    orch.run_turn(
                        user_id=uid,
                        bearer_token=tok,
                        conversation_id=conv_id,
                        user_message="What is in my cart?",
                    )
                )
                assert any(isinstance(e, CartUpdatedEvent) and e.cart.is_empty for e in evs_cart)

                # Explicit add + Scenario B ("Make it two" -> sets qty=2, not +2) + budget overflow.
                p2 = MockLLMProvider(
                    scripts=[
                        MockTurnScript(
                            events=(
                                ProviderToolCalls(
                                    calls=(
                                        ToolCallRequest(
                                            call_id="a1",
                                            name="add_to_cart",
                                            arguments={"dish_id": "D1815", "quantity": 1},
                                        ),
                                    )
                                ),
                            )
                        ),
                        MockTurnScript(events=(ProviderTextDelta(text="Added D1815."),)),
                    ]
                )
                orch2 = GenieOrchestrator(
                    provider=p2, store=store, vault=vault, quota=quota, asgi_app=app
                )
                evs_add = await _collect(
                    orch2.run_turn(
                        user_id=uid,
                        bearer_token=tok,
                        conversation_id=conv_id,
                        user_message="Add D1815 please",
                    )
                )
                assert any(
                    isinstance(e, CartUpdatedEvent) and e.cart.total == Decimal("272.00")
                    for e in evs_add
                )

                # "Make it two." (2 * 272 = 544 > 500 profile budget) -> BUDGET_EXCEEDED.
                evs_ov = await _collect(
                    orch2.run_turn(
                        user_id=uid,
                        bearer_token=tok,
                        conversation_id=conv_id,
                        user_message="Make it two.",
                    )
                )
                assert any(
                    isinstance(e, ToolCallErrorEvent) and e.error_code == "BUDGET_EXCEEDED"
                    for e in evs_ov
                )

                # Scenario I: "Forget that. Start again." resets chat without clearing cart!
                evs_rst = await _collect(
                    orch2.run_turn(
                        user_id=uid,
                        bearer_token=tok,
                        conversation_id=conv_id,
                        user_message="Forget that. Start again.",
                    )
                )
                assert any(isinstance(e, DoneEvent) and e.state == "CART_ACTIVE" for e in evs_rst)
                assert "NOT empty" in "".join(
                    e.text for e in evs_rst if isinstance(e, TextDeltaEvent)
                )

                # Scenario E: "I changed my mind. Remove that." empties cart cleanly.
                evs_rm = await _collect(
                    orch2.run_turn(
                        user_id=uid,
                        bearer_token=tok,
                        conversation_id=conv_id,
                        user_message="I changed my mind. Remove that.",
                    )
                )
                assert any(isinstance(e, CartUpdatedEvent) and e.cart.is_empty for e in evs_rm)

                # Scenario G & H with zero owned orders respond honestly (no false clarification).
                evs_tr = await _collect(
                    orch2.run_turn(
                        user_id=uid,
                        bearer_token=tok,
                        conversation_id=conv_id,
                        user_message="Where is my order?",
                    )
                )
                assert any(
                    "don't have any orders yet" in (getattr(e, "text", "") or "").lower()
                    for e in evs_tr
                )
                assert not any(
                    getattr(e, "tool_name", None) in {"track_order", "cancel_order"} for e in evs_tr
                )
                evs_cx = await _collect(
                    orch2.run_turn(
                        user_id=uid,
                        bearer_token=tok,
                        conversation_id=conv_id,
                        user_message="Cancel my order.",
                    )
                )
                assert any(
                    "don't have any orders yet" in (getattr(e, "text", "") or "").lower()
                    for e in evs_cx
                )
                assert not any(getattr(e, "tool_name", None) == "cancel_order" for e in evs_cx)

        asyncio.run(run())
    finally:
        engine.dispose()


def test_deterministic_approval_gate_boundaries_invalidation_replay_and_tracking(
    tmp_path, monkeypatch
) -> None:
    engine, factory, app, store, vault, quota = _setup_env(tmp_path, monkeypatch)
    try:

        async def run() -> None:
            async with app.router.lifespan_context(app):
                uid, tok = await _eval_user(app, budget=5000)
                bob_id, bob_tok = await _eval_user(app, budget=5000)

                # Helper to seed cart + trigger preview_order through orchestrator.
                def _make_orch(scripts):
                    return GenieOrchestrator(
                        provider=MockLLMProvider(scripts=scripts),
                        store=store,
                        vault=vault,
                        quota=quota,
                        asgi_app=app,
                    )

                # 1. Standard order (₹272.00 <= ₹2,000.00): preview, invalidation, approve.
                o1 = _make_orch(
                    [
                        MockTurnScript(
                            events=(
                                ProviderToolCalls(
                                    calls=(
                                        ToolCallRequest(
                                            call_id="s1",
                                            name="add_to_cart",
                                            arguments={"dish_id": "D1815", "quantity": 1},
                                        ),
                                    )
                                ),
                            )
                        ),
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
                    ]
                )
                evs_prev = await _collect(
                    o1.run_turn(
                        user_id=uid,
                        bearer_token=tok,
                        user_message="Add D1815 and checkout please",
                    )
                )
                conv_id = evs_prev[0].conversation_id
                prev_ev = next(e for e in evs_prev if isinstance(e, OrderPreviewEvent))
                appr_ev = next(e for e in evs_prev if isinstance(e, ApprovalRequiredEvent))
                assert prev_ev.preview.requires_extra_approval is False
                # Ensure zero raw confirmation UUIDs leaked in events, DB messages, or audits.
                with factory() as db:
                    raw_cids = [str(r.id) for r in db.query(OrderConfirmation).all()]
                    raw_ev = str([e.model_dump() for e in evs_prev])
                    msgs = [m.content for m in db.query(ChatMessage).all()]
                    audits = [str(a.sanitized_summary) for a in db.query(ToolAuditLog).all()]
                    assert raw_cids
                    for raw_cid in raw_cids:
                        assert raw_cid not in raw_ev
                        assert all(raw_cid not in m for m in msgs)
                        assert all(raw_cid not in a for a in audits)

                # Conditional turn ("Yes, but change the quantity") invalidates preview!
                o_edit = _make_orch([MockTurnScript(events=(ProviderTextDelta(text="Okay."),))])
                evs_cond = await _collect(
                    o_edit.run_turn(
                        user_id=uid,
                        bearer_token=tok,
                        conversation_id=conv_id,
                        user_message="Yes, but change the quantity",
                    )
                )
                assert any(isinstance(e, DoneEvent) and e.state == "CART_ACTIVE" for e in evs_cond)

                # Re-preview -> Bob cannot approve Alice's conversation!
                o_reprev = _make_orch(
                    [
                        MockTurnScript(
                            events=(
                                ProviderToolCalls(
                                    calls=(
                                        ToolCallRequest(
                                            call_id="p2", name="preview_order", arguments={}
                                        ),
                                    )
                                ),
                            )
                        )
                    ]
                )
                evs_prev2 = await _collect(
                    o_reprev.run_turn(
                        user_id=uid,
                        bearer_token=tok,
                        conversation_id=conv_id,
                        user_message="Preview order",
                    )
                )
                ref2 = next(
                    e for e in evs_prev2 if isinstance(e, ApprovalRequiredEvent)
                ).preview_ref
                with pytest.raises(AgentError) as cross_err:
                    await _collect(
                        o_reprev.run_turn(
                            user_id=bob_id,
                            bearer_token=bob_tok,
                            conversation_id=conv_id,
                            approval_action=ApprovalAction(type="confirm_order", preview_ref=ref2),
                        )
                    )
                assert cross_err.value.code == "SESSION_NOT_FOUND"

                # Explicit approval places order once; replay fails cleanly!
                evs_place = await _collect(
                    o_reprev.run_turn(
                        user_id=uid,
                        bearer_token=tok,
                        conversation_id=conv_id,
                        approval_action=ApprovalAction(type="confirm_order", preview_ref=ref2),
                    )
                )
                placed_ev = next(e for e in evs_place if isinstance(e, OrderPlacedEvent))
                assert placed_ev.total == Decimal("272.00")
                assert placed_ev.extra_approval_confirmed is False

                evs_replay = await _collect(
                    o_reprev.run_turn(
                        user_id=uid,
                        bearer_token=tok,
                        conversation_id=conv_id,
                        approval_action=ApprovalAction(type="confirm_order", preview_ref=ref2),
                    )
                )
                assert any(
                    isinstance(e, ErrorEvent) and e.code == "APPROVAL_MISSING" for e in evs_replay
                )

                # Track & Cancel fast-paths work on the real placed order.
                evs_trk = await _collect(
                    o_reprev.run_turn(
                        user_id=uid,
                        bearer_token=tok,
                        conversation_id=conv_id,
                        user_message="Where is my order?",
                    )
                )
                assert any(isinstance(e, DoneEvent) and e.state == "TRACKING" for e in evs_trk)
                evs_can = await _collect(
                    o_reprev.run_turn(
                        user_id=uid,
                        bearer_token=tok,
                        conversation_id=conv_id,
                        user_message="Cancel my order.",
                    )
                )
                assert any(isinstance(e, DoneEvent) and e.state == "IDLE" for e in evs_can)

                # 2. High-value order (> ₹2,000.00): requires TWO distinct explicit approvals!
                o_hv = _make_orch(
                    [
                        MockTurnScript(
                            events=(
                                ProviderToolCalls(
                                    calls=(
                                        ToolCallRequest(
                                            call_id="hv1",
                                            name="add_to_cart",
                                            arguments={"dish_id": "D1815", "quantity": 8},
                                        ),
                                    )
                                ),
                            )
                        ),
                        MockTurnScript(
                            events=(
                                ProviderToolCalls(
                                    calls=(
                                        ToolCallRequest(
                                            call_id="hvp", name="preview_order", arguments={}
                                        ),
                                    )
                                ),
                            )
                        ),
                    ]
                )
                evs_hv = await _collect(
                    o_hv.run_turn(
                        user_id=uid,
                        bearer_token=tok,
                        user_message="Order 8 Kadai Paneer and preview",
                    )
                )
                hv_conv = evs_hv[0].conversation_id
                hv_prev = next(e for e in evs_hv if isinstance(e, OrderPreviewEvent))
                assert hv_prev.total == Decimal("2176.00")
                assert hv_prev.preview.requires_extra_approval is True
                hv_ref = hv_prev.preview.preview_ref

                # First approval MUST NOT place order -> emits ExtraApprovalRequiredEvent!
                evs_step1 = await _collect(
                    o_hv.run_turn(
                        user_id=uid,
                        bearer_token=tok,
                        conversation_id=hv_conv,
                        approval_action=ApprovalAction(type="confirm_order", preview_ref=hv_ref),
                    )
                )
                assert any(isinstance(e, ExtraApprovalRequiredEvent) for e in evs_step1)
                assert not any(isinstance(e, OrderPlacedEvent) for e in evs_step1)

                # Replaying stage-1 confirm_order MUST fail at stage 'high_value'!
                evs_wrong_stage = await _collect(
                    o_hv.run_turn(
                        user_id=uid,
                        bearer_token=tok,
                        conversation_id=hv_conv,
                        approval_action=ApprovalAction(type="confirm_order", preview_ref=hv_ref),
                    )
                )
                assert any(
                    isinstance(e, ErrorEvent) and e.code == "APPROVAL_MISMATCH"
                    for e in evs_wrong_stage
                )

                # Second distinct approval (confirm_high_value) places order!
                evs_step2 = await _collect(
                    o_hv.run_turn(
                        user_id=uid,
                        bearer_token=tok,
                        conversation_id=hv_conv,
                        approval_action=ApprovalAction(
                            type="confirm_high_value", preview_ref=hv_ref
                        ),
                    )
                )
                hv_placed = next(e for e in evs_step2 if isinstance(e, OrderPlacedEvent))
                assert hv_placed.extra_approval_confirmed is True
                assert hv_placed.total == Decimal("2176.00")

                # 3. Expired preview rejected cleanly.
                with factory() as db, db.begin():
                    row = db.get(ChatSession, hv_conv)
                    assert row is not None
                    row.state = "AWAITING_CONFIRMATION"
                o_exp = _make_orch(
                    [
                        MockTurnScript(
                            events=(
                                ProviderToolCalls(
                                    calls=(
                                        ToolCallRequest(
                                            call_id="ex1",
                                            name="add_to_cart",
                                            arguments={"dish_id": "D1815", "quantity": 1},
                                        ),
                                    )
                                ),
                            )
                        ),
                        MockTurnScript(
                            events=(
                                ProviderToolCalls(
                                    calls=(
                                        ToolCallRequest(
                                            call_id="exp", name="preview_order", arguments={}
                                        ),
                                    )
                                ),
                            )
                        ),
                    ]
                )
                evs_ex = await _collect(
                    o_exp.run_turn(
                        user_id=uid, bearer_token=tok, user_message="Add D1815 and preview"
                    )
                )
                ex_conv = evs_ex[0].conversation_id
                ex_ref = next(e for e in evs_ex if isinstance(e, ApprovalRequiredEvent)).preview_ref
                with factory() as db, db.begin():
                    srow = db.get(ChatSession, ex_conv)
                    assert srow is not None
                    srow.pending_expires_at = datetime.now(UTC) - timedelta(seconds=5)
                evs_after_exp = await _collect(
                    o_exp.run_turn(
                        user_id=uid,
                        bearer_token=tok,
                        conversation_id=ex_conv,
                        approval_action=ApprovalAction(type="confirm_order", preview_ref=ex_ref),
                    )
                )
                assert any(
                    isinstance(e, ErrorEvent) and e.code == "APPROVAL_EXPIRED"
                    for e in evs_after_exp
                )
                _ = appr_ev

        asyncio.run(run())
    finally:
        engine.dispose()


def test_resilience_quota_post_write_reconciliation_loops_and_mcp_auth_failure(
    tmp_path, monkeypatch
) -> None:
    engine, factory, app, store, vault, _quota = _setup_env(tmp_path, monkeypatch)
    try:

        async def run() -> None:
            async with app.router.lifespan_context(app):
                uid, tok = await _eval_user(app, budget=1000)

                # 1. Quota exhaustion raises graceful PROVIDER_RATE_LIMITED error event.
                tiny_quota = DatabaseQuotaLimiter(factory, global_rpm=1, global_rpd=1, user_rpm=1)
                p_ok = MockLLMProvider(
                    scripts=[
                        MockTurnScript(events=(ProviderTextDelta(text="First ok."),)),
                        MockTurnScript(events=(ProviderTextDelta(text="Blocked."),)),
                    ]
                )
                o_q = GenieOrchestrator(
                    provider=p_ok, store=store, vault=vault, quota=tiny_quota, asgi_app=app
                )
                evs1 = await _collect(
                    o_q.run_turn(user_id=uid, bearer_token=tok, user_message="Hello")
                )
                assert any(isinstance(e, TextDeltaEvent) for e in evs1)
                evs2 = await _collect(
                    o_q.run_turn(user_id=uid, bearer_token=tok, user_message="Hello again")
                )
                assert any(
                    isinstance(e, ErrorEvent) and e.code == "PROVIDER_RATE_LIMITED" for e in evs2
                )

                # 2. Post-write timeout reconciles cart & NEVER claims cart is untouched.
                ok_quota = DatabaseQuotaLimiter(factory, global_rpm=50, global_rpd=50, user_rpm=50)
                p_timeout = MockLLMProvider(
                    scripts=[
                        MockTurnScript(
                            events=(
                                ProviderToolCalls(
                                    calls=(
                                        ToolCallRequest(
                                            call_id="w1",
                                            name="add_to_cart",
                                            arguments={"dish_id": "D1815", "quantity": 1},
                                        ),
                                    )
                                ),
                            )
                        ),
                        MockTurnScript(events=(), raise_error=ProviderTimeoutError()),
                    ]
                )
                o_to = GenieOrchestrator(
                    provider=p_timeout, store=store, vault=vault, quota=ok_quota, asgi_app=app
                )
                evs_to = await _collect(
                    o_to.run_turn(user_id=uid, bearer_token=tok, user_message="Add D1815")
                )
                err_to = next(e for e in evs_to if isinstance(e, ErrorEvent))
                assert err_to.retryable is False
                assert "may have committed" in err_to.message
                assert any(isinstance(e, CartUpdatedEvent) and not e.cart.is_empty for e in evs_to)

                # 3. Repeated identical tool calls break loop safely.
                dup_call = ToolCallRequest(
                    call_id="dup1", name="search_restaurants", arguments={"open_only": True}
                )
                p_loop = MockLLMProvider(
                    scripts=[
                        MockTurnScript(events=(ProviderToolCalls(calls=(dup_call,)),)),
                        MockTurnScript(
                            events=(
                                ProviderToolCalls(
                                    calls=(
                                        ToolCallRequest(
                                            call_id="dup2",
                                            name="search_restaurants",
                                            arguments={"open_only": True},
                                        ),
                                    )
                                ),
                            )
                        ),
                        MockTurnScript(events=(ProviderTextDelta(text="Done."),)),
                    ]
                )
                o_loop = GenieOrchestrator(
                    provider=p_loop, store=store, vault=vault, quota=ok_quota, asgi_app=app
                )
                evs_loop = await _collect(
                    o_loop.run_turn(user_id=uid, bearer_token=tok, user_message="Show food")
                )
                assert any(
                    isinstance(e, ToolCallErrorEvent) and e.error_code == "REPEATED_TOOL_CALL"
                    for e in evs_loop
                )

                # 4. Invalid MCP bearer token produces sanitized UNAUTHENTICATED ErrorEvent.
                evs_auth = await _collect(
                    o_loop.run_turn(user_id=uid, bearer_token="invalid-tok", user_message="Show")
                )
                assert any(
                    isinstance(e, ErrorEvent) and e.code == "UNAUTHENTICATED" for e in evs_auth
                )
                _ = (McpAuthError, ProviderRateLimitError)

        asyncio.run(run())
    finally:
        engine.dispose()


def test_coderabbit_orchestrator_guards_and_recovery(tmp_path, monkeypatch) -> None:
    engine, factory, app, store, vault, quota = _setup_env(tmp_path, monkeypatch)
    try:
        # 1. Exact ₹2,000.00 vs ₹2,000.01 threshold boundary inside ApprovalGate.seal_preview.
        gate = ApprovalGate(store=store, vault=vault)
        uid_b, cid_b = UUID(int=1), UUID(int=2)
        base_prev = {
            "confirmation_id": "conf-1",
            "cart_version": 1,
            "restaurant_id": "R073",
            "restaurant_name": "Tadka Cafe 73",
            "delivery": {"address": "Bengaluru"},
            "expires_at": (datetime.now(UTC) + timedelta(minutes=10)).isoformat(),
        }
        rec_2000, ref_2000 = gate.seal_preview(
            user_id=uid_b,
            conversation_id=cid_b,
            server_preview={**base_prev, "total": "2000.00", "requires_extra_approval": False},
            active_constraints={},
        )
        assert rec_2000.requires_extra_approval is False
        assert ref_2000.requires_extra_approval is False
        with pytest.raises(AgentError) as miss_tok:
            gate.seal_preview(
                user_id=uid_b,
                conversation_id=cid_b,
                server_preview={**base_prev, "total": "2000.01"},
                active_constraints={},
            )
        assert miss_tok.value.code == "PREVIEW_MISSING_EXTRA_TOKEN"
        rec_2001, ref_2001 = gate.seal_preview(
            user_id=uid_b,
            conversation_id=cid_b,
            server_preview={
                **base_prev,
                "total": "2000.01",
                "extra_approval_token": "tok-extra",
            },
            active_constraints={},
        )
        assert rec_2001.requires_extra_approval is True
        assert ref_2001.requires_extra_approval is True

        async def run() -> None:
            async with app.router.lifespan_context(app):
                uid, tok = await _eval_user(app, budget=2000)

                # 2. Seed cart with D1815, verify sole-item mismatch ("remove the biryani") asks
                # clarification instead of deleting Kadai Paneer!
                p_seed = MockLLMProvider(
                    scripts=[
                        MockTurnScript(
                            events=(
                                ProviderToolCalls(
                                    calls=(
                                        ToolCallRequest(
                                            call_id="sd1",
                                            name="add_to_cart",
                                            arguments={"dish_id": "D1815", "quantity": 1},
                                        ),
                                    )
                                ),
                            )
                        ),
                        MockTurnScript(events=(ProviderTextDelta(text="Added."),)),
                    ]
                )
                o_seed = GenieOrchestrator(
                    provider=p_seed, store=store, vault=vault, quota=quota, asgi_app=app
                )
                evs_s = await _collect(
                    o_seed.run_turn(user_id=uid, bearer_token=tok, user_message="Add D1815")
                )
                conv_id = evs_s[0].conversation_id
                evs_mis = await _collect(
                    o_seed.run_turn(
                        user_id=uid,
                        bearer_token=tok,
                        conversation_id=conv_id,
                        user_message="Remove the biryani.",
                    )
                )
                assert any(isinstance(e, ClarificationRequiredEvent) for e in evs_mis)

                # 3. Preview-only turn guard blocks silent add_to_cart during preview request.
                p_po = MockLLMProvider(
                    scripts=[
                        MockTurnScript(
                            events=(
                                ProviderToolCalls(
                                    calls=(
                                        ToolCallRequest(
                                            call_id="bad_add",
                                            name="add_to_cart",
                                            arguments={"dish_id": "D1815", "quantity": 1},
                                        ),
                                        ToolCallRequest(
                                            call_id="bad_args",
                                            name="search_restaurants",
                                            arguments={"max_eta_minutes": "20 minutes"},
                                        ),
                                    )
                                ),
                            )
                        ),
                        MockTurnScript(events=(ProviderTextDelta(text="Blocked."),)),
                    ]
                )
                o_po = GenieOrchestrator(
                    provider=p_po, store=store, vault=vault, quota=quota, asgi_app=app
                )
                evs_po = await _collect(
                    o_po.run_turn(
                        user_id=uid,
                        bearer_token=tok,
                        conversation_id=conv_id,
                        user_message="Preview my order please.",
                    )
                )
                err_codes = {e.error_code for e in evs_po if isinstance(e, ToolCallErrorEvent)}
                assert "PREVIEW_ONLY_TURN_GUARD" in err_codes
                assert "INVALID_TOOL_ARGUMENTS" in err_codes

                # 4. Preview invalidation persists even if provider fails later in the turn.
                p_prev = MockLLMProvider(
                    scripts=[
                        MockTurnScript(
                            events=(
                                ProviderToolCalls(
                                    calls=(
                                        ToolCallRequest(
                                            call_id="pv1", name="preview_order", arguments={}
                                        ),
                                    )
                                ),
                            )
                        )
                    ]
                )
                o_prev = GenieOrchestrator(
                    provider=p_prev, store=store, vault=vault, quota=quota, asgi_app=app
                )
                await _collect(
                    o_prev.run_turn(
                        user_id=uid,
                        bearer_token=tok,
                        conversation_id=conv_id,
                        user_message="Preview my order",
                    )
                )
                # Two retryable failures ensure both initial attempt and single retry fail.
                p_fail = MockLLMProvider(
                    scripts=[
                        MockTurnScript(events=(), raise_error=ProviderTimeoutError()),
                        MockTurnScript(events=(), raise_error=ProviderTimeoutError()),
                    ]
                )
                o_fail = GenieOrchestrator(
                    provider=p_fail, store=store, vault=vault, quota=quota, asgi_app=app
                )
                evs_inv = await _collect(
                    o_fail.run_turn(
                        user_id=uid,
                        bearer_token=tok,
                        conversation_id=conv_id,
                        user_message="Yes, but wait let me think",
                    )
                )
                assert any(isinstance(e, ErrorEvent) for e in evs_inv)
                detail = store.get_session_detail(user_id=uid, conversation_id=conv_id)
                assert detail["pending_preview"] is None
                assert detail["state"] == "CART_ACTIVE"

                # 5. Failed retryable LLM attempt that emits tool calls before raising must reset
                # attempt-local step_calls so the retry's text-only reply executes zero tools.
                class _EmitCallsThenFailProvider:
                    provider_name = "mock"
                    model_id = "mock-emit-fail-v1"

                    def __init__(self) -> None:
                        self.calls = 0

                    async def stream_chat(self, **_kwargs):
                        self.calls += 1
                        if self.calls == 1:
                            yield ProviderToolCalls(
                                calls=(
                                    ToolCallRequest(
                                        call_id="leak",
                                        name="search_restaurants",
                                        arguments={"open_only": True},
                                    ),
                                )
                            )
                            raise ProviderError("transient", retryable=True)
                        yield ProviderTextDelta(text="Recovered.")

                o_retry = GenieOrchestrator(
                    provider=_EmitCallsThenFailProvider(),
                    store=store,
                    vault=vault,
                    quota=quota,
                    asgi_app=app,
                )
                evs_rt = await _collect(
                    o_retry.run_turn(
                        user_id=uid,
                        bearer_token=tok,
                        conversation_id=conv_id,
                        user_message="Hello again",
                    )
                )
                assert "Recovered." in "".join(
                    e.text for e in evs_rt if isinstance(e, TextDeltaEvent)
                )
                assert not any(isinstance(e, ToolCallErrorEvent) for e in evs_rt)
                assert next(e for e in evs_rt if isinstance(e, DoneEvent)).tool_calls_count == 0

                # 6. Early close right after MessageStartEvent releases turn lease cleanly.
                gen = o_retry.run_turn(
                    user_id=uid,
                    bearer_token=tok,
                    conversation_id=conv_id,
                    user_message="Quick ping",
                )
                first_ev = await anext(gen)
                assert isinstance(first_ev, MessageStartEvent)
                await gen.aclose()
                # Confirm lease was cleared immediately so another turn does not hit TURN_CONFLICT.
                with factory() as db:
                    srow = db.get(ChatSession, conv_id)
                    assert srow is not None and srow.active_turn_id is None

        asyncio.run(run())
    finally:
        engine.dispose()
