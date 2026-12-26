"""Phase 5E.1 regression tests: conversational order references (A-L),
natural customer-facing order copy, OrderSummary batch previews, and title derivation.
"""

from __future__ import annotations

import asyncio
import re
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import httpx
from cryptography.fernet import Fernet
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import sessionmaker

from app.agent.orchestrator import GenieOrchestrator
from app.agent.providers.base import ProviderToolCalls
from app.agent.providers.mock import MockLLMProvider, MockTurnScript
from app.agent.state import ApprovalAction
from app.core.auth import authenticate_access_token
from app.db import session as db_session
from app.db.base import Base
from app.main import create_app
from app.models import (
    ChatMessage,
    ChatSession,
    Dish,
    DishAllergen,
    Order,
    OrderStatusHistory,
    Restaurant,
)
from app.schemas.cart import CartMutationInput
from app.schemas.checkout import PlaceOrderInput
from app.services.agent_store import DatabaseQuotaLimiter, SqlAlchemyConversationStore
from app.services.approval_vault import FernetApprovalVault
from app.services.auth import rate_limiter
from app.services.cart import add_to_cart
from app.services.checkout import place_order, preview_order
from app.services.orders import list_orders
from app.services.seed import seed_database

_FULL_UUID_RE = re.compile(
    r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b",
    re.IGNORECASE,
)
_RAW_UPPER_STATUS_RE = re.compile(
    r"\b(?:PLACED|ACCEPTED|PREPARING|OUT_FOR_DELIVERY|DELIVERED|CANCELLED)\b"
)


def _setup(tmp_path, monkeypatch, name: str):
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


async def _eval_user(app, *, city="Bengaluru", budget=2000):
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


def _pick_dishes(factory, *, count: int = 3):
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
                Dish.price >= Decimal("100.00"),
                Dish.price <= Decimal("300.00"),
            )
            .order_by(Restaurant.id.asc(), Dish.price.asc(), Dish.id.asc())
        ).all()
        picked = []
        seen_rest: set[str] = set()
        for dish, rest in rows:
            if dish.id in peanuts or rest.id in seen_rest:
                continue
            seen_rest.add(rest.id)
            picked.append((dish.id, dish.name, rest.id, rest.name))
            if len(picked) >= count:
                return picked
    raise AssertionError("Insufficient veg dishes found")


def _place_order_backdated(
    factory,
    token: str,
    dish_id: str,
    *,
    seconds_ago: int = 0,
    forced_status: str | None = None,
    quantity: int = 1,
) -> UUID:
    with factory() as db:
        user = authenticate_access_token(token, db)
        add_to_cart(db, user, CartMutationInput(dish_id=dish_id, quantity=quantity, mode="set"))
        db.commit()
        prev = preview_order(db, user)
        db.commit()
        placed = place_order(
            db,
            user,
            PlaceOrderInput(confirmation_id=str(prev.confirmation_id)),
        )
        db.commit()
        oid = placed.order_id
        order = db.get(Order, oid)
        assert order is not None
        if seconds_ago:
            order.created_at = datetime.now(UTC) - timedelta(seconds=seconds_ago)
        if forced_status:
            order.status = forced_status
            if forced_status == "CANCELLED":
                order.cancelled_at = datetime.now(UTC) - timedelta(seconds=max(1, seconds_ago - 1))
            if forced_status in {"DELIVERED", "CANCELLED"}:
                db.add(
                    OrderStatusHistory(
                        order_id=oid,
                        status=forced_status,
                        reason="Simulated test setup",
                        created_at=datetime.now(UTC) - timedelta(seconds=max(0, seconds_ago - 2)),
                    )
                )
        db.commit()
        return oid


def _get_status(factory, order_id: UUID) -> str:
    with factory() as db:
        order = db.get(Order, order_id)
        assert order is not None
        return order.status


