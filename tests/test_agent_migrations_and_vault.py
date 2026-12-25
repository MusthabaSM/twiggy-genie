"""Tests for 0003_agent_conversations migration, FernetApprovalVault, store, and shared quota."""

from __future__ import annotations

import dataclasses
import os
import pathlib
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import sessionmaker
from test_order_concurrency import commerce_pg as commerce_pg

from app.agent.errors import AgentConfigError, AgentError, ProviderRateLimitError
from app.agent.state import (
    ApprovalBinding,
    PendingApprovalRecord,
    ToolAuditEntry,
    TurnSavePayload,
    compute_constraints_hash,
    validate_state_transition,
)
from app.db.base import Base
from app.models import User, UserProfile
from app.services.agent_store import DatabaseQuotaLimiter, SqlAlchemyConversationStore
from app.services.approval_vault import FernetApprovalVault

_BACKEND = pathlib.Path(__file__).resolve().parents[1] / "backend"


def _make_user(factory, label: str = "a") -> User:
    with factory() as db, db.begin():
        u = User(id=uuid4(), email=f"{label}-{uuid4().hex[:6]}@example.com", is_eval=True)
        db.add(u)
        db.flush()
        db.add(UserProfile(user_id=u.id, city="Bengaluru", diet="veg"))
        return u


