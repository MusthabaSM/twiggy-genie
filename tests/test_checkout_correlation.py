"""Part A exact zero-migration checkout correlation regression tests.

Verifies that uncertain-order recovery correlates strictly via server-side
client_request_id -> chat_request_idempotency -> SHA-256 confirmation_id digest
or completed order_placed event, NEVER heuristically by restaurant_id + total.
"""

from __future__ import annotations

import asyncio
from decimal import Decimal
from uuid import UUID, uuid4

import httpx
from cryptography.fernet import Fernet
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker

from app.agent.events import OrderPreviewEvent
from app.agent.mcp_client import McpToolClient, McpTransportError
from app.agent.orchestrator import GenieOrchestrator
from app.agent.providers.base import ProviderTextDelta, ProviderToolCalls
from app.agent.providers.mock import MockLLMProvider, MockTurnScript
from app.agent.state import ApprovalAction, compute_confirmation_correlation_digest
from app.core.auth import authenticate_access_token
from app.db import session as db_session
from app.db.base import Base
from app.main import create_app
from app.models import ChatRequestIdempotency, Dish, DishAllergen, Order, Restaurant
from app.schemas.cart import CartMutationInput
from app.schemas.checkout import PlaceOrderInput
from app.services.agent_store import (
    CHECKOUT_CORRELATION_MARKER_KEY,
    DatabaseQuotaLimiter,
    SqlAlchemyConversationStore,
    compute_chat_request_hash,
)
from app.services.approval_vault import FernetApprovalVault
from app.services.auth import rate_limiter
from app.services.cart import add_to_cart
from app.services.checkout import place_order, preview_order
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
    return db_file, engine, factory, app, store, vault, quota, key


async def _create_eval_user(app, *, diet="veg", allergens=None, city="Bengaluru", budget=2000):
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


def _pick_veg_dish(factory, *, city="Bengaluru"):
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
                Restaurant.city == city,
                Restaurant.is_open.is_(True),
                Dish.veg_type == "veg",
                Dish.price >= Decimal("120.00"),
                Dish.price <= Decimal("300.00"),
            )
            .order_by(Dish.price.asc(), Dish.id.asc())
        ).all()
        for dish, rest in rows:
            if dish.id not in peanuts:
                return dish.id, rest.id, Decimal(str(dish.price)), dish.name
    raise AssertionError("No veg dish found")


def _count_orders(factory, user_id: UUID) -> int:
    with factory() as db:
        return int(
            db.scalar(select(func.count()).select_from(Order).where(Order.user_id == user_id)) or 0
        )


def _place_direct_order(factory, token: str, dish_id: str, quantity: int = 1) -> tuple[UUID, str]:
    with factory() as db:
        user = authenticate_access_token(token, db)
        add_to_cart(
            db,
            user,
            CartMutationInput(dish_id=dish_id, quantity=quantity, mode="set"),
        )
        db.commit()
        prev = preview_order(db, user)
        db.commit()
        placed = place_order(
            db,
            user,
            PlaceOrderInput(confirmation_id=str(prev.confirmation_id)),
        )
        db.commit()
        return UUID(str(placed.order_id)), str(prev.confirmation_id)


async def _run_preview_turn(
    *, app, store, vault, quota, factory, user_id: UUID, token: str, dish_id: str, quantity: int = 1
) -> tuple[UUID, UUID]:
    with factory() as db:
        user = authenticate_access_token(token, db)
        add_to_cart(
            db,
            user,
            CartMutationInput(dish_id=dish_id, quantity=quantity, mode="set"),
        )
        db.commit()
    provider = MockLLMProvider(
        scripts=[
            MockTurnScript(
                events=(
                    ProviderToolCalls(calls=[ToolCallRequest_shim("tc1", "preview_order", {})]),
                )
            ),
            MockTurnScript(events=(ProviderTextDelta(text="Preview ready."),)),
        ]
    )
    orch = GenieOrchestrator(provider=provider, store=store, vault=vault, quota=quota, asgi_app=app)
    conv_id = None
    preview_ref = None
    seen = []
    async for ev in orch.run_turn(
        user_id=user_id,
        bearer_token=token,
        user_message="Preview my order",
        profile_budget=Decimal("2000.00"),
    ):
        seen.append(type(ev).__name__)
        conv_id = ev.conversation_id
        if isinstance(ev, OrderPreviewEvent):
            preview_ref = ev.preview.preview_ref
    assert conv_id is not None and preview_ref is not None, f"No preview emitted; seen={seen}"
    return conv_id, preview_ref


