"""Use independent transactions against SQLite and a disposable PostgreSQL 18 cluster."""

import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, event, inspect, select, text
from sqlalchemy.orm import sessionmaker
from test_independent_agent_support import Harness, local_app, migrate
from test_independent_agent_support import independent_db as independent_db
from test_order_concurrency import commerce_pg as commerce_pg

from app.agent.errors import AgentError
from app.agent.state import TurnSavePayload
from app.models import ChatSession, LlmQuotaBucket, User
from app.services import agent_store
from app.services.agent_store import DatabaseQuotaLimiter, SqlAlchemyConversationStore


def test_upgrade_existing_sqlite_and_postgres(commerce_pg, tmp_path):
    # New DB on the test fixture's private cluster. No configured URL is used.
    assert commerce_pg.url.host == "127.0.0.1" and commerce_pg.url.username == "tester"
    with commerce_pg.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
        assert connection.dialect.server_version_info[0] == 18
        connection.execute(text("CREATE DATABASE agent_upgrade"))
    for engine in [
        create_engine(f"sqlite:///{(tmp_path / 'upgrade.db').as_posix()}"),
        create_engine(commerce_pg.url.set(database="agent_upgrade")),
    ]:
        try:
            migrate(engine, "0002_checkout_context")
            before = set(inspect(engine).get_table_names())
            key = uuid4()
            with engine.begin() as conn:
                conn.execute(User.__table__.insert().values(id=key, is_eval=True))
            migrate(engine)
            assert set(inspect(engine).get_table_names()) - before == {
                "chat_sessions",
                "chat_messages",
                "tool_audit_logs",
                "llm_quota_buckets",
                "chat_request_idempotency",
                "shared_orders",
                "shared_order_members",
                "shared_order_lines",
            }
            with engine.connect() as conn:
                assert conn.scalar(select(User.id)) == key
                assert (
                    conn.scalar(text("select version_num from alembic_version"))
                    == "0005_group_ordering"
                )
        finally:
            engine.dispose()


@pytest.fixture(params=["sqlite", "pg"])
def database(request, independent_db):
    if request.param == "sqlite":
        yield independent_db
        return
    pg = request.getfixturevalue("commerce_pg")
    engine = create_engine(pg.url, connect_args={"options": "-c timezone=UTC"})
    try:
        yield sessionmaker(engine, expire_on_commit=False, autoflush=False)
    finally:
        engine.dispose()


@pytest.mark.parametrize("zone", ["UTC", "Asia/Kolkata"])
def test_postgres_preview_round_trip(commerce_pg, monkeypatch, zone):
    engine = create_engine(commerce_pg.url, connect_args={"options": f"-c timezone={zone}"})
    factory = sessionmaker(engine, expire_on_commit=False, autoflush=False)

    async def run():
        async with local_app(factory, monkeypatch) as app:
            lab = Harness(app, factory, monkeypatch)
            await lab.login()
            await lab.mcp("add_to_cart", dish_id="D2114")
            action = await lab.preview()
            lab.restart()
            events = await lab.turn(action=action)
            errors = [e.code for e in events if e.type == "error"]
            assert len(lab.orders()) == 1 and events[-1].state == "ORDER_PLACED", (zone, errors)

    try:
        asyncio.run(run())
    finally:
        engine.dispose()


def test_postgres_quota_shared_across_timezones(commerce_pg):
    # A new user gets just one request in the same absolute minute, across two instances.
    user = uuid4()

    def freeze_clock(conn, cursor, statement, parameters, context, executemany):
        # Let PostgreSQL return this instant through the real session time zone and driver.
        return statement.replace(
            "clock_timestamp()", "TIMESTAMPTZ '2038-01-01 00:20:00+00'"
        ), parameters

    for zone in ("UTC", "Asia/Kolkata"):
        engine = create_engine(commerce_pg.url, connect_args={"options": f"-c timezone={zone}"})
        event.listen(engine, "before_cursor_execute", freeze_clock, retval=True)
        try:
            limiter = DatabaseQuotaLimiter(
                sessionmaker(engine), global_rpm=12, global_rpd=450, user_rpm=1
            )
            try:
                limiter.acquire_request_slot(user_id=user)
            except AgentError as exc:
                assert zone == "Asia/Kolkata" and exc.code == "PROVIDER_RATE_LIMITED"
                return
        finally:
            engine.dispose()
    pytest.fail("Two time zones admitted two calls in one minute for a one-call user")


def owner(factory):
    with factory.begin() as db:
        user = User(id=uuid4(), is_eval=True)
        db.add(user)
        return user.id


def run_parallel(actions):
    gate = threading.Barrier(len(actions), timeout=10)

    def start(fn):
        gate.wait()
        try:
            return fn()
        except AgentError as exc:
            return exc.code

    with ThreadPoolExecutor(max_workers=len(actions)) as pool:
        return list(pool.map(start, actions))


def test_atomic_lease(database, monkeypatch):
    user = owner(database)
    store = SqlAlchemyConversationStore(database)
    snap = store.load_or_create_session(user_id=user)
    if database.kw["bind"].dialect.name == "sqlite":
        # Force the legitimate overlap that PostgreSQL serializes with FOR UPDATE.
        both_read = threading.Barrier(2, timeout=10)
        load = store._lock_owned

        def concurrent_read(*args):
            row = load(*args)
            both_read.wait()
            return row

        monkeypatch.setattr(store, "_lock_owned", concurrent_read)

    def acquire():
        return store.acquire_turn_lease(
            user_id=user,
            conversation_id=snap.id,
            expected_version=snap.version,
            turn_id=uuid4(),
            lease_seconds=60,
        )

    outcomes = run_parallel([acquire, acquire])
    assert outcomes.count("TURN_CONFLICT") == 1 and outcomes.count(snap.version + 1) == 1, outcomes


