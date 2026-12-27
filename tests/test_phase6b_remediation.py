"""Phase 6B regression tests for quantity, cuisine, vague clarification & selection prompts."""

from __future__ import annotations

from decimal import Decimal
from uuid import UUID

import httpx
from cryptography.fernet import Fernet
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.agent.constraints import (
    enforce_effective_constraints,
    extract_constraints,
    is_vague_discovery_intent,
)
from app.agent.contracts import ToolCallRequest
from app.agent.events import (
    ClarificationRequiredEvent,
    DoneEvent,
    TextDeltaEvent,
    ToolCallStartEvent,
)
from app.agent.orchestrator import GenieOrchestrator
from app.agent.providers.base import ProviderTextDelta, ProviderToolCalls
from app.agent.providers.mock import MockLLMProvider, MockTurnScript
from app.db import session as db_session
from app.db.base import Base
from app.main import create_app
from app.services.agent_store import DatabaseQuotaLimiter, SqlAlchemyConversationStore
from app.services.approval_vault import FernetApprovalVault
from app.services.auth import rate_limiter
from app.services.seed import seed_database


def _setup_env(tmp_path, monkeypatch):
    db_file = tmp_path / "phase6b.db"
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


def test_extract_constraints_quantity_cuisine_and_negation() -> None:
    assert extract_constraints("chicken biryani for two").quantity == 2
    assert extract_constraints("order 10 paneer biryanis for the office").quantity == 10
    assert extract_constraints("three plates of idli").quantity == 3
    assert extract_constraints("for 30 minutes").quantity is None
    assert extract_constraints("set budget to ₹200").quantity is None

    assert extract_constraints("a dessert under 150").cuisine == "Desserts"
    assert extract_constraints("chinese food, I am allergic to soy").cuisine == "Chinese"
    assert extract_constraints("no desserts please").cuisine is None
    assert extract_constraints("Chinese or South Indian").cuisine is None


def test_enforce_effective_constraints_locks_turn_quantity_and_cuisine() -> None:
    active = {"city": "Bengaluru", "diet": "veg", "exclude_allergens": ["tree_nut"]}
    search_args = enforce_effective_constraints(
        {"quantity": 1, "cuisine": "North Indian"},
        active,
        is_search=True,
        turn_quantity=10,
        turn_cuisine="Desserts",
    )
    assert search_args["quantity"] == 10
    assert search_args["cuisine"] == "Desserts"
    assert search_args["open_only"] is True

    # Never leak search-only turn overrides onto get_menu or add_to_cart.
    menu_args = enforce_effective_constraints(
        {"restaurant_id": "R001"},
        active,
        is_menu=True,
        turn_quantity=10,
        turn_cuisine="Desserts",
    )
    assert "quantity" not in menu_args
    assert "cuisine" not in menu_args


def test_vague_discovery_intent_boundaries() -> None:
    assert is_vague_discovery_intent(
        "something nice",
        delta=extract_constraints("something nice"),
        has_prior_options=False,
    )
    assert is_vague_discovery_intent(
        "Surprise me!",
        delta=extract_constraints("Surprise me!"),
        has_prior_options=False,
    )
    assert not is_vague_discovery_intent(
        "something nice under 300",
        delta=extract_constraints("something nice under 300"),
        has_prior_options=False,
    )
    assert not is_vague_discovery_intent(
        "something nice",
        delta=extract_constraints("something nice"),
        has_prior_options=True,
    )
    assert not is_vague_discovery_intent(
        "a dessert under 150",
        delta=extract_constraints("a dessert under 150"),
        has_prior_options=False,
    )


def test_orchestrator_vague_request_asks_clarification_without_search(
    tmp_path, monkeypatch
) -> None:
    engine, app, store, vault, quota = _setup_env(tmp_path, monkeypatch)
    try:

        async def run() -> None:
            async with app.router.lifespan_context(app):
                uid, tok = await _eval_user(app, diet="veg", city="Delhi")
                provider = MockLLMProvider(scripts=[])
                orch = GenieOrchestrator(
                    provider=provider,
                    store=store,
                    vault=vault,
                    quota=quota,
                    asgi_app=app,
                )
                events = await _collect(
                    orch.run_turn(user_id=uid, bearer_token=tok, user_message="something nice")
                )
                assert any(isinstance(ev, ClarificationRequiredEvent) for ev in events)
                assert not any(isinstance(ev, ToolCallStartEvent) for ev in events)
                done = [ev for ev in events if isinstance(ev, DoneEvent)][-1]
                assert done.state == "AWAITING_CLARIFICATION"
                text = "".join(ev.text for ev in events if isinstance(ev, TextDeltaEvent))
                assert "?" in text

        import asyncio

        asyncio.run(run())
    finally:
        engine.dispose()


