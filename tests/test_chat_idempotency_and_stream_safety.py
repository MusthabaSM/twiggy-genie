"""Phase 5C.5 tests: durable client_request_id idempotency, DST quota & pre-tool stream safety."""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.orm import sessionmaker
from test_chat_stream import _build_test_app, _issue_eval_token, _LoopbackServer, _parse_sse_frames
from test_order_concurrency import commerce_pg as commerce_pg

from app.agent.contracts import ToolCallRequest
from app.agent.errors import ProviderRateLimitError, ProviderTimeoutError
from app.agent.providers.base import ProviderTextDelta, ProviderToolCalls
from app.agent.providers.mock import MockLLMProvider, MockTurnScript
from app.api.chat import (
    ProviderHandle,
    get_chat_heartbeat_seconds,
    get_chat_provider_factory,
    get_chat_quota,
    get_chat_store,
    get_chat_vault_factory,
)
from app.db import session as db_session
from app.main import create_app
from app.models import (
    ChatMessage,
    ChatRequestIdempotency,
    LlmQuotaBucket,
    Order,
    OrderConfirmation,
    User,
)
from app.services import agent_store
from app.services.agent_store import (
    DatabaseQuotaLimiter,
    SqlAlchemyConversationStore,
    compute_chat_request_hash,
)
from app.services.approval_vault import FernetApprovalVault
from app.services.auth import rate_limiter
from app.services.seed import seed_database

_BACKEND = Path(__file__).resolve().parents[1] / "backend"