async def _run_turn(
    orch: GenieOrchestrator,
    *,
    user_id: UUID,
    token: str,
    message: str = "",
    conversation_id: UUID | None = None,
    approval_action: ApprovalAction | None = None,
    profile_budget: Decimal | None = Decimal("2000.00"),
):
    events = []
    async for ev in orch.run_turn(
        user_id=user_id,
        bearer_token=token,
        user_message=message,
        conversation_id=conversation_id,
        approval_action=approval_action,
        profile_budget=profile_budget,
    ):
        events.append(ev)
    text = "".join(ev.text for ev in events if ev.type == "text_delta")
    conv_id = next((ev.conversation_id for ev in events if hasattr(ev, "conversation_id")), None)
    return conv_id, text, events


def _last_assistant_struct(factory, conv_id: UUID) -> dict:
    with factory() as db:
        msg = db.scalars(
            select(ChatMessage)
            .where(ChatMessage.session_id == conv_id, ChatMessage.role == "assistant")
            .order_by(ChatMessage.seq.desc())
        ).first()
        return dict(msg.structured_payload or {}) if msg else {}


def _assert_natural_text(text: str) -> None:
    assert not _FULL_UUID_RE.search(text), f"Raw UUID leaked in assistant text: {text!r}"
    assert not _RAW_UPPER_STATUS_RE.search(text), f"Raw uppercase status leaked: {text!r}"


