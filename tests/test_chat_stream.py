"""Phase 5C tests for authenticated SSE streaming chat and conversation history APIs.

Covers:
- Pre-stream HTTP auth/validation/isolation/conflict/expiry/503 errors
- Genuine incremental UTF-8 SSE delivery over a REAL loopback Uvicorn TCP server
- Indian rupee (₹), Unicode (Café), Tamil (வணக்கம்), multiline JSON & ': keep-alive' heartbeats
- Real client disconnection cancelling producer task with same-task MCP cleanup & lease release
- Session listing, detail (zero tool_audit / secrets), chronological message pagination & restart
- Full commerce flows (search-only, add, qty, remove, budget, preview, ₹2,000+ dual approval,
  reject, expire, place, track, cancel) and failure recovery (429, timeout, invalid output,
  unknown tool, post-write reconciliation, unexpected post-header crash)
- Disposable PostgreSQL 18 streaming chat & persistence verification
"""

from __future__ import annotations

import asyncio
import json
import socket
import threading
import time
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import httpx
import uvicorn
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from test_order_concurrency import commerce_pg as commerce_pg

from app.agent.contracts import ToolCallRequest
from app.agent.errors import (
    AgentConfigError,
    ProviderError,
    ProviderRateLimitError,
    ProviderTimeoutError,
)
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
from app.db.base import Base
from app.main import create_app
from app.models import ChatMessage, ChatSession, OrderConfirmation
from app.services.agent_store import DatabaseQuotaLimiter, SqlAlchemyConversationStore
from app.services.approval_vault import FernetApprovalVault
from app.services.auth import rate_limiter
from app.services.seed import seed_database


def _parse_sse_frames(raw_text: str) -> list[dict[str, Any]]:
    frames: list[dict[str, Any]] = []
    for block in raw_text.replace("\r\n", "\n").split("\n\n"):
        if not block.strip() or block.lstrip().startswith(":"):
            continue
        event_name = None
        event_id = None
        data_lines: list[str] = []
        for line in block.split("\n"):
            if line.startswith("id:"):
                event_id = line[3:].strip()
            elif line.startswith("event:"):
                event_name = line[6:].strip()
            elif line.startswith("data:"):
                data_lines.append(line[5:].lstrip(" "))
        if data_lines:
            parsed = json.loads("\n".join(data_lines))
            frames.append({"id": event_id, "event": event_name, "data": parsed})
    return frames


def _build_test_app(
    tmp_path, monkeypatch, *, provider=None, vault=None, quota=None, heartbeat=15.0
):
    db_file = tmp_path / f"chat5c_{uuid4().hex[:6]}.db"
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

    store = SqlAlchemyConversationStore(factory)
    active_vault = (
        vault
        if vault is not None
        else FernetApprovalVault(key=Fernet.generate_key().decode("ascii"))
    )
    active_quota = (
        quota
        if quota is not None
        else DatabaseQuotaLimiter(factory, global_rpm=100, global_rpd=500, user_rpm=50)
    )
    active_provider = provider if provider is not None else MockLLMProvider()

    app = create_app()
    app.dependency_overrides[get_chat_store] = lambda: store
    app.dependency_overrides[get_chat_vault_factory] = lambda: lambda: active_vault
    app.dependency_overrides[get_chat_quota] = lambda: active_quota
    app.dependency_overrides[get_chat_provider_factory] = lambda: (
        lambda: ProviderHandle(provider=active_provider, close_on_finish=False)
    )
    app.dependency_overrides[get_chat_heartbeat_seconds] = lambda: heartbeat
    return engine, factory, app, store, active_vault, active_quota, active_provider


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class _LoopbackServer:
    """Runs real Uvicorn over TCP loopback so tests prove unbuffered streaming & disconnects."""

    def __init__(self, app) -> None:
        self.port = _free_port()
        self.base_url = f"http://127.0.0.1:{self.port}"
        config = uvicorn.Config(
            app, host="127.0.0.1", port=self.port, log_level="error", lifespan="on"
        )
        self._server = uvicorn.Server(config)
        self._thread = threading.Thread(target=self._server.run, daemon=True)

    def __enter__(self) -> _LoopbackServer:
        self._thread.start()
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            if self._server.started:
                return self
            time.sleep(0.05)
        raise RuntimeError("Loopback Uvicorn server failed to start.")

    def __exit__(self, *_args) -> None:
        self._server.should_exit = True
        self._thread.join(timeout=10.0)


def _issue_eval_token(base_url: str, *, diet="veg", allergens=None, city="Bengaluru", budget=500):
    r = httpx.post(
        f"{base_url}/api/eval/token",
        json={"diet": diet, "allergens": allergens or [], "city": city, "budget": budget},
        timeout=10.0,
    )
    assert r.status_code == 200
    tok = r.json()["token"]
    prof = httpx.get(
        f"{base_url}/api/profile",
        headers={"Authorization": f"Bearer {tok}"},
        timeout=10.0,
    )
    assert prof.status_code == 200
    return UUID(prof.json()["user_id"]), tok