def ToolCallRequest_shim(call_id: str, tool_name: str, arguments: dict):
    from app.agent.contracts import ToolCallRequest

    return ToolCallRequest(call_id=call_id, name=tool_name, arguments=arguments)


async def _with_lifespan(app, coro_fn):
    async with app.router.lifespan_context(app):
        return await coro_fn()


def _assert_no_secrets(payload: dict, raw_confirmation_ids: list[str] | None = None) -> None:
    text = str(payload)
    assert "confirmation_id" not in text
    assert "extra_approval_token" not in text
    assert CHECKOUT_CORRELATION_MARKER_KEY not in text
    assert "gAAAA" not in text
    for cid in raw_confirmation_ids or []:
        assert cid not in text


def test_unrelated_identical_order_not_attributed_and_auth_isolated(tmp_path, monkeypatch):
    """Scenarios 1, 2, 4, 10: identical rest+total+dish+qty never falsely attributed."""
    _, engine, factory, app, store, vault, quota, _ = _setup_env(
        tmp_path, monkeypatch, "corr_unrelated"
    )
    try:

        async def _run():
            tok_a, uid_a = await _create_eval_user(app)
            tok_b, _ = await _create_eval_user(app)
            dish_id, _, _, _ = _pick_veg_dish(factory)

            # Existing identical order (same restaurant, total, dish, quantity).
            existing_oid, existing_cid = _place_direct_order(factory, tok_a, dish_id, quantity=1)
            assert _count_orders(factory, uid_a) == 1

            # Create a fresh preview in a conversation.
            conv_id, preview_ref = await _run_preview_turn(
                app=app,
                store=store,
                vault=vault,
                quota=quota,
                factory=factory,
                user_id=uid_a,
                token=tok_a,
                dish_id=dish_id,
            )
            other_conv = uuid4()

            # Simulate write-ahead correlation marker for a lost response BEFORE placement.
            req_id = "apr-lost-before"
            req_hash = compute_chat_request_hash(
                conversation_id=conv_id,
                message=None,
                approval_action={"type": "confirm_order", "preview_ref": str(preview_ref)},
            )
            claim = store.claim_request_id(
                user_id=uid_a,
                client_request_id=req_id,
                request_hash=req_hash,
                lease_seconds=60.0,
            )
            store.record_checkout_attempt_correlation(
                user_id=uid_a,
                client_request_id=req_id,
                request_hash=req_hash,
                conversation_id=conv_id,
                preview_ref=preview_ref,
                confirmation_digest=compute_confirmation_correlation_digest(uuid4()),
                attempt_token=claim.attempt_token,
            )
            store.finalize_request_id(
                user_id=uid_a,
                client_request_id=req_id,
                request_hash=req_hash,
                status="failed_uncertain",
                attempt_token=claim.attempt_token,
                wrote_mutation=True,
                conversation_id=conv_id,
            )

            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8000"
            ) as client:
                # Requires auth.
                r401 = await client.get(
                    "/api/chat/checkout-status", params={"client_request_id": req_id}
                )
                assert r401.status_code == 401

                # Must NOT attribute existing_oid despite identical restaurant, total, dish & qty!
                r_same = await client.get(
                    "/api/chat/checkout-status",
                    params={
                        "client_request_id": req_id,
                        "conversation_id": str(conv_id),
                        "preview_ref": str(preview_ref),
                    },
                    headers={"Authorization": f"Bearer {tok_a}"},
                )
                assert r_same.status_code == 200
                body = r_same.json()
                assert body["status"] == "uncertain"
                assert body["order"] is None
                assert body["correlation_source"] == "none"
                _assert_no_secrets(body, [existing_cid])

                # Wrong conversation ID cannot read correlation.
                r_other_conv = await client.get(
                    "/api/chat/checkout-status",
                    params={
                        "client_request_id": req_id,
                        "conversation_id": str(other_conv),
                        "preview_ref": str(preview_ref),
                    },
                    headers={"Authorization": f"Bearer {tok_a}"},
                )
                assert r_other_conv.status_code == 200
                assert r_other_conv.json()["status"] == "uncertain"
                assert r_other_conv.json()["order"] is None

                # Wrong preview_ref cannot match marker.
                r_wrong_pref = await client.get(
                    "/api/chat/checkout-status",
                    params={
                        "client_request_id": req_id,
                        "conversation_id": str(conv_id),
                        "preview_ref": str(uuid4()),
                    },
                    headers={"Authorization": f"Bearer {tok_a}"},
                )
                assert r_wrong_pref.status_code == 200
                assert r_wrong_pref.json()["status"] == "uncertain"
                assert r_wrong_pref.json()["order"] is None

                # Missing client_request_id row returns uncertain.
                r_missing = await client.get(
                    "/api/chat/checkout-status",
                    params={"client_request_id": "apr-does-not-exist"},
                    headers={"Authorization": f"Bearer {tok_a}"},
                )
                assert r_missing.status_code == 200
                assert r_missing.json()["status"] == "uncertain"
                assert r_missing.json()["order"] is None

                # Cross-user isolation: User B cannot correlate User A's client_request_id.
                r_user_b = await client.get(
                    "/api/chat/checkout-status",
                    params={"client_request_id": req_id},
                    headers={"Authorization": f"Bearer {tok_b}"},
                )
                assert r_user_b.status_code == 200
                assert r_user_b.json()["status"] == "uncertain"
                assert r_user_b.json()["order"] is None

                # wrote_mutation=True with missing marker returns uncertain.
                req_no_marker = "apr-no-marker"
                h2 = compute_chat_request_hash(
                    conversation_id=conv_id, message="hi", approval_action=None
                )
                c2 = store.claim_request_id(
                    user_id=uid_a,
                    client_request_id=req_no_marker,
                    request_hash=h2,
                    lease_seconds=60.0,
                )
                store.mark_request_mutating(
                    user_id=uid_a,
                    client_request_id=req_no_marker,
                    request_hash=h2,
                    attempt_token=c2.attempt_token,
                )
                r_nomarker = await client.get(
                    "/api/chat/checkout-status",
                    params={"client_request_id": req_no_marker},
                    headers={"Authorization": f"Bearer {tok_a}"},
                )
                assert r_nomarker.status_code == 200
                assert r_nomarker.json()["status"] == "uncertain"
                assert r_nomarker.json()["order"] is None

            assert _count_orders(factory, uid_a) == 1
            assert existing_oid is not None

        asyncio.run(_with_lifespan(app, _run))
    finally:
        engine.dispose()


