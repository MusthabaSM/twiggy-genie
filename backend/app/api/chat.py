"""Authenticated SSE streaming chat and UI-safe conversation history endpoints.

Lifecycle guarantees:
- Authenticates via a short dedicated DB session closed BEFORE streaming begins (never pins a
  pooled DB connection across a 120s SSE stream).
- Delegates every turn strictly to GenieOrchestrator.run_turn() inside ONE single producer
  asyncio.Task so McpToolClient initialization, tool calls, cleanup, and DB turn-lease release
  always share the exact same owning task.
- Pre-stream failures (401/404/409/410/422/503) propagate before StreamingResponse emits 200 OK.
- Keep-alive comments (': keep-alive\\n\\n') wait on a bounded asyncio.Queue — zero per-iteration
  child task creation around the async generator.
- Client disconnect cancels the producer task and shields same-task cleanup before returning.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import Annotated, Any
from uuid import UUID, uuid4

import anyio
from fastapi import APIRouter, Depends, Header, Query, Request, status
from fastapi.responses import StreamingResponse

from app.agent.contracts import redact_sensitive_payload
from app.agent.errors import AgentError
from app.agent.events import BaseAgentEvent, DoneEvent, ErrorEvent
from app.agent.mcp_client import McpToolClient
from app.agent.orchestrator import GenieOrchestrator
from app.agent.providers import LLMProvider, create_llm_provider
from app.agent.state import ApprovalVaultProtocol, QuotaLimiterProtocol
from app.core.auth import authenticate_access_token, extract_bearer_token
from app.core.config import settings
from app.core.exceptions import AppError
from app.core.logging import request_id_ctx, sanitize_text
from app.db import session as db_session
from app.schemas.chat import (
    ChatMessagePageResponse,
    ChatSessionDetailResponse,
    ChatSessionListResponse,
    ChatStreamRequest,
    CheckoutStatusResponse,
    RecommendationAction,
)
from app.services.agent_store import (
    DatabaseQuotaLimiter,
    SqlAlchemyConversationStore,
    compute_chat_request_hash,
)
from app.services.approval_vault import FernetApprovalVault

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/chat", tags=["chat"])

_SSE_HEADERS = {
    "Cache-Control": "no-cache, no-store, no-transform",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}
_KEEP_ALIVE_FRAME = b": keep-alive\n\n"
_EVENT_QUEUE_MAXSIZE = 64


@dataclass(slots=True)
class ProviderHandle:
    """Pairs an LLMProvider instance with whether the request owns closing it."""

    provider: LLMProvider
    close_on_finish: bool = False


def get_chat_store() -> SqlAlchemyConversationStore:
    return SqlAlchemyConversationStore(db_session.SessionLocal)


def get_chat_vault_factory() -> Callable[[], ApprovalVaultProtocol]:
    return FernetApprovalVault


def get_chat_quota() -> QuotaLimiterProtocol:
    return DatabaseQuotaLimiter(db_session.SessionLocal)


def get_chat_provider_factory() -> Callable[[], ProviderHandle]:
    def _factory() -> ProviderHandle:
        return ProviderHandle(provider=create_llm_provider(settings), close_on_finish=True)

    return _factory


def get_chat_heartbeat_seconds() -> float:
    return 15.0


def _authenticate_short_session(
    authorization: str | None,
) -> tuple[UUID, Any, str, tuple[str, ...]]:
    """Verify bearer token in a short standalone DB session and return detached scalars."""
    raw_token = extract_bearer_token(authorization)
    with db_session.SessionLocal() as db:
        try:
            auth_user = authenticate_access_token(raw_token, db)
            return auth_user.user_id, auth_user.default_budget, raw_token, auth_user.allergens
        finally:
            db.rollback()


def encode_event_dict_sse(safe_dict: dict[str, Any]) -> bytes:
    """Encode a redacted AgentEvent dictionary as a UTF-8 SSE frame."""
    cleaned = redact_sensitive_payload(safe_dict)
    event_name = str(cleaned.get("type", "message")).replace("\r", "").replace("\n", "")
    seq_val = int(cleaned.get("seq", 0))
    data = json.dumps(cleaned, ensure_ascii=False, separators=(",", ":"))
    return f"id: {seq_val}\nevent: {event_name}\ndata: {data}\n\n".encode()


def encode_agent_event_sse(event: BaseAgentEvent) -> bytes:
    """Encode a canonical AgentEvent as a redacted UTF-8 SSE frame (preserves ₹ and Tamil)."""
    return encode_event_dict_sse(event.model_dump(mode="json"))


async def _reconcile_cart_readonly(asgi_app: Any, bearer_token: str) -> dict[str, Any] | None:
    """Fetch authoritative cart state read-only without mutating or calling the LLM."""
    try:
        async with McpToolClient(
            bearer_token=bearer_token,
            asgi_app=asgi_app,
            timeout_seconds=5.0,
        ) as mcp:
            res = await mcp.call_tool("view_cart", {})
            full = res.server_data if res.server_data is not None else res.data
            if res.ok and isinstance(full, dict):
                return redact_sensitive_payload(full)  # type: ignore[return-value]
    except Exception:
        return None
    return None


def _put_sentinel_nowait(queue: asyncio.Queue[bytes | None]) -> None:
    """Push end-of-stream sentinel without ever blocking on a full cancelled queue."""
    try:
        queue.put_nowait(None)
    except asyncio.QueueFull:
        with contextlib.suppress(asyncio.QueueEmpty):
            queue.get_nowait()
        with contextlib.suppress(asyncio.QueueFull):
            queue.put_nowait(None)


async def _put_frame(queue: asyncio.Queue[bytes | None], frame: bytes) -> None:
    await queue.put(frame)


async def _run_turn_producer(
    *,
    orchestrator: GenieOrchestrator,
    provider_handle: ProviderHandle,
    queue: asyncio.Queue[bytes | None],
    ready_fut: asyncio.Future[None],
    user_id: UUID,
    bearer_token: str,
    user_message: str,
    user_display_text: str | None = None,
    recommendation_action: RecommendationAction | None = None,
    conversation_id: UUID | None,
    approval_action: Any,
    profile_budget: Any,
    request_id: str | None,
    profile_allergens: tuple[str, ...] = (),
    store: SqlAlchemyConversationStore | None = None,
    client_request_id: str | None = None,
    request_hash: str | None = None,
    attempt_token: UUID | None = None,
) -> None:
    """Own the entire orchestrator generator and McpToolClient inside one single asyncio.Task."""
    turn_started = time.perf_counter()
    emitted_done = False
    saw_error = False
    last_error_code: str | None = None
    cancelled = False
    mut_marked = False
    place_order_attempted = False
    attached_conv = False
    captured_events: list[dict[str, Any]] = []
    last_conv_id = conversation_id or uuid4()
    last_turn_id = uuid4()
    last_seq = 0
    last_state: Any = "IDLE"
    gen: AsyncIterator[BaseAgentEvent] | None = None
    log_token = request_id_ctx.set(request_id) if request_id else None

    async def _mark_mutating() -> None:
        nonlocal mut_marked
        if client_request_id and request_hash and store is not None:
            await anyio.to_thread.run_sync(
                lambda: store.mark_request_mutating(
                    user_id=user_id,
                    client_request_id=client_request_id,
                    request_hash=request_hash,
                    attempt_token=attempt_token,
                )
            )
        mut_marked = True

    async def _record_place_order_attempt(
        conv_id: UUID, preview_ref: UUID, confirmation_digest: str
    ) -> None:
        nonlocal mut_marked, place_order_attempted, attached_conv
        if client_request_id and request_hash and store is not None:
            await anyio.to_thread.run_sync(
                lambda: store.record_checkout_attempt_correlation(
                    user_id=user_id,
                    client_request_id=client_request_id,
                    request_hash=request_hash,
                    conversation_id=conv_id,
                    preview_ref=preview_ref,
                    confirmation_digest=confirmation_digest,
                    attempt_token=attempt_token,
                )
            )
        mut_marked = True
        place_order_attempted = True
        attached_conv = True

    def _capture(ev: BaseAgentEvent) -> None:
        nonlocal saw_error, last_error_code
        if isinstance(ev, ErrorEvent):
            saw_error = True
            last_error_code = ev.code
        if client_request_id and request_hash:
            captured_events.append(
                SqlAlchemyConversationStore._scrub_public(ev.model_dump(mode="json"))
            )

    try:
        gen = orchestrator.run_turn(
            user_id=user_id,
            bearer_token=bearer_token,
            user_message=user_message,
            user_display_text=user_display_text,
            **({"recommendation_action": recommendation_action} if recommendation_action else {}),
            conversation_id=conversation_id,
            approval_action=approval_action,
            profile_budget=profile_budget,
            **({"profile_allergens": profile_allergens} if profile_allergens else {}),
            on_before_mutation=_mark_mutating if (client_request_id and request_hash) else None,
            on_before_place_order=(
                _record_place_order_attempt if (client_request_id and request_hash) else None
            ),
        )
        # Pull first event BEFORE StreamingResponse headers are sent so 404/409/410 stay HTTP!
        first_ev = await anext(gen)
        last_conv_id = first_ev.conversation_id
        last_turn_id = first_ev.turn_id
        last_seq = first_ev.seq
        if isinstance(first_ev, DoneEvent):
            emitted_done = True
            last_state = first_ev.state
        elif hasattr(first_ev, "state"):
            last_state = first_ev.state
        if client_request_id and request_hash and store is not None and not attached_conv:
            attached_conv = True
            await anyio.to_thread.run_sync(
                lambda: store.attach_request_conversation(
                    user_id=user_id,
                    client_request_id=client_request_id,
                    request_hash=request_hash,
                    conversation_id=last_conv_id,
                    attempt_token=attempt_token,
                )
            )
        _capture(first_ev)

        await _put_frame(queue, encode_agent_event_sse(first_ev))
        if not ready_fut.done():
            ready_fut.set_result(None)

        async for ev in gen:
            last_conv_id = ev.conversation_id
            last_turn_id = ev.turn_id
            last_seq = ev.seq
            if isinstance(ev, DoneEvent):
                emitted_done = True
                last_state = ev.state
            elif hasattr(ev, "state"):
                last_state = ev.state
            _capture(ev)
            await _put_frame(queue, encode_agent_event_sse(ev))
    except StopAsyncIteration:
        if not ready_fut.done():
            ready_fut.set_result(None)
    except asyncio.CancelledError:
        cancelled = True
        if not ready_fut.done():
            ready_fut.cancel()
        raise
    except (AppError, AgentError) as exc:
        saw_error = True
        last_error_code = exc.code
        if not ready_fut.done():
            ready_fut.set_exception(exc)
            return
        retryable = bool(getattr(exc, "retryable", False))
        err_ev = ErrorEvent(
            conversation_id=last_conv_id,
            turn_id=last_turn_id,
            seq=last_seq + 1,
            code=exc.code,
            message=exc.message,
            retryable=retryable,
        )
        _capture(err_ev)
        await _put_frame(queue, encode_agent_event_sse(err_ev))
        if not emitted_done:
            done_ev = DoneEvent(
                conversation_id=last_conv_id,
                turn_id=last_turn_id,
                seq=last_seq + 2,
                state=last_state,
                total_latency_ms=round((time.perf_counter() - turn_started) * 1000),
                tool_calls_count=0,
            )
            emitted_done = True
            _capture(done_ev)
            await _put_frame(queue, encode_agent_event_sse(done_ev))
    except Exception as exc:
        saw_error = True
        # Only report PLACE_ORDER_AMBIGUOUS once place_order correlation was actually attempted.
        last_error_code = "PLACE_ORDER_AMBIGUOUS" if place_order_attempted else "INTERNAL_ERROR"
        logger.error(
            "Chat stream failed unexpectedly: %s (%s)",
            type(exc).__name__,
            sanitize_text(str(exc)),
            extra={"error_code": "STREAM_INTERNAL_ERROR"},
        )
        if not ready_fut.done():
            ready_fut.set_exception(
                AppError(
                    status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                    code="INTERNAL_ERROR",
                    message="An unexpected internal error occurred.",
                )
            )
            return
        err_ev = ErrorEvent(
            conversation_id=last_conv_id,
            turn_id=last_turn_id,
            seq=last_seq + 1,
            code=last_error_code,
            message=(
                "We couldn't confirm the final status after placement began. "
                "Do not retry automatically; check your order status first."
                if place_order_attempted
                else "Streaming failed unexpectedly. Refresh your cart or orders before retrying."
            ),
            retryable=False,
        )
        _capture(err_ev)
        await _put_frame(queue, encode_agent_event_sse(err_ev))
        if not emitted_done:
            done_ev = DoneEvent(
                conversation_id=last_conv_id,
                turn_id=last_turn_id,
                seq=last_seq + 2,
                state=last_state,
                total_latency_ms=round((time.perf_counter() - turn_started) * 1000),
                tool_calls_count=0,
            )
            emitted_done = True
            _capture(done_ev)
            await _put_frame(queue, encode_agent_event_sse(done_ev))
    finally:
        # Close generator & provider strictly inside the owning task WITHOUT adding a newer
        # AnyIO shield around any open inner MCP cancel scope (preserves LIFO scope exit).
        if gen is not None:
            with contextlib.suppress(Exception, asyncio.CancelledError):
                await gen.aclose()
        if provider_handle.close_on_finish:
            aclose_fn = getattr(provider_handle.provider, "aclose", None)
            if callable(aclose_fn):
                with contextlib.suppress(Exception, asyncio.CancelledError):
                    await aclose_fn()
        if client_request_id and request_hash and store is not None:
            if emitted_done and not saw_error and not cancelled:
                final_status: Any = "completed"
            elif mut_marked:
                final_status = "failed_uncertain"
            else:
                final_status = "failed_safe"
            with contextlib.suppress(Exception):
                await anyio.to_thread.run_sync(
                    lambda: store.finalize_request_id(
                        user_id=user_id,
                        client_request_id=client_request_id,
                        request_hash=request_hash,
                        status=final_status,
                        attempt_token=attempt_token,
                        response_events=captured_events if final_status == "completed" else None,
                        error_code=last_error_code,
                        http_status=200 if ready_fut.done() and not ready_fut.cancelled() else None,
                        wrote_mutation=mut_marked,
                        conversation_id=last_conv_id if attached_conv else None,
                    )
                )
        if log_token is not None:
            request_id_ctx.reset(log_token)
        if cancelled:
            _put_sentinel_nowait(queue)
        else:
            # Preserve every queued SSE frame on normal completion for slow consumers.
            await queue.put(None)


@router.post(
    "/stream",
    status_code=status.HTTP_200_OK,
    summary="Execute one authenticated Genie turn and stream canonical UTF-8 SSE events",
    responses={
        401: {"description": "Missing, invalid, expired, or revoked bearer token"},
        404: {"description": "Conversation not found or owned by another user"},
        409: {"description": "Concurrent turn conflict or stale conversation version"},
        410: {"description": "Conversation has expired"},
        422: {"description": "Invalid request payload"},
        503: {"description": "LLM provider or encrypted approval vault is not configured"},
    },
)
async def stream_chat(
    request: Request,
    payload: ChatStreamRequest,
    authorization: Annotated[str | None, Header(alias="Authorization")] = None,
    store: SqlAlchemyConversationStore = Depends(get_chat_store),  # noqa: B008
    vault_factory: Callable[[], ApprovalVaultProtocol] = Depends(get_chat_vault_factory),  # noqa: B008
    quota: QuotaLimiterProtocol = Depends(get_chat_quota),  # noqa: B008
    provider_factory: Callable[[], ProviderHandle] = Depends(get_chat_provider_factory),  # noqa: B008
    heartbeat_seconds: float = Depends(get_chat_heartbeat_seconds),  # noqa: B008
) -> StreamingResponse:
    user_id, default_budget, raw_token, profile_allergens = await anyio.to_thread.run_sync(
        _authenticate_short_session, authorization
    )
    vault = vault_factory()
    request_id = getattr(request.state, "request_id", None) or request_id_ctx.get()

    logger.info(
        "Chat stream requested",
        extra={
            "method": request.method,
            "path": request.url.path,
            "client_request_id": payload.client_request_id,
            "has_approval_action": payload.approval_action is not None,
        },
    )

    client_req_id = payload.client_request_id
    req_hash: str | None = None
    attempt_token: UUID | None = None
    if client_req_id:
        req_hash = compute_chat_request_hash(
            conversation_id=payload.conversation_id,
            message=payload.message,
            approval_action=(
                payload.approval_action.model_dump(mode="json")
                if payload.approval_action is not None
                else (
                    payload.recommendation_action.model_dump(mode="json")
                    if payload.recommendation_action
                    else None
                )
            ),
            display_text=payload.display_text,
        )
        claim = await anyio.to_thread.run_sync(
            lambda: store.claim_request_id(
                user_id=user_id,
                client_request_id=client_req_id,
                request_hash=req_hash or "",
                lease_seconds=settings.agent_turn_deadline_seconds + 15.0,
                ttl_hours=settings.agent_session_ttl_hours,
            )
        )
        if claim.outcome == "conflict":
            raise AppError(
                status_code=status.HTTP_409_CONFLICT,
                code="REQUEST_ID_CONFLICT",
                message=(
                    "This client_request_id was already used with a different message, "
                    "conversation, or approval action."
                ),
            )
        if claim.outcome == "in_progress":
            raise AppError(
                status_code=status.HTTP_409_CONFLICT,
                code="REQUEST_IN_PROGRESS",
                message="A request with this client_request_id is still running. Wait briefly.",
            )
        if claim.outcome == "uncertain":
            reconciled_cart = await _reconcile_cart_readonly(request.app, raw_token)
            details: dict[str, Any] = {}
            if claim.conversation_id is not None:
                details["conversation_id"] = str(claim.conversation_id)
            if reconciled_cart is not None:
                details["cart"] = reconciled_cart
            raise AppError(
                status_code=status.HTTP_409_CONFLICT,
                code="REQUEST_OUTCOME_UNCERTAIN",
                message=(
                    "An earlier attempt with this client_request_id may have mutated state "
                    "before finishing. Check your cart and orders before submitting a new "
                    "client_request_id."
                ),
                details=details or None,
            )
        if claim.outcome == "replay" and claim.replay_events is not None:
            replay_headers = dict(_SSE_HEADERS)
            replay_headers["X-Idempotent-Replay"] = "true"
            if request_id:
                replay_headers["X-Request-ID"] = request_id
            replay_frames = [encode_event_dict_sse(ev) for ev in claim.replay_events]

            async def _replay_bytes() -> AsyncIterator[bytes]:
                for frame in replay_frames:
                    yield frame

            return StreamingResponse(
                _replay_bytes(),
                media_type="text/event-stream",
                headers=replay_headers,
            )
        attempt_token = claim.attempt_token

    provider_handle = provider_factory()
    orchestrator = GenieOrchestrator(
        provider=provider_handle.provider,
        store=store,
        vault=vault,
        quota=quota,
        asgi_app=request.app,
    )

    queue: asyncio.Queue[bytes | None] = asyncio.Queue(maxsize=_EVENT_QUEUE_MAXSIZE)
    loop = asyncio.get_running_loop()
    ready_fut: asyncio.Future[None] = loop.create_future()
    producer_task = asyncio.create_task(
        _run_turn_producer(
            orchestrator=orchestrator,
            provider_handle=provider_handle,
            store=store,
            queue=queue,
            ready_fut=ready_fut,
            user_id=user_id,
            bearer_token=raw_token,
            user_message=payload.recommendation_action.label()
            if payload.recommendation_action
            else payload.message or "",
            recommendation_action=payload.recommendation_action,
            user_display_text=payload.display_text,
            conversation_id=payload.conversation_id,
            approval_action=payload.approval_action,
            profile_budget=default_budget,
            profile_allergens=profile_allergens,
            request_id=request_id,
            client_request_id=client_req_id,
            request_hash=req_hash,
            attempt_token=attempt_token,
        )
    )

    try:
        await ready_fut
    except BaseException:
        if not producer_task.done():
            producer_task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            with anyio.CancelScope(shield=True):
                await producer_task
        raise

    async def _stream_bytes() -> AsyncIterator[bytes]:
        try:
            while True:
                try:
                    item = await asyncio.wait_for(queue.get(), timeout=heartbeat_seconds)
                except TimeoutError:
                    yield _KEEP_ALIVE_FRAME
                    continue
                if item is None:
                    break
                yield item
        finally:
            if not producer_task.done():
                producer_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                with anyio.CancelScope(shield=True):
                    await producer_task

    headers = dict(_SSE_HEADERS)
    if request_id:
        headers["X-Request-ID"] = request_id
    return StreamingResponse(
        _stream_bytes(),
        media_type="text/event-stream",
        headers=headers,
    )


@router.get(
    "/sessions",
    response_model=ChatSessionListResponse,
    status_code=status.HTTP_200_OK,
    summary="List conversations owned by the authenticated user",
)
def list_chat_sessions(
    authorization: Annotated[str | None, Header(alias="Authorization")] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0, le=10000)] = 0,
    store: SqlAlchemyConversationStore = Depends(get_chat_store),  # noqa: B008
) -> ChatSessionListResponse:
    user_id, _, _, _ = _authenticate_short_session(authorization)
    data = store.list_sessions_page(user_id=user_id, limit=limit, offset=offset)
    return ChatSessionListResponse.model_validate(data)


@router.get(
    "/sessions/{conversation_id}",
    response_model=ChatSessionDetailResponse,
    status_code=status.HTTP_200_OK,
    summary="Retrieve UI-safe state and messages for an owned conversation",
)
def get_chat_session(
    conversation_id: UUID,
    authorization: Annotated[str | None, Header(alias="Authorization")] = None,
    messages_limit: Annotated[int, Query(ge=1, le=200)] = 50,
    messages_offset: Annotated[int, Query(ge=0, le=100000)] = 0,
    store: SqlAlchemyConversationStore = Depends(get_chat_store),  # noqa: B008
) -> ChatSessionDetailResponse:
    user_id, _, _, _ = _authenticate_short_session(authorization)
    data = store.get_session_detail_safe(
        user_id=user_id,
        conversation_id=conversation_id,
        messages_limit=messages_limit,
        messages_offset=messages_offset,
    )
    return ChatSessionDetailResponse.model_validate(data)


@router.get(
    "/checkout-status",
    response_model=CheckoutStatusResponse,
    status_code=status.HTTP_200_OK,
    summary="Read-only exact server-side correlation for a checkout client_request_id",
)
def get_checkout_status(
    client_request_id: Annotated[
        str, Query(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_.:-]+$")
    ],
    conversation_id: UUID | None = None,
    preview_ref: UUID | None = None,
    authorization: Annotated[str | None, Header(alias="Authorization")] = None,
    store: SqlAlchemyConversationStore = Depends(get_chat_store),  # noqa: B008
) -> CheckoutStatusResponse:
    user_id, _, _, _ = _authenticate_short_session(authorization)
    data = store.resolve_checkout_status(
        user_id=user_id,
        client_request_id=client_request_id,
        conversation_id=conversation_id,
        preview_ref=preview_ref,
    )
    return CheckoutStatusResponse.model_validate(data)


@router.get(
    "/sessions/{conversation_id}/messages",
    response_model=ChatMessagePageResponse,
    status_code=status.HTTP_200_OK,
    summary="List chronologically ordered messages for an owned conversation",
)
def list_chat_messages(
    conversation_id: UUID,
    authorization: Annotated[str | None, Header(alias="Authorization")] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0, le=100000)] = 0,
    store: SqlAlchemyConversationStore = Depends(get_chat_store),  # noqa: B008
) -> ChatMessagePageResponse:
    user_id, _, _, _ = _authenticate_short_session(authorization)
    data = store.list_messages_page(
        user_id=user_id,
        conversation_id=conversation_id,
        limit=limit,
        offset=offset,
    )
    return ChatMessagePageResponse.model_validate(data)
