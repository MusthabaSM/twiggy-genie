"""Concurrent writers on a disposable, migrated PostgreSQL cluster only."""

import os
import secrets
import socket
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from queue import Queue
from time import monotonic, sleep

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import URL, create_engine, select, text
from sqlalchemy.orm import Session
from test_mcp_orders import persisted, seeded_order
from test_menu_cart import identity

from app.core.exceptions import AppError
from app.models import Order
from app.services.orders import (
    cancel_order,
    get_database_now,
    stage_thresholds_seconds,
    track_order,
)
from app.services.seed import seed_database


@pytest.fixture(scope="session")
def commerce_pg(tmp_path_factory):
    """Phase 3A loopback launcher with migrations and triggers on its own connection."""
    tmp_path = tmp_path_factory.mktemp("commerce_pg")
    location = os.getenv("TWIGGY_TEST_PG_BIN")
    if not location:
        pytest.skip("Set TWIGGY_TEST_PG_BIN to a local PostgreSQL bin directory")
    data = tmp_path / "pgdata"
    password = secrets.token_hex(32)
    pwfile = tmp_path / "init-password"
    pwfile.write_text(password, encoding="ascii")

    def run(name, *args):
        subprocess.run(
            [str(Path(location) / name), *args],
            check=True,
            timeout=75,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )

    try:
        run(
            "initdb",
            "-D",
            str(data),
            "-U",
            "tester",
            "--auth=scram-sha-256",
            f"--pwfile={pwfile}",
            "--no-sync",
            "--encoding=UTF8",
            "--locale=C",
        )
    finally:
        pwfile.unlink()
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    try:
        run(
            "pg_ctl",
            "start",
            "-D",
            str(data),
            "-l",
            str(tmp_path / "pg.log"),
            "-o",
            f"-h 127.0.0.1 -p {port} -F",
            "-w",
        )
        engine = create_engine(
            URL.create(
                "postgresql+psycopg",
                username="tester",
                password=password,
                host="127.0.0.1",
                port=port,
                database="postgres",
            ),
            connect_args={"options": "-c lock_timeout=5000"},
        )
        try:
            config = Config(str(Path(__file__).resolve().parents[1] / "backend" / "alembic.ini"))
            with engine.begin() as connection:
                config.attributes["connection"] = connection
                command.upgrade(config, "head")
            with Session(engine) as db:
                seed_database(db)
            yield engine
        finally:
            engine.dispose()
    finally:
        if (data / "postmaster.pid").exists():
            run("pg_ctl", "stop", "-D", str(data), "-m", "fast", "-w")


def race(engine, *actions):
    """Release all workers after each has checked out a different PostgreSQL connection."""
    gate = threading.Barrier(len(actions), timeout=10)

    def run(action):
        with Session(engine, expire_on_commit=False, autoflush=False) as db:
            pid = db.scalar(text("SELECT pg_backend_pid()"))
            gate.wait()
            try:
                result = action(db)
                db.commit()
            except AppError as exc:
                db.rollback()
                result = exc
            return pid, result

    with ThreadPoolExecutor(max_workers=len(actions)) as pool:
        responses = list(pool.map(run, actions))
    assert len({pid for pid, _ in responses}) == len(actions)
    return [result for _, result in responses]


def across_deadline(engine, lock_stmt, deadline, action):
    """Confirm the worker is blocked *before* the deadline and release only after it."""
    ready = Queue()

    def worker():
        with Session(engine, expire_on_commit=False, autoflush=False) as db:
            ready.put(db.scalar(text("SELECT pg_backend_pid()")))
            try:
                result = action(db)
                db.commit()
                return result
            except AppError as exc:
                db.rollback()
                return exc

    with ThreadPoolExecutor(max_workers=1) as pool:
        with Session(engine) as holder, holder.begin():
            holder.execute(lock_stmt.with_for_update()).one()
            future = pool.submit(worker)
            worker_pid = ready.get(timeout=5)
            check = text("SELECT pg_backend_pid() = ANY(pg_blocking_pids(:worker))")
            started = monotonic()
            while not holder.scalar(check, {"worker": worker_pid}):
                assert not future.done() and monotonic() - started < 3
                sleep(0.01)
            assert get_database_now(holder) < deadline
            holder.execute(text("SELECT pg_sleep_until(:deadline)"), {"deadline": deadline})
            assert get_database_now(holder) >= deadline
        return future.result(timeout=8)