def test_lost_response_after_commit_restart_multiple_identical_and_before_commit(
    tmp_path, monkeypatch
):
    """Scenarios 3, 5, 6, 7, 8: exact digest match survives drops, restarts & identical orders."""
    db_file, engine, factory, app, store, vault, quota, key = _setup_env(
        tmp_path, monkeypatch, "corr_recovery"
    )
    try:

        async def _run():
            tok, uid = await _create_eval_user(app)
            dish_id, _, _, _ = _pick_veg_dish(factory)

            # Place TWO identical orders (same restaurant, total, dish, quantity).
            oid_1, cid_1 = _place_direct_order(factory, tok, dish_id, quantity=1)
            oid_2, cid_2 = _place_direct_order(factory, tok, dish_id, quantity=1)
            assert _count_orders(factory, uid) == 2

            # Run a preview + real approval whose MCP place_order COMMITS then drops transport!
            conv_id, preview_ref = await _run_preview_turn(
                app=app,
                store=store,
                vault=vault,
                quota=quota,
                factory=factory,
                user_id=uid,
                token=tok,
                dish_id=dish_id,
            )
            req_post_commit = "apr-post-commit"
            req_hash = compute_chat_request_hash(
                conversation_id=conv_id,
                message=None,
                approval_action={"type": "confirm_order", "preview_ref": str(preview_ref)},
            )
            claim = store.claim_request_id(
                user_id=uid,
                client_request_id=req_post_commit,
                request_hash=req_hash,
                lease_seconds=60.0,
            )

            class _DropAfterPlaceMcp(McpToolClient):
                async def call_tool(
                    self, tool_name: str, arguments: dict, *, tool_call_id: str | None = None
                ):
                    res = await super().call_tool(tool_name, arguments, tool_call_id=tool_call_id)
                    if tool_name == "place_order":
                        raise McpTransportError("Simulated response drop after DB commit")
                    return res

            async def _on_before_place(cid: UUID, pref: UUID, digest: str) -> None:
                store.record_checkout_attempt_correlation(
                    user_id=uid,
                    client_request_id=req_post_commit,
                    request_hash=req_hash,
                    conversation_id=cid,
                    preview_ref=pref,
                    confirmation_digest=digest,
                    attempt_token=claim.attempt_token,
                )

            orch = GenieOrchestrator(
                provider=MockLLMProvider(),
                store=store,
                vault=vault,
                quota=quota,
                mcp_client_factory=lambda t: _DropAfterPlaceMcp(bearer_token=t, asgi_app=app),
            )
            async for _ in orch.run_turn(
                user_id=uid,
                bearer_token=tok,
                conversation_id=conv_id,
                approval_action=ApprovalAction(type="confirm_order", preview_ref=preview_ref),
                profile_budget=Decimal("2000.00"),
                on_before_place_order=_on_before_place,
            ):
                pass
            # Leave row as failed_uncertain (or even in_progress on hard crash).
            store.finalize_request_id(
                user_id=uid,
                client_request_id=req_post_commit,
                request_hash=req_hash,
                status="failed_uncertain",
                attempt_token=claim.attempt_token,
                wrote_mutation=True,
                conversation_id=conv_id,
            )
            # Three identical orders now exist (oid_1, oid_2, and the newly committed order).
            assert _count_orders(factory, uid) == 3

            # Simulate FULL application restart against the same SQLite DB file.
            restart_engine = create_engine(
                f"sqlite:///{db_file.as_posix()}",
                connect_args={"check_same_thread": False},
                future=True,
            )
            restart_factory = sessionmaker(
                bind=restart_engine, autoflush=False, expire_on_commit=False
            )
            monkeypatch.setattr(db_session, "SessionLocal", restart_factory)
            restart_app = create_app()
            try:
                async with restart_app.router.lifespan_context(restart_app):
                    async with httpx.AsyncClient(
                        transport=httpx.ASGITransport(app=restart_app),
                        base_url="http://127.0.0.1:8000",
                    ) as client:
                        r = await client.get(
                            "/api/chat/checkout-status",
                            params={
                                "client_request_id": req_post_commit,
                                "conversation_id": str(conv_id),
                                "preview_ref": str(preview_ref),
                            },
                            headers={"Authorization": f"Bearer {tok}"},
                        )
                        assert r.status_code == 200
                        data = r.json()
                        assert data["status"] == "confirmed"
                        assert data["correlation_source"] == "confirmation_digest"
                        matched_id = UUID(data["order"]["order_id"])
                        assert matched_id not in {oid_1, oid_2}
                        _assert_no_secrets(data, [cid_1, cid_2])

                    # Also verify raw in_progress row (before finalize ran) resolves identically!
                    with restart_factory() as db, db.begin():
                        row = db.get(ChatRequestIdempotency, (uid, req_post_commit))
                        assert row is not None
                        row.status = "in_progress"
                    async with httpx.AsyncClient(
                        transport=httpx.ASGITransport(app=restart_app),
                        base_url="http://127.0.0.1:8000",
                    ) as client:
                        r_prog = await client.get(
                            "/api/chat/checkout-status",
                            params={
                                "client_request_id": req_post_commit,
                                "conversation_id": str(conv_id),
                                "preview_ref": str(preview_ref),
                            },
                            headers={"Authorization": f"Bearer {tok}"},
                        )
                        assert r_prog.status_code == 200
                        assert r_prog.json()["status"] == "confirmed"
                        assert UUID(r_prog.json()["order"]["order_id"]) == matched_id

                    # Concurrent second browser tab loses response BEFORE placement commit.
                    conv_2, pref_2 = await _run_preview_turn(
                        app=restart_app,
                        store=SqlAlchemyConversationStore(restart_factory),
                        vault=FernetApprovalVault(key=key),
                        quota=DatabaseQuotaLimiter(
                            restart_factory, global_rpm=200, global_rpd=1000, user_rpm=100
                        ),
                        factory=restart_factory,
                        user_id=uid,
                        token=tok,
                        dish_id=dish_id,
                    )
                    req_pre_commit = "apr-pre-commit-tab2"
                    h2 = compute_chat_request_hash(
                        conversation_id=conv_2,
                        message=None,
                        approval_action={"type": "confirm_order", "preview_ref": str(pref_2)},
                    )
                    rstore = SqlAlchemyConversationStore(restart_factory)
                    claim2 = rstore.claim_request_id(
                        user_id=uid,
                        client_request_id=req_pre_commit,
                        request_hash=h2,
                        lease_seconds=60.0,
                    )

                    class _DropBeforePlaceMcp(McpToolClient):
                        async def call_tool(
                            self,
                            tool_name: str,
                            arguments: dict,
                            *,
                            tool_call_id: str | None = None,
                        ):
                            if tool_name == "place_order":
                                raise McpTransportError("Simulated drop before DB commit")
                            return await super().call_tool(
                                tool_name, arguments, tool_call_id=tool_call_id
                            )

                    async def _on_before_place_2(cid: UUID, pref: UUID, digest: str) -> None:
                        rstore.record_checkout_attempt_correlation(
                            user_id=uid,
                            client_request_id=req_pre_commit,
                            request_hash=h2,
                            conversation_id=cid,
                            preview_ref=pref,
                            confirmation_digest=digest,
                            attempt_token=claim2.attempt_token,
                        )

                    orch2 = GenieOrchestrator(
                        provider=MockLLMProvider(),
                        store=rstore,
                        vault=FernetApprovalVault(key=key),
                        quota=DatabaseQuotaLimiter(
                            restart_factory, global_rpm=200, global_rpd=1000, user_rpm=100
                        ),
                        mcp_client_factory=lambda t: _DropBeforePlaceMcp(
                            bearer_token=t, asgi_app=restart_app
                        ),
                    )
                    async for _ in orch2.run_turn(
                        user_id=uid,
                        bearer_token=tok,
                        conversation_id=conv_2,
                        approval_action=ApprovalAction(type="confirm_order", preview_ref=pref_2),
                        profile_budget=Decimal("2000.00"),
                        on_before_place_order=_on_before_place_2,
                    ):
                        pass
                    rstore.finalize_request_id(
                        user_id=uid,
                        client_request_id=req_pre_commit,
                        request_hash=h2,
                        status="failed_uncertain",
                        attempt_token=claim2.attempt_token,
                        wrote_mutation=True,
                        conversation_id=conv_2,
                    )
                    assert _count_orders(restart_factory, uid) == 3

                    async with httpx.AsyncClient(
                        transport=httpx.ASGITransport(app=restart_app),
                        base_url="http://127.0.0.1:8000",
                    ) as client:
                        r_pre = await client.get(
                            "/api/chat/checkout-status",
                            params={
                                "client_request_id": req_pre_commit,
                                "conversation_id": str(conv_2),
                                "preview_ref": str(pref_2),
                            },
                            headers={"Authorization": f"Bearer {tok}"},
                        )
                        assert r_pre.status_code == 200
                        assert r_pre.json()["status"] == "uncertain"
                        assert r_pre.json()["order"] is None
                        assert r_pre.json()["correlation_source"] == "none"
            finally:
                restart_engine.dispose()

        asyncio.run(_with_lifespan(app, _run))
    finally:
        engine.dispose()


