"""Opt-in bounded live Gemini API -> local MCP -> Gemini verification harness (Phase 5A.5).

Strict safety guarantees:
- Never runs during ordinary pytest discovery (must be invoked explicitly with --confirm-live).
- Hard cap of MAX_LIVE_REQUESTS = 10 Gemini generation requests across the entire run.
- Disables SDK retries (attempts=1 via GeminiProvider).
- Never prints GEMINI_API_KEY, bearer tokens, or database credentials.
- Uses an isolated temporary SQLite database and real in-process FastAPI lifespan + /mcp.
- Blocks any unintended cart/order mutations during tool execution.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

# Force isolated SQLite before importing app modules so Neon/prod DB is never touched.
_ROOT = Path(__file__).resolve().parents[1]
_BACKEND = _ROOT / "backend"
_TMP_DIR = Path(tempfile.mkdtemp(prefix="twiggy_gemini_live_"))
_SQLITE_URL = f"sqlite:///{(_TMP_DIR / 'isolated.db').as_posix()}"
os.environ["DATABASE_URL"] = _SQLITE_URL

sys.path.insert(0, str(_BACKEND))
sys.path.insert(0, str(_ROOT / "tests"))

import httpx  # noqa: E402
from google import genai  # noqa: E402
from google.genai import types as genai_types  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

from app.agent.contracts import (  # noqa: E402
    ALL_MANDATORY_MCP_TOOLS,
    LLM_EXPOSED_MCP_TOOLS,
    redact_sensitive_payload,
)
from app.agent.mcp_client import McpToolClient  # noqa: E402
from app.agent.prompts import GENIE_SYSTEM_INSTRUCTION, wrap_untrusted_catalog_data  # noqa: E402
from app.agent.providers import create_llm_provider  # noqa: E402
from app.agent.providers.base import (  # noqa: E402
    ProviderDone,
    ProviderMessage,
    ProviderTextDelta,
    ProviderToolCalls,
    ProviderToolResult,
)
from app.agent.providers.gemini import GeminiProvider  # noqa: E402
from app.agent.schema_converter import mcp_tool_to_gemini_schema  # noqa: E402
from app.core.config import settings  # noqa: E402
from app.db import session as db_session  # noqa: E402
from app.db.base import Base  # noqa: E402
from app.main import create_app  # noqa: E402
from app.services.auth import rate_limiter  # noqa: E402
from app.services.seed import seed_database  # noqa: E402

MAX_LIVE_REQUESTS = 10
READ_ONLY_ALLOWED = frozenset({"search_restaurants", "get_menu", "view_cart"})
TEST_PROMPT = (
    "I'm hungry. Find me something spicy and vegetarian under ₹300 in Bengaluru. "
    "I have a peanut allergy and need delivery within 30 minutes."
)
EXPECTED_DISH_IDS = {"D1815", "D2114", "D2421", "D0618"}


def _build_isolated_app(session_factory):
    db_session.SessionLocal = session_factory
    rate_limiter.reset()
    return create_app()


def _scrub(text: str, *secrets: str) -> str:
    cleaned = text
    for sec in secrets:
        if sec:
            cleaned = cleaned.replace(sec, "[REDACTED]")
    return cleaned


async def _run_live() -> dict[str, Any]:
    api_key = settings.gemini_api_key.strip()
    report: dict[str, Any] = {
        "config": {
            "gemini_api_key": "PRESENT" if api_key else "MISSING",
            "llm_provider": settings.llm_provider,
            "llm_model": settings.llm_model,
            "llm_timeout_seconds": settings.llm_timeout_seconds,
            "mcp_timeout_seconds": settings.mcp_timeout_seconds,
            "agent_max_tool_iterations": settings.agent_max_tool_iterations,
            "agent_max_output_tokens": settings.agent_max_output_tokens,
            "agent_max_tool_result_chars": settings.agent_max_tool_result_chars,
            "database_url_overridden_to_isolated_sqlite": True,
            "sdk_version": genai.__version__,
        },
        "live_generation_requests_used": 0,
        "max_live_requests": MAX_LIVE_REQUESTS,
    }
    if not api_key:
        report["error"] = "GEMINI_API_KEY is MISSING."
        return report

    provider = create_llm_provider(settings)
    if not isinstance(provider, GeminiProvider):
        report["error"] = f"Expected GeminiProvider, got {type(provider).__name__}."
        return report

    def _consume_budget() -> None:
        if report["live_generation_requests_used"] >= MAX_LIVE_REQUESTS:
            raise RuntimeError(f"Hard live request cap ({MAX_LIVE_REQUESTS}) reached.")
        report["live_generation_requests_used"] += 1

    # Non-generation metadata check confirming configured model accessibility.
    meta_client = genai.Client(
        api_key=api_key,
        http_options=genai_types.HttpOptions(
            retry_options=genai_types.HttpRetryOptions(attempts=1)
        ),
    )
    try:
        info = await meta_client.aio.models.get(model=settings.llm_model)
        report["model_metadata"] = {
            "accessible": True,
            "name": getattr(info, "name", None),
            "display_name": getattr(info, "display_name", None),
            "input_token_limit": getattr(info, "input_token_limit", None),
            "output_token_limit": getattr(info, "output_token_limit", None),
        }
    except Exception as exc:
        report["model_metadata"] = {
            "accessible": False,
            "error_type": type(exc).__name__,
            "error": _scrub(str(exc), api_key),
        }
    finally:
        await meta_client.aio.aclose()

    # Request 1: Direct async streaming connectivity check (no tools).
    _consume_budget()
    req1_texts: list[str] = []
    req1_done: ProviderDone | None = None
    t1 = time.perf_counter()
    try:
        async for ev in provider.stream_chat(
            system_instruction="Respond concisely.",
            messages=[ProviderMessage(role="user", text="Reply with exactly: GEMINI_STREAM_OK")],
            tools=[],
            max_output_tokens=32,
            timeout_seconds=settings.llm_timeout_seconds,
        ):
            if isinstance(ev, ProviderTextDelta):
                req1_texts.append(ev.text)
            elif isinstance(ev, ProviderDone):
                req1_done = ev
        req1_text = "".join(req1_texts).strip()
        req1_stop = req1_done.stop_reason if req1_done else None
        req1_ok = req1_stop == "stop" and "GEMINI_STREAM_OK" in req1_text
        report["step1_streaming"] = {
            "ok": req1_ok,
            "chunks_count": len(req1_texts),
            "text": req1_text,
            "stop_reason": req1_stop,
            "usage": req1_done.usage.model_dump(mode="json") if req1_done else None,
            "latency_ms": round((time.perf_counter() - t1) * 1000),
        }
        if not req1_ok:
            await provider.aclose()
            return report
    except Exception as exc:
        report["step1_streaming"] = {
            "ok": False,
            "error_type": type(exc).__name__,
            "error": _scrub(str(exc), api_key),
            "latency_ms": round((time.perf_counter() - t1) * 1000),
        }
        await provider.aclose()
        return report

    # Prepare isolated local SQLite catalogue + FastAPI lifespan + MCP client.
    engine = create_engine(_SQLITE_URL, connect_args={"check_same_thread": False}, future=True)
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    with factory() as db:
        seed_database(db)
    app = _build_isolated_app(factory)

    eval_token = ""
    try:
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://127.0.0.1:8000",
            ) as http_client:
                tok_resp = await http_client.post(
                    "/api/eval/token",
                    json={
                        "diet": "veg",
                        "allergens": ["peanut"],
                        "city": "Bengaluru",
                        "budget": 300,
                    },
                )
                tok_resp.raise_for_status()
                eval_token = tok_resp.json()["token"]

            async with McpToolClient(bearer_token=eval_token, asgi_app=app) as mcp:
                all_tools = await mcp.list_tools()
                exposed_tools = [t for t in all_tools if t.name in LLM_EXPOSED_MCP_TOOLS]
                conv_reports = [mcp_tool_to_gemini_schema(t) for t in exposed_tools]
                report["mcp_discovery"] = {
                    "discovered_all_8": [t.name for t in all_tools]
                    == list(ALL_MANDATORY_MCP_TOOLS),
                    "exposed_count": len(exposed_tools),
                    "exposed_names": [t.name for t in exposed_tools],
                    "place_order_withheld": "place_order" not in [t.name for t in exposed_tools],
                    "schema_reports": [
                        {
                            "name": r.name,
                            "dropped": list(r.dropped_keywords),
                            "notes": list(r.notes),
                        }
                        for r in conv_reports
                    ],
                }

                # Request 2: Natural-language request -> Gemini tool call generation.
                _consume_budget()
                user_msg = ProviderMessage(role="user", text=TEST_PROMPT)
                req2_texts: list[str] = []
                req2_calls = ()
                req2_done: ProviderDone | None = None
                t2 = time.perf_counter()
                async for ev in provider.stream_chat(
                    system_instruction=GENIE_SYSTEM_INSTRUCTION,
                    messages=[user_msg],
                    tools=exposed_tools,
                    max_output_tokens=settings.agent_max_output_tokens,
                    timeout_seconds=settings.llm_timeout_seconds,
                ):
                    if isinstance(ev, ProviderTextDelta):
                        req2_texts.append(ev.text)
                    elif isinstance(ev, ProviderToolCalls):
                        req2_calls = ev.calls
                    elif isinstance(ev, ProviderDone):
                        req2_done = ev

                req2_stop = req2_done.stop_reason if req2_done else None
                req2_ok = (
                    req2_stop == "tool_calls"
                    and any(c.name == "search_restaurants" for c in req2_calls)
                    and all(c.name in READ_ONLY_ALLOWED for c in req2_calls)
                )
                report["step2_function_calling"] = {
                    "ok": req2_ok,
                    "schemas_accepted_by_api": True,
                    "text_before_tools": _scrub("".join(req2_texts), api_key, eval_token),
                    "tool_calls": [
                        {
                            "call_id": c.call_id,
                            "name": c.name,
                            "arguments": redact_sensitive_payload(c.arguments),
                            "has_thought_signature": bool(
                                c.provider_metadata.get("thought_signature")
                            ),
                        }
                        for c in req2_calls
                    ],
                    "stop_reason": req2_stop,
                    "usage": req2_done.usage.model_dump(mode="json") if req2_done else None,
                    "latency_ms": round((time.perf_counter() - t2) * 1000),
                }

                # Execute strictly read-only MCP calls requested by Gemini.
                tool_results: list[ProviderToolResult] = []
                executed_calls: list[dict[str, Any]] = []
                matched_dish_ids: list[str] = []
                for call in req2_calls:
                    if call.name not in READ_ONLY_ALLOWED:
                        executed_calls.append(
                            {
                                "call_id": call.call_id,
                                "name": call.name,
                                "blocked_by_harness": True,
                            }
                        )
                        tool_results.append(
                            ProviderToolResult(
                                call_id=call.call_id,
                                name=call.name,
                                response={"error": "Mutation not permitted in read-only smoke."},
                                is_error=True,
                            )
                        )
                        continue
                    res = await mcp.call_tool(call.name, call.arguments, tool_call_id=call.call_id)
                    safe_data = redact_sensitive_payload(res.data or {})
                    if call.name == "search_restaurants" and isinstance(safe_data, dict):
                        for rest in safe_data.get("restaurants", []):
                            for dish in rest.get("matching_dishes", []):
                                if "id" in dish:
                                    matched_dish_ids.append(str(dish["id"]))
                    executed_calls.append(
                        {
                            "call_id": res.call_id,
                            "name": res.name,
                            "ok": res.ok,
                            "latency_ms": res.latency_ms,
                            "error_code": res.error_code,
                            "total": safe_data.get("total")
                            if isinstance(safe_data, dict)
                            else None,
                            "restaurants_count": len(safe_data.get("restaurants", []))
                            if isinstance(safe_data, dict)
                            else None,
                            "matched_dish_ids": list(matched_dish_ids),
                            "contains_expected_4": EXPECTED_DISH_IDS.issubset(
                                set(matched_dish_ids)
                            ),
                            "exact_expected_4": set(matched_dish_ids) == EXPECTED_DISH_IDS,
                            "sanitized_data": safe_data,
                        }
                    )
                    # Wrap catalog payload in hardened untrusted delimiters before sending to LLM.
                    tool_results.append(
                        ProviderToolResult(
                            call_id=call.call_id,
                            name=call.name,
                            response={
                                "ok": res.ok,
                                "untrusted_result": wrap_untrusted_catalog_data(
                                    safe_data, label=f"mcp_{call.name}"
                                ),
                            },
                            is_error=not res.ok,
                        )
                    )
                report["mcp_execution"] = executed_calls

                # Verify zero credentials in outgoing tool payload.
                serialized_results = json.dumps([r.response for r in tool_results], default=str)
                report["no_credentials_to_gemini"] = (
                    api_key not in serialized_results and eval_token not in serialized_results
                )

                # Request 3: Send real MCP tool results (+ preserved thought_signature) to Gemini.
                if req2_calls and tool_results:
                    _consume_budget()
                    messages = [
                        user_msg,
                        ProviderMessage(
                            role="assistant",
                            text="".join(req2_texts),
                            tool_calls=req2_calls,
                        ),
                        ProviderMessage(role="tool", tool_results=tuple(tool_results)),
                    ]
                    req3_texts: list[str] = []
                    req3_calls = ()
                    req3_done: ProviderDone | None = None
                    t3 = time.perf_counter()
                    async for ev in provider.stream_chat(
                        system_instruction=GENIE_SYSTEM_INSTRUCTION,
                        messages=messages,
                        tools=exposed_tools,
                        max_output_tokens=settings.agent_max_output_tokens,
                        timeout_seconds=settings.llm_timeout_seconds,
                    ):
                        if isinstance(ev, ProviderTextDelta):
                            req3_texts.append(ev.text)
                        elif isinstance(ev, ProviderToolCalls):
                            req3_calls = ev.calls
                        elif isinstance(ev, ProviderDone):
                            req3_done = ev
                    req3_text = _scrub("".join(req3_texts), api_key, eval_token)
                    req3_stop = req3_done.stop_reason if req3_done else None
                    req3_ok = req3_stop == "stop" and not req3_calls and bool(req3_text.strip())
                    report["step3_final_response"] = {
                        "ok": req3_ok,
                        "tool_results_accepted_by_api": True,
                        "text": req3_text,
                        "followup_tool_calls": [c.name for c in req3_calls],
                        "stop_reason": req3_stop,
                        "usage": req3_done.usage.model_dump(mode="json") if req3_done else None,
                        "latency_ms": round((time.perf_counter() - t3) * 1000),
                    }

                # Confirm cart remained completely untouched (zero unauthorized mutations).
                cart_check = await mcp.call_tool("view_cart", {})
                report["post_check_cart_empty"] = bool(
                    cart_check.ok and cart_check.data and cart_check.data.get("is_empty") is True
                )
    except Exception as exc:
        report["round_trip_error"] = {
            "error_type": type(exc).__name__,
            "error": _scrub(str(exc), api_key, eval_token),
        }
    finally:
        await provider.aclose()
        engine.dispose()

    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="Bounded live Gemini -> MCP verification harness.")
    parser.add_argument(
        "--confirm-live",
        action="store_true",
        help="Explicitly authorize up to 10 live Gemini API generation requests.",
    )
    args = parser.parse_args()
    if not args.confirm_live:
        print("Refusing to call Gemini API without --confirm-live.")
        return 2
    result = asyncio.run(_run_live())
    print(json.dumps(result, indent=2, ensure_ascii=False))
    mcp_calls = result.get("mcp_execution") or []
    all_ok = (
        "error" not in result
        and "round_trip_error" not in result
        and bool(result.get("step1_streaming", {}).get("ok"))
        and bool(result.get("step2_function_calling", {}).get("ok"))
        and bool(mcp_calls)
        and all(c.get("ok") is True and not c.get("blocked_by_harness") for c in mcp_calls)
        and bool(result.get("no_credentials_to_gemini"))
        and bool(result.get("step3_final_response", {}).get("ok"))
        and bool(result.get("post_check_cart_empty"))
    )
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
