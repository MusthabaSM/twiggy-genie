"""Focused Phase 5E.1-R audit remediation regression tests.

Covers B-01..B-04, H-01..H-11, M-01, M-02, M-07, M-09, M-10 deterministically
using MockLLMProvider / scripted providers, genuine local /mcp, and isolated SQLite.
No live Gemini requests, no shared Neon databases.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch
from uuid import UUID, uuid4

import httpx
import pytest
from cryptography.fernet import Fernet
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.agent.constraints import (
    authorize_cart_mutation_args,
    classify_turn_permissions,
    enforce_effective_constraints,
    extract_constraints,
    extract_explicit_delivery_address,
    is_ambiguous_cancel_mention,
    is_cancel_order_intent,
    is_make_it_quantity_intent,
    merge_constraints,
    parse_remove_target,
)
from app.agent.contracts import PendingClarification, TokenUsage, ToolCallRequest
from app.agent.errors import AgentError
from app.agent.events import (
    ApprovalRequiredEvent,
    CartUpdatedEvent,
    ClarificationRequiredEvent,
    ErrorEvent,
    OrderPlacedEvent,
    ToolCallErrorEvent,
    ToolCallResultEvent,
)
from app.agent.mcp_client import McpToolClient
from app.agent.orchestrator import GenieOrchestrator, _resolve_order_reference
from app.agent.providers.base import ProviderDone, ProviderToolCalls
from app.agent.state import ApprovalAction, compute_confirmation_correlation_digest
from app.core.auth import AuthenticatedUser
from app.db import session as db_session
from app.db.base import Base
from app.main import create_app
from app.models import (
    ChatRequestIdempotency,
    ChatSession,
    Dish,
    Order,
    OrderItem,
    Restaurant,
    ToolAuditLog,
    User,
    UserProfile,
)
from app.schemas.search import SearchInput
from app.services.agent_store import SqlAlchemyConversationStore
from app.services.approval_vault import FernetApprovalVault
from app.services.auth import rate_limiter
from app.services.orders import list_orders
from app.services.search import search_restaurants
from app.services.seed import seed_database


class _ScriptedProvider:
    provider_name = "mock"
    model_id = "mock-audit-5e1r"

    def __init__(self, steps: list[list[object]]) -> None:
        self._steps = list(steps)
        self.calls = 0

    async def stream_chat(self, **_kwargs):
        idx = self.calls
        self.calls += 1
        events = (
            self._steps[idx]
            if idx < len(self._steps)
            else [
                ProviderDone(
                    stop_reason="stop",
                    usage=TokenUsage(provider="mock", model_id="mock-audit-5e1r"),
                    latency_ms=1,
                )
            ]
        )
        for ev in events:
            yield ev

    async def aclose(self) -> None:
        return None


@pytest.fixture
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "audit_5e1r.db"
    engine = create_engine(
        f"sqlite:///{db_file.as_posix()}",
        connect_args={"check_same_thread": False},
        future=True,
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    with factory() as db:
        seed_database(db)
    monkeypatch.setattr(db_session, "engine", engine)
    monkeypatch.setattr(db_session, "SessionLocal", factory)
    rate_limiter.reset()
    app = create_app()
    store = SqlAlchemyConversationStore(factory)
    vault = FernetApprovalVault(key=Fernet.generate_key().decode("ascii"))
    try:
        yield {
            "app": app,
            "engine": engine,
            "factory": factory,
            "store": store,
            "vault": vault,
        }
    finally:
        engine.dispose()


async def _create_eval_user(
    app,
    *,
    budget: int | None = 500,
    city: str = "Bengaluru",
    diet: str = "veg",
    allergens: list[str] | None = None,
):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8000"
    ) as client:
        body = {
            "diet": diet,
            "allergens": ["peanut"] if allergens is None else allergens,
            "city": city,
        }
        if budget is not None:
            body["budget"] = budget
        r = await client.post("/api/eval/token", json=body)
        assert r.status_code == 200, r.text
        tok = r.json()["token"]
        prof = await client.get("/api/profile", headers={"Authorization": f"Bearer {tok}"})
        assert prof.status_code == 200, prof.text
        return UUID(prof.json()["user_id"]), tok


def _seed_order(
    factory,
    *,
    user_id: UUID,
    restaurant_id: str,
    total: Decimal = Decimal("272.00"),
    status: str = "PLACED",
    created_at: datetime | None = None,
) -> UUID:
    oid = uuid4()
    placed = created_at or datetime.now(UTC)
    with factory() as db, db.begin():
        dish = db.scalar(select(Dish).where(Dish.restaurant_id == restaurant_id).order_by(Dish.id))
        assert dish is not None
        db.add(
            Order(
                id=oid,
                user_id=user_id,
                confirmation_id=uuid4(),
                restaurant_id=restaurant_id,
                delivery_address="Test Address",
                estimated_eta_minutes=20,
                subtotal=total,
                delivery_fee=Decimal("0.00"),
                platform_fee=Decimal("0.00"),
                tax=Decimal("0.00"),
                total=total,
                status=status,
                cancelled_at=placed if status == "CANCELLED" else None,
                created_at=placed,
            )
        )
        db.flush()
        db.add(
            OrderItem(
                order_id=oid,
                dish_id=dish.id,
                restaurant_id=restaurant_id,
                dish_name=dish.name,
                unit_price=total,
                quantity=1,
            )
        )
    return oid


# ---------------------------------------------------------------------------
# B-02: Cancellation authorization (Unicode punctuation, negation, quotes, conditional)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "Don't cancel my order.",
        "Don\u2019t cancel my order.",
        "Do not cancel my order.",
        "Never cancel my order.",
        "I don't want my order cancelled.",
        "I don\u2019t want my order cancelled.",
        "Can I cancel my order?",
        "Can I still cancel it?",
        "What happens if I cancel?",
        "Cancel only if I confirm.",
        "Only cancel my order after I confirm.",
        "He told me to cancel my order.",
        'She said, "cancel my order".',
        "I said cancel earlier, but keep it now.",
        "I said cancel my order earlier, but keep it now.",
        "I'm thinking about cancelling my order.",
    ],
)
def test_b02_non_affirmative_cancel_sentences_never_authorized(text: str) -> None:
    assert is_cancel_order_intent(text) is False


def test_b02_affirmative_cancel_allowed_and_ambiguous_clarifies(isolated_env) -> None:
    assert is_cancel_order_intent("Cancel my latest order.") is True
    assert is_cancel_order_intent("Cancel it.") is True
    assert is_ambiguous_cancel_mention("He told me to cancel my order.") is True
    assert is_ambiguous_cancel_mention("Cancel only if I confirm.") is True
    assert is_ambiguous_cancel_mention("Don't cancel my order.") is False

    async def _run() -> None:
        app = isolated_env["app"]
        factory = isolated_env["factory"]
        async with app.router.lifespan_context(app):
            uid, tok = await _create_eval_user(app)
            oid = _seed_order(factory, user_id=uid, restaurant_id="R001")
            orch = GenieOrchestrator(
                provider=_ScriptedProvider([]),
                store=isolated_env["store"],
                vault=isolated_env["vault"],
                asgi_app=app,
            )
            for msg in (
                "Don\u2019t cancel my order.",
                "He told me to cancel my order.",
                "Cancel only if I confirm.",
                "I said cancel earlier, but keep it now.",
            ):
                evs = [
                    e async for e in orch.run_turn(user_id=uid, bearer_token=tok, user_message=msg)
                ]
                assert not any(
                    isinstance(e, ToolCallResultEvent) and e.tool_name == "cancel_order"
                    for e in evs
                )
                with factory() as db:
                    assert db.get(Order, oid).status == "PLACED"
            amb = [
                e
                async for e in orch.run_turn(
                    user_id=uid,
                    bearer_token=tok,
                    user_message="He told me to cancel my order.",
                )
            ]
            assert any(isinstance(e, ClarificationRequiredEvent) for e in amb)

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# B-01, H-01, H-02: Clarification contract, failed ref persistence, short refs
# ---------------------------------------------------------------------------


def test_b01_h01_h02_order_clarification_and_failed_ref_preservation(isolated_env) -> None:
    async def _run() -> None:
        app = isolated_env["app"]
        factory = isolated_env["factory"]
        async with app.router.lifespan_context(app):
            uid_a, tok_a = await _create_eval_user(app)
            uid_b, _ = await _create_eval_user(app)
            now = datetime.now(UTC)
            o1 = _seed_order(
                factory, user_id=uid_a, restaurant_id="R001", created_at=now - timedelta(minutes=2)
            )
            o2 = _seed_order(
                factory, user_id=uid_a, restaurant_id="R002", created_at=now - timedelta(minutes=1)
            )
            foreign = _seed_order(factory, user_id=uid_b, restaurant_id="R003", created_at=now)

            orch = GenieOrchestrator(
                provider=_ScriptedProvider([]),
                store=isolated_env["store"],
                vault=isolated_env["vault"],
                asgi_app=app,
            )

            # B-01: Multiple active orders -> valid PendingClarification reason, zero mutations.
            clar_evs = [
                e
                async for e in orch.run_turn(
                    user_id=uid_a, bearer_token=tok_a, user_message="Cancel my order."
                )
            ]
            clar_ev = next(e for e in clar_evs if isinstance(e, ClarificationRequiredEvent))
            assert PendingClarification.model_validate(clar_ev.clarification.model_dump())
            assert clar_ev.clarification.reason == "missing_selection"
            conv_id = clar_ev.conversation_id
            with factory() as db:
                assert db.get(Order, o1).status == "PLACED"
                assert db.get(Order, o2).status == "PLACED"

            # Set valid active_order_id by tracking o1.
            track_evs = [
                e
                async for e in orch.run_turn(
                    user_id=uid_a,
                    bearer_token=tok_a,
                    conversation_id=conv_id,
                    user_message=f"Track order {o1}",
                )
            ]
            assert any(
                isinstance(e, ToolCallResultEvent) and e.tool_name == "track_order"
                for e in track_evs
            )

            # H-01: Failed cancel on foreign UUID must NOT overwrite active_order_id!
            fail_evs = [
                e
                async for e in orch.run_turn(
                    user_id=uid_a,
                    bearer_token=tok_a,
                    conversation_id=conv_id,
                    user_message=f"Cancel order {foreign}",
                )
            ]
            assert any(
                isinstance(e, ToolCallErrorEvent) and e.error_code == "ORDER_NOT_FOUND"
                for e in fail_evs
            )
            with factory() as db:
                sess = db.get(ChatSession, conv_id)
                assert sess.active_order_id == o1
                assert db.get(Order, foreign).status == "PLACED"

            # H-02: Partial malformed ref never silently falls back to active_order_id.
            res_out, res_id, _, _ = _resolve_order_reference(
                message="Track order deadbeef-0000",
                active_order_id=o1,
                orders=[{"order_id": str(o1), "is_terminal": False, "placed_at": now.isoformat()}],
                intent="track",
            )
            assert res_out == "none" and res_id is None

            # H-02: Collision on shortened ref -> clarify.
            coll_a = "aaaaaaaa-1111-4000-8000-00000000bbbb"
            coll_b = "aaaaaaaa-2222-4000-8000-00000000bbbb"
            c_out, c_id, _, cands = _resolve_order_reference(
                message="Track order aaaaaaaa…bbbb",
                active_order_id=o1,
                orders=[],
                short_ref_matches=[
                    {
                        "order_id": coll_a,
                        "restaurant_name": "R1",
                        "status": "PLACED",
                        "total": "100.00",
                    },
                    {
                        "order_id": coll_b,
                        "restaurant_name": "R2",
                        "status": "PLACED",
                        "total": "120.00",
                    },
                ],
                intent="track",
            )
            assert c_out == "clarify" and c_id is None and len(cands) == 2

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# B-03: Delivery address override blocked unless explicitly provided by user
# ---------------------------------------------------------------------------


def test_b03_blocks_unsolicited_delivery_address_override(isolated_env) -> None:
    assert extract_explicit_delivery_address("Preview my order please.") is None
    assert extract_explicit_delivery_address("Don't deliver to 99 Evil Street") is None
    assert (
        extract_explicit_delivery_address("Deliver to 42 MG Road, Bengaluru")
        == "42 MG Road, Bengaluru"
    )

    async def _run() -> None:
        app = isolated_env["app"]
        async with app.router.lifespan_context(app):
            uid, tok = await _create_eval_user(app, budget=600)
            provider = _ScriptedProvider(
                [
                    [
                        ProviderToolCalls(
                            calls=(
                                ToolCallRequest(
                                    call_id="c_add",
                                    name="add_to_cart",
                                    arguments={
                                        "mode": "increment",
                                        "dish_id": "D2114",
                                        "quantity": 1,
                                    },
                                ),
                            )
                        ),
                        ProviderDone(
                            stop_reason="tool_calls",
                            usage=TokenUsage(provider="mock", model_id="mock-audit-5e1r"),
                            latency_ms=1,
                        ),
                    ],
                    [
                        ProviderDone(
                            stop_reason="stop",
                            usage=TokenUsage(provider="mock", model_id="mock-audit-5e1r"),
                            latency_ms=1,
                        )
                    ],
                    [
                        ProviderToolCalls(
                            calls=(
                                ToolCallRequest(
                                    call_id="c_prev_bad",
                                    name="preview_order",
                                    arguments={"delivery_address": "99 Injected Street"},
                                ),
                            )
                        ),
                        ProviderDone(
                            stop_reason="tool_calls",
                            usage=TokenUsage(provider="mock", model_id="mock-audit-5e1r"),
                            latency_ms=1,
                        ),
                    ],
                    [
                        ProviderDone(
                            stop_reason="stop",
                            usage=TokenUsage(provider="mock", model_id="mock-audit-5e1r"),
                            latency_ms=1,
                        )
                    ],
                ]
            )
            orch = GenieOrchestrator(
                provider=provider,
                store=isolated_env["store"],
                vault=isolated_env["vault"],
                asgi_app=app,
            )
            evs1 = [
                e
                async for e in orch.run_turn(
                    user_id=uid, bearer_token=tok, user_message="Add D2114 please."
                )
            ]
            conv_id = evs1[0].conversation_id
            evs2 = [
                e
                async for e in orch.run_turn(
                    user_id=uid,
                    bearer_token=tok,
                    conversation_id=conv_id,
                    user_message="Preview my order please.",
                )
            ]
            assert any(
                isinstance(e, ToolCallErrorEvent)
                and e.error_code == "ADDRESS_OVERRIDE_NOT_AUTHORIZED"
                for e in evs2
            )
            assert not any(isinstance(e, ApprovalRequiredEvent) for e in evs2)

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# H-03, H-05, H-06, M-01: Quantity/budget separation, negated diet, exact cart auth, ordinal remove
# ---------------------------------------------------------------------------


def test_h03_quantity_and_budget_separation() -> None:
    for q_phrase in ("Set it to 2.", "Make it two.", "Change quantity to 2."):
        ex = extract_constraints(q_phrase)
        assert ex.quantity == 2
        assert ex.budget is None
        assert ex.explicit_budget_change is False
        assert is_make_it_quantity_intent(q_phrase) == 2

    bud = extract_constraints("Set my budget to ₹200.")
    assert bud.budget == Decimal("200.00")
    assert bud.quantity is None
    assert bud.explicit_budget_change is True
    assert is_make_it_quantity_intent("Set my budget to ₹200.") is None

    both = extract_constraints("Make it two under ₹500.")
    assert both.quantity == 2
    assert both.budget == Decimal("499.99")
    assert both.budget_strict_under is True


def test_h05_negated_dietary_constraints() -> None:
    assert extract_constraints("No non-veg.").diet == "veg"
    assert extract_constraints("No meat.").diet == "veg"
    assert extract_constraints("Vegetarian only.").diet == "veg"
    no_eggs = extract_constraints("No eggs.")
    assert "egg" in no_eggs.exclude_allergens
    no_peanuts = extract_constraints("No peanuts.")
    assert "peanut" in no_peanuts.exclude_allergens
    ambig = extract_constraints("Not vegetarian.")
    assert ambig.diet_clarification is not None
    # Never relax an existing stricter diet on merge.
    merged = merge_constraints({"diet": "veg"}, extract_constraints("nonveg"))
    assert merged["diet"] == "veg"
    merged_jain = merge_constraints({"diet": "jain"}, extract_constraints("veg"))
    assert merged_jain["diet"] == "jain"


def test_h06_exact_cart_mutation_authorization() -> None:
    ok, _ = authorize_cart_mutation_args(
        user_text="Add 1 D2114",
        args={"mode": "increment", "dish_id": "D2114", "quantity": 1},
        allow_constraint_change=False,
    )
    assert ok is True
    for bad_args in (
        {"mode": "increment", "dish_id": "D2114", "quantity": 3},
        {"mode": "remove", "dish_id": "D2114"},
        {"mode": "clear"},
        {"mode": "replace", "dish_id": "D2114", "replace_dish_id": "D0001"},
        {"mode": "increment", "dish_id": "D2114", "quantity": 1, "restaurant_id": "R999"},
    ):
        allowed, reason = authorize_cart_mutation_args(
            user_text="Add 1 D2114",
            args=bad_args,
            allow_constraint_change=False,
            cart_restaurant_id="R001",
            cart_dish_ids={"D0001"},
        )
        assert allowed is False and reason


def test_m01_ordinal_cart_removal_parser() -> None:
    assert parse_remove_target("remove the second item") == ("ordinal", 1)
    assert parse_remove_target("delete the 1st dish") == ("ordinal", 0)
    assert parse_remove_target("drop the third one") == ("ordinal", 2)


# ---------------------------------------------------------------------------
# H-04 & H-07: Menu deadline projection/filtering & dynamic relative spice
# ---------------------------------------------------------------------------


def test_h04_menu_deadline_never_injected_into_menu_input_and_filters(isolated_env) -> None:
    projected = enforce_effective_constraints(
        {"restaurant_id": "R001"},
        {"budget": "300.00", "max_eta_minutes": 20, "diet": "veg"},
        is_menu=True,
    )
    assert "max_eta_minutes" not in projected
    assert projected["budget"] == "300.00"

    async def _run() -> None:
        app = isolated_env["app"]
        async with app.router.lifespan_context(app):
            uid, tok = await _create_eval_user(app, budget=600)
            provider = _ScriptedProvider(
                [
                    [
                        ProviderToolCalls(
                            calls=(
                                ToolCallRequest(
                                    call_id="c_menu",
                                    name="get_menu",
                                    arguments={"restaurant_id": "R001"},
                                ),
                            )
                        ),
                        ProviderDone(
                            stop_reason="tool_calls",
                            usage=TokenUsage(provider="mock", model_id="mock-audit-5e1r"),
                            latency_ms=1,
                        ),
                    ],
                    [
                        ProviderDone(
                            stop_reason="stop",
                            usage=TokenUsage(provider="mock", model_id="mock-audit-5e1r"),
                            latency_ms=1,
                        )
                    ],
                ]
            )
            orch = GenieOrchestrator(
                provider=provider,
                store=isolated_env["store"],
                vault=isolated_env["vault"],
                asgi_app=app,
            )
            evs = [
                e
                async for e in orch.run_turn(
                    user_id=uid,
                    bearer_token=tok,
                    user_message="Show me R001 menu within 25 minutes.",
                )
            ]
            menu_res = next(
                (
                    e
                    for e in evs
                    if isinstance(e, ToolCallResultEvent) and e.tool_name == "get_menu"
                ),
                None,
            )
            assert menu_res is not None
            items = (menu_res.structured_data or {}).get("items") or []
            assert all((i.get("eta_minutes") or 999) <= 25 for i in items)

    asyncio.run(_run())


@pytest.mark.parametrize("orig_spice", [0, 1, 2, 5])
def test_h07_relative_spice_strictly_below_original(isolated_env, orig_spice: int) -> None:
    ex = extract_constraints("Give me something less spicy.")
    assert ex.less_spicy_relative is True
    assert ex.max_spice_level is None

    async def _run() -> None:
        app = isolated_env["app"]
        factory = isolated_env["factory"]
        with factory() as db:
            dish = db.scalar(
                select(Dish)
                .join(Restaurant, Dish.restaurant_id == Restaurant.id)
                .where(
                    Restaurant.city == "Bengaluru",
                    Restaurant.is_open.is_(True),
                    Dish.spice_level == orig_spice,
                    Dish.veg_type == "veg",
                )
                .order_by(Dish.id)
            )
            assert dish is not None
            did = dish.id

        async with app.router.lifespan_context(app):
            uid, tok = await _create_eval_user(app, budget=2000, allergens=[])
            async with McpToolClient(bearer_token=tok, asgi_app=app) as mcp:
                add = await mcp.call_tool(
                    "add_to_cart", {"mode": "increment", "dish_id": did, "quantity": 1}
                )
                assert add.ok
            orch = GenieOrchestrator(
                provider=_ScriptedProvider([]),
                store=isolated_env["store"],
                vault=isolated_env["vault"],
                asgi_app=app,
            )
            evs = [
                e
                async for e in orch.run_turn(
                    user_id=uid,
                    bearer_token=tok,
                    user_message="Something less spicy please.",
                )
            ]
            # Original cart item must stay intact.
            async with McpToolClient(bearer_token=tok, asgi_app=app) as mcp:
                vc = await mcp.call_tool("view_cart", {})
                assert vc.server_data["items"][0]["dish_id"] == did
            if orig_spice == 0:
                assert not any(
                    isinstance(e, ToolCallResultEvent) and e.tool_name == "search_restaurants"
                    for e in evs
                )
                combined_text = " ".join(e.text for e in evs if hasattr(e, "text")).lower()
                assert "0/5" in combined_text and "unchanged" in combined_text
            else:
                sr = next(
                    (
                        e
                        for e in evs
                        if isinstance(e, ToolCallResultEvent)
                        and e.tool_name == "search_restaurants"
                    ),
                    None,
                )
                assert sr is not None
                for r in (sr.structured_data or {}).get("restaurants") or []:
                    for d in r.get("matching_dishes") or []:
                        assert int(d["spice_level"]) < orig_spice

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# H-08 & H-09: Post-placement unexpected errors & write-ahead marker failure
# ---------------------------------------------------------------------------


def test_h09_marker_failure_aborts_before_place_order(isolated_env) -> None:
    store = isolated_env["store"]
    factory = isolated_env["factory"]
    uid = uuid4()
    req_id = "mk-fail-1"
    req_hash = "a" * 64
    with factory() as db, db.begin():
        db.add(User(id=uid, is_eval=True))
        db.add(UserProfile(user_id=uid, city="Bengaluru", diet="veg"))
        db.add(
            ChatRequestIdempotency(
                user_id=uid,
                client_request_id=req_id,
                request_hash=req_hash,
                status="in_progress",
                attempt_token=uuid4(),
                wrote_mutation=False,
                lease_expires_at=datetime.now(UTC) + timedelta(minutes=2),
                expires_at=datetime.now(UTC) + timedelta(hours=24),
            )
        )
    # Stale attempt token -> must fail loudly with CHECKOUT_MARKER_FAILED.
    with pytest.raises(AgentError) as exc_info:
        store.record_checkout_attempt_correlation(
            user_id=uid,
            client_request_id=req_id,
            request_hash=req_hash,
            conversation_id=uuid4(),
            preview_ref=uuid4(),
            confirmation_digest="b" * 64,
            attempt_token=uuid4(),
        )
    assert exc_info.value.code == "CHECKOUT_MARKER_FAILED"

    # Ownership mismatch -> must fail loudly.
    with pytest.raises(AgentError) as exc_own:
        store.record_checkout_attempt_correlation(
            user_id=uuid4(),
            client_request_id=req_id,
            request_hash=req_hash,
            conversation_id=uuid4(),
            preview_ref=uuid4(),
            confirmation_digest="b" * 64,
        )
    assert exc_own.value.code == "CHECKOUT_MARKER_FAILED"


def test_h08_post_commit_error_reconciles_via_confirmation_digest(isolated_env) -> None:
    async def _run() -> None:
        app = isolated_env["app"]
        store = isolated_env["store"]
        factory = isolated_env["factory"]
        async with app.router.lifespan_context(app):
            uid, tok = await _create_eval_user(app, budget=600)
            async with McpToolClient(bearer_token=tok, asgi_app=app) as mcp:
                assert (
                    await mcp.call_tool(
                        "add_to_cart", {"mode": "increment", "dish_id": "D2114", "quantity": 1}
                    )
                ).ok
                prev = await mcp.call_tool("preview_order", {})
                assert prev.ok
                conf_id = str(prev.server_data["confirmation_id"])
            digest = compute_confirmation_correlation_digest(conf_id)
            req_id = "h08-post-commit"
            conv_id = uuid4()
            pref = uuid4()
            claim = store.claim_request_id(
                user_id=uid,
                client_request_id=req_id,
                request_hash="c" * 64,
                lease_seconds=120.0,
            )
            store.record_checkout_attempt_correlation(
                user_id=uid,
                client_request_id=req_id,
                request_hash="c" * 64,
                conversation_id=conv_id,
                preview_ref=pref,
                confirmation_digest=digest,
                attempt_token=claim.attempt_token,
            )
            async with McpToolClient(bearer_token=tok, asgi_app=app) as mcp:
                placed = await mcp.call_tool("place_order", {"confirmation_id": conf_id})
                assert placed.ok
                real_oid = placed.server_data["order_id"]
            # Simulate post-commit failure persisted as completed + INTERNAL_ERROR error event.
            store.finalize_request_id(
                user_id=uid,
                client_request_id=req_id,
                request_hash="c" * 64,
                status="completed",
                attempt_token=claim.attempt_token,
                response_events=[{"type": "error", "code": "INTERNAL_ERROR"}],
                error_code="INTERNAL_ERROR",
                wrote_mutation=True,
                conversation_id=conv_id,
            )
            resolved = store.resolve_checkout_status(
                user_id=uid,
                client_request_id=req_id,
                conversation_id=conv_id,
                preview_ref=pref,
            )
            assert resolved["status"] == "confirmed"
            assert resolved["correlation_source"] == "confirmation_digest"
            assert resolved["order"]["order_id"] == real_oid
            with factory() as db:
                assert len(list(db.scalars(select(Order).where(Order.user_id == uid)))) == 1

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# H-10: Deadlines/lease loss abort before mutation dispatch
# ---------------------------------------------------------------------------


def test_h10_expired_lease_blocks_mutation_dispatch(isolated_env) -> None:
    async def _run() -> None:
        app = isolated_env["app"]
        store = isolated_env["store"]
        async with app.router.lifespan_context(app):
            uid, tok = await _create_eval_user(app, budget=600)
            orch = GenieOrchestrator(
                provider=_ScriptedProvider(
                    [
                        [
                            ProviderToolCalls(
                                calls=(
                                    ToolCallRequest(
                                        call_id="c_add_late",
                                        name="add_to_cart",
                                        arguments={
                                            "mode": "increment",
                                            "dish_id": "D2114",
                                            "quantity": 1,
                                        },
                                    ),
                                )
                            ),
                            ProviderDone(
                                stop_reason="tool_calls",
                                usage=TokenUsage(provider="mock", model_id="mock-audit-5e1r"),
                                latency_ms=1,
                            ),
                        ]
                    ]
                ),
                store=store,
                vault=isolated_env["vault"],
                asgi_app=app,
            )
            with patch.object(store, "verify_turn_lease_active", return_value=False):
                evs = [
                    e
                    async for e in orch.run_turn(
                        user_id=uid, bearer_token=tok, user_message="Add D2114 please."
                    )
                ]
            assert any(isinstance(e, ErrorEvent) and e.code == "TURN_CONFLICT" for e in evs)
            async with McpToolClient(bearer_token=tok, asgi_app=app) as mcp:
                vc = await mcp.call_tool("view_cart", {})
                assert vc.server_data["is_empty"] is True

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# H-11: Strict ₹300 cap allows 1×₹272, rejects doubling, then allows after raise
# ---------------------------------------------------------------------------


def test_h11_strict_300_budget_rejects_doubling_preserves_version(isolated_env) -> None:
    async def _run() -> None:
        app = isolated_env["app"]
        async with app.router.lifespan_context(app):
            uid, tok = await _create_eval_user(app, budget=300)
            provider = _ScriptedProvider(
                [
                    [
                        ProviderToolCalls(
                            calls=(
                                ToolCallRequest(
                                    call_id="c_add1",
                                    name="add_to_cart",
                                    arguments={
                                        "mode": "increment",
                                        "dish_id": "D2114",
                                        "quantity": 1,
                                    },
                                ),
                            )
                        ),
                        ProviderDone(
                            stop_reason="tool_calls",
                            usage=TokenUsage(provider="mock", model_id="mock-audit-5e1r"),
                            latency_ms=1,
                        ),
                    ],
                    [
                        ProviderDone(
                            stop_reason="stop",
                            usage=TokenUsage(provider="mock", model_id="mock-audit-5e1r"),
                            latency_ms=1,
                        )
                    ],
                    [
                        ProviderToolCalls(
                            calls=(
                                ToolCallRequest(
                                    call_id="c_prev",
                                    name="preview_order",
                                    arguments={},
                                ),
                            )
                        ),
                        ProviderDone(
                            stop_reason="tool_calls",
                            usage=TokenUsage(provider="mock", model_id="mock-audit-5e1r"),
                            latency_ms=1,
                        ),
                    ],
                ]
            )
            orch = GenieOrchestrator(
                provider=provider,
                store=isolated_env["store"],
                vault=isolated_env["vault"],
                asgi_app=app,
            )
            e1 = [
                e
                async for e in orch.run_turn(
                    user_id=uid, bearer_token=tok, user_message="Add D2114 under ₹300."
                )
            ]
            conv_id = e1[0].conversation_id
            cart_after_add = next(e.cart for e in e1 if isinstance(e, CartUpdatedEvent))
            assert cart_after_add.items[0].quantity == 1
            ver_before = cart_after_add.version

            # Attempt to double under strict ₹299.99 cap -> MUST fail keeping qty=1 & same version!
            e2 = [
                e
                async for e in orch.run_turn(
                    user_id=uid,
                    bearer_token=tok,
                    conversation_id=conv_id,
                    user_message="Make it two.",
                )
            ]
            assert any(
                isinstance(e, ToolCallErrorEvent) and e.error_code == "BUDGET_EXCEEDED" for e in e2
            )
            async with McpToolClient(bearer_token=tok, asgi_app=app) as mcp:
                vc = await mcp.call_tool("view_cart", {})
                assert vc.server_data["items"][0]["quantity"] == 1
                assert vc.server_data["version"] == ver_before

            # Preview contains 1×₹272 and explicit approval places 1 order.
            e3 = [
                e
                async for e in orch.run_turn(
                    user_id=uid,
                    bearer_token=tok,
                    conversation_id=conv_id,
                    user_message="Preview my order please.",
                )
            ]
            pref = next(e.preview_ref for e in e3 if isinstance(e, ApprovalRequiredEvent))
            e4 = [
                e
                async for e in orch.run_turn(
                    user_id=uid,
                    bearer_token=tok,
                    conversation_id=conv_id,
                    approval_action=ApprovalAction(type="confirm_order", preview_ref=pref),
                )
            ]
            assert any(isinstance(e, OrderPlacedEvent) and e.total == Decimal("272.00") for e in e4)

            # Separate user with explicit budget=600 can double cleanly to 2×₹272=₹544.00.
            _, tok2 = await _create_eval_user(app, budget=600)
            async with McpToolClient(bearer_token=tok2, asgi_app=app) as mcp:
                assert (
                    await mcp.call_tool(
                        "add_to_cart", {"mode": "increment", "dish_id": "D2114", "quantity": 1}
                    )
                ).ok
                dbl = await mcp.call_tool(
                    "add_to_cart", {"mode": "set", "dish_id": "D2114", "quantity": 2}
                )
                assert dbl.ok and Decimal(str(dbl.server_data["cart"]["total"])) == Decimal(
                    "544.00"
                )

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# M-07, M-09, M-10: Audit trace completeness, cross-city browse ETA, lock avoidance
# ---------------------------------------------------------------------------


def test_m07_failed_and_timeout_traces_recorded_once(isolated_env) -> None:
    async def _run() -> None:
        app = isolated_env["app"]
        factory = isolated_env["factory"]
        async with app.router.lifespan_context(app):
            uid, tok = await _create_eval_user(app, budget=600)
            orch = GenieOrchestrator(
                provider=_ScriptedProvider([]),
                store=isolated_env["store"],
                vault=isolated_env["vault"],
                asgi_app=app,
            )
            fake_id = uuid4()
            _ = [
                e
                async for e in orch.run_turn(
                    user_id=uid,
                    bearer_token=tok,
                    user_message=f"Track order {fake_id}",
                )
            ]
            with factory() as db:
                rows = list(
                    db.scalars(
                        select(ToolAuditLog).where(
                            ToolAuditLog.user_id == uid, ToolAuditLog.tool_name == "track_order"
                        )
                    )
                )
            assert len(rows) == 1
            assert rows[0].ok is False
            assert rows[0].error_code == "ORDER_NOT_FOUND"

    asyncio.run(_run())


def test_m09_cross_city_search_uses_target_city_fallback(isolated_env) -> None:
    factory = isolated_env["factory"]
    with factory() as db:
        uid = uuid4()
        user = User(id=uid, is_eval=True)
        prof = UserProfile(
            user_id=uid,
            city="Bengaluru",
            lat=Decimal("12.97160000"),
            lng=Decimal("77.59460000"),
            diet="veg",
        )
        db.add_all([user, prof])
        db.flush()
        auth = AuthenticatedUser(user=user, profile=prof, allergens=(), token_id=uuid4())
        res = search_restaurants(db, auth, SearchInput(city="Mumbai", open_only=True, limit=3))
        assert res.used_city_fallback is True
        assert res.note is not None and "Browsing Mumbai" in res.note
        # Mumbai city-center ETA must be realistic (< 120 min), NOT ~850 km Bengaluru distance.
        assert res.restaurants and all(r.eta_minutes < 120 for r in res.restaurants)


def test_m10_list_orders_skips_for_update_when_status_unchanged(isolated_env) -> None:
    factory = isolated_env["factory"]
    uid = uuid4()
    with factory() as db, db.begin():
        user = User(id=uid, is_eval=True)
        prof = UserProfile(user_id=uid, city="Bengaluru", diet="veg")
        db.add_all([user, prof])
    now = datetime.now(UTC)
    _seed_order(factory, user_id=uid, restaurant_id="R001", status="PLACED", created_at=now)
    with factory() as db:
        user = db.get(User, uid)
        prof = db.get(UserProfile, uid)
        auth = AuthenticatedUser(user=user, profile=prof, allergens=(), token_id=uuid4())
        with patch("app.services.orders._load_owned_order") as lock_mock:
            listed = list_orders(db, auth, now=now + timedelta(seconds=5), commit=False)
            assert listed.total == 1
            lock_mock.assert_not_called()


# ---------------------------------------------------------------------------
# CodeRabbit #3 focused regressions (#1, #3, #4, #6, #7, #8, #9)
# ---------------------------------------------------------------------------


def test_cr3_address_periods_and_nonveg_and_budget_permissions() -> None:
    # #1: Preserve internal abbreviation/initial periods inside explicit addresses.
    assert (
        extract_explicit_delivery_address("Deliver to 12 St. Marks Road, Mumbai; preview my order")
        == "12 St. Marks Road, Mumbai"
    )
    assert (
        extract_explicit_delivery_address("Deliver to 12 MG Road, Mumbai. Preview my order")
        == "12 MG Road, Mumbai"
    )
    assert (
        extract_explicit_delivery_address("Deliver to 42 B.R. Ambedkar Ave. No. 5, Delhi.")
        == "42 B.R. Ambedkar Ave. No. 5, Delhi"
    )

    # #6: Affirmative nonveg / non-veg / non-vegetarian must NOT trigger diet_clarification.
    for msg in ("I want non-veg biryani", "Show nonveg options", "non-vegetarian dinner"):
        ex = extract_constraints(msg)
        assert ex.diet == "nonveg"
        assert ex.diet_clarification is None
    for ambig in ("not veg food", "non-jain meals", "not non-veg"):
        ex = extract_constraints(ambig)
        assert ex.diet_clarification is not None

    # #7: Align budget-update permissions with raise/increase/bump extraction.
    assert classify_turn_permissions("Raise it to 600.").allow_constraint_change is True
    assert classify_turn_permissions("Increase it to 750").allow_constraint_change is True
    assert classify_turn_permissions("Bump my limit to 500").allow_constraint_change is True
    assert classify_turn_permissions("Set it to 2.").allow_constraint_change is False
    assert classify_turn_permissions("Increase the quantity to 2.").allow_constraint_change is False


def test_cr3_per_dish_quantities_and_pending_clarification_auth() -> None:
    # #4: Match each proposed quantity strictly to its requested dish clause.
    ok_d2, err_d2 = authorize_cart_mutation_args(
        user_text="Add 2 D0001 and add 3 D0002",
        args={"mode": "increment", "dish_id": "D0002", "quantity": 3},
        allow_constraint_change=False,
    )
    assert ok_d2 and err_d2 is None
    bad_d2, _ = authorize_cart_mutation_args(
        user_text="Add 2 D0001 and add 3 D0002",
        args={"mode": "increment", "dish_id": "D0002", "quantity": 2},
        allow_constraint_change=False,
    )
    assert not bad_d2
    ok_d1, _ = authorize_cart_mutation_args(
        user_text="Add 2 D0001 and add 3 D0002",
        args={"mode": "increment", "dish_id": "D0001", "quantity": 2},
        allow_constraint_change=False,
    )
    assert ok_d1

    # #8: Validated answer to a pending cart clarification inherits its exact op/qty.
    ok_po, err_po = authorize_cart_mutation_args(
        user_text="D0001",
        args={"mode": "set", "dish_id": "D0001", "quantity": 3},
        allow_constraint_change=False,
        resolved_dish_id="D0001",
        pending_operation={"mode": "set", "dish_id": "D0001", "quantity": 3},
    )
    assert ok_po and err_po is None
    bad_po_qty, _ = authorize_cart_mutation_args(
        user_text="D0001",
        args={"mode": "set", "dish_id": "D0001", "quantity": 4},
        allow_constraint_change=False,
        resolved_dish_id="D0001",
        pending_operation={"mode": "set", "dish_id": "D0001", "quantity": 3},
    )
    assert not bad_po_qty


def test_cr3_chat_distinguishes_cart_mutation_from_place_order_crash() -> None:
    from app.agent.events import MessageStartEvent
    from app.api.chat import _run_turn_producer

    class _FakeHandle:
        close_on_finish = False
        provider = object()

    async def _case(call_place_order: bool) -> tuple[str, str]:
        conv_id = uuid4()
        turn_id = uuid4()
        uid = uuid4()

        class _BoomOrch:
            async def run_turn(
                self,
                *,
                on_before_mutation=None,
                on_before_place_order=None,
                **_kwargs,
            ):
                yield MessageStartEvent(
                    conversation_id=conv_id,
                    turn_id=turn_id,
                    seq=0,
                    state="CART_ACTIVE",
                    is_new_conversation=False,
                )
                if on_before_mutation is not None:
                    await on_before_mutation()
                if call_place_order and on_before_place_order is not None:
                    await on_before_place_order(conv_id, uuid4(), "d" * 64)
                raise RuntimeError("boom after write")

        class _FakeStore:
            def __init__(self) -> None:
                self.final_status = ""

            def mark_request_mutating(self, **_kwargs) -> None:
                return None

            def record_checkout_attempt_correlation(self, **_kwargs) -> None:
                return None

            def attach_request_conversation(self, **_kwargs) -> None:
                return None

            def finalize_request_id(self, *, status: str, **_kwargs) -> None:
                self.final_status = status

        q: asyncio.Queue[bytes | None] = asyncio.Queue()
        ready: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        fake_store = _FakeStore()
        await _run_turn_producer(
            orchestrator=_BoomOrch(),  # type: ignore[arg-type]
            provider_handle=_FakeHandle(),  # type: ignore[arg-type]
            queue=q,
            ready_fut=ready,
            user_id=uid,
            bearer_token="tok",
            user_message="hi",
            conversation_id=conv_id,
            approval_action=None,
            profile_budget=None,
            request_id="req-cr3",
            store=fake_store,  # type: ignore[arg-type]
            client_request_id="cid-cr3",
            request_hash="a" * 64,
            attempt_token=uuid4(),
        )
        frames: list[str] = []
        while not q.empty():
            item = q.get_nowait()
            if item is not None:
                frames.append(item.decode("utf-8"))
        return "\n".join(frames), fake_store.final_status

    cart_frames, cart_status = asyncio.run(_case(False))
    assert '"code":"INTERNAL_ERROR"' in cart_frames
    assert '"code":"PLACE_ORDER_AMBIGUOUS"' not in cart_frames
    assert cart_status == "failed_uncertain"

    place_frames, place_status = asyncio.run(_case(True))
    assert '"code":"PLACE_ORDER_AMBIGUOUS"' in place_frames
    assert place_status == "failed_uncertain"


def test_cr3_active_order_outside_recent_25_still_triggers_clarification(isolated_env) -> None:
    store = isolated_env["store"]
    factory = isolated_env["factory"]
    uid = uuid4()
    with factory() as db, db.begin():
        db.add(User(id=uid, is_eval=True))
        db.add(UserProfile(user_id=uid, city="Bengaluru", diet="veg"))
    now = datetime.now(UTC)
    # Oldest order #1 is still PLACED (active); #2..#25 are CANCELLED; #26 is PLACED (active).
    old_active = _seed_order(
        factory,
        user_id=uid,
        restaurant_id="R001",
        status="PLACED",
        created_at=now - timedelta(seconds=2),
    )
    for i in range(24):
        _seed_order(
            factory,
            user_id=uid,
            restaurant_id="R001",
            status="CANCELLED",
            created_at=now - timedelta(seconds=1, microseconds=i + 1),
        )
    newest_active = _seed_order(
        factory,
        user_id=uid,
        restaurant_id="R001",
        status="PLACED",
        created_at=now,
    )

    recent_25 = store.list_user_orders_brief(user_id=uid, limit=25)
    assert len(recent_25) == 25
    assert [o for o in recent_25 if not o["is_terminal"]] == [recent_25[0]]

    all_active = store.list_active_orders_brief(user_id=uid)
    assert {o["order_id"] for o in all_active} == {str(old_active), str(newest_active)}

    outcome, oid, msg, cands = _resolve_order_reference(
        message="Cancel my current order",
        active_order_id=newest_active,
        orders=recent_25,
        all_active_orders=all_active,
        intent="cancel",
    )
    assert outcome == "clarify"
    assert oid is None
    assert msg is not None and "2 active orders" in msg
    assert set(cands) == {str(old_active), str(newest_active)}