def test_completed_checkout_replay_and_status_endpoint_no_duplicate(tmp_path, monkeypatch):
    """Scenario 9: replay strips internal marker, returns exact order, zero duplicate orders."""
    import json

    from app.api.chat import ProviderHandle, get_chat_provider_factory, get_chat_vault_factory

    _, engine, factory, app, store, vault, quota, _ = _setup_env(
        tmp_path, monkeypatch, "corr_replay"
    )
    app.dependency_overrides[get_chat_vault_factory] = lambda: lambda: vault
    app.dependency_overrides[get_chat_provider_factory] = lambda: (
        lambda: ProviderHandle(provider=MockLLMProvider(scripts=[]), close_on_finish=False)
    )
    try:

        def _extract_order_placed_id(sse_text: str) -> UUID:
            for block in sse_text.split("\n\n"):
                if "event: order_placed" in block:
                    for line in block.splitlines():
                        if line.startswith("data: "):
                            data = json.loads(line[6:])
                            return UUID(str(data["order_id"]))
            raise AssertionError(f"No order_placed event in SSE: {sse_text[:400]}")

        async def _run():
            tok, uid = await _create_eval_user(app)
            dish_id, _, _, _ = _pick_veg_dish(factory)
            conv_id, preview_ref = await _run_preview_turn(
                app=app,
                store=store,
                vault=vault,
                quota=quota,
                factory=factory,
                user_id=uid,
                token=tok,
                dish_id=dish_id,
            )
            req_id = "apr-replay-exact"
            payload = {
                "conversation_id": str(conv_id),
                "approval_action": {"type": "confirm_order", "preview_ref": str(preview_ref)},
                "client_request_id": req_id,
            }
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8000"
            ) as client:
                r1 = await client.post(
                    "/api/chat/stream",
                    json=payload,
                    headers={"Authorization": f"Bearer {tok}"},
                )
                assert r1.status_code == 200
                oid_r1 = _extract_order_placed_id(r1.text)
                assert CHECKOUT_CORRELATION_MARKER_KEY not in r1.text
                assert _count_orders(factory, uid) == 1
                with factory() as db:
                    persisted_oid = db.scalar(select(Order.id).where(Order.user_id == uid))
                assert oid_r1 == persisted_oid

                # Replay exact request ID -> no duplicate order, no internal marker leaked.
                r2 = await client.post(
                    "/api/chat/stream",
                    json=payload,
                    headers={"Authorization": f"Bearer {tok}"},
                )
                assert r2.status_code == 200
                assert r2.headers.get("X-Idempotent-Replay") == "true"
                oid_r2 = _extract_order_placed_id(r2.text)
                assert oid_r2 == persisted_oid
                assert CHECKOUT_CORRELATION_MARKER_KEY not in r2.text
                assert _count_orders(factory, uid) == 1

                # Status endpoint confirms via idempotency_event with exact order.
                rs = await client.get(
                    "/api/chat/checkout-status",
                    params={
                        "client_request_id": req_id,
                        "conversation_id": str(conv_id),
                        "preview_ref": str(preview_ref),
                    },
                    headers={"Authorization": f"Bearer {tok}"},
                )
                assert rs.status_code == 200
                body = rs.json()
                assert body["status"] == "confirmed"
                assert body["correlation_source"] == "idempotency_event"
                assert UUID(body["order"]["order_id"]) == persisted_oid
                _assert_no_secrets(body)

                # Wrong preview_ref against completed request must return uncertain (not order A).
                rs_wrong = await client.get(
                    "/api/chat/checkout-status",
                    params={
                        "client_request_id": req_id,
                        "conversation_id": str(conv_id),
                        "preview_ref": str(uuid4()),
                    },
                    headers={"Authorization": f"Bearer {tok}"},
                )
                assert rs_wrong.status_code == 200
                assert rs_wrong.json()["status"] == "uncertain"
                assert rs_wrong.json()["order"] is None

                # Confirm claim_request_id defense-in-depth strips any stray correlation marker.
                stray_id = "apr-stray-marker"
                h = compute_chat_request_hash(
                    conversation_id=conv_id, message="replay-check", approval_action=None
                )
                c = store.claim_request_id(
                    user_id=uid, client_request_id=stray_id, request_hash=h, lease_seconds=60.0
                )
                store.finalize_request_id(
                    user_id=uid,
                    client_request_id=stray_id,
                    request_hash=h,
                    status="completed",
                    attempt_token=c.attempt_token,
                    response_events=[
                        {CHECKOUT_CORRELATION_MARKER_KEY: {"confirmation_digest": "deadbeef"}},
                        {"type": "text_delta", "text": "ok"},
                    ],
                )
                replay = store.claim_request_id(
                    user_id=uid, client_request_id=stray_id, request_hash=h, lease_seconds=60.0
                )
                assert replay.outcome == "replay"
                assert replay.replay_events == [{"type": "text_delta", "text": "ok"}]

        asyncio.run(_with_lifespan(app, _run))
    finally:
        engine.dispose()
