"""Phase 9B regression tests: typo ambiguity, Tamil/multilingual spice, dedup & search latency."""

from __future__ import annotations

from uuid import UUID

import httpx
import pytest
from cryptography.fernet import Fernet
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.agent.constraints import (
    enforce_effective_constraints,
    extract_constraints,
    is_search_only_intent,
    merge_constraints,
)
from app.agent.contracts import ToolCallRequest
from app.agent.events import (
    ClarificationRequiredEvent,
    DoneEvent,
    ToolCallResultEvent,
)
from app.agent.orchestrator import GenieOrchestrator
from app.agent.providers.base import ProviderToolCalls
from app.agent.providers.mock import MockLLMProvider, MockTurnScript
from app.db import session as db_session
from app.db.base import Base
from app.main import create_app
from app.services.agent_store import DatabaseQuotaLimiter, SqlAlchemyConversationStore
from app.services.approval_vault import FernetApprovalVault
from app.services.auth import rate_limiter
from app.services.seed import seed_database


def _setup_env(tmp_path, monkeypatch):
    db_file = tmp_path / "phase9b.db"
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
    return engine, app, store, vault, quota


async def _eval_user(app, *, diet="veg", allergens=None, city="Bengaluru", budget=None):
    payload: dict[str, object] = {
        "diet": diet,
        "allergens": allergens or [],
        "city": city,
    }
    if budget is not None:
        payload["budget"] = budget
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8000"
    ) as client:
        r = await client.post("/api/eval/token", json=payload)
        assert r.status_code == 200
        tok = r.json()["token"]
        prof = await client.get("/api/profile", headers={"Authorization": f"Bearer {tok}"})
        assert prof.status_code == 200
        return UUID(prof.json()["user_id"]), tok


async def _collect(gen):
    return [ev async for ev in gen]


@pytest.mark.parametrize(
    ("text", "exp_min", "exp_max", "exp_rel"),
    [
        ("காரம் அதிகமாக உணவு சஜஸ்ட் பண்ணு", 4, None, False),
        ("அதிக காரம் வேண்டும்", 4, None, False),
        ("காரம் வேண்டாம்", None, 1, False),
        ("காரம் கம்மியா", None, None, True),
        ("மிதமான காரம்", 2, 3, False),
        ("romba kaaram venam", None, 1, False),
        ("romba kaaram vendam", None, 1, False),
        ("romba kaaram", 4, None, False),
        ("kaaram adhigam", 4, None, False),
        ("kaaram kammi", None, None, True),
        ("zyada teekha", 4, None, False),
        ("teekha nahi", None, 1, False),
        ("kam teekha", None, None, True),
    ],
)
def test_multilingual_tamil_tanglish_hinglish_spice(text, exp_min, exp_max, exp_rel) -> None:
    d = extract_constraints(text)
    assert d.min_spice_level == exp_min
    assert d.max_spice_level == exp_max
    assert d.less_spicy_relative is exp_rel


def test_tamil_high_spice_overrides_prior_less_spicy_preserving_safety() -> None:
    # Prior state after a less-spicy alternative turn.
    prior = {
        "city": "Bengaluru",
        "diet": "veg",
        "exclude_allergens": ["peanut"],
        "budget": "350.00",
        "max_spice_level": 3,
    }
    msg = "காரம் அதிகமாக உணவு சஜஸ்ட் பண்ணு"
    assert is_search_only_intent(msg) is True
    merged = merge_constraints(prior, extract_constraints(msg))
    assert merged["min_spice_level"] == 4
    assert "max_spice_level" not in merged
    assert merged["diet"] == "veg"
    assert merged["exclude_allergens"] == ["peanut"]
    assert merged["budget"] == "350.00"

    # Even if the model passes stale max_spice_level=3, enforcement locks >=4.
    enforced = enforce_effective_constraints(
        {"max_spice_level": 3, "query": "paneer"},
        merged,
        is_search=True,
    )
    assert enforced["min_spice_level"] == 4
    assert "max_spice_level" not in enforced
    assert enforced["exclude_allergens"] == ["peanut"]


