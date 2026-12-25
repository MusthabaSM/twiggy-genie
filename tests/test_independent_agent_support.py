"""Shared offline harness. Only model responses are scripted. All MCP traffic uses ASGI."""

import asyncio
from contextlib import asynccontextmanager
from functools import wraps
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from cryptography.fernet import Fernet
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import sessionmaker
from test_agent_orchestrator import _eval_user

from app.agent.contracts import ToolCallRequest
from app.agent.mcp_client import McpToolClient
from app.agent.orchestrator import GenieOrchestrator
from app.agent.providers.base import ProviderTextDelta, ProviderToolCalls
from app.agent.providers.mock import MockLLMProvider, MockTurnScript
from app.agent.state import ApprovalAction
from app.core.config import settings
from app.db import session
from app.main import create_app
from app.models import Cart, CartItem, ChatSession, Order
from app.services.agent_store import SqlAlchemyConversationStore
from app.services.approval_vault import FernetApprovalVault
from app.services.auth import rate_limiter
from app.services.seed import seed_database

ROOT = Path(__file__).resolve().parents[1]
SEARCH = (
    "I'm hungry. Find me something spicy and vegetarian under ₹300 in Bengaluru. "
    "I have a peanut allergy and need delivery within 30 minutes."
)


def migrate(engine, target="head"):
    cfg = Config(str(ROOT / "backend" / "alembic.ini"))
    with engine.begin() as conn:
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, target)
        if target == "head":
            command.check(cfg)


@pytest.fixture(scope="session")
def independent_db(tmp_path_factory):
    path = tmp_path_factory.mktemp("independent") / "agent.db"
    engine = create_engine(
        f"sqlite:///{path.as_posix()}", connect_args={"check_same_thread": False}
    )

    @event.listens_for(engine, "connect")
    def enable_fk(conn, _):
        conn.execute("PRAGMA foreign_keys=ON")

    try:
        migrate(engine)
        factory = sessionmaker(engine, expire_on_commit=False, autoflush=False)
        with factory() as db:
            seed_database(db)
        yield factory
    finally:
        engine.dispose()


@pytest.fixture
def lab(independent_db, monkeypatch):
    return independent_db, monkeypatch


@asynccontextmanager
async def local_app(factory, monkeypatch):
    monkeypatch.setattr(session, "SessionLocal", factory)
    monkeypatch.setattr(settings, "llm_provider", "mock")
    monkeypatch.setattr(settings, "gemini_api_key", "")
    rate_limiter.reset()
    app = create_app()
    try:
        async with app.router.lifespan_context(app):
            yield app
    except ExceptionGroup as group:
        # Unwrap a lone assertion from the SDK's lifespan task group for pytest.
        if len(group.exceptions) == 1:
            raise group.exceptions[0] from None
        raise


def scenario(fn):
    @wraps(fn)
    def run(lab, **kwargs):
        factory, patch = lab

        async def exercise():
            async with local_app(factory, patch) as app:
                await fn(Harness(app, factory, patch), **kwargs)

        asyncio.run(exercise())

    return run


def call(tool, **kwargs):
    return ToolCallRequest(call_id="test_" + uuid4().hex[:12], name=tool, arguments=kwargs)


def add(key="D2114", **kwargs):
    return call("add_to_cart", dish_id=key, **kwargs)


def codes(events):
    return [
        e.error_code if e.type == "tool_call_error" else e.code
        for e in events
        if e.type in {"error", "tool_call_error"}
    ]


def answer(events):
    return "".join(e.text for e in events if e.type == "text_delta")


class Harness:
    def __init__(self, app, factory, patch):
        self.app = app
        self.factory = factory
        self.patch = patch
        self.key = Fernet.generate_key().decode()
        self.cid = None
        self.restart()

    def restart(self, **kwargs):
        self.store = SqlAlchemyConversationStore(self.factory)
        self.model = MockLLMProvider()
        self.agent = GenieOrchestrator(
            provider=self.model,
            store=self.store,
            vault=FernetApprovalVault(key=self.key),
            asgi_app=self.app,
            **kwargs,
        )

    async def login(self, **profile):
        self.uid, self.token = await _eval_user(self.app, **{"budget": 600, **profile})
        self.cid = None

    def stream(self, message="", action=None):
        return self.agent.run_turn(
            user_id=self.uid,
            bearer_token=self.token,
            conversation_id=self.cid,
            user_message=message,
            approval_action=action,
        )

    async def turn(self, message="", *steps, action=None):
        for step in steps:
            if isinstance(step, MockTurnScript):
                self.model.enqueue(step)
            elif isinstance(step, str):
                self.model.enqueue(MockTurnScript(events=(ProviderTextDelta(text=step),)))
            else:
                calls = step if isinstance(step, tuple) else (step,)
                self.model.enqueue(MockTurnScript(events=(ProviderToolCalls(calls=calls),)))
        events = [event async for event in self.stream(message, action)]
        self.cid = events[0].conversation_id
        assert events[-1].type == "done"
        return events

    async def mcp(self, name, **kwargs):
        async with McpToolClient(bearer_token=self.token, asgi_app=self.app) as client:
            result = await client.call_tool(name, kwargs)
            assert result.ok, result.error_code
            return result.server_data or result.data

    async def cart(self):
        cart = await self.mcp("view_cart")
        with self.factory() as db:
            parent = db.scalar(select(Cart).where(Cart.user_id == self.uid))
            if parent is None:
                assert cart["cart_id"] is None and cart["is_empty"]
            else:
                assert str(parent.id) == cart["cart_id"] and parent.version == cart["version"]
                assert {x["dish_id"]: x["quantity"] for x in cart["items"]} == dict(
                    db.execute(
                        select(CartItem.dish_id, CartItem.quantity).where(
                            CartItem.cart_id == parent.id
                        )
                    ).all()
                )
        return cart

    def row(self):
        with self.factory() as db:
            return db.get(ChatSession, self.cid)

    def orders(self):
        with self.factory() as db:
            return db.scalars(select(Order).where(Order.user_id == self.uid)).all()

    async def preview(self, **kwargs):
        events = await self.turn("Preview my order please.", call("preview_order", **kwargs))
        assert not codes(events), codes(events)
        ref = next(e.preview_ref for e in events if e.type == "approval_required")
        assert self.row().pending_preview_ref == ref
        return ApprovalAction(type="confirm_order", preview_ref=ref)

    async def live_search(self):
        await self.login(allergens=["peanut"])
        events = await self.turn(
            SEARCH,
            call(
                "search_restaurants",
                budget="600.00",
                min_spice_level=3,
                open_only=False,
                max_eta_minutes=60,
            ),
            "",
        )
        assert self.row().constraints_json["budget"] == "299.99"
        assert "D2114" in answer(events)
        return events