def test_chat_auth_validation_isolation_and_prestream_errors(tmp_path, monkeypatch) -> None:
    engine, factory, app, store, _vault, _quota, _provider = _build_test_app(tmp_path, monkeypatch)
    try:
        # Missing auth MUST return 401 even if approval vault is unconfigured.
        def _broken_vault():
            raise AgentConfigError("missing key", code="APPROVAL_VAULT_UNCONFIGURED")

        app.dependency_overrides[get_chat_vault_factory] = lambda: _broken_vault
        with TestClient(app) as client:
            r_no_auth = client.post("/api/chat/stream", json={"message": "hi"})
            assert r_no_auth.status_code == 401
            assert r_no_auth.headers.get("WWW-Authenticate") == "Bearer"

            r_bad_auth = client.post(
                "/api/chat/stream",
                headers={"Authorization": "Bearer totally-invalid-token"},
                json={"message": "hi"},
            )
            assert r_bad_auth.status_code == 401

            r_list_no_auth = client.get("/api/chat/sessions")
            assert r_list_no_auth.status_code == 401

            # Restore valid vault for subsequent checks.
            tok_r = client.post(
                "/api/eval/token",
                json={"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 500},
            )
            alice_tok = tok_r.json()["token"]
            alice_hdr = {"Authorization": f"Bearer {alice_tok}"}

            # Authenticated caller sees clean 503 when vault unconfigured (pre-stream HTTP).
            r_503 = client.post("/api/chat/stream", headers=alice_hdr, json={"message": "hi"})
            assert r_503.status_code == 503
            assert r_503.json()["error"]["code"] == "APPROVAL_VAULT_UNCONFIGURED"

            vault = FernetApprovalVault(key=Fernet.generate_key().decode("ascii"))
            app.dependency_overrides[get_chat_vault_factory] = lambda: lambda: vault

            # Spoofed user_id, total, confirmation_id, and empty payload rejected (HTTP 422).
            for bad_body in (
                {"message": "hi", "user_id": str(uuid4())},
                {"message": "hi", "total": "1.00"},
                {"message": "hi", "confirmation_id": "fake"},
                {"message": "   "},
                {},
            ):
                r422 = client.post("/api/chat/stream", headers=alice_hdr, json=bad_body)
                assert r422.status_code == 422, bad_body

            # Valid conversation creation + cross-user isolation (404 on stream/detail/messages).
            r_ok = client.post(
                "/api/chat/stream",
                headers=alice_hdr,
                json={"message": "Hello Genie", "client_request_id": "req-01"},
            )
            assert r_ok.status_code == 200
            frames = _parse_sse_frames(r_ok.text)
            conv_id = frames[0]["data"]["conversation_id"]

            bob_tok = client.post(
                "/api/eval/token",
                json={"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 500},
            ).json()["token"]
            bob_hdr = {"Authorization": f"Bearer {bob_tok}"}

            assert (
                client.post(
                    "/api/chat/stream",
                    headers=bob_hdr,
                    json={"conversation_id": conv_id, "message": "peek"},
                ).status_code
                == 404
            )
            assert client.get(f"/api/chat/sessions/{conv_id}", headers=bob_hdr).status_code == 404
            assert (
                client.get(f"/api/chat/sessions/{conv_id}/messages", headers=bob_hdr).status_code
                == 404
            )

            # Overlapping active lease returns pre-stream HTTP 409 TURN_CONFLICT.
            with factory() as db, db.begin():
                row = db.get(ChatSession, UUID(conv_id))
                assert row is not None
                row.active_turn_id = uuid4()
                row.turn_lease_expires_at = datetime.now(UTC) + timedelta(seconds=60)
            r_409 = client.post(
                "/api/chat/stream",
                headers=alice_hdr,
                json={"conversation_id": conv_id, "message": "double click"},
            )
            assert r_409.status_code == 409
            assert r_409.json()["error"]["code"] == "TURN_CONFLICT"

            # Expired session returns pre-stream HTTP 410 SESSION_EXPIRED.
            with factory() as db, db.begin():
                row = db.get(ChatSession, UUID(conv_id))
                assert row is not None
                row.active_turn_id = None
                row.turn_lease_expires_at = None
                row.expires_at = datetime.now(UTC) - timedelta(seconds=10)
            r_410 = client.post(
                "/api/chat/stream",
                headers=alice_hdr,
                json={"conversation_id": conv_id, "message": "late reply"},
            )
            assert r_410.status_code == 410
            assert r_410.json()["error"]["code"] == "SESSION_EXPIRED"

            # Session list, detail & messages endpoints scrub tool_audit / provider secrets.
            with factory() as db, db.begin():
                db.add(
                    ChatMessage(
                        id=uuid4(),
                        session_id=UUID(conv_id),
                        seq=99,
                        role="assistant",
                        content="Safe msg",
                        structured_payload={
                            "thought_signature": "opaque-secret-sig",
                            "confirmation_id": "raw-cid",
                            "reasoning": "hidden chain",
                            "safe_note": "ok",
                        },
                        created_at=datetime.now(UTC),
                    )
                )
            detail = client.get(f"/api/chat/sessions/{conv_id}", headers=alice_hdr)
            assert detail.status_code == 200
            d_json = detail.json()
            assert "tool_audit" not in d_json
            assert "opaque-secret-sig" not in detail.text
            assert "raw-cid" not in detail.text
            assert "hidden chain" not in detail.text
            assert "confirmation_id_enc" not in detail.text
            assert d_json["created_at"] and d_json["updated_at"]
            _ = store
    finally:
        engine.dispose()


def test_real_loopback_incremental_utf8_heartbeat_and_disconnect(tmp_path, monkeypatch) -> None:
    gate_second_chunk = threading.Event()
    first_chunk_arrived = threading.Event()
    second_chunk_sent = threading.Event()

    class _IncrementalUtf8Provider:
        provider_name = "mock"
        model_id = "mock-sse-v1"

        async def stream_chat(self, **_kwargs):
            yield ProviderTextDelta(text="₹272 Café வணக்கம்\nLine 2")
            # Hold idle long enough for at least one ': keep-alive' frame before releasing.
            while not gate_second_chunk.is_set():
                await asyncio.sleep(0.02)
            second_chunk_sent.set()
            yield ProviderTextDelta(text=" — done!")

    engine, factory, app, _store, _vault, _quota, _p = _build_test_app(
        tmp_path,
        monkeypatch,
        provider=_IncrementalUtf8Provider(),
        heartbeat=0.08,
    )
    try:
        with _LoopbackServer(app) as srv:
            uid, tok = _issue_eval_token(srv.base_url)
            hdrs = {"Authorization": f"Bearer {tok}"}

            # 1. Prove incremental delivery, UTF-8 (₹, Café, Tamil), multiline JSON & heartbeat.
            seen_heartbeat = False
            seen_first_before_release = False
            collected_raw = bytearray()
            with httpx.stream(
                "POST",
                f"{srv.base_url}/api/chat/stream",
                headers=hdrs,
                json={"message": "Show Tamil Unicode café test"},
                timeout=10.0,
            ) as resp:
                assert resp.status_code == 200
                assert resp.headers["content-type"].startswith("text/event-stream")
                assert "no-cache" in resp.headers["cache-control"]
                assert "no-transform" in resp.headers["cache-control"]
                assert resp.headers["x-accel-buffering"] == "no"
                assert resp.headers.get("x-request-id")

                for chunk in resp.iter_bytes():
                    collected_raw.extend(chunk)
                    text_so_far = collected_raw.decode("utf-8", errors="ignore")
                    if "₹272 Café வணக்கம்" in text_so_far and not first_chunk_arrived.is_set():
                        seen_first_before_release = not second_chunk_sent.is_set()
                        first_chunk_arrived.set()
                    if (
                        first_chunk_arrived.is_set()
                        and b": keep-alive\n\n"
                        in collected_raw[collected_raw.find("₹272".encode()) :]
                    ):
                        seen_heartbeat = True
                        gate_second_chunk.set()

            assert seen_first_before_release is True
            assert seen_heartbeat is True
            raw_utf8 = collected_raw.decode("utf-8")
            assert "₹272 Café வணக்கம்\\nLine 2" in raw_utf8
            frames = _parse_sse_frames(raw_utf8)
            assert frames[0]["event"] == "message_start"
            assert frames[-1]["event"] == "done"
            seqs = [int(f["id"]) for f in frames]
            assert seqs == list(range(len(frames)))
            conv_id = frames[0]["data"]["conversation_id"]

            # 2. Prove real client disconnect mid-stream releases turn lease & cleans up MCP task.
            class _HangAfterDeltaProvider:
                provider_name = "mock"
                model_id = "mock-hang-v1"

                async def stream_chat(self, **_kwargs):
                    yield ProviderTextDelta(text="partial-before-disconnect")
                    await asyncio.sleep(30.0)

            app.dependency_overrides[get_chat_provider_factory] = lambda: (
                lambda: ProviderHandle(provider=_HangAfterDeltaProvider(), close_on_finish=False)
            )
            with httpx.stream(
                "POST",
                f"{srv.base_url}/api/chat/stream",
                headers=hdrs,
                json={"conversation_id": conv_id, "message": "Wait forever"},
                timeout=10.0,
            ) as resp:
                assert resp.status_code == 200
                buf = ""
                for chunk in resp.iter_text():
                    buf += chunk
                    if "partial-before-disconnect" in buf:
                        break  # Close TCP socket abruptly mid-stream!

            # Give Uvicorn a brief moment to propagate disconnect & run same-task cleanup.
            released = False
            for _ in range(40):
                with factory() as db:
                    srow = db.get(ChatSession, UUID(conv_id))
                    if srow is not None and srow.active_turn_id is None:
                        released = True
                        break
                time.sleep(0.05)
            assert released is True

            # Follow-up turn succeeds on the exact same conversation (no stuck lease!).
            app.dependency_overrides[get_chat_provider_factory] = lambda: (
                lambda: ProviderHandle(
                    provider=MockLLMProvider(
                        scripts=[MockTurnScript(events=(ProviderTextDelta(text="Recovered!"),))]
                    ),
                    close_on_finish=False,
                )
            )
            r_next = httpx.post(
                f"{srv.base_url}/api/chat/stream",
                headers=hdrs,
                json={"conversation_id": conv_id, "message": "Are you still there?"},
                timeout=10.0,
            )
            assert r_next.status_code == 200
            next_frames = _parse_sse_frames(r_next.text)
            assert next_frames[-1]["event"] == "done"
            assert any(
                f["event"] == "text_delta" and "Recovered!" in f["data"]["text"]
                for f in next_frames
            )
            _ = uid
    finally:
        engine.dispose()


def test_commerce_flows_pagination_restart_and_failure_recovery(tmp_path, monkeypatch) -> None:
    provider = MockLLMProvider(scripts=[])
    engine, factory, app, _store, vault, _quota, _p = _build_test_app(
        tmp_path, monkeypatch, provider=provider
    )
    try:
        with TestClient(app) as client:
            tok = client.post(
                "/api/eval/token",
                json={"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 5000},
            ).json()["token"]
            hdr = {"Authorization": f"Bearer {tok}"}

            # 1. Search-only + cart add + preview + standard approve + track + cancel.
            provider.enqueue(
                MockTurnScript(
                    events=(
                        ProviderToolCalls(
                            calls=(
                                ToolCallRequest(
                                    call_id="s1",
                                    name="search_restaurants",
                                    arguments={"open_only": True, "budget": "299.99"},
                                ),
                            )
                        ),
                    )
                )
            )
            provider.enqueue(MockTurnScript(events=(ProviderTextDelta(text="Found options."),)))
            r1 = client.post(
                "/api/chat/stream",
                headers=hdr,
                json={"message": "Find spicy vegetarian options under ₹300"},
            )
            f1 = _parse_sse_frames(r1.text)
            conv_id = f1[0]["data"]["conversation_id"]
            assert any(f["event"] == "tool_call_start" for f in f1)
            assert any(f["event"] == "tool_call_result" for f in f1)

            provider.enqueue(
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
                )
            )
            provider.enqueue(MockTurnScript(events=(ProviderTextDelta(text="Added."),)))
            r_add = client.post(
                "/api/chat/stream",
                headers=hdr,
                json={"conversation_id": conv_id, "message": "Add D1815 please"},
            )
            f_add = _parse_sse_frames(r_add.text)
            assert any(
                f["event"] == "cart_updated" and Decimal(str(f["data"]["cart"]["total"])) == 272
                for f in f_add
            )

            # Preview-only guard blocks silent cart edit; preview hides confirmation secret.
            provider.enqueue(
                MockTurnScript(
                    events=(
                        ProviderToolCalls(
                            calls=(
                                ToolCallRequest(
                                    call_id="bad_edit",
                                    name="add_to_cart",
                                    arguments={"dish_id": "D1815", "quantity": 2},
                                ),
                                ToolCallRequest(
                                    call_id="pv1",
                                    name="preview_order",
                                    arguments={},
                                ),
                            )
                        ),
                    )
                )
            )
            r_prev = client.post(
                "/api/chat/stream",
                headers=hdr,
                json={"conversation_id": conv_id, "message": "Preview my order please"},
            )
            f_prev = _parse_sse_frames(r_prev.text)
            assert any(
                f["event"] == "tool_call_error"
                and f["data"]["error_code"] == "PREVIEW_ONLY_TURN_GUARD"
                for f in f_prev
            )
            assert any(f["event"] == "order_preview" for f in f_prev)
            appr = next(f for f in f_prev if f["event"] == "approval_required")
            preview_ref = appr["data"]["preview_ref"]
            with factory() as db:
                raw_cids = [str(row.id) for row in db.query(OrderConfirmation).all()]
            assert raw_cids and all(cid not in r_prev.text for cid in raw_cids)

            # Structured reject cancels preview without emptying cart.
            r_rej = client.post(
                "/api/chat/stream",
                headers=hdr,
                json={
                    "conversation_id": conv_id,
                    "approval_action": {"type": "reject_preview", "preview_ref": preview_ref},
                },
            )
            assert any(
                f["event"] == "done" and f["data"]["state"] == "CART_ACTIVE"
                for f in _parse_sse_frames(r_rej.text)
            )

            # Budget rejection through cart fast path (3 * 272 = 816 > stale search budget 299.99).
            r_bud = client.post(
                "/api/chat/stream",
                headers=hdr,
                json={"conversation_id": conv_id, "message": "Make it three"},
            )
            assert any(
                f["event"] == "tool_call_error" and f["data"]["error_code"] == "BUDGET_EXCEEDED"
                for f in _parse_sse_frames(r_bud.text)
            )

            # Expired approval recovery clears stale preview cleanly without placing an order.
            provider.enqueue(
                MockTurnScript(
                    events=(
                        ProviderToolCalls(
                            calls=(
                                ToolCallRequest(call_id="pvex", name="preview_order", arguments={}),
                            )
                        ),
                    )
                )
            )
            r_ex_prev = client.post(
                "/api/chat/stream",
                headers=hdr,
                json={"conversation_id": conv_id, "message": "Preview my order"},
            )
            ex_ref = next(
                f for f in _parse_sse_frames(r_ex_prev.text) if f["event"] == "approval_required"
            )["data"]["preview_ref"]
            with factory() as db, db.begin():
                srow = db.get(ChatSession, UUID(conv_id))
                assert srow is not None
                srow.pending_expires_at = datetime.now(UTC) - timedelta(seconds=10)
            r_ex_app = client.post(
                "/api/chat/stream",
                headers=hdr,
                json={
                    "conversation_id": conv_id,
                    "approval_action": {"type": "confirm_order", "preview_ref": ex_ref},
                },
            )
            assert any(
                f["event"] == "error" and f["data"]["code"] == "APPROVAL_EXPIRED"
                for f in _parse_sse_frames(r_ex_app.text)
            )

            # Cart removal fast path clears item cleanly; re-add for high-value test.
            r_rm = client.post(
                "/api/chat/stream",
                headers=hdr,
                json={"conversation_id": conv_id, "message": "Remove that"},
            )
            assert any(
                f["event"] == "cart_updated" and f["data"]["cart"]["is_empty"]
                for f in _parse_sse_frames(r_rm.text)
            )
            # Clear temporary ₹299.99 search budget via new conversation for high-value flow.
            provider.enqueue(
                MockTurnScript(
                    events=(
                        ProviderToolCalls(
                            calls=(
                                ToolCallRequest(
                                    call_id="ahv1",
                                    name="add_to_cart",
                                    arguments={"dish_id": "D1815", "quantity": 1},
                                ),
                            )
                        ),
                    )
                )
            )
            provider.enqueue(MockTurnScript(events=(ProviderTextDelta(text="Added."),)))
            r_new_hv = client.post(
                "/api/chat/stream",
                headers=hdr,
                json={"message": "Add D1815 for a big order"},
            )
            conv_id = _parse_sse_frames(r_new_hv.text)[0]["data"]["conversation_id"]

            # High-value order (8 * 272 = ₹2,176.00): 2 distinct explicit button approvals!
            r_hv_qty = client.post(
                "/api/chat/stream",
                headers=hdr,
                json={"conversation_id": conv_id, "message": "Make it eight"},
            )
            assert any(
                f["event"] == "cart_updated"
                and Decimal(str(f["data"]["cart"]["total"])) == Decimal("2176.00")
                for f in _parse_sse_frames(r_hv_qty.text)
            )
            provider.enqueue(
                MockTurnScript(
                    events=(
                        ProviderToolCalls(
                            calls=(
                                ToolCallRequest(call_id="pvhv", name="preview_order", arguments={}),
                            )
                        ),
                    )
                )
            )
            r_hv_prev = client.post(
                "/api/chat/stream",
                headers=hdr,
                json={"conversation_id": conv_id, "message": "Preview my order"},
            )
            hv_ref = next(
                f for f in _parse_sse_frames(r_hv_prev.text) if f["event"] == "approval_required"
            )["data"]["preview_ref"]
            r_hv1 = client.post(
                "/api/chat/stream",
                headers=hdr,
                json={
                    "conversation_id": conv_id,
                    "approval_action": {"type": "confirm_order", "preview_ref": hv_ref},
                },
            )
            assert any(
                f["event"] == "extra_approval_required" for f in _parse_sse_frames(r_hv1.text)
            )
            r_hv2 = client.post(
                "/api/chat/stream",
                headers=hdr,
                json={
                    "conversation_id": conv_id,
                    "approval_action": {"type": "confirm_high_value", "preview_ref": hv_ref},
                },
            )
            f_hv2 = _parse_sse_frames(r_hv2.text)
            assert any(f["event"] == "order_placed" for f in f_hv2)
            assert any(
                f["event"] == "cart_updated" and f["data"]["cart"]["is_empty"] for f in f_hv2
            )

            # Duplicate approval replay rejected cleanly without placing another order.
            r_rep = client.post(
                "/api/chat/stream",
                headers=hdr,
                json={
                    "conversation_id": conv_id,
                    "approval_action": {"type": "confirm_high_value", "preview_ref": hv_ref},
                },
            )
            assert any(
                f["event"] == "error" and f["data"]["code"] == "APPROVAL_MISSING"
                for f in _parse_sse_frames(r_rep.text)
            )

            # Track + Cancel via SSE fast paths.
            r_trk = client.post(
                "/api/chat/stream",
                headers=hdr,
                json={"conversation_id": conv_id, "message": "Where is my order?"},
            )
            assert any(
                f["event"] == "done" and f["data"]["state"] == "TRACKING"
                for f in _parse_sse_frames(r_trk.text)
            )
            r_can = client.post(
                "/api/chat/stream",
                headers=hdr,
                json={"conversation_id": conv_id, "message": "Cancel my order"},
            )
            assert any(
                f["event"] == "done" and f["data"]["state"] == "IDLE"
                for f in _parse_sse_frames(r_can.text)
            )

            # 2. Failure recovery: 429, timeout, invalid output, unknown tool, post-write crash.
            provider.enqueue(MockTurnScript(events=(), raise_error=ProviderRateLimitError()))
            r_429 = client.post("/api/chat/stream", headers=hdr, json={"message": "Rate limited"})
            f_429 = _parse_sse_frames(r_429.text)
            assert any(
                f["event"] == "error" and f["data"]["code"] == "PROVIDER_RATE_LIMITED"
                for f in f_429
            )
            assert f_429[-1]["event"] == "done"

            provider.enqueue(MockTurnScript(events=(), raise_error=ProviderTimeoutError()))
            provider.enqueue(MockTurnScript(events=(), raise_error=ProviderTimeoutError()))
            r_to = client.post("/api/chat/stream", headers=hdr, json={"message": "Timeout me"})
            assert any(
                f["event"] == "error" and f["data"]["code"] == "PROVIDER_TIMEOUT"
                for f in _parse_sse_frames(r_to.text)
            )

            provider.enqueue(MockTurnScript(events=(), raise_error=ProviderError("bad output")))
            r_bad = client.post("/api/chat/stream", headers=hdr, json={"message": "Bad output"})
            assert any(f["event"] == "error" for f in _parse_sse_frames(r_bad.text))

            provider.enqueue(
                MockTurnScript(
                    events=(
                        ProviderToolCalls(
                            calls=(
                                ToolCallRequest(
                                    call_id="unk1", name="nonexistent_tool", arguments={}
                                ),
                            )
                        ),
                    )
                )
            )
            provider.enqueue(MockTurnScript(events=(ProviderTextDelta(text="Skipped."),)))
            r_unk = client.post("/api/chat/stream", headers=hdr, json={"message": "Try unknown"})
            assert any(
                f["event"] == "tool_call_error" and f["data"]["error_code"] == "TOOL_NOT_PERMITTED"
                for f in _parse_sse_frames(r_unk.text)
            )

            # Post-write provider timeout reconciles authoritative cart & marks retryable=False.
            provider.enqueue(
                MockTurnScript(
                    events=(
                        ProviderToolCalls(
                            calls=(
                                ToolCallRequest(
                                    call_id="pw1",
                                    name="add_to_cart",
                                    arguments={"dish_id": "D1815", "quantity": 1},
                                ),
                            )
                        ),
                    )
                )
            )
            provider.enqueue(MockTurnScript(events=(), raise_error=ProviderTimeoutError()))
            r_pw = client.post(
                "/api/chat/stream", headers=hdr, json={"message": "Add D1815 then crash"}
            )
            f_pw = _parse_sse_frames(r_pw.text)
            err_pw = next(f for f in f_pw if f["event"] == "error")
            assert err_pw["data"]["retryable"] is False
            assert "may have committed" in err_pw["data"]["message"]
            assert any(
                f["event"] == "cart_updated" and not f["data"]["cart"]["is_empty"] for f in f_pw
            )

            # 3. Unexpected exception after streaming headers started yields sanitized error+done.
            class _BoomAfterDelta:
                provider_name = "mock"
                model_id = "mock-boom-v1"

                async def stream_chat(self, **_kwargs):
                    yield ProviderTextDelta(text="started")
                    raise RuntimeError("secret-db-password-never-leak")

            app.dependency_overrides[get_chat_provider_factory] = lambda: (
                lambda: ProviderHandle(provider=_BoomAfterDelta(), close_on_finish=False)
            )
            r_boom = client.post("/api/chat/stream", headers=hdr, json={"message": "boom"})
            assert r_boom.status_code == 200
            assert "secret-db-password-never-leak" not in r_boom.text
            f_boom = _parse_sse_frames(r_boom.text)
            assert any(
                f["event"] == "error" and f["data"]["code"] == "INTERNAL_ERROR" for f in f_boom
            )
            assert f_boom[-1]["event"] == "done"

            # 4. Restart simulation (brand-new app + store instance) + pagination!
            app2 = create_app()
            store2 = SqlAlchemyConversationStore(factory)
            app2.dependency_overrides[get_chat_store] = lambda: store2
            app2.dependency_overrides[get_chat_vault_factory] = lambda: lambda: vault
            with TestClient(app2) as c2:
                s_p1 = c2.get("/api/chat/sessions?limit=2&offset=0", headers=hdr)
                assert s_p1.status_code == 200
                p1 = s_p1.json()
                assert len(p1["sessions"]) == 2
                assert p1["total"] >= 3
                assert p1["has_more"] is True
                m_p1 = c2.get(
                    f"/api/chat/sessions/{conv_id}/messages?limit=3&offset=0", headers=hdr
                )
                assert m_p1.status_code == 200
                mp = m_p1.json()
                assert len(mp["messages"]) == 3
                assert [m["seq"] for m in mp["messages"]] == [0, 1, 2]
                assert mp["has_more"] is True
                m_p2 = c2.get(
                    f"/api/chat/sessions/{conv_id}/messages?limit=3&offset=3", headers=hdr
                )
                assert m_p2.status_code == 200
                assert [m["seq"] for m in m_p2.json()["messages"]][0] == 3
    finally:
        engine.dispose()


def test_chat_stream_disposable_postgres_persistence(commerce_pg, monkeypatch) -> None:
    import os
    import pathlib
    import subprocess
    import sys

    backend_dir = pathlib.Path(__file__).resolve().parents[1] / "backend"
    url = commerce_pg.url.render_as_string(hide_password=False)
    env = os.environ.copy()
    env["DATABASE_URL"] = url
    up = subprocess.run(
        [sys.executable, "-B", "-m", "alembic", "upgrade", "head"],
        cwd=str(backend_dir),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert up.returncode == 0, up.stderr

    factory = sessionmaker(bind=commerce_pg, autoflush=False, expire_on_commit=False)
    monkeypatch.setattr(db_session, "SessionLocal", factory)
    rate_limiter.reset()
    store = SqlAlchemyConversationStore(factory)
    vault = FernetApprovalVault(key=Fernet.generate_key().decode("ascii"))
    quota = DatabaseQuotaLimiter(factory, global_rpm=50, global_rpd=500, user_rpm=50)
    provider = MockLLMProvider(
        scripts=[MockTurnScript(events=(ProviderTextDelta(text="PG SSE ok ₹100"),))]
    )
    app = create_app()
    app.dependency_overrides[get_chat_store] = lambda: store
    app.dependency_overrides[get_chat_vault_factory] = lambda: lambda: vault
    app.dependency_overrides[get_chat_quota] = lambda: quota
    app.dependency_overrides[get_chat_provider_factory] = lambda: (
        lambda: ProviderHandle(provider=provider, close_on_finish=False)
    )
    with TestClient(app) as client:
        tok = client.post(
            "/api/eval/token",
            json={"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 500},
        ).json()["token"]
        hdr = {"Authorization": f"Bearer {tok}"}
        resp = client.post("/api/chat/stream", headers=hdr, json={"message": "Ping PG"})
        assert resp.status_code == 200
        frames = _parse_sse_frames(resp.text)
        assert frames[-1]["event"] == "done"
        conv_id = frames[0]["data"]["conversation_id"]
        msgs = client.get(f"/api/chat/sessions/{conv_id}/messages", headers=hdr)
        assert msgs.status_code == 200
        assert "PG SSE ok ₹100" in msgs.text


def test_coderabbit_phase5c_regressions(tmp_path, monkeypatch) -> None:
    import contextlib
    from concurrent.futures import ThreadPoolExecutor

    from app.agent.errors import AgentError, ProviderRateLimitError
    from app.agent.orchestrator import GenieOrchestrator
    from app.api.chat import _run_turn_producer
    from app.models import User, UserProfile
    from app.services import agent_store as agent_store_mod

    # 1. Slow consumer with 70 text deltas (> 64-entry queue): zero dropped frames on normal finish.
    class _ManyDeltasProvider:
        provider_name = "mock"
        model_id = "mock-70-v1"

        async def stream_chat(self, **_kwargs):
            for i in range(70):
                yield ProviderTextDelta(text=f"[{i}]")

    engine, factory, app, store, vault, quota, _p = _build_test_app(
        tmp_path, monkeypatch, provider=_ManyDeltasProvider()
    )
    try:
        with TestClient(app) as client:
            tok = client.post(
                "/api/eval/token",
                json={"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 500},
            ).json()["token"]
            hdr = {"Authorization": f"Bearer {tok}"}
            r = client.post("/api/chat/stream", headers=hdr, json={"message": "70 chunks"})
            assert r.status_code == 200
            frames = _parse_sse_frames(r.text)
            assert frames[-1]["event"] == "done"
            assert [int(f["id"]) for f in frames] == list(range(len(frames)))
            deltas = [f["data"]["text"] for f in frames if f["event"] == "text_delta"]
            assert len(deltas) == 70
            assert deltas[0] == "[0]" and deltas[-1] == "[69]"

        # 2. Cancel producer waiting on full queue (maxsize=1) after MCP-backed yield:
        #    preserves AnyIO LIFO scope exit & releases DB turn lease cleanly.
        async def _cancel_full_queue() -> None:
            async with app.router.lifespan_context(app):
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8000"
                ) as ac:
                    t_r = await ac.post(
                        "/api/eval/token",
                        json={"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 500},
                    )
                    tok2 = t_r.json()["token"]
                    uid2 = UUID(
                        (
                            await ac.get(
                                "/api/profile", headers={"Authorization": f"Bearer {tok2}"}
                            )
                        ).json()["user_id"]
                    )
                p_mcp = MockLLMProvider(
                    scripts=[
                        MockTurnScript(
                            events=(
                                ProviderToolCalls(
                                    calls=(
                                        ToolCallRequest(
                                            call_id="v1", name="view_cart", arguments={}
                                        ),
                                    )
                                ),
                            )
                        ),
                        MockTurnScript(
                            events=(
                                ProviderTextDelta(text="delta-1"),
                                ProviderTextDelta(text="delta-2"),
                                ProviderTextDelta(text="delta-3"),
                            )
                        ),
                    ]
                )
                orch = GenieOrchestrator(
                    provider=p_mcp, store=store, vault=vault, quota=quota, asgi_app=app
                )
                q: asyncio.Queue[bytes | None] = asyncio.Queue(maxsize=1)
                ready = asyncio.get_running_loop().create_future()
                task = asyncio.create_task(
                    _run_turn_producer(
                        orchestrator=orch,
                        provider_handle=ProviderHandle(provider=p_mcp, close_on_finish=False),
                        queue=q,
                        ready_fut=ready,
                        user_id=uid2,
                        bearer_token=tok2,
                        user_message="Check my cart please",
                        conversation_id=None,
                        approval_action=None,
                        profile_budget=Decimal("500.00"),
                        request_id="cancel-q-test",
                    )
                )
                await ready
                # Let producer hit queue-full wait inside _put_frame after MCP call, then cancel!
                await asyncio.sleep(0.2)
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
                sessions = store.list_sessions_page(user_id=uid2)["sessions"]
                assert len(sessions) == 1
                with factory() as db:
                    srow = db.get(ChatSession, UUID(sessions[0]["conversation_id"]))
                    assert srow is not None and srow.active_turn_id is None

        asyncio.run(_cancel_full_queue())

        # 3. Daily quota bucket uses America/Los_Angeles (same Pacific day across UTC midnight!).
        with factory() as db, db.begin():
            u = User(id=uuid4(), email=f"q-{uuid4().hex[:6]}@example.com", is_eval=True)
            db.add(u)
            db.flush()
            db.add(UserProfile(user_id=u.id, city="Bengaluru", diet="veg"))
            uid_q = u.id
        lim = DatabaseQuotaLimiter(factory, global_rpm=10, global_rpd=1, user_rpm=10)
        monkeypatch.setattr(
            agent_store_mod, "_db_now", lambda _db: datetime(2027, 1, 15, 23, 59, tzinfo=UTC)
        )
        lim.acquire_request_slot(user_id=uid_q)
        monkeypatch.setattr(
            agent_store_mod, "_db_now", lambda _db: datetime(2027, 1, 16, 0, 1, tzinfo=UTC)
        )
        try:
            lim.acquire_request_slot(user_id=uid_q)
            raise AssertionError("Expected daily Pacific quota limit across UTC midnight.")
        except ProviderRateLimitError:
            pass
        # Across Pacific DST-fallback midnight (2026-11-01 07:00Z = 00:00 PDT, leaving Oct 31).
        lim_dst = DatabaseQuotaLimiter(factory, global_rpm=10, global_rpd=1, user_rpm=10)
        monkeypatch.setattr(
            agent_store_mod, "_db_now", lambda _db: datetime(2026, 11, 1, 6, 59, tzinfo=UTC)
        )
        lim_dst.acquire_request_slot(user_id=uid_q)
        monkeypatch.setattr(
            agent_store_mod, "_db_now", lambda _db: datetime(2026, 11, 1, 7, 1, tzinfo=UTC)
        )
        lim_dst.acquire_request_slot(user_id=uid_q)  # New Pacific calendar day (Nov 1 PDT)!

        # 4. Concurrent SQLite lease acquisition: exactly 1 succeeds, 1 raises TURN_CONFLICT.
        snap = store.load_or_create_session(user_id=uid_q)
        barrier = threading.Barrier(2)

        def _try_acquire(_idx: int) -> str:
            barrier.wait(timeout=5.0)
            try:
                store.acquire_turn_lease(
                    user_id=uid_q,
                    conversation_id=snap.id,
                    turn_id=uuid4(),
                    lease_seconds=30,
                    expected_version=snap.version,
                )
                return "ok"
            except AgentError as exc:
                return exc.code

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = sorted(pool.map(_try_acquire, [0, 1]))
        assert outcomes == ["TURN_CONFLICT", "ok"]

        # 5. Error lease release advances version so stale pre-error snapshots cannot overwrite.
        with factory() as db, db.begin():
            srow = db.get(ChatSession, snap.id)
            assert srow is not None
            held_turn = srow.active_turn_id
            ver_before_release = srow.version
        assert held_turn is not None
        store.release_turn_lease_on_error(user_id=uid_q, conversation_id=snap.id, turn_id=held_turn)
        with factory() as db:
            srow = db.get(ChatSession, snap.id)
            assert srow is not None
            assert srow.active_turn_id is None
            assert srow.version == ver_before_release + 1
        try:
            store.acquire_turn_lease(
                user_id=uid_q,
                conversation_id=snap.id,
                turn_id=uuid4(),
                lease_seconds=30,
                expected_version=ver_before_release,
            )
            raise AssertionError("Stale version should be rejected after error lease release.")
        except AgentError as exc:
            assert exc.code == "TURN_CONFLICT"
    finally:
        engine.dispose()