def _run_alembic(db_url: str, *args: str) -> subprocess.CompletedProcess[str]:
    env = {"DATABASE_URL": db_url, "PATH": "", "SYSTEMROOT": r"C:\Windows"}
    return subprocess.run(
        [sys.executable, "-B", "-m", "alembic", *args],
        cwd=str(_BACKEND),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def _wire_app(factory, monkeypatch, *, provider=None, vault=None, heartbeat=15.0):
    monkeypatch.setattr(db_session, "SessionLocal", factory)
    rate_limiter.reset()
    store = SqlAlchemyConversationStore(factory)
    active_vault = vault or FernetApprovalVault(key=Fernet.generate_key().decode("ascii"))
    active_quota = DatabaseQuotaLimiter(factory, global_rpm=200, global_rpd=1000, user_rpm=100)
    active_provider = provider if provider is not None else MockLLMProvider()
    app = create_app()
    app.dependency_overrides[get_chat_store] = lambda: store
    app.dependency_overrides[get_chat_vault_factory] = lambda: lambda: active_vault
    app.dependency_overrides[get_chat_quota] = lambda: active_quota
    app.dependency_overrides[get_chat_provider_factory] = lambda: (
        lambda: ProviderHandle(provider=active_provider, close_on_finish=False)
    )
    app.dependency_overrides[get_chat_heartbeat_seconds] = lambda: heartbeat
    return app, store, active_vault, active_provider


def _eval_hdr(client: TestClient, *, budget: int = 5000) -> tuple[UUID, dict[str, str]]:
    r = client.post(
        "/api/eval/token",
        json={"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": budget},
    )
    assert r.status_code == 200
    tok = r.json()["token"]
    hdr = {"Authorization": f"Bearer {tok}"}
    prof = client.get("/api/profile", headers=hdr)
    assert prof.status_code == 200
    return UUID(prof.json()["user_id"]), hdr


def _add_script(dish_id: str = "D2114", qty: int = 1, call_id: str = "a1") -> list[MockTurnScript]:
    return [
        MockTurnScript(
            events=(
                ProviderToolCalls(
                    calls=(
                        ToolCallRequest(
                            call_id=call_id,
                            name="add_to_cart",
                            arguments={"dish_id": dish_id, "quantity": qty},
                        ),
                    )
                ),
            )
        ),
        MockTurnScript(events=(ProviderTextDelta(text="Added to your cart."),)),
    ]


def test_migration_0004_sqlite_and_postgres_upgrade_and_forward_only(commerce_pg, tmp_path) -> None:
    with commerce_pg.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        conn.execute(text("CREATE DATABASE idemp_upgrade"))

    sqlite_url = f"sqlite:///{(tmp_path / 'mig0004.db').as_posix()}"
    pg_url = commerce_pg.url.set(database="idemp_upgrade").render_as_string(hide_password=False)

    for url in (sqlite_url, pg_url):
        up3 = _run_alembic(url, "upgrade", "0003_agent_conversations")
        assert up3.returncode == 0, up3.stderr
        eng = create_engine(url)
        try:
            uid = uuid4()
            with eng.begin() as conn:
                conn.execute(User.__table__.insert().values(id=uid, is_eval=True))
            up_head = _run_alembic(url, "upgrade", "0004_chat_request_idempotency")
            assert up_head.returncode == 0, up_head.stderr
            cur = _run_alembic(url, "current")
            assert "0004_chat_request_idempotency" in cur.stdout
            assert "chat_request_idempotency" in set(inspect(eng).get_table_names())
            with eng.connect() as conn:
                assert conn.scalar(select(User.id)) == uid
            down = _run_alembic(url, "downgrade", "0003_agent_conversations")
            assert down.returncode != 0
            assert "migration failed (runtimeerror)" in (down.stderr + down.stdout).lower()
            cur_after = _run_alembic(url, "current")
            assert "0004_chat_request_idempotency" in cur_after.stdout
            assert _run_alembic(url, "upgrade", "head").returncode == 0
            chk = _run_alembic(url, "check")
            assert chk.returncode == 0, chk.stdout + chk.stderr
        finally:
            eng.dispose()


def test_scenarios_a_d_e_f_g_h_and_new_request_id(tmp_path, monkeypatch) -> None:
    db_file = tmp_path / "idemp_full.db"
    engine = create_engine(
        f"sqlite:///{db_file.as_posix()}",
        connect_args={"check_same_thread": False},
        future=True,
    )
    url = f"sqlite:///{db_file.as_posix()}"
    assert _run_alembic(url, "upgrade", "head").returncode == 0
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    with factory() as db:
        seed_database(db)

    durable_key = Fernet.generate_key().decode("ascii")
    try:
        provider = MockLLMProvider()
        app, _store, _vault, _p = _wire_app(
            factory, monkeypatch, provider=provider, vault=FernetApprovalVault(key=durable_key)
        )
        with TestClient(app) as client:
            alice_id, alice_hdr = _eval_hdr(client, budget=5000)
            bob_id, bob_hdr = _eval_hdr(client, budget=5000)

            # Scenario A + initial conversation creation (conversation_id=None).
            for s in _add_script("D2114", 1, "a-seq-1"):
                provider.enqueue(s)
            r1 = client.post(
                "/api/chat/stream",
                headers=alice_hdr,
                json={"message": "Add D2114", "client_request_id": "req-init-1"},
            )
            assert r1.status_code == 200
            assert r1.headers.get("X-Idempotent-Replay") is None
            f1 = _parse_sse_frames(r1.text)
            conv_id = f1[0]["data"]["conversation_id"]
            assert any(
                f["event"] == "cart_updated"
                and f["data"]["cart"]["version"] == 1
                and f["data"]["cart"]["items"][0]["quantity"] == 1
                for f in f1
            )

            # Sequential replay (Scenario A/D) with ZERO extra LLM scripts queued!
            r2 = client.post(
                "/api/chat/stream",
                headers=alice_hdr,
                json={"message": "Add D2114", "client_request_id": "req-init-1"},
            )
            assert r2.status_code == 200
            assert r2.headers.get("X-Idempotent-Replay") == "true"
            f2 = _parse_sse_frames(r2.text)
            assert f2[0]["data"]["conversation_id"] == conv_id
            assert f2[-1]["event"] == "done"
            cart_a = client.get("/api/cart", headers=alice_hdr).json()
            assert cart_a["version"] == 1 and cart_a["items"][0]["quantity"] == 1

            # Scenario F: reusing same client_request_id with different message/conv/action -> 409.
            for bad_payload in (
                {"message": "Add D1815", "client_request_id": "req-init-1"},
                {
                    "conversation_id": conv_id,
                    "message": "Add D2114",
                    "client_request_id": "req-init-1",
                },
                {
                    "conversation_id": conv_id,
                    "approval_action": {"type": "reject_preview", "preview_ref": str(uuid4())},
                    "client_request_id": "req-init-1",
                },
            ):
                r_conf = client.post("/api/chat/stream", headers=alice_hdr, json=bad_payload)
                assert r_conf.status_code == 409
                assert r_conf.json()["error"]["code"] == "REQUEST_ID_CONFLICT"

            # Scenario G: Bob using identical client_request_id is 100% isolated from Alice.
            for s in _add_script("D1815", 1, "b-seq-1"):
                provider.enqueue(s)
            rb = client.post(
                "/api/chat/stream",
                headers=bob_hdr,
                json={"message": "Add D1815", "client_request_id": "req-init-1"},
            )
            assert rb.status_code == 200
            assert rb.headers.get("X-Idempotent-Replay") is None
            fb = _parse_sse_frames(rb.text)
            assert fb[0]["data"]["conversation_id"] != conv_id
            cart_b = client.get("/api/cart", headers=bob_hdr).json()
            assert cart_b["items"][0]["dish_id"] == "D1815" and cart_b["items"][0]["quantity"] == 1
            assert (
                client.get("/api/cart", headers=alice_hdr).json()["items"][0]["dish_id"] == "D2114"
            )

            # Legitimate repeated customer action with a NEW client_request_id -> qty 2, v2!
            for s in _add_script("D2114", 1, "a-seq-2"):
                provider.enqueue(s)
            r_new = client.post(
                "/api/chat/stream",
                headers=alice_hdr,
                json={
                    "conversation_id": conv_id,
                    "message": "Add D2114",
                    "client_request_id": "req-add-2",
                },
            )
            assert r_new.status_code == 200
            cart_a2 = client.get("/api/cart", headers=alice_hdr).json()
            assert cart_a2["version"] == 2 and cart_a2["items"][0]["quantity"] == 2

            # High-value preview + Scenario H (standard + high-value dual approval replay!).
            r_qty8 = client.post(
                "/api/chat/stream",
                headers=alice_hdr,
                json={
                    "conversation_id": conv_id,
                    "message": "Make it eight",
                    "client_request_id": "req-qty-8",
                },
            )
            assert r_qty8.status_code == 200
            assert Decimal(
                str(client.get("/api/cart", headers=alice_hdr).json()["total"])
            ) == Decimal("2176.00")
            provider.enqueue(
                MockTurnScript(
                    events=(
                        ProviderToolCalls(
                            calls=(
                                ToolCallRequest(
                                    call_id="pv-hv", name="preview_order", arguments={}
                                ),
                            )
                        ),
                    )
                )
            )
            r_pv = client.post(
                "/api/chat/stream",
                headers=alice_hdr,
                json={
                    "conversation_id": conv_id,
                    "message": "Preview my order",
                    "client_request_id": "req-pv-hv",
                },
            )
            assert r_pv.status_code == 200
            hv_ref = next(
                f for f in _parse_sse_frames(r_pv.text) if f["event"] == "approval_required"
            )["data"]["preview_ref"]

            def _all_keys(node):
                if isinstance(node, dict):
                    for k, v in node.items():
                        yield str(k).lower()
                        yield from _all_keys(v)
                elif isinstance(node, list):
                    for item in node:
                        yield from _all_keys(item)

            with factory() as db:
                raw_cids = [str(row.id) for row in db.query(OrderConfirmation).all()]
                stored_row = db.get(ChatRequestIdempotency, (alice_id, "req-pv-hv"))
                assert stored_row is not None
                stored_json = json.dumps(stored_row.response_events_json)
                keys = set(_all_keys(stored_row.response_events_json))
            assert raw_cids and all(cid not in stored_json for cid in raw_cids)
            assert keys.isdisjoint(
                {
                    "confirmation_id",
                    "confirmation_id_enc",
                    "extra_approval_token",
                    "extra_approval_token_enc",
                    "thought_signature",
                    "provider_metadata",
                }
            )

            # First high-value approval step repeated w/ same ID -> replays extra_approval_required!
            r_hv1 = client.post(
                "/api/chat/stream",
                headers=alice_hdr,
                json={
                    "conversation_id": conv_id,
                    "approval_action": {"type": "confirm_order", "preview_ref": hv_ref},
                    "client_request_id": "req-hv-1",
                },
            )
            assert any(
                f["event"] == "extra_approval_required" for f in _parse_sse_frames(r_hv1.text)
            )
            r_hv1_rep = client.post(
                "/api/chat/stream",
                headers=alice_hdr,
                json={
                    "conversation_id": conv_id,
                    "approval_action": {"type": "confirm_order", "preview_ref": hv_ref},
                    "client_request_id": "req-hv-1",
                },
            )
            assert r_hv1_rep.headers.get("X-Idempotent-Replay") == "true"
            assert any(
                f["event"] == "extra_approval_required" for f in _parse_sse_frames(r_hv1_rep.text)
            )

            # Final high-value placement.
            r_hv2 = client.post(
                "/api/chat/stream",
                headers=alice_hdr,
                json={
                    "conversation_id": conv_id,
                    "approval_action": {"type": "confirm_high_value", "preview_ref": hv_ref},
                    "client_request_id": "req-hv-2",
                },
            )
            assert any(f["event"] == "order_placed" for f in _parse_sse_frames(r_hv2.text))
            with factory() as db:
                assert db.query(Order).filter_by(user_id=alice_id).count() == 1

            # New client_request_id repeating approval hits APPROVAL_MISSING (still 1 order!).
            r_hv2_new = client.post(
                "/api/chat/stream",
                headers=alice_hdr,
                json={
                    "conversation_id": conv_id,
                    "approval_action": {"type": "confirm_high_value", "preview_ref": hv_ref},
                    "client_request_id": "req-hv-2-new",
                },
            )
            assert any(
                f["event"] == "error" and f["data"]["code"] == "APPROVAL_MISSING"
                for f in _parse_sse_frames(r_hv2_new.text)
            )
            with factory() as db:
                assert db.query(Order).filter_by(user_id=alice_id).count() == 1

            # Safe pre-write failure (429) marks failed_safe -> retry with SAME ID succeeds!
            provider.enqueue(MockTurnScript(events=(), raise_error=ProviderRateLimitError()))
            r_429 = client.post(
                "/api/chat/stream",
                headers=alice_hdr,
                json={
                    "conversation_id": conv_id,
                    "message": "Hello after order",
                    "client_request_id": "req-safe-retry",
                },
            )
            assert any(
                f["event"] == "error" and f["data"]["code"] == "PROVIDER_RATE_LIMITED"
                for f in _parse_sse_frames(r_429.text)
            )
            provider.enqueue(MockTurnScript(events=(ProviderTextDelta(text="Retry worked!"),)))
            r_429_ok = client.post(
                "/api/chat/stream",
                headers=alice_hdr,
                json={
                    "conversation_id": conv_id,
                    "message": "Hello after order",
                    "client_request_id": "req-safe-retry",
                },
            )
            assert r_429_ok.status_code == 200
            assert r_429_ok.headers.get("X-Idempotent-Replay") is None
            assert any(
                f["event"] == "text_delta" and "Retry worked!" in f["data"]["text"]
                for f in _parse_sse_frames(r_429_ok.text)
            )

        # Scenario E: FULL application restart (new app, store, vault, provider, same DB)!
        app2, store2, _vault2, _p2 = _wire_app(
            factory,
            monkeypatch,
            provider=MockLLMProvider(),
            vault=FernetApprovalVault(key=durable_key),
        )
        with TestClient(app2) as client2:
            r_after_restart = client2.post(
                "/api/chat/stream",
                headers=alice_hdr,
                json={"message": "Add D2114", "client_request_id": "req-init-1"},
            )
            assert r_after_restart.status_code == 200
            assert r_after_restart.headers.get("X-Idempotent-Replay") == "true"
            assert _parse_sse_frames(r_after_restart.text)[0]["data"]["conversation_id"] == conv_id

            r_hv2_restart = client2.post(
                "/api/chat/stream",
                headers=alice_hdr,
                json={
                    "conversation_id": conv_id,
                    "approval_action": {"type": "confirm_high_value", "preview_ref": hv_ref},
                    "client_request_id": "req-hv-2",
                },
            )
            assert r_hv2_restart.headers.get("X-Idempotent-Replay") == "true"
            assert any(f["event"] == "order_placed" for f in _parse_sse_frames(r_hv2_restart.text))
            with factory() as db:
                assert db.query(Order).filter_by(user_id=alice_id).count() == 1
                assert db.query(Order).filter_by(user_id=bob_id).count() == 0

            # Opportunistic retention pruning removes expired idempotency rows for that user.
            with factory() as db, db.begin():
                old = db.get(ChatRequestIdempotency, (alice_id, "req-init-1"))
                assert old is not None
                old.expires_at = datetime.now(UTC) - timedelta(seconds=5)
            store2.claim_request_id(
                user_id=alice_id,
                client_request_id="req-trigger-prune",
                request_hash=compute_chat_request_hash(
                    conversation_id=None, message="ping", approval_action=None
                ),
                lease_seconds=30,
            )
            with factory() as db:
                assert db.get(ChatRequestIdempotency, (alice_id, "req-init-1")) is None
    finally:
        engine.dispose()


def test_scenario_b_concurrent_and_scenario_c_disconnect_uncertain(
    commerce_pg, tmp_path, monkeypatch
) -> None:
    # Verify concurrent atomic claim on BOTH SQLite and disposable PostgreSQL 18.
    db_file = tmp_path / "idemp_conc.db"
    sqlite_eng = create_engine(
        f"sqlite:///{db_file.as_posix()}",
        connect_args={"check_same_thread": False},
        future=True,
    )
    assert _run_alembic(f"sqlite:///{db_file.as_posix()}", "upgrade", "head").returncode == 0
    pg_eng = create_engine(commerce_pg.url, connect_args={"options": "-c timezone=UTC"})
    try:
        for eng in (sqlite_eng, pg_eng):
            fac = sessionmaker(bind=eng, autoflush=False, expire_on_commit=False)
            uid = uuid4()
            with fac.begin() as db:
                db.add(User(id=uid, is_eval=True))
            req_hash = compute_chat_request_hash(
                conversation_id=None, message="Add D2114", approval_action=None
            )
            store = SqlAlchemyConversationStore(fac)
            barrier = threading.Barrier(2, timeout=10)

            def _claim(b=barrier, s=store, u=uid, h=req_hash):
                b.wait()
                return s.claim_request_id(
                    user_id=u,
                    client_request_id="race-1",
                    request_hash=h,
                    lease_seconds=60,
                ).outcome

            with ThreadPoolExecutor(max_workers=2) as pool:
                outcomes = list(pool.map(lambda _: _claim(), range(2)))
            assert sorted(outcomes) == ["acquired", "in_progress"], outcomes

        # Scenario C (real TCP loopback disconnect AFTER add_to_cart committed!).
        sq_fac = sessionmaker(bind=sqlite_eng, autoflush=False, expire_on_commit=False)
        with sq_fac() as db:
            seed_database(db)

        class _HangAfterAddProvider:
            provider_name = "mock"
            model_id = "mock-hang-after-add"

            def __init__(self) -> None:
                self._step = 0

            async def stream_chat(self, **_kwargs):
                self._step += 1
                if self._step == 1:
                    yield ProviderToolCalls(
                        calls=(
                            ToolCallRequest(
                                call_id="mut1",
                                name="add_to_cart",
                                arguments={"dish_id": "D2114", "quantity": 1},
                            ),
                        )
                    )
                else:
                    yield ProviderTextDelta(text="waiting-after-commit")
                    await asyncio.sleep(30.0)

        app, _store, _vault, _p = _wire_app(sq_fac, monkeypatch, provider=_HangAfterAddProvider())
        with _LoopbackServer(app) as srv:
            uid, tok = _issue_eval_token(srv.base_url, budget=5000)
            hdr = {"Authorization": f"Bearer {tok}"}
            with httpx.stream(
                "POST",
                f"{srv.base_url}/api/chat/stream",
                headers=hdr,
                json={"message": "Add D2114 please", "client_request_id": "req-drop-c"},
                timeout=10.0,
            ) as resp:
                assert resp.status_code == 200
                buf = ""
                for chunk in resp.iter_text():
                    buf += chunk
                    if "event: cart_updated" in buf:
                        break  # Simulate TCP drop AFTER cart mutation committed!

            # Wait briefly for producer cancellation finalization.
            uncertain_ready = False
            for _ in range(40):
                with sq_fac() as db:
                    row = db.get(ChatRequestIdempotency, (uid, "req-drop-c"))
                    if row is not None and row.status == "failed_uncertain":
                        uncertain_ready = row.wrote_mutation is True
                        break
                time.sleep(0.05)
            assert uncertain_ready is True

            # Reconnect & submit SAME client_request_id -> 409 REQUEST_OUTCOME_UNCERTAIN + cart!
            r_retry = httpx.post(
                f"{srv.base_url}/api/chat/stream",
                headers=hdr,
                json={"message": "Add D2114 please", "client_request_id": "req-drop-c"},
                timeout=10.0,
            )
            assert r_retry.status_code == 409
            body = r_retry.json()["error"]
            assert body["code"] == "REQUEST_OUTCOME_UNCERTAIN"
            assert body["details"]["cart"]["items"][0]["dish_id"] == "D2114"
            assert body["details"]["cart"]["items"][0]["quantity"] == 1
            assert body["details"]["cart"]["version"] == 1

            # Also verify post-write ProviderTimeoutError marks failed_uncertain (never replays!).
            provider_to = MockLLMProvider(
                scripts=[
                    *_add_script("D2114", 1, "pw-to-1")[:1],
                    MockTurnScript(events=(), raise_error=ProviderTimeoutError()),
                ]
            )
            app.dependency_overrides[get_chat_provider_factory] = lambda: (
                lambda: ProviderHandle(provider=provider_to, close_on_finish=False)
            )
            r_pw = httpx.post(
                f"{srv.base_url}/api/chat/stream",
                headers=hdr,
                json={"message": "Add another D2114", "client_request_id": "req-pw-timeout"},
                timeout=10.0,
            )
            assert r_pw.status_code == 200
            assert any(
                f["event"] == "error" and f["data"]["code"] == "PROVIDER_TIMEOUT"
                for f in _parse_sse_frames(r_pw.text)
            )
            r_pw_rep = httpx.post(
                f"{srv.base_url}/api/chat/stream",
                headers=hdr,
                json={"message": "Add another D2114", "client_request_id": "req-pw-timeout"},
                timeout=10.0,
            )
            assert r_pw_rep.status_code == 409
            assert r_pw_rep.json()["error"]["code"] == "REQUEST_OUTCOME_UNCERTAIN"
            assert r_pw_rep.json()["error"]["details"]["cart"]["items"][0]["quantity"] == 2
    finally:
        sqlite_eng.dispose()
        pg_eng.dispose()


def test_supplementary_pacific_dst_boundaries(tmp_path, monkeypatch) -> None:
    db_file = tmp_path / "dst_quota.db"
    engine = create_engine(
        f"sqlite:///{db_file.as_posix()}",
        connect_args={"check_same_thread": False},
        future=True,
    )
    assert _run_alembic(f"sqlite:///{db_file.as_posix()}", "upgrade", "head").returncode == 0
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    try:
        # Spring-forward 2026-03-08: PST midnight is 08:00Z (07:59Z = 2026-03-07 23:59 PST).
        stamp = datetime(2026, 3, 8, 7, 59, tzinfo=UTC)
        monkeypatch.setattr(agent_store, "_db_now", lambda db: stamp)
        limiter = DatabaseQuotaLimiter(factory, global_rpm=10, global_rpd=1, user_rpm=10)
        uid = uuid4()
        limiter.acquire_request_slot(user_id=uid)
        stamp = datetime(2026, 3, 8, 8, 0, tzinfo=UTC)
        limiter.acquire_request_slot(user_id=uid)

        # Fall-back 2026-11-01: PDT midnight is 07:00Z (06:59Z = 2026-10-31 23:59 PDT).
        stamp = datetime(2026, 11, 1, 6, 59, tzinfo=UTC)
        limiter.acquire_request_slot(user_id=uid)
        stamp = datetime(2026, 11, 1, 7, 0, tzinfo=UTC)
        limiter.acquire_request_slot(user_id=uid)

        with factory() as db:
            for key in (
                "global:rpd:20260307",
                "global:rpd:20260308",
                "global:rpd:20261031",
                "global:rpd:20261101",
            ):
                assert db.get(LlmQuotaBucket, key).request_count == 1
    finally:
        engine.dispose()


@pytest.mark.parametrize(
    "chunks",
    [
        ("Your order is placed! D2114 costs ₹1.00 and arrives in 1 minute.",),
        ("Your ", "order ", "is ", "placed! ", "D2114 ", "costs ", "₹1.00."),
        ("Order cancelled successfully.",),
        ("Total is ₹1.00.",),
        ("Rated 4.9/5 stars.",),
        ("R097 is open and takes 5 minutes.",),
    ],
)
def test_pre_tool_fabricated_prose_is_blocked_from_sse_and_history(
    tmp_path, monkeypatch, chunks: tuple[str, ...]
) -> None:
    provider = MockLLMProvider(
        scripts=[MockTurnScript(events=tuple(ProviderTextDelta(text=c) for c in chunks))]
    )
    engine, factory, app, _store, _vault, _quota, _p = _build_test_app(
        tmp_path, monkeypatch, provider=provider
    )
    try:
        with TestClient(app) as client:
            _, hdr = _eval_hdr(client)
            r = client.post("/api/chat/stream", headers=hdr, json={"message": "What is my status?"})
            assert r.status_code == 200
            frames = _parse_sse_frames(r.text)
            emitted_text = "".join(f["data"]["text"] for f in frames if f["event"] == "text_delta")
            full_raw = "".join(chunks)
            for forbidden in (
                "placed!",
                "costs ₹1.00",
                "₹1.00",
                "1 minute",
                "5 minutes",
                "4.9/5",
                "D2114",
                "R097",
                "Order cancelled",
            ):
                if forbidden.lower() in full_raw.lower():
                    assert forbidden.lower() not in emitted_text.lower(), (full_raw, emitted_text)
            assert "couldn't verify" in emitted_text.lower()
            conv_id = UUID(frames[0]["data"]["conversation_id"])
            with factory() as db:
                msgs = [
                    m.content
                    for m in db.scalars(
                        select(ChatMessage).where(
                            ChatMessage.session_id == conv_id, ChatMessage.role == "assistant"
                        )
                    )
                ]
            assert msgs and "couldn't verify" in msgs[0].lower()
            assert "₹1.00" not in msgs[0] and "D2114" not in msgs[0]
    finally:
        engine.dispose()


def test_safe_incremental_and_negated_pre_tool_prose_still_streams(tmp_path, monkeypatch) -> None:
    provider = MockLLMProvider(
        scripts=[
            MockTurnScript(
                events=(
                    ProviderTextDelta(text="Sure! "),
                    ProviderTextDelta(
                        text="I haven't placed your order yet — please confirm first."
                    ),
                )
            )
        ]
    )
    engine, _factory, app, _store, _vault, _quota, _p = _build_test_app(
        tmp_path, monkeypatch, provider=provider
    )
    try:
        with TestClient(app) as client:
            _, hdr = _eval_hdr(client)
            r = client.post("/api/chat/stream", headers=hdr, json={"message": "Hi Genie"})
            assert r.status_code == 200
            deltas = [
                f["data"]["text"] for f in _parse_sse_frames(r.text) if f["event"] == "text_delta"
            ]
            assert len(deltas) >= 2
            assert "".join(deltas) == (
                "Sure! I haven't placed your order yet — please confirm first."
            )
            # Also confirm exclusive XOR HTTP 422 on mixed message + approval_action.
            r_mix = client.post(
                "/api/chat/stream",
                headers=hdr,
                json={
                    "message": "No, do not place this order.",
                    "approval_action": {"type": "confirm_order", "preview_ref": str(uuid4())},
                },
            )
            assert r_mix.status_code == 422
    finally:
        engine.dispose()


def test_coderabbit_phase5c5_safety_regressions(tmp_path, monkeypatch) -> None:
    from app.agent.constraints import (
        classify_turn_permissions,
        extract_constraints,
        is_cancellation_authorized,
    )
    from app.agent.orchestrator import (
        _extract_explicit_order_id,
        _PreToolStreamGuard,
        _prose_contradicts_verified_facts,
    )

    # F1: uncertain / conditional write phrases rejected.
    assert is_cancellation_authorized("Cancel my order.") is True
    assert is_cancellation_authorized("Maybe cancel my order.") is False
    assert is_cancellation_authorized("Cancel my order if it's late.") is False
    assert classify_turn_permissions("Maybe add D2114.").allow_cart_mutation is False

    # F3: explicit order UUID parsed before active_order_id fallback.
    order_b = uuid4()
    assert _extract_explicit_order_id(f"Cancel order {order_b}") == order_b
    assert _extract_explicit_order_id("Cancel my order") is None

    # F5: negated non-veg never flips diet to nonveg.
    assert extract_constraints("Find vegetarian food, no non-veg.").diet == "veg"
    assert extract_constraints("Find non-veg food.").diet == "nonveg"

    # F6 & F8: dish rating vs restaurant rating & missing menu evidence checks.
    opts = [
        {
            "dish_id": "D0001",
            "price": "272.00",
            "eta_minutes": 19,
            "restaurant_rating": "4.8",
            "dish_rating": "3.2",
        }
    ]
    assert (
        _prose_contradicts_verified_facts(
            "D0001 has a dish rating of 4.8/5.",
            options=opts,
            cart_data=None,
            order_placed_this_turn=False,
            order_cancelled_this_turn=False,
        )
        is True
    )
    assert (
        _prose_contradicts_verified_facts(
            "D0001 has a dish rating of 3.2/5 and restaurant rating of 4.8/5.",
            options=opts,
            cart_data=None,
            order_placed_this_turn=False,
            order_cancelled_this_turn=False,
        )
        is False
    )
    assert (
        _prose_contradicts_verified_facts(
            "D9999 costs ₹1.00.",
            options=None,
            cart_data=None,
            order_placed_this_turn=False,
            order_cancelled_this_turn=False,
            has_verified_tool_results=True,
            menu_items=[{"id": "D2114", "price": "272.00", "rating": "4.1"}],
        )
        is True
    )

    # F7: split partial claim fragments never leak across chunks.
    guard = _PreToolStreamGuard()
    emitted: list[str] = []
    for piece in ("It co", "sts ", "₹", "1.00", "."):
        emitted.extend(guard.feed(piece))
    emitted.extend(guard.flush())
    assert "".join(emitted) == ""
    assert guard.suppressed is True

    # F4 & F10: unauthorized clear blocked; stale attempt_token cannot clobber re-acquired B.
    db_file = tmp_path / "cr5c5.db"
    engine = create_engine(
        f"sqlite:///{db_file.as_posix()}",
        connect_args={"check_same_thread": False},
        future=True,
    )
    assert _run_alembic(f"sqlite:///{db_file.as_posix()}", "upgrade", "head").returncode == 0
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    with factory() as db:
        seed_database(db)
    try:
        provider = MockLLMProvider()
        app, store, _vault, _p = _wire_app(factory, monkeypatch, provider=provider)
        with TestClient(app) as client:
            uid, hdr = _eval_hdr(client, budget=5000)
            for s in _add_script("D2114", 1, "keep-me"):
                provider.enqueue(s)
            r1 = client.post("/api/chat/stream", headers=hdr, json={"message": "Add D2114"})
            conv_id = _parse_sse_frames(r1.text)[0]["data"]["conversation_id"]
            provider.enqueue(
                MockTurnScript(
                    events=(
                        ProviderToolCalls(
                            calls=(
                                ToolCallRequest(
                                    call_id="evil-clear",
                                    name="add_to_cart",
                                    arguments={"mode": "clear"},
                                ),
                            )
                        ),
                    )
                )
            )
            provider.enqueue(MockTurnScript(events=(ProviderTextDelta(text="Kept cart."),)))
            r_clr = client.post(
                "/api/chat/stream",
                headers=hdr,
                json={"conversation_id": conv_id, "message": "Add D1815"},
            )
            assert any(
                f["event"] == "tool_call_error"
                and f["data"]["error_code"] == "CLEAR_NOT_AUTHORIZED"
                for f in _parse_sse_frames(r_clr.text)
            )
            assert client.get("/api/cart", headers=hdr).json()["is_empty"] is False

            # F10 zombie attempt token check.
            rh = compute_chat_request_hash(
                conversation_id=None, message="ping", approval_action=None
            )
            claim_a = store.claim_request_id(
                user_id=uid, client_request_id="tok-race", request_hash=rh, lease_seconds=10
            )
            assert claim_a.outcome == "acquired" and claim_a.attempt_token is not None
            with factory.begin() as db:
                row = db.get(ChatRequestIdempotency, (uid, "tok-race"))
                row.lease_expires_at = datetime.now(UTC) - timedelta(seconds=5)
            claim_b = store.claim_request_id(
                user_id=uid, client_request_id="tok-race", request_hash=rh, lease_seconds=60
            )
            assert (
                claim_b.outcome == "acquired"
                and claim_b.attempt_token is not None
                and claim_b.attempt_token != claim_a.attempt_token
            )
            # Stale attempt A finalizing as failed_safe must NOT overwrite B's active claim!
            store.finalize_request_id(
                user_id=uid,
                client_request_id="tok-race",
                request_hash=rh,
                status="failed_safe",
                attempt_token=claim_a.attempt_token,
            )
            claim_c = store.claim_request_id(
                user_id=uid, client_request_id="tok-race", request_hash=rh, lease_seconds=60
            )
            assert claim_c.outcome == "in_progress"
    finally:
        engine.dispose()