def test_cancel_crosses_preparing_boundary(commerce_pg):
    with Session(commerce_pg, expire_on_commit=False) as db, db.begin():
        user = identity(db)
        key = seeded_order(db, user, "PREPARING", seconds_before=2)
        deadline = db.get(Order, key).created_at + timedelta(
            seconds=stage_thresholds_seconds()["PREPARING"]
        )
    outcome = across_deadline(
        commerce_pg,
        select(Order.id).where(Order.id == key),
        deadline,
        lambda db: cancel_order(db, user, key),
    )
    assert isinstance(outcome, AppError) and outcome.code == "CANCELLATION_NOT_ELIGIBLE"
    with Session(commerce_pg) as db:
        persisted(db, key, ["PLACED", "ACCEPTED", "PREPARING"])


def test_track_during_cancel(commerce_pg):
    with Session(commerce_pg, expire_on_commit=False) as db, db.begin():
        owner = identity(db)
        key = seeded_order(db, owner, "ACCEPTED")
    tracked, cancelled = race(
        commerce_pg,
        lambda db: track_order(db, owner, key),
        lambda db: cancel_order(db, owner, key, reason="Cancel once"),
    )
    assert cancelled.status == "CANCELLED"
    assert tracked.status in {"ACCEPTED", "CANCELLED"}
    stages = ["PLACED", "ACCEPTED", "CANCELLED"]
    assert [event.status for event in tracked.timeline] == (
        stages if tracked.is_terminal else stages[:2]
    )
    assert tracked.can_cancel == (tracked.status == "ACCEPTED")
    with Session(commerce_pg) as db:
        persisted(db, key, stages)
        assert track_order(db, owner, key).status == "CANCELLED"


def test_simultaneous_cancellations(commerce_pg):
    with Session(commerce_pg, expire_on_commit=False) as db, db.begin():
        owner = identity(db)
        key = seeded_order(db, owner)
    results = race(
        commerce_pg,
        lambda db: cancel_order(db, owner, key, reason="First"),
        lambda db: cancel_order(db, owner, key, reason="Second"),
    )
    (winner,) = [r for r in results if not isinstance(r, AppError)]
    (loser,) = [r for r in results if isinstance(r, AppError)]
    assert winner.status == "CANCELLED" and loser.code == "ALREADY_CANCELLED"
    assert loser.details["reason"] == winner.reason
    with Session(commerce_pg) as db:
        events = persisted(db, key, ["PLACED", "CANCELLED"])
        assert events["CANCELLED"].reason == winner.reason


def test_cross_user_order_isolation(commerce_pg):
    with Session(commerce_pg, expire_on_commit=False) as db, db.begin():
        a, b = identity(db), identity(db)
        first, second = seeded_order(db, a), seeded_order(db, b)
    results = race(
        commerce_pg,
        lambda db: track_order(db, a, second),
        lambda db: cancel_order(db, b, first),
        lambda db: cancel_order(db, a, first),
        lambda db: track_order(db, b, second),
    )
    assert [e.code for e in results[:2]] == ["ORDER_NOT_FOUND", "ORDER_NOT_FOUND"]
    assert results[2].order_id == first and results[3].order_id == second
    with Session(commerce_pg) as db:
        persisted(db, first, ["PLACED", "CANCELLED"])
        persisted(db, second, ["PLACED"])
        assert db.get(Order, second).user_id == b.user_id