@pytest.mark.anyio
async def test_at_the_first_one_clarifies_without_mutation_or_llm(tmp_path, monkeypatch) -> None:
    engine, app, store, vault, quota = _setup_env(tmp_path, monkeypatch)
    try:
        async with app.router.lifespan_context(app):
            user_id, token = await _eval_user(app, diet="veg", city="Bengaluru", budget=500)
            provider_no_call = MockLLMProvider(scripts=[])
            orch = GenieOrchestrator(
                store=store,
                vault=vault,
                provider=provider_no_call,
                quota=quota,
                asgi_app=app,
            )
            # 1) Without prior options -> friendly clarification, 0 LLM calls.
            evs_empty = await _collect(
                orch.run_turn(user_id=user_id, bearer_token=token, user_message="at the first one")
            )
            assert any(isinstance(e, ClarificationRequiredEvent) for e in evs_empty)
            done_empty = [e for e in evs_empty if isinstance(e, DoneEvent)][-1]
            assert done_empty.state == "AWAITING_CLARIFICATION"
            assert done_empty.tool_calls_count == 0
            assert len(provider_no_call.recorded_calls) == 0

            # 2) Seed prior search options, then send "at the first one" -> asks add vs details.
            search_provider = MockLLMProvider(
                scripts=[
                    MockTurnScript(
                        events=(
                            ProviderToolCalls(
                                calls=(
                                    ToolCallRequest(
                                        call_id="c1",
                                        name="search_restaurants",
                                        arguments={
                                            "city": "Bengaluru",
                                            "diet": "veg",
                                            "open_only": True,
                                        },
                                    ),
                                )
                            ),
                        )
                    ),
                    MockTurnScript(events=()),
                ]
            )
            orch_search = GenieOrchestrator(
                store=store,
                vault=vault,
                provider=search_provider,
                quota=quota,
                asgi_app=app,
            )
            evs_search = await _collect(
                orch_search.run_turn(
                    user_id=user_id,
                    bearer_token=token,
                    user_message="Find veg dishes under 300 in Bengaluru",
                )
            )
            done_search = [e for e in evs_search if isinstance(e, DoneEvent)][-1]
            assert done_search.state == "AWAITING_SELECTION"
            conv_id = done_search.conversation_id

            evs_typo = await _collect(
                orch.run_turn(
                    user_id=user_id,
                    bearer_token=token,
                    conversation_id=conv_id,
                    user_message="at the first one",
                )
            )
            clar_evs = [e for e in evs_typo if isinstance(e, ClarificationRequiredEvent)]
            assert len(clar_evs) == 1
            assert "add it to your cart" in clar_evs[0].clarification.question.lower()
            assert len(provider_no_call.recorded_calls) == 0
            done_typo = [e for e in evs_typo if isinstance(e, DoneEvent)][-1]
            assert done_typo.state == "AWAITING_SELECTION"
            assert done_typo.tool_calls_count == 0
    finally:
        engine.dispose()


@pytest.mark.anyio
async def test_multiple_searches_in_one_turn_keep_only_latest_search_cards(
    tmp_path, monkeypatch
) -> None:
    engine, app, store, vault, quota = _setup_env(tmp_path, monkeypatch)
    try:
        async with app.router.lifespan_context(app):
            user_id, token = await _eval_user(app, diet="veg", city="Bengaluru", budget=500)
            provider = MockLLMProvider(
                scripts=[
                    # Emit two search calls in the same step (broad + narrowed).
                    MockTurnScript(
                        events=(
                            ProviderToolCalls(
                                calls=(
                                    ToolCallRequest(
                                        call_id="s1",
                                        name="search_restaurants",
                                        arguments={
                                            "city": "Bengaluru",
                                            "diet": "veg",
                                            "open_only": True,
                                            "limit": 4,
                                        },
                                    ),
                                    ToolCallRequest(
                                        call_id="s2",
                                        name="search_restaurants",
                                        arguments={
                                            "city": "Bengaluru",
                                            "diet": "veg",
                                            "open_only": True,
                                            "min_spice_level": 4,
                                            "limit": 1,
                                        },
                                    ),
                                )
                            ),
                        )
                    ),
                    MockTurnScript(events=()),
                ]
            )
            orch = GenieOrchestrator(
                store=store,
                vault=vault,
                provider=provider,
                quota=quota,
                asgi_app=app,
            )
            evs = await _collect(
                orch.run_turn(
                    user_id=user_id,
                    bearer_token=token,
                    user_message="Find spicy veg food under 300 in Bengaluru",
                )
            )
            assert sum(isinstance(e, ToolCallResultEvent) for e in evs) == 2
            conv_id = [e for e in evs if isinstance(e, DoneEvent)][-1].conversation_id
            page = store.list_messages_page(user_id=user_id, conversation_id=conv_id, limit=20)
            assistant_msgs = [m for m in page["messages"] if m["role"] == "assistant"]
            assert assistant_msgs
            recs = (assistant_msgs[-1]["structured_payload"] or {}).get("recommendations") or []
            search_entries = [r for r in recs if r.get("kind") == "search_results"]
            assert len(search_entries) == 1
            assert len(search_entries[0]["restaurants"]) == 1
    finally:
        engine.dispose()
