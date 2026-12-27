"""Regression tests for multi-turn temporary budget relaxation and safety preservation."""

from __future__ import annotations

from decimal import Decimal
from uuid import UUID

import httpx
import pytest
from cryptography.fernet import Fernet
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.agent.constraints import (
    classify_turn_permissions,
    enforce_effective_constraints,
    extract_constraints,
    has_explicit_budget_reset,
    is_ambiguous_budget_relaxation,
    merge_constraints,
)
from app.agent.contracts import ToolCallRequest
from app.agent.events import (
    ClarificationRequiredEvent,
    DoneEvent,
    ErrorEvent,
    TextDeltaEvent,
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
    db_file = tmp_path / "budget_relax.db"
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
    "phrase",
    [
        "no budget limit",
        "no budget limit give all spicy foods",
        "remove budget",
        "remove budget limit",
        "any price",
        "any price spicy food",
        "forget the price limit",
        "clear budget filter",
        "drop the price cap",
        "reset budget",
        "without a budget limit",
        "ignore budget",
    ],
)
def test_explicit_budget_reset_expressions_and_no_cart_mutation(phrase: str) -> None:
    assert has_explicit_budget_reset(phrase) is True
    delta = extract_constraints(phrase)
    assert delta.explicit_reset_budget is True
    perms = classify_turn_permissions(phrase)
    # Never treat "remove budget" as a cart mutation!
    assert perms.allow_cart_mutation is False
    assert perms.allow_preview is False
    assert perms.is_search_only is True


@pytest.mark.parametrize(
    "phrase",
    [
        "don't remove my budget limit",
        "do not forget the price limit",
        "keep the budget limit",
        "spicy foods under 100",
        "give me spicy foods under 50",
        "no budget limit under 100",
    ],
)
def test_negated_or_bounded_phrases_do_not_reset_budget(phrase: str) -> None:
    delta = extract_constraints(phrase)
    assert delta.explicit_reset_budget is False


def test_merge_restores_profile_budget_and_preserves_safety_constraints() -> None:
    prior = {
        "city": "Bengaluru",
        "diet": "veg",
        "exclude_allergens": ["peanut"],
        "min_spice_level": 4,
        "budget": "99.99",
        "requested_budget": "100.00",
        "budget_strict_under": True,
    }
    # Without saved profile budget -> temporary cap removed cleanly.
    merged_none = merge_constraints(
        prior, extract_constraints("no budget limit give all spicy foods"), profile_budget=None
    )
    assert "budget" not in merged_none
    assert "requested_budget" not in merged_none
    assert "budget_strict_under" not in merged_none
    assert merged_none["city"] == "Bengaluru"
    assert merged_none["diet"] == "veg"
    assert merged_none["exclude_allergens"] == ["peanut"]
    assert merged_none["min_spice_level"] == 4

    # With saved profile budget -> restored to profile budget (never bypassed!).
    merged_prof = merge_constraints(
        prior,
        extract_constraints("forget the price limit"),
        profile_budget=Decimal("500.00"),
    )
    assert merged_prof["budget"] == "500.00"
    assert merged_prof["budget_strict_under"] is False
    assert merged_prof["exclude_allergens"] == ["peanut"]

    # Non-numeric model placeholders (e.g., "unlimited") must never fail Pydantic validation.
    enforced = enforce_effective_constraints(
        {"budget": "unlimited", "query": "dosa"}, merged_none, is_search=True
    )
    assert "budget" not in enforced
    assert enforced["min_spice_level"] == 4
    assert enforced["exclude_allergens"] == ["peanut"]

    # Ambiguous relaxation detection.
    assert is_ambiguous_budget_relaxation("okay then give all spicy foods", has_active_budget=True)
    assert not is_ambiguous_budget_relaxation(
        "no budget limit give all spicy foods", has_active_budget=True
    )