def test_order_refs_cases_a_to_l(tmp_path, monkeypatch):
    async def run():
        _eng, factory, app, store, vault, quota, _key = _setup(tmp_path, monkeypatch, "refs")
        dishes = _pick_dishes(factory, count=3)
        provider = MockLLMProvider()

        async with app.router.lifespan_context(app):
            orch = GenieOrchestrator(
                provider=provider, store=store, vault=vault, quota=quota, asgi_app=app
            )
            tok_a, uid_a = await _eval_user(app)
            tok_b, uid_b = await _eval_user(app)

            # Case A: one active order resolves automatically and uses natural prose.
            oid1 = _place_order_backdated(factory, tok_a, dishes[0][0], seconds_ago=5)
            conv_a, txt_a, evs_a = await _run_turn(
                orch, user_id=uid_a, token=tok_a, message="Where is my order?"
            )
            _assert_natural_text(txt_a)
            assert dishes[0][3] in txt_a
            assert any(e.type == "tool_call_result" and e.tool_name == "track_order" for e in evs_a)
            assert _last_assistant_struct(factory, conv_a)["tracked_order"]["order_id"] == str(oid1)

            # Case H: "Can I still cancel it?" stays read-only (never calls cancel_order!).
            _, txt_h, evs_h = await _run_turn(
                orch,
                user_id=uid_a,
                token=tok_a,
                message="Can I still cancel it?",
                conversation_id=conv_a,
            )
            _assert_natural_text(txt_h)
            assert "yes, you can still cancel" in txt_h.lower()
            assert not any(getattr(e, "tool_name", None) == "cancel_order" for e in evs_h)
            assert _get_status(factory, oid1) == "PLACED"

            # Case B & I: multiple active orders with no session focus clarify, never cancel.
            oid2 = _place_order_backdated(factory, tok_a, dishes[1][0], seconds_ago=1)
            conv_b, txt_b, evs_b = await _run_turn(
                orch, user_id=uid_a, token=tok_a, message="Cancel it"
            )
            _assert_natural_text(txt_b)
            assert "2 active orders" in txt_b.lower()
            assert any(e.type == "clarification_required" for e in evs_b)
            assert _get_status(factory, oid1) == "PLACED"
            assert _get_status(factory, oid2) == "PLACED"

            # Case G: explicit UUID selects a different specific order deterministically.
            _, txt_g, _ = await _run_turn(
                orch,
                user_id=uid_a,
                token=tok_a,
                message=f"Track order {oid1}",
                conversation_id=conv_b,
            )
            _assert_natural_text(txt_g)
            assert _last_assistant_struct(factory, conv_b)["tracked_order"]["order_id"] == str(oid1)

            # Abbreviated ref echoed from assistant output also resolves when unique.
            short_oid1 = f"{str(oid1)[:8]}…{str(oid1)[-4:]}"
            _, txt_short, _ = await _run_turn(
                orch,
                user_id=uid_a,
                token=tok_a,
                message=f"Track order {short_oid1}",
                conversation_id=conv_b,
            )
            _assert_natural_text(txt_short)
            assert _last_assistant_struct(factory, conv_b)["tracked_order"]["order_id"] == str(oid1)

            # Case D: previously tracked older order (oid1), then "Cancel my latest order."
            # MUST cancel oid2 (newest), NOT oid1 (older)!
            _, txt_d, _ = await _run_turn(
                orch,
                user_id=uid_a,
                token=tok_a,
                message="Cancel my latest order.",
                conversation_id=conv_b,
            )
            _assert_natural_text(txt_d)
            assert _get_status(factory, oid2) == "CANCELLED"
            assert _get_status(factory, oid1) == "PLACED"
            assert _last_assistant_struct(factory, conv_b)["cancelled_order"]["order_id"] == str(
                oid2
            )

            # Case F: after cancellation, "Where is my order?" reports cancelled honestly.
            _, txt_f, _ = await _run_turn(
                orch,
                user_id=uid_a,
                token=tok_a,
                message="Where is my order?",
                conversation_id=conv_b,
            )
            _assert_natural_text(txt_f)
            assert "cancelled" in txt_f.lower()

            # Explicit "current order" targets active nonterminal oid1 rather than cancelled oid2.
            _, txt_cur, _ = await _run_turn(
                orch,
                user_id=uid_a,
                token=tok_a,
                message="Track my current order",
                conversation_id=conv_b,
            )
            _assert_natural_text(txt_cur)
            assert _last_assistant_struct(factory, conv_b)["tracked_order"]["order_id"] == str(oid1)

            # Case C: one active order (oid1) + completed orders resolves cleanly in fresh session.
            _, txt_c, _ = await _run_turn(
                orch, user_id=uid_a, token=tok_a, message="Where is my order?"
            )
            _assert_natural_text(txt_c)
            assert _get_status(factory, oid1) == "PLACED"
            assert dishes[0][3] in txt_c

            # Case E: latest order is DELIVERED while older oid1 is still PLACED.
            # "Cancel my latest order." MUST refuse to cancel latest and NEVER touch oid1!
            oid3 = _place_order_backdated(
                factory, tok_a, dishes[2][0], seconds_ago=0, forced_status="DELIVERED"
            )
            conv_e, txt_e, evs_e = await _run_turn(
                orch, user_id=uid_a, token=tok_a, message="Cancel my latest order."
            )
            _assert_natural_text(txt_e)
            assert "delivered" in txt_e.lower()
            assert any(
                e.type == "tool_call_error" and e.error_code == "CANCELLATION_NOT_ELIGIBLE"
                for e in evs_e
            )
            assert _get_status(factory, oid3) == "DELIVERED"
            assert _get_status(factory, oid1) == "PLACED"

            # Case J: simulated restart (fresh store/orchestrator on same DB) preserves context.
            restarted_store = SqlAlchemyConversationStore(factory)
            restarted_orch = GenieOrchestrator(
                provider=provider, store=restarted_store, vault=vault, quota=quota, asgi_app=app
            )
            _, txt_j, _ = await _run_turn(
                restarted_orch,
                user_id=uid_a,
                token=tok_a,
                message="Where is my order?",
                conversation_id=conv_e,
            )
            _assert_natural_text(txt_j)
            assert "delivered" in txt_j.lower()

            # Case K: account switching — User B cannot access User A's active order UUID.
            _, txt_k, evs_k = await _run_turn(
                restarted_orch,
                user_id=uid_b,
                token=tok_b,
                message=f"Cancel order {oid1}",
            )
            _assert_natural_text(txt_k)
            assert any(
                e.type == "tool_call_error" and e.error_code == "ORDER_NOT_FOUND" for e in evs_k
            )
            assert _get_status(factory, oid1) == "PLACED"

            # Case L: concurrent order from another session — User B creates two active orders
            # in separate flows; "Cancel my latest order." cancels only the newest one.
            b1 = _place_order_backdated(factory, tok_b, dishes[0][0], seconds_ago=10)
            b2 = _place_order_backdated(factory, tok_b, dishes[1][0], seconds_ago=1)
            _, txt_l1, _ = await _run_turn(
                restarted_orch, user_id=uid_b, token=tok_b, message="Track my latest order"
            )
            _assert_natural_text(txt_l1)
            assert dishes[1][3] in txt_l1
            _, txt_l2, _ = await _run_turn(
                restarted_orch, user_id=uid_b, token=tok_b, message="Cancel my latest order."
            )
            _assert_natural_text(txt_l2)
            assert _get_status(factory, b2) == "CANCELLED"
            assert _get_status(factory, b1) == "PLACED"
            # Explicit previous order reference cancels b1 without ambiguity.
            _, txt_l3, _ = await _run_turn(
                restarted_orch, user_id=uid_b, token=tok_b, message="Cancel my previous order."
            )
            _assert_natural_text(txt_l3)
            assert _get_status(factory, b1) == "CANCELLED"

    asyncio.run(run())