def test_orchestrator_locks_cuisine_and_reports_empty_constraints(tmp_path, monkeypatch) -> None:
    engine, app, store, vault, quota = _setup_env(tmp_path, monkeypatch)
    try:

        async def run() -> None:
            async with app.router.lifespan_context(app):
                uid, tok = await _eval_user(
                    app, diet="veg", allergens=["tree_nut"], city="Bengaluru"
                )
                # Model tries to omit cuisine on a dessert request; orchestrator must lock Desserts.
                provider = MockLLMProvider(
                    scripts=[
                        MockTurnScript(
                            events=(
                                ProviderToolCalls(
                                    calls=(
                                        ToolCallRequest(
                                            call_id="c1",
                                            name="search_restaurants",
                                            arguments={"budget": "149.99", "open_only": True},
                                        ),
                                    )
                                ),
                            )
                        ),
                        MockTurnScript(events=()),
                    ]
                )
                orch = GenieOrchestrator(
                    provider=provider,
                    store=store,
                    vault=vault,
                    quota=quota,
                    asgi_app=app,
                )
                events = await _collect(
                    orch.run_turn(user_id=uid, bearer_token=tok, user_message="a dessert under 150")
                )
                starts = [ev for ev in events if isinstance(ev, ToolCallStartEvent)]
                assert len(starts) == 1
                assert starts[0].sanitized_args["cuisine"] == "Desserts"
                assert Decimal(str(starts[0].sanitized_args["budget"])) == Decimal("149.99")
                text = "".join(ev.text for ev in events if isinstance(ev, TextDeltaEvent))
                assert "?" in text

                # Infeasible dessert cap surfaces active cuisine + budget filters honestly.
                provider_empty = MockLLMProvider(
                    scripts=[
                        MockTurnScript(
                            events=(
                                ProviderToolCalls(
                                    calls=(
                                        ToolCallRequest(
                                            call_id="c2",
                                            name="search_restaurants",
                                            arguments={"budget": "9.99", "open_only": True},
                                        ),
                                    )
                                ),
                            )
                        ),
                        MockTurnScript(events=()),
                    ]
                )
                orch_empty = GenieOrchestrator(
                    provider=provider_empty,
                    store=store,
                    vault=vault,
                    quota=quota,
                    asgi_app=app,
                )
                events_empty = await _collect(
                    orch_empty.run_turn(
                        user_id=uid, bearer_token=tok, user_message="a dessert under 10"
                    )
                )
                starts_e = [ev for ev in events_empty if isinstance(ev, ToolCallStartEvent)]
                assert starts_e[0].sanitized_args["cuisine"] == "Desserts"
                text_e = "".join(ev.text for ev in events_empty if isinstance(ev, TextDeltaEvent))
                assert "Desserts" in text_e
                assert "9.99" in text_e
                assert "?" in text_e

        import asyncio

        asyncio.run(run())
    finally:
        engine.dispose()


def test_orchestrator_enforces_search_quantity_and_appends_selection_prompt(
    tmp_path, monkeypatch
) -> None:
    engine, app, store, vault, quota = _setup_env(tmp_path, monkeypatch)
    try:

        async def run() -> None:
            async with app.router.lifespan_context(app):
                # Case 1: "chicken biryani for two" enforces quantity=2 and appends '?'.
                uid1, tok1 = await _eval_user(app, diet="nonveg", city="Mumbai")
                provider1 = MockLLMProvider(
                    scripts=[
                        MockTurnScript(
                            events=(
                                ProviderToolCalls(
                                    calls=(
                                        ToolCallRequest(
                                            call_id="q2",
                                            name="search_restaurants",
                                            arguments={"query": "chicken biryani", "quantity": 1},
                                        ),
                                    )
                                ),
                            )
                        ),
                        MockTurnScript(
                            events=(ProviderTextDelta(text="Here are matching options."),)
                        ),
                    ]
                )
                orch1 = GenieOrchestrator(
                    provider=provider1,
                    store=store,
                    vault=vault,
                    quota=quota,
                    asgi_app=app,
                )
                events1 = await _collect(
                    orch1.run_turn(
                        user_id=uid1, bearer_token=tok1, user_message="chicken biryani for two"
                    )
                )
                starts1 = [ev for ev in events1 if isinstance(ev, ToolCallStartEvent)]
                assert starts1[0].sanitized_args["quantity"] == 2
                text1 = "".join(ev.text for ev in events1 if isinstance(ev, TextDeltaEvent))
                assert "?" in text1
                assert [ev for ev in events1 if isinstance(ev, DoneEvent)][
                    -1
                ].state == "AWAITING_SELECTION"

                # Case 2: "order 10 paneer biryanis" w/ ₹400 cap enforces quantity=10.
                uid2, tok2 = await _eval_user(app, diet="veg", city="Pune", budget=400)
                provider2 = MockLLMProvider(
                    scripts=[
                        MockTurnScript(
                            events=(
                                ProviderToolCalls(
                                    calls=(
                                        ToolCallRequest(
                                            call_id="q10",
                                            name="search_restaurants",
                                            arguments={"query": "paneer biryani", "quantity": 1},
                                        ),
                                    )
                                ),
                            )
                        ),
                        MockTurnScript(events=()),
                    ]
                )
                orch2 = GenieOrchestrator(
                    provider=provider2,
                    store=store,
                    vault=vault,
                    quota=quota,
                    asgi_app=app,
                )
                events2 = await _collect(
                    orch2.run_turn(
                        user_id=uid2,
                        bearer_token=tok2,
                        user_message="order 10 paneer biryanis for the office",
                        profile_budget=Decimal("400.00"),
                    )
                )
                starts2 = [ev for ev in events2 if isinstance(ev, ToolCallStartEvent)]
                assert starts2[0].sanitized_args["quantity"] == 10
                text2 = "".join(ev.text for ev in events2 if isinstance(ev, TextDeltaEvent))
                assert "10 portions" in text2
                assert "400" in text2
                assert "?" in text2

        import asyncio

        asyncio.run(run())
    finally:
        engine.dispose()