@pytest.mark.anyio
async def test_four_turn_budget_relaxation_sequence_end_to_end(tmp_path, monkeypatch) -> None:
    engine, app, store, vault, quota = _setup_env(tmp_path, monkeypatch)
    try:
        async with app.router.lifespan_context(app):
            uid, tok = await _eval_user(
                app, diet="veg", allergens=["peanut"], city="Bengaluru", budget=500
            )
            profile_budget = Decimal("500.00")

            def _search_script(call_id: str, budget_arg=None):
                args: dict[str, object] = {
                    "city": "Bengaluru",
                    "diet": "veg",
                    "min_spice_level": 4,
                    "open_only": True,
                }
                if budget_arg is not None:
                    args["budget"] = budget_arg
                return MockTurnScript(
                    events=(
                        ProviderToolCalls(
                            calls=(
                                ToolCallRequest(
                                    call_id=call_id,
                                    name="search_restaurants",
                                    arguments=args,
                                ),
                            )
                        ),
                    )
                )

            provider = MockLLMProvider(
                scripts=[
                    _search_script("t1"),
                    MockTurnScript(events=()),
                    _search_script("t2"),
                    MockTurnScript(events=()),
                    # Turn 3 clarifies deterministically (0 LLM calls consumed!).
                    # Turn 4 passes non-numeric "unlimited" to verify safe stripping + restore.
                    _search_script("t4", budget_arg="unlimited"),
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

            # Turn 1: under 50 -> empty
            e1 = await _collect(
                orch.run_turn(
                    user_id=uid,
                    bearer_token=tok,
                    profile_budget=profile_budget,
                    user_message="give me spicy foods under 50",
                )
            )
            assert not any(isinstance(e, ErrorEvent) for e in e1)
            r1 = [e for e in e1 if isinstance(e, ToolCallResultEvent)][-1]
            assert r1.structured_data["total"] == 0
            assert r1.structured_data["effective_budget"] == "49.99"
            conv_id = [e for e in e1 if isinstance(e, DoneEvent)][-1].conversation_id

            # Turn 2: under 100 -> empty
            e2 = await _collect(
                orch.run_turn(
                    user_id=uid,
                    bearer_token=tok,
                    conversation_id=conv_id,
                    profile_budget=profile_budget,
                    user_message="okay then spicy foods under 100",
                )
            )
            assert not any(isinstance(e, ErrorEvent) for e in e2)
            r2 = [e for e in e2 if isinstance(e, ToolCallResultEvent)][-1]
            assert r2.structured_data["total"] == 0
            assert r2.structured_data["effective_budget"] == "99.99"

            # Turn 3: ambiguous "okay then give all spicy foods" -> clarifies, keeps ₹99.99!
            e3 = await _collect(
                orch.run_turn(
                    user_id=uid,
                    bearer_token=tok,
                    conversation_id=conv_id,
                    profile_budget=profile_budget,
                    user_message="okay then give all spicy foods",
                )
            )
            assert any(isinstance(e, ClarificationRequiredEvent) for e in e3)
            t3_text = "".join(e.text for e in e3 if isinstance(e, TextDeltaEvent))
            assert "99.99" in t3_text
            assert "500.00" in t3_text

            # Turn 4: explicit "no budget limit give all spicy foods" -> restores ₹500.00 profile
            # budget, preserves veg/peanut/Bengaluru/spice>=4, zero errors, returns real matches!
            e4 = await _collect(
                orch.run_turn(
                    user_id=uid,
                    bearer_token=tok,
                    conversation_id=conv_id,
                    profile_budget=profile_budget,
                    user_message="no budget limit give all spicy foods",
                )
            )
            assert not any(isinstance(e, ErrorEvent) for e in e4)
            r4 = [e for e in e4 if isinstance(e, ToolCallResultEvent)][-1]
            assert r4.structured_data["effective_budget"] == "500.00"
            assert r4.structured_data["total"] == 12
            t4_text = "".join(e.text for e in e4 if isinstance(e, TextDeltaEvent))
            assert "500.00" in t4_text
            assert "99.99" in t4_text
    finally:
        engine.dispose()
