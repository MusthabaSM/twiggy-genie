"""Opt-in bounded live Gemini Phase 5C SSE streaming verification over loopback Uvicorn.

Safety guarantees:
- Requires explicit --confirm-live; never collected by pytest.
- Hard cap MAX_LIVE_REQUESTS = 8 across the entire run (paced >= 5.2s, <= 11.5 RPM).
- Uses isolated temporary SQLite DB and random in-memory Fernet key (never touches Neon/prod).
- Uses real loopback TCP Uvicorn + httpx.stream() to prove genuine unbuffered SSE delivery.
- Never prints GEMINI_API_KEY, bearer tokens, raw confirmation IDs, or extra approval tokens.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

_ROOT = Path(__file__).resolve().parents[1]
_BACKEND = _ROOT / "backend"
_TMP_DIR = Path(tempfile.mkdtemp(prefix="twiggy_5c_live_"))
_SQLITE_URL = f"sqlite:///{(_TMP_DIR / 'live5c.db').as_posix()}"
os.environ["DATABASE_URL"] = _SQLITE_URL

sys.path.insert(0, str(_BACKEND))

import httpx  # noqa: E402
import uvicorn  # noqa: E402
from cryptography.fernet import Fernet  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

from app.agent.providers import create_llm_provider  # noqa: E402
from app.api.chat import (  # noqa: E402
    ProviderHandle,
    get_chat_provider_factory,
    get_chat_quota,
    get_chat_store,
    get_chat_vault_factory,
)
from app.core.config import settings  # noqa: E402
from app.db import session as db_session  # noqa: E402
from app.db.base import Base  # noqa: E402
from app.main import create_app  # noqa: E402
from app.services.agent_store import DatabaseQuotaLimiter, SqlAlchemyConversationStore  # noqa: E402
from app.services.approval_vault import FernetApprovalVault  # noqa: E402
from app.services.auth import rate_limiter  # noqa: E402
from app.services.seed import seed_database  # noqa: E402

MAX_LIVE_REQUESTS = 8
MIN_PACE_SECONDS = 5.2


class _LiveBudgetState:
    def __init__(self) -> None:
        self.requests_used = 0
        self.input_tokens = 0
        self.output_tokens = 0
        self.total_tokens = 0
        self.last_ts = 0.0
        self.model_id = settings.llm_model


class _CountingPacedProvider:
    def __init__(self, inner, state: _LiveBudgetState) -> None:
        self._inner = inner
        self._state = state
        self.provider_name = inner.provider_name
        self.model_id = inner.model_id
        self._state.model_id = inner.model_id

    async def stream_chat(self, **kwargs):
        if self._state.requests_used >= MAX_LIVE_REQUESTS:
            raise RuntimeError(f"Hard live cap ({MAX_LIVE_REQUESTS}) reached.")
        elapsed = time.monotonic() - self._state.last_ts
        if self._state.last_ts > 0 and elapsed < MIN_PACE_SECONDS:
            await asyncio.sleep(MIN_PACE_SECONDS - elapsed)
        self._state.requests_used += 1
        self._state.last_ts = time.monotonic()
        async for ev in self._inner.stream_chat(**kwargs):
            usage = getattr(ev, "usage", None)
            if usage is not None:
                self._state.input_tokens += usage.input_tokens or 0
                self._state.output_tokens += usage.output_tokens or 0
                self._state.total_tokens += usage.total_tokens or 0
            yield ev

    async def aclose(self) -> None:
        await self._inner.aclose()


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _parse_sse(raw: str) -> list[dict[str, Any]]:
    frames: list[dict[str, Any]] = []
    for block in raw.replace("\r\n", "\n").split("\n\n"):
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
            frames.append(
                {"id": event_id, "event": event_name, "data": json.loads("\n".join(data_lines))}
            )
    return frames


def _stream_turn(base_url: str, headers: dict[str, str], payload: dict[str, Any]) -> dict[str, Any]:
    t0 = time.perf_counter()
    raw = bytearray()
    chunk_count = 0
    chunk_offsets_ms: list[int] = []
    with httpx.stream(
        "POST",
        f"{base_url}/api/chat/stream",
        headers=headers,
        json=payload,
        timeout=120.0,
    ) as resp:
        status_code = resp.status_code
        resp_headers = {
            "content-type": resp.headers.get("content-type"),
            "cache-control": resp.headers.get("cache-control"),
            "x-accel-buffering": resp.headers.get("x-accel-buffering"),
            "x-request-id": resp.headers.get("x-request-id"),
        }
        for chunk in resp.iter_bytes():
            if chunk:
                chunk_count += 1
                chunk_offsets_ms.append(round((time.perf_counter() - t0) * 1000))
                raw.extend(chunk)
    elapsed_ms = round((time.perf_counter() - t0) * 1000)
    frames = _parse_sse(raw.decode("utf-8"))
    text = "".join(f["data"]["text"] for f in frames if f["event"] == "text_delta").strip()
    events = [f["event"] for f in frames]
    stream_spread_ms = (
        (chunk_offsets_ms[-1] - chunk_offsets_ms[0]) if len(chunk_offsets_ms) >= 2 else 0
    )
    return {
        "status_code": status_code,
        "headers": resp_headers,
        "latency_ms": elapsed_ms,
        "chunk_count": chunk_count,
        "stream_spread_ms": stream_spread_ms,
        "has_done": bool(events and events[-1] == "done"),
        "error_events": [f["data"].get("code") for f in frames if f["event"] == "error"],
        "event_sequence": events,
        "conversation_id": frames[0]["data"]["conversation_id"] if frames else None,
        "text_delta_count": events.count("text_delta"),
        "tools_ok": [f["data"]["tool_name"] for f in frames if f["event"] == "tool_call_result"],
        "tools_err": [
            {"tool": f["data"]["tool_name"], "code": f["data"]["error_code"]}
            for f in frames
            if f["event"] == "tool_call_error"
        ],
        "cart_updated_count": events.count("cart_updated"),
        "preview_ref": next(
            (f["data"]["preview_ref"] for f in frames if f["event"] == "approval_required"), None
        ),
        "has_order_preview": "order_preview" in events,
        "has_order_placed": "order_placed" in events,
        "state": frames[-1]["data"].get("state")
        if frames and frames[-1]["event"] == "done"
        else None,
        "text": text,
    }


def _run() -> dict[str, Any]:
    if not settings.gemini_api_key.strip():
        return {"ok": False, "error": "GEMINI_API_KEY missing."}
    engine = create_engine(_SQLITE_URL, connect_args={"check_same_thread": False}, future=True)
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    with factory() as db:
        seed_database(db)
    db_session.SessionLocal = factory
    rate_limiter.reset()

    store = SqlAlchemyConversationStore(factory)
    vault = FernetApprovalVault(key=Fernet.generate_key().decode("ascii"))
    quota = DatabaseQuotaLimiter(factory, global_rpm=12, global_rpd=450, user_rpm=12)
    budget = _LiveBudgetState()

    def _provider_factory() -> ProviderHandle:
        # Fresh per-request provider closed on the owning Uvicorn event loop (mirrors production).
        return ProviderHandle(
            provider=_CountingPacedProvider(create_llm_provider(settings), budget),
            close_on_finish=True,
        )

    app = create_app()
    app.dependency_overrides[get_chat_store] = lambda: store
    app.dependency_overrides[get_chat_vault_factory] = lambda: lambda: vault
    app.dependency_overrides[get_chat_quota] = lambda: quota
    app.dependency_overrides[get_chat_provider_factory] = lambda: _provider_factory

    port = _free_port()
    base_url = f"http://127.0.0.1:{port}"
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error", lifespan="on")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    results: dict[str, Any] = {"model": budget.model_id, "turns": {}}
    try:
        thread.start()
        deadline = time.monotonic() + 10.0
        while not server.started and time.monotonic() < deadline:
            time.sleep(0.05)

        tok_r = httpx.post(
            f"{base_url}/api/eval/token",
            json={
                "diet": "veg",
                "allergens": ["peanut"],
                "city": "Bengaluru",
                "budget": 600,
            },
            timeout=10.0,
        )
        tok_r.raise_for_status()
        headers = {"Authorization": f"Bearer {tok_r.json()['token']}"}

        t1 = _stream_turn(
            base_url,
            headers,
            {
                "message": (
                    "I'm hungry. Find me something spicy and vegetarian under ₹300 in Bengaluru. "
                    "I have a peanut allergy and need delivery within 30 minutes."
                )
            },
        )
        results["turns"]["1_bengaluru_search"] = t1
        conv_id = t1["conversation_id"]

        t2 = _stream_turn(
            base_url,
            headers,
            {"conversation_id": conv_id, "message": "Add D2114 please."},
        )
        results["turns"]["2_add_d2114"] = t2

        if not t2.get("preview_ref"):
            t3 = _stream_turn(
                base_url,
                headers,
                {"conversation_id": conv_id, "message": "Preview my order please."},
            )
            results["turns"]["3_preview_only"] = t3
            active_ref = t3.get("preview_ref")
        else:
            active_ref = t2.get("preview_ref")

        # Conversation restoration check (zero LLM calls).
        restored = httpx.get(
            f"{base_url}/api/chat/sessions/{conv_id}", headers=headers, timeout=10.0
        )
        msgs = httpx.get(
            f"{base_url}/api/chat/sessions/{conv_id}/messages", headers=headers, timeout=10.0
        )
        sessions = httpx.get(f"{base_url}/api/chat/sessions", headers=headers, timeout=10.0)
        restored_json = restored.json() if restored.status_code == 200 else {}
        results["restoration"] = {
            "sessions_status": sessions.status_code,
            "sessions_total": sessions.json().get("total") if sessions.status_code == 200 else 0,
            "detail_status": restored.status_code,
            "detail_has_tool_audit": "tool_audit" in restored_json,
            "detail_state": restored_json.get("state"),
            "detail_has_pending_preview": restored_json.get("pending_preview") is not None,
            "messages_status": msgs.status_code,
            "messages_total": msgs.json().get("total") if msgs.status_code == 200 else 0,
        }
    finally:
        server.should_exit = True
        thread.join(timeout=10.0)
        engine.dispose()

    results["live_requests_used"] = budget.requests_used
    results["max_live_requests"] = MAX_LIVE_REQUESTS
    results["input_tokens"] = budget.input_tokens
    results["output_tokens"] = budget.output_tokens
    results["total_tokens"] = budget.total_tokens
    t1_r = results["turns"].get("1_bengaluru_search", {})
    t2_r = results["turns"].get("2_add_d2114", {})
    t3_r = results["turns"].get("3_preview_only")
    turns_ok = all(
        tr.get("status_code") == 200 and tr.get("has_done") is True and not tr.get("error_events")
        for tr in (t1_r, t2_r, *([t3_r] if t3_r is not None else []))
    )
    rest = results.get("restoration", {})
    results["ok"] = bool(
        turns_ok
        and t1_r.get("chunk_count", 0) >= 2
        and t1_r.get("stream_spread_ms", 0) > 0
        and t1_r.get("text_delta_count", 0) >= 1
        and "search_restaurants" in (t1_r.get("tools_ok") or [])
        and "D1815" in t1_r.get("text", "")
        and "D2114" in t1_r.get("text", "")
        and "D2421" in t1_r.get("text", "")
        and "D0618" in t1_r.get("text", "")
        and t2_r.get("cart_updated_count", 0) >= 1
        and bool(active_ref)
        and rest.get("sessions_status") == 200
        and rest.get("sessions_total", 0) >= 1
        and rest.get("detail_status") == 200
        and rest.get("detail_has_tool_audit") is False
        and rest.get("detail_has_pending_preview") is True
        and rest.get("messages_status") == 200
        and rest.get("messages_total", 0) >= 4
    )
    return results


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--confirm-live", action="store_true")
    args = parser.parse_args()
    if not args.confirm_live:
        print("Refusing to call Gemini API without --confirm-live.")
        return 2
    out = _run()
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