def test_order_summary_items_preview_and_no_n_plus_one(tmp_path, monkeypatch):
    async def run():
        engine, factory, app, _store, _vault, _quota, _key = _setup(tmp_path, monkeypatch, "n1")
        dishes = _pick_dishes(factory, count=3)
        async with app.router.lifespan_context(app):
            tok, _uid = await _eval_user(app)
            _place_order_backdated(factory, tok, dishes[0][0], quantity=2)
            with factory() as db:
                user = authenticate_access_token(tok, db)
                q1: list[str] = []

                def _count1(_conn, _cursor, stmt, _params, _ctx, _many):
                    q1.append(stmt)

                event.listen(engine, "before_cursor_execute", _count1)
                res1 = list_orders(db, user, commit=True)
                event.remove(engine, "before_cursor_execute", _count1)
                assert res1.total == 1
                assert res1.orders[0].items_preview[0].dish_name == dishes[0][1]
                assert res1.orders[0].items_preview[0].quantity == 2
                assert res1.orders[0].estimated_eta_minutes is not None

            _place_order_backdated(factory, tok, dishes[1][0], quantity=1)
            _place_order_backdated(factory, tok, dishes[2][0], quantity=1)
            with factory() as db:
                user = authenticate_access_token(tok, db)
                q3: list[str] = []

                def _count3(_conn, _cursor, stmt, _params, _ctx, _many):
                    q3.append(stmt)

                event.listen(engine, "before_cursor_execute", _count3)
                res3 = list_orders(db, user, commit=True)
                event.remove(engine, "before_cursor_execute", _count3)
                assert res3.total == 3
                assert all(len(o.items_preview) == 1 for o in res3.orders)
                # Constant batch queries for Order/Restaurant/OrderItem (no per-order N+1 select).
                item_selects = [s for s in q3 if "FROM order_items" in s]
                rest_selects = [s for s in q3 if "FROM restaurants" in s]
                assert len(item_selects) == 1
                assert len(rest_selects) == 1

    asyncio.run(run())


def test_generic_title_upgrade_and_custom_title_preserved(tmp_path, monkeypatch):
    async def run():
        _eng, factory, app, store, vault, quota, _key = _setup(tmp_path, monkeypatch, "titles")
        dishes = _pick_dishes(factory, count=1)
        dish_id, dish_name, _rest_id, rest_name = dishes[0]
        provider = MockLLMProvider(scripts=[MockTurnScript(events=[ProviderToolCalls(calls=())])])

        async with app.router.lifespan_context(app):
            tok, uid = await _eval_user(app)
            with factory() as db:
                user = authenticate_access_token(tok, db)
                add_to_cart(db, user, CartMutationInput(dish_id=dish_id, quantity=1, mode="set"))
                db.commit()

            # Scripted preview turn starting from generic "Preview my order".
            preview_provider = MockLLMProvider(
                scripts=[
                    MockTurnScript(
                        events=[
                            ProviderToolCalls(
                                calls=(
                                    __import__(
                                        "app.agent.contracts", fromlist=["ToolCallRequest"]
                                    ).ToolCallRequest(
                                        call_id="call_prev_1", name="preview_order", arguments={}
                                    ),
                                )
                            )
                        ]
                    )
                ]
            )
            orch = GenieOrchestrator(
                provider=preview_provider, store=store, vault=vault, quota=quota, asgi_app=app
            )
            conv_id, txt, _ = await _run_turn(
                orch, user_id=uid, token=tok, message="Preview my order"
            )
            _assert_natural_text(txt)
            with factory() as db:
                row = db.get(ChatSession, conv_id)
                assert row is not None
                assert row.title != "Preview my order"
                assert rest_name in (row.title or "")
                assert dish_name in (row.title or "")

            # Confirm a user-authored meaningful title is never overwritten.
            custom_id = uuid4()
            with factory() as db:
                db.add(
                    ChatSession(
                        id=custom_id,
                        user_id=uid,
                        title="Friday Team Lunch",
                        state="IDLE",
                        constraints_json={},
                        display_context_json={},
                        expires_at=datetime.now(UTC) + timedelta(hours=24),
                    )
                )
                db.commit()
            orch2 = GenieOrchestrator(
                provider=provider, store=store, vault=vault, quota=quota, asgi_app=app
            )
            _place_order_backdated(factory, tok, dish_id)
            await _run_turn(
                orch2,
                user_id=uid,
                token=tok,
                message="Where is my order?",
                conversation_id=custom_id,
            )
            with factory() as db:
                row2 = db.get(ChatSession, custom_id)
                assert row2 is not None
                assert row2.title == "Friday Team Lunch"

    asyncio.run(run())