def _run_alembic(db_url: str, *args: str) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["DATABASE_URL"] = db_url
    return subprocess.run(
        [sys.executable, "-B", "-m", "alembic", *args],
        cwd=str(_BACKEND),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_migration_0003_sqlite_upgrade_and_check(tmp_path) -> None:
    db_file = tmp_path / "mig0003.db"
    url = f"sqlite:///{db_file.as_posix()}"
    up = _run_alembic(url, "upgrade", "head")
    assert up.returncode == 0, up.stderr
    chk = _run_alembic(url, "check")
    assert chk.returncode == 0, chk.stdout + chk.stderr
    cur = _run_alembic(url, "current")
    assert "0004_chat_request_idempotency" in cur.stdout

    eng = create_engine(url)
    try:
        tables = set(inspect(eng).get_table_names())
        assert {
            "chat_sessions",
            "chat_messages",
            "tool_audit_logs",
            "llm_quota_buckets",
            "chat_request_idempotency",
        }.issubset(tables)
        assert len(tables) >= 19
    finally:
        eng.dispose()


def test_migration_0003_postgres_upgrade_and_check(commerce_pg) -> None:
    url = commerce_pg.url.render_as_string(hide_password=False)
    up = _run_alembic(url, "upgrade", "head")
    assert up.returncode == 0, up.stderr
    chk = _run_alembic(url, "check")
    assert chk.returncode == 0, chk.stdout + chk.stderr
    cur = _run_alembic(url, "current")
    assert "0004_chat_request_idempotency" in cur.stdout

    eng = commerce_pg
    tables = set(inspect(eng).get_table_names())
    assert {
        "chat_sessions",
        "chat_messages",
        "tool_audit_logs",
        "llm_quota_buckets",
        "chat_request_idempotency",
    }.issubset(tables)
    # Verify concurrent-safe store + quota on real PostgreSQL 18.
    factory = sessionmaker(bind=eng, autoflush=False, expire_on_commit=False)
    u1 = _make_user(factory, "pg1")
    u2 = _make_user(factory, "pg2")
    store = SqlAlchemyConversationStore(factory)
    snap = store.load_or_create_session(user_id=u1.id)
    t1 = uuid4()
    ver = store.acquire_turn_lease(
        user_id=u1.id, conversation_id=snap.id, turn_id=t1, lease_seconds=30
    )
    # Overlapping turn rejected with 409 TURN_CONFLICT.
    with pytest.raises(AgentError) as conflict:
        store.acquire_turn_lease(
            user_id=u1.id, conversation_id=snap.id, turn_id=uuid4(), lease_seconds=30
        )
    assert conflict.value.code == "TURN_CONFLICT"
    # Foreign user gets identical 404 SESSION_NOT_FOUND.
    with pytest.raises(AgentError) as foreign:
        store.load_or_create_session(user_id=u2.id, conversation_id=snap.id)
    assert foreign.value.code == "SESSION_NOT_FOUND"
    store.save_and_release_turn(
        TurnSavePayload(
            user_id=u1.id,
            conversation_id=snap.id,
            turn_id=t1,
            expected_version=ver,
            state="IDLE",
            title="PG check",
            active_order_id=None,
            last_cart_version=None,
            constraints={},
            display_context={},
            pending_clarification=None,
            pending_approval=None,
            new_messages=[("user", "hi", None), ("assistant", "hello", None)],
            audit_entries=[],
        )
    )
    # Shared DB quota across two limiter instances (simulating two serverless instances).
    q1 = DatabaseQuotaLimiter(factory, global_rpm=2, global_rpd=10, user_rpm=5)
    q2 = DatabaseQuotaLimiter(factory, global_rpm=2, global_rpd=10, user_rpm=5)
    q1.acquire_request_slot(user_id=u1.id)
    q2.acquire_request_slot(user_id=u2.id)
    with pytest.raises(ProviderRateLimitError):
        q1.acquire_request_slot(user_id=u1.id)


def test_fernet_approval_vault_binding_and_key_errors() -> None:
    with pytest.raises(AgentConfigError) as missing:
        FernetApprovalVault(key="")
    assert missing.value.code == "APPROVAL_VAULT_UNCONFIGURED"

    with pytest.raises(AgentConfigError) as invalid:
        FernetApprovalVault(key="not-a-valid-fernet-key")
    assert invalid.value.code == "APPROVAL_VAULT_INVALID_KEY"

    key = Fernet.generate_key().decode("ascii")
    vault = FernetApprovalVault(key=key)
    other_vault = FernetApprovalVault(key=Fernet.generate_key().decode("ascii"))
    binding = ApprovalBinding(
        user_id=uuid4(),
        conversation_id=uuid4(),
        preview_ref=uuid4(),
        cart_version=2,
        total=Decimal("2001.00"),
        restaurant_id="R073",
        delivery_address="Indiranagar, Bengaluru",
        constraints_hash=compute_constraints_hash({"budget": "2500.00"}),
        expires_at=datetime.now(UTC) + timedelta(minutes=10),
    )
    ct = vault.encrypt_secret(
        secret="raw-confirmation-uuid", kind="confirmation_id", binding=binding
    )
    assert "raw-confirmation-uuid" not in ct
    assert key not in ct
    assert (
        vault.decrypt_secret(ciphertext=ct, kind="confirmation_id", binding=binding)
        == "raw-confirmation-uuid"
    )

    # Wrong key, wrong secret kind, wrong user, wrong conversation, or drifted state all fail.
    with pytest.raises(AgentError) as bad_key:
        other_vault.decrypt_secret(ciphertext=ct, kind="confirmation_id", binding=binding)
    assert bad_key.value.code == "APPROVAL_MISMATCH"

    with pytest.raises(AgentError) as bad_kind:
        vault.decrypt_secret(ciphertext=ct, kind="extra_approval_token", binding=binding)
    assert bad_kind.value.code == "APPROVAL_MISMATCH"

    for field_name, bad_val in (
        ("user_id", uuid4()),
        ("conversation_id", uuid4()),
        ("preview_ref", uuid4()),
        ("cart_version", 3),
        ("total", Decimal("2002.00")),
        ("restaurant_id", "R085"),
        ("delivery_address", "Other Address"),
        ("constraints_hash", compute_constraints_hash({"budget": "500.00"})),
    ):
        altered = dataclasses.replace(binding, **{field_name: bad_val})
        with pytest.raises(AgentError) as mismatch:
            vault.decrypt_secret(ciphertext=ct, kind="confirmation_id", binding=altered)
        assert mismatch.value.code == "APPROVAL_MISMATCH"


def test_store_persistence_isolation_expiry_atomic_consume_and_quota(tmp_path) -> None:
    eng = create_engine(f"sqlite:///{(tmp_path / 'store.db').as_posix()}")
    Base.metadata.create_all(eng)
    factory = sessionmaker(bind=eng, autoflush=False, expire_on_commit=False)
    try:
        alice = _make_user(factory, "alice")
        bob = _make_user(factory, "bob")
        vault = FernetApprovalVault(key=Fernet.generate_key().decode("ascii"))

        store1 = SqlAlchemyConversationStore(factory)
        snap = store1.load_or_create_session(user_id=alice.id)
        t1 = uuid4()
        ver = store1.acquire_turn_lease(
            user_id=alice.id, conversation_id=snap.id, turn_id=t1, lease_seconds=30
        )
        preview_ref = uuid4()
        exp = datetime.now(UTC) + timedelta(minutes=10)
        chash = compute_constraints_hash({"diet": "veg"})
        binding = ApprovalBinding(
            user_id=alice.id,
            conversation_id=snap.id,
            preview_ref=preview_ref,
            cart_version=1,
            total=Decimal("272.00"),
            restaurant_id="R073",
            delivery_address="Bengaluru",
            constraints_hash=chash,
            expires_at=exp,
        )
        pending = PendingApprovalRecord(
            preview_ref=preview_ref,
            confirmation_id_enc=vault.encrypt_secret(
                secret="super-secret-cid", kind="confirmation_id", binding=binding
            ),
            extra_approval_token_enc=None,
            cart_version=1,
            total=Decimal("272.00"),
            delivery_address="Bengaluru",
            restaurant_id="R073",
            requires_extra_approval=False,
            stage="initial",
            expires_at=exp,
            constraints_hash=chash,
        )
        store1.save_and_release_turn(
            TurnSavePayload(
                user_id=alice.id,
                conversation_id=snap.id,
                turn_id=t1,
                expected_version=ver,
                state="AWAITING_CONFIRMATION",
                title="Veg dinner",
                active_order_id=None,
                last_cart_version=1,
                constraints={"diet": "veg", "budget": "299.99"},
                display_context={"options": [{"dish_id": "D1815"}]},
                pending_clarification=None,
                pending_approval=pending,
                new_messages=[
                    ("user", "Find veg food", None),
                    ("assistant", "Found D1815", {"confirmation_id": "super-secret-cid"}),
                ],
                audit_entries=[
                    ToolAuditEntry(
                        user_id=alice.id,
                        session_id=snap.id,
                        turn_id=t1,
                        tool_name="preview_order",
                        ok=True,
                        latency_ms=12,
                        sanitized_args={"confirmation_id": "super-secret-cid"},
                    )
                ],
            )
        )

        # Fresh store instance simulates process restart: full state preserved, secrets scrubbed.
        store2 = SqlAlchemyConversationStore(factory)
        detail = store2.get_session_detail(user_id=alice.id, conversation_id=snap.id)
        assert detail["state"] == "AWAITING_CONFIRMATION"
        assert "super-secret-cid" not in str(detail)
        assert "confirmation_id_enc" not in str(detail)

        # Bob cannot view or modify Alice's session.
        with pytest.raises(AgentError) as exc:
            store2.get_session_detail(user_id=bob.id, conversation_id=snap.id)
        assert exc.value.code == "SESSION_NOT_FOUND"

        # Atomic single-use consume succeeds once and rejects replay.
        t2 = uuid4()
        store2.acquire_turn_lease(
            user_id=alice.id, conversation_id=snap.id, turn_id=t2, lease_seconds=30
        )
        got = store2.consume_pending_approval_atomic(
            user_id=alice.id,
            conversation_id=snap.id,
            turn_id=t2,
            preview_ref=preview_ref,
            expected_stage="initial",
        )
        assert got.preview_ref == preview_ref
        with pytest.raises(AgentError) as replay:
            store2.consume_pending_approval_atomic(
                user_id=alice.id,
                conversation_id=snap.id,
                turn_id=t2,
                preview_ref=preview_ref,
                expected_stage="initial",
            )
        assert replay.value.code == "APPROVAL_MISSING"
        store2.release_turn_lease_on_error(user_id=alice.id, conversation_id=snap.id, turn_id=t2)

        # Shared quota limiter enforces RPM, RPD, and per-user caps across instances.
        limiter_a = DatabaseQuotaLimiter(factory, global_rpm=3, global_rpd=4, user_rpm=2)
        limiter_b = DatabaseQuotaLimiter(factory, global_rpm=3, global_rpd=4, user_rpm=2)
        limiter_a.acquire_request_slot(user_id=alice.id)
        limiter_b.acquire_request_slot(user_id=alice.id)
        with pytest.raises(ProviderRateLimitError):
            limiter_a.acquire_request_slot(user_id=alice.id)
        # Bob still has own per-user allowance until global RPM=3 hits.
        limiter_b.acquire_request_slot(user_id=bob.id)
        with pytest.raises(ProviderRateLimitError):
            limiter_a.acquire_request_slot(user_id=bob.id)
    finally:
        eng.dispose()


def test_vault_unicode_and_store_coderabbit_regressions(tmp_path) -> None:
    # State transitions allow placing/tracking -> previewing a subsequent order.
    validate_state_transition("ORDER_PLACED", "AWAITING_CONFIRMATION")
    validate_state_transition("TRACKING", "AWAITING_CONFIRMATION")

    # Unicode delivery address round-trips cleanly via UTF-8 constant-time compare.
    vault = FernetApprovalVault(key=Fernet.generate_key().decode("ascii"))
    exp = datetime.now(UTC) + timedelta(minutes=10)
    uni_binding = ApprovalBinding(
        user_id=uuid4(),
        conversation_id=uuid4(),
        preview_ref=uuid4(),
        cart_version=1,
        total=Decimal("100.00"),
        restaurant_id="R073",
        delivery_address="12, Café Road, Indiranagar",
        constraints_hash=compute_constraints_hash({}),
        expires_at=exp,
    )
    ct = vault.encrypt_secret(secret="cid-uni", kind="confirmation_id", binding=uni_binding)
    assert vault.decrypt_secret(ciphertext=ct, kind="confirmation_id", binding=uni_binding) == (
        "cid-uni"
    )
    with pytest.raises(AgentError) as uni_err:
        vault.decrypt_secret(
            ciphertext=ct,
            kind="confirmation_id",
            binding=dataclasses.replace(uni_binding, delivery_address="12, Cafe Road, Indiranagar"),
        )
    assert uni_err.value.code == "APPROVAL_MISMATCH"

    eng = create_engine(f"sqlite:///{(tmp_path / 'cr_store.db').as_posix()}")
    Base.metadata.create_all(eng)
    factory = sessionmaker(bind=eng, autoflush=False, expire_on_commit=False)
    try:
        alice = _make_user(factory, "cr_alice")
        store = SqlAlchemyConversationStore(factory)
        snap = store.load_or_create_session(user_id=alice.id)

        # Stale expected_version rejected before acquiring turn lease.
        with pytest.raises(AgentError) as stale:
            store.acquire_turn_lease(
                user_id=alice.id,
                conversation_id=snap.id,
                turn_id=uuid4(),
                lease_seconds=30,
                expected_version=snap.version + 99,
            )
        assert stale.value.code == "TURN_CONFLICT"

        # Save an already-expired pending approval, then ensure APPROVAL_EXPIRED commits cleanup.
        t1 = uuid4()
        ver = store.acquire_turn_lease(
            user_id=alice.id,
            conversation_id=snap.id,
            turn_id=t1,
            lease_seconds=30,
            expected_version=snap.version,
        )
        pref = uuid4()
        past_exp = datetime.now(UTC) - timedelta(seconds=10)
        b_past = dataclasses.replace(
            uni_binding,
            user_id=alice.id,
            conversation_id=snap.id,
            preview_ref=pref,
            expires_at=past_exp,
        )
        pending = PendingApprovalRecord(
            preview_ref=pref,
            confirmation_id_enc=vault.encrypt_secret(
                secret="expired-cid", kind="confirmation_id", binding=b_past
            ),
            extra_approval_token_enc=None,
            cart_version=1,
            total=Decimal("100.00"),
            delivery_address=b_past.delivery_address,
            restaurant_id="R073",
            requires_extra_approval=False,
            stage="initial",
            expires_at=past_exp,
            constraints_hash=b_past.constraints_hash,
        )
        store.save_and_release_turn(
            TurnSavePayload(
                user_id=alice.id,
                conversation_id=snap.id,
                turn_id=t1,
                expected_version=ver,
                state="AWAITING_CONFIRMATION",
                title="Expired preview",
                active_order_id=None,
                last_cart_version=1,
                constraints={},
                display_context={},
                pending_clarification=None,
                pending_approval=pending,
                new_messages=[],
                audit_entries=[],
            )
        )
        t2 = uuid4()
        store.acquire_turn_lease(
            user_id=alice.id, conversation_id=snap.id, turn_id=t2, lease_seconds=30
        )
        with pytest.raises(AgentError) as exp_exc:
            store.consume_pending_approval_atomic(
                user_id=alice.id,
                conversation_id=snap.id,
                turn_id=t2,
                preview_ref=pref,
                expected_stage="initial",
            )
        assert exp_exc.value.code == "APPROVAL_EXPIRED"
        # Fresh read confirms cleanup persisted despite APPROVAL_EXPIRED exception.
        after = store.get_session_detail(user_id=alice.id, conversation_id=snap.id)
        assert after["pending_preview"] is None
        assert after["state"] == "CART_ACTIVE"
        store.release_turn_lease_on_error(user_id=alice.id, conversation_id=snap.id, turn_id=t2)
    finally:
        eng.dispose()