def test_stale_rejection_and_lease_takeover(database):
    user = owner(database)
    store = SqlAlchemyConversationStore(database)
    snap = store.load_or_create_session(user_id=user)
    one, two = uuid4(), uuid4()
    args = dict(user_id=user, conversation_id=snap.id)
    version = store.acquire_turn_lease(
        **args, expected_version=snap.version, turn_id=one, lease_seconds=30
    )
    with database.begin() as db:
        db.get(ChatSession, snap.id).turn_lease_expires_at = datetime.now(UTC) - timedelta(
            seconds=10
        )
    with pytest.raises(AgentError) as stale:
        store.acquire_turn_lease(
            **args, expected_version=snap.version, turn_id=two, lease_seconds=30
        )
    assert stale.value.code == "TURN_CONFLICT"
    store.acquire_turn_lease(**args, expected_version=version, turn_id=two, lease_seconds=30)
    store.release_turn_lease_on_error(**args, turn_id=one)
    with pytest.raises(AgentError) as write:
        store.save_and_release_turn(
            TurnSavePayload(
                **args,
                turn_id=one,
                expected_version=version,
                state="IDLE",
                title=None,
                active_order_id=None,
                last_cart_version=None,
                constraints={},
                display_context={},
                pending_clarification=None,
                pending_approval=None,
                new_messages=[],
                audit_entries=[],
            )
        )
    assert write.value.code == "TURN_CONFLICT"
    with database() as db:
        assert db.get(ChatSession, snap.id).active_turn_id == two


def test_expired_lease_cannot_write(database):
    user = owner(database)
    store = SqlAlchemyConversationStore(database)
    snap = store.load_or_create_session(user_id=user)
    turn = uuid4()
    args = dict(user_id=user, conversation_id=snap.id, turn_id=turn)
    version = store.acquire_turn_lease(**args, expected_version=snap.version, lease_seconds=30)
    with database.begin() as db:
        db.get(ChatSession, snap.id).turn_lease_expires_at = datetime.now(UTC) - timedelta(
            seconds=10
        )
    with pytest.raises(AgentError) as failure:
        store.save_and_release_turn(
            TurnSavePayload(
                **args,
                expected_version=version,
                state="IDLE",
                title="late",
                active_order_id=None,
                last_cart_version=None,
                constraints={},
                display_context={},
                pending_clarification=None,
                pending_approval=None,
                new_messages=[],
                audit_entries=[],
            )
        )
    assert failure.value.code == "TURN_CONFLICT"


def test_atomic_global_and_user_quota(database, monkeypatch):
    users = [uuid4(), uuid4()]
    stamp = datetime(2037, 8, 5, 1, 0, tzinfo=UTC)
    monkeypatch.setattr(agent_store, "_db_now", lambda db: stamp)

    def take(uid):
        def consume():
            factory = sessionmaker(database.kw["bind"])
            limiter = DatabaseQuotaLimiter(factory, global_rpm=12, global_rpd=450, user_rpm=6)
            limiter.acquire_request_slot(user_id=uid)
            return "ok"

        return consume

    for uid in users:
        results = run_parallel([take(uid) for _ in range(9)])
        assert results.count("ok") == 6 and results.count("PROVIDER_RATE_LIMITED") == 3
    assert run_parallel([take(uuid4())]) == ["PROVIDER_RATE_LIMITED"]
    with database() as db:
        for key in ("global:rpm:20370805T0100", "global:rpd:20370804"):
            assert db.get(LlmQuotaBucket, key).request_count == 12


def test_day_boundary_and_failed_reservation(database, monkeypatch):
    # Canonical RPD policy (ADR-018): midnight America/Los_Angeles (2037-08-07 07:00Z = 00:00 PDT).
    stamp = datetime(2037, 8, 7, 6, 58, tzinfo=UTC)
    monkeypatch.setattr(agent_store, "_db_now", lambda db: stamp)
    limiter = DatabaseQuotaLimiter(database, global_rpm=12, global_rpd=1, user_rpm=6)
    uid = uuid4()
    limiter.acquire_request_slot(user_id=uid)
    stamp += timedelta(minutes=1)
    with pytest.raises(AgentError) as rejected:
        limiter.acquire_request_slot(user_id=uid)
    assert rejected.value.code == "PROVIDER_RATE_LIMITED"
    stamp += timedelta(minutes=1)
    limiter.acquire_request_slot(user_id=uid)
    with database() as db:
        assert db.get(LlmQuotaBucket, "global:rpd:20370807").request_count == 1
        assert db.get(LlmQuotaBucket, "global:rpm:20370807T0659") is None


def test_restart_and_simultaneous_approval(database, monkeypatch):
    async def run():
        async with local_app(database, monkeypatch) as app:
            lab = Harness(app, database, monkeypatch)
            await lab.login()
            await lab.mcp("add_to_cart", dish_id="D2114")
            action = await lab.preview()
            previous = lab.row().version
        # New application lifespan, new provider, vault and store with the same durable key.
        async with local_app(database, monkeypatch) as app:
            lab.app = app
            lab.restart()
            assert lab.row().version == previous

            async def submit():
                try:
                    events = await lab.turn(action=action)
                    return [e.code for e in events if e.type == "error"] or [events[-1].state]
                except AgentError as exc:
                    assert exc.code == "TURN_CONFLICT"
                    return [exc.code]

            outcomes = await asyncio.gather(submit(), submit())
            assert outcomes.count(["ORDER_PLACED"]) == 1 and len(lab.orders()) == 1, (
                outcomes,
                len(lab.orders()),
            )
            assert not lab.row().pending_preview_ref and lab.row().active_turn_id is None

    asyncio.run(run())