def _force_placed_at(factory, order_ids: list[UUID], ts: datetime) -> None:
    with factory() as db:
        for oid in order_ids:
            row = db.get(Order, oid)
            assert row is not None
            row.created_at = ts
        db.commit()


def test_identical_timestamp_ambiguity_clarifies_and_preserves_explicit_refs(tmp_path, monkeypatch):
    async def run():
        _eng, factory, app, store, vault, quota, _key = _setup(tmp_path, monkeypatch, "tie_refs")
        dishes = _pick_dishes(factory, count=3)
        shared_ts = datetime.now(UTC).replace(microsecond=0)
        earlier_ts = shared_ts - timedelta(seconds=10)

        async with app.router.lifespan_context(app):
            orch = GenieOrchestrator(
                provider=MockLLMProvider(), store=store, vault=vault, quota=quota, asgi_app=app
            )
            # User 1: two eligible active orders from different restaurants, identical timestamp.
            tok1, uid1 = await _eval_user(app)
            o_r1 = _place_order_backdated(factory, tok1, dishes[0][0])
            o_r2 = _place_order_backdated(factory, tok1, dishes[1][0])
            _force_placed_at(factory, [o_r1, o_r2], shared_ts)

            for msg in (
                "Cancel my latest order.",
                "Cancel my previous order.",
                "Track my latest order.",
            ):
                _cid, txt, evs = await _run_turn(orch, user_id=uid1, token=tok1, message=msg)
                _assert_natural_text(txt)
                assert any(e.type == "clarification_required" for e in evs), msg
                assert not any(
                    getattr(e, "tool_name", None) in {"cancel_order", "track_order"} for e in evs
                ), msg
                assert "placement time" in txt.lower()
                assert dishes[0][3] in txt and dishes[1][3] in txt
                assert _get_status(factory, o_r1) == "PLACED"
                assert _get_status(factory, o_r2) == "PLACED"

            # Explicit UUID and unique shortened ref still work cleanly even when timestamps tie.
            short_r1 = f"{str(o_r1)[:8]}…{str(o_r1)[-4:]}"
            cid_ref, txt_ref, _ = await _run_turn(
                orch, user_id=uid1, token=tok1, message=f"Track order {short_r1}"
            )
            _assert_natural_text(txt_ref)
            assert _last_assistant_struct(factory, cid_ref)["tracked_order"]["order_id"] == str(
                o_r1
            )
            _, txt_uuid, _ = await _run_turn(
                orch, user_id=uid1, token=tok1, message=f"Cancel order {o_r2}"
            )
            _assert_natural_text(txt_uuid)
            assert _get_status(factory, o_r2) == "CANCELLED"
            assert _get_status(factory, o_r1) == "PLACED"

            # User 2: same restaurant, identical totals, identical timestamp + unique latest.
            tok2, uid2 = await _eval_user(app)
            s1 = _place_order_backdated(factory, tok2, dishes[0][0], quantity=1)
            s2 = _place_order_backdated(factory, tok2, dishes[0][0], quantity=1)
            _force_placed_at(factory, [s1, s2], shared_ts)
            _, txt_same, evs_same = await _run_turn(
                orch, user_id=uid2, token=tok2, message="Cancel my latest order."
            )
            _assert_natural_text(txt_same)
            assert any(e.type == "clarification_required" for e in evs_same)
            assert _get_status(factory, s1) == "PLACED"
            assert _get_status(factory, s2) == "PLACED"

            # Unique newest order (later timestamp) while two earlier orders tie:
            # "Track my latest order." resolves, "Cancel my previous order." clarifies.
            s3 = _place_order_backdated(factory, tok2, dishes[2][0], quantity=1)
            _force_placed_at(factory, [s1, s2], earlier_ts)
            _force_placed_at(factory, [s3], shared_ts)
            cid_ok, txt_ok, _ = await _run_turn(
                orch, user_id=uid2, token=tok2, message="Track my latest order."
            )
            _assert_natural_text(txt_ok)
            assert _last_assistant_struct(factory, cid_ok)["tracked_order"]["order_id"] == str(s3)

            _, txt_prev, evs_prev = await _run_turn(
                orch,
                user_id=uid2,
                token=tok2,
                message="Cancel my previous order.",
                conversation_id=cid_ok,
            )
            _assert_natural_text(txt_prev)
            assert any(e.type == "clarification_required" for e in evs_prev)
            assert _get_status(factory, s1) == "PLACED"
            assert _get_status(factory, s2) == "PLACED"
            assert _get_status(factory, s3) == "PLACED"

    asyncio.run(run())


def test_post_error_checkout_recovery_and_unbounded_order_lookup(tmp_path, monkeypatch):
    async def run():
        _eng, factory, app, store, _vault, _quota, _key = _setup(tmp_path, monkeypatch, "cr_fixes")
        dishes = _pick_dishes(factory, count=1)
        async with app.router.lifespan_context(app):
            tok, uid = await _eval_user(app)
            oid = _place_order_backdated(factory, tok, dishes[0][0])
            # Ownership and shortened-ref lookup succeed independently of the recent-25 window.
            assert store.has_owned_order(user_id=uid, order_id=oid) is True
            assert store.has_owned_order(user_id=uid, order_id=uuid4()) is False
            matches = store.find_owned_orders_by_short_ref(
                user_id=uid,
                prefix=str(oid)[:8],
                suffix=str(oid)[-4:],
            )
            assert [m["order_id"] for m in matches] == [str(oid)]

            # saw_error + wrote_mutation with no match stays "uncertain" (valid schema).
            from app.models import ChatRequestIdempotency
            from app.schemas.chat import CheckoutStatusResponse
            from app.services.agent_store import (
                CHECKOUT_CORRELATION_MARKER_KEY,
                compute_chat_request_hash,
            )

            req_id = f"cr-ambig-{uuid4().hex[:8]}"
            with factory() as db:
                db.add(
                    ChatRequestIdempotency(
                        user_id=uid,
                        client_request_id=req_id,
                        request_hash=compute_chat_request_hash(
                            conversation_id=None, message=None, approval_action={"type": "confirm"}
                        ),
                        status="completed",
                        wrote_mutation=True,
                        error_code="PLACE_ORDER_AMBIGUOUS",
                        lease_expires_at=datetime.now(UTC) + timedelta(minutes=2),
                        response_events_json=[
                            {"type": "error", "code": "PLACE_ORDER_AMBIGUOUS"},
                            {
                                CHECKOUT_CORRELATION_MARKER_KEY: {
                                    "conversation_id": str(uuid4()),
                                    "preview_ref": str(uuid4()),
                                    "confirmation_digest": "0" * 64,
                                }
                            },
                        ],
                        expires_at=datetime.now(UTC) + timedelta(hours=24),
                    )
                )
                db.commit()
            res_ambig = store.resolve_checkout_status(user_id=uid, client_request_id=req_id)
            parsed = CheckoutStatusResponse.model_validate(res_ambig)
            assert parsed.status == "uncertain"

    asyncio.run(run())
