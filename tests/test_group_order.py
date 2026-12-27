"""Shared-order HTTP regressions against isolated migrated SQLite and PostgreSQL."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from threading import Barrier
from uuid import UUID

import pytest
from sqlalchemy import create_engine, event, inspect, select, text
from sqlalchemy.orm import Session, sessionmaker
from starlette.testclient import TestClient
from test_independent_agent_support import migrate
from test_order_concurrency import commerce_pg as commerce_pg

from app.core.config import settings
from app.db import session as db_session
from app.main import create_app
from app.models import Cart, CartItem, Dish, User
from app.models.group_order import SharedOrder
from app.services.auth import rate_limiter
from app.services.seed import seed_database

BASE = "/api/groups"
DOSA = "D2114"


@pytest.fixture(params=["sqlite", "postgresql"])
def lab(request, tmp_path, monkeypatch):
    if request.param == "postgresql":
        engine = request.getfixturevalue("commerce_pg")
    else:
        engine = create_engine(f"sqlite:///{(tmp_path / 'groups.db').as_posix()}")

        @event.listens_for(engine, "connect")
        def sqlite_fk(connection, _):
            connection.execute("PRAGMA foreign_keys=ON")

        migrate(engine)
        with Session(engine) as db:
            seed_database(db)
    sessions = sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(db_session, "SessionLocal", sessions)
    monkeypatch.setattr(settings, "llm_provider", "mock")
    rate_limiter.reset()
    try:
        with TestClient(create_app()) as client:
            yield client, sessions
    finally:
        if request.param == "sqlite":
            engine.dispose()


def identity(client, **attributes):
    profile = {"city": "Bengaluru", "diet": "veg", "allergens": [], "budget": 5000, **attributes}
    response = client.post("/api/eval/token", json=profile)
    assert response.status_code == 200, response.text
    return {"Authorization": "Bearer " + response.json()["token"]}


def cart_add(client, host, **options):
    response = client.post("/api/cart/items", headers=host, json={"dish_id": DOSA, **options})
    assert response.status_code == 200, response.text
    return response.json()["cart"]


def create(client, host):
    response = client.post(BASE, headers=host)
    assert response.status_code == 201, response.text
    assert response.headers["cache-control"] == "no-store"
    return response.json()


def join(client, guest, invitation):
    response = client.post(BASE + "/join", headers=guest, json={"invitation": invitation})
    assert response.status_code == 200, response.text
    return response.json()


def room(client, who, group):
    response = client.get(BASE + "/" + group["id"], headers=who)
    assert response.status_code == 200, response.text
    return response.json()


def adjust(client, guest, group, dish=DOSA, quantity=1):
    return client.patch(
        f"{BASE}/{group['id']}/items/{dish}",
        headers=guest,
        json={"version": group["version"], "quantity": quantity},
    )


def control(client, who, group, action):
    return client.post(
        f"{BASE}/{group['id']}/{action}",
        headers=who,
        json={"version": group["version"]},
    )


def code(response):
    return response.json()["error"]["code"]


def test_group_lifecycle_and_checkout(lab):
    client, sessions = lab
    host, guest, outsider = (identity(client) for _ in range(3))
    assert client.post(BASE, headers=host).status_code == 409
    old_cart = cart_add(client, host)
    old_preview = client.post("/api/orders/preview", headers=host, json={}).json()
    created = create(client, host)
    group, invitation = created["group"], created["invitation"]
    with sessions() as db:
        row = db.get(SharedOrder, UUID(group["id"]))
        assert row.invite_digest != invitation and len(row.invite_digest) == 64
    path = BASE + "/" + group["id"]
    assert client.get(path).status_code == 401
    assert client.get(path, headers=outsider).status_code == 404
    assert client.get(path + "/menu", headers=outsider).status_code == 404
    assert client.get(BASE, headers=outsider).json() == []
    assert client.post(BASE + "/join", json={"invitation": invitation}).status_code == 401
    assert (
        client.post(BASE + "/join", headers=outsider, json={"invitation": "A" * 43}).status_code
        == 404
    )
    group = join(client, guest, invitation)
    assert len(group["contributions"]) == 2 and group["my_slot"] == 1
    assert join(client, guest, invitation)["version"] == group["version"]
    assert client.get(BASE, headers=guest).json()[0]["id"] == group["id"]
    visible = {
        "id",
        "restaurant_name",
        "is_host",
        "expires_at",
        "status",
        "version",
        "invitation_revoked",
        "restaurant_id",
        "my_slot",
        "contributions",
        "total",
    }
    assert set(group) == visible
    assert set(group["contributions"][0]) == {"slot", "items", "subtotal"}
    assert invitation not in str(group)
    menu = client.get(path + "/menu", headers=guest).json()
    assert len(menu) == 25 and next(d for d in menu if d["dish_id"] == DOSA)["price"] == "272.00"
    assert adjust(client, outsider, group).status_code == 404
    assert adjust(client, host, group).status_code == 409
    assert adjust(client, guest, group, "D0004").status_code == 409
    group = adjust(client, guest, group, quantity=2).json()
    assert Decimal(group["total"]) == 816
    group = adjust(client, guest, group, quantity=0).json()
    assert Decimal(group["total"]) == 272
    group = adjust(client, guest, group, quantity=7).json()
    assert Decimal(group["total"]) == 2176
    assert len(group["contributions"]) == 2
    assert Decimal(group["contributions"][1]["subtotal"]) == 1904
    assert control(client, guest, group, "finalize").status_code == 403
    assert control(client, guest, group, "revoke").status_code == 403
    assert control(client, guest, group, "invite").status_code == 403
    assert client.get("/api/cart", headers=guest).json()["is_empty"]
    assert client.get("/api/cart", headers=host).json() == old_cart
    imported = control(client, host, group, "finalize")
    assert imported.status_code == 200, imported.text
    assert imported.json()["status"] == "imported"
    assert code(control(client, host, imported.json(), "finalize")) == "GROUP_IMPORTED"
    after = client.get("/api/cart", headers=host).json()
    assert after["version"] == old_cart["version"] + 1 and after["items"][0]["quantity"] == 8
    assert client.get("/api/orders", headers=host).json()["orders"] == []
    assert (
        client.post(
            "/api/orders/place",
            headers=host,
            json={
                "confirmation_id": old_preview["confirmation_id"],
            },
        ).status_code
        == 409
    )
    preview = client.post("/api/orders/preview", headers=host, json={}).json()
    assert preview["requires_extra_approval"] is True and Decimal(preview["total"]) == 2176
    approval = {"confirmation_id": preview["confirmation_id"]}
    assert client.post("/api/orders/place", headers=guest, json=approval).status_code in {404, 409}
    assert client.post("/api/orders/place", headers=host, json=approval).status_code == 409
    placed = client.post(
        "/api/orders/place",
        headers=host,
        json={
            **approval,
            "extra_approval_confirmed": True,
            "extra_approval_token": preview["extra_approval_token"],
        },
    )
    assert placed.status_code == 201, placed.text
    assert client.get("/api/orders", headers=host).json()["orders"]
    assert client.get("/api/orders", headers=guest).json()["orders"] == []


def test_restrictions_rechecked_and_no_partial_import(lab):
    client, _ = lab
    host = identity(client, diet="nonveg")
    guest = identity(client, allergens=["peanut"], budget=400)
    original = cart_add(client, host, budget="1200")
    created = create(client, host)
    group = join(client, guest, created["invitation"])
    assert code(adjust(client, guest, group, "D2121")) == "DIET_VIOLATION"
    assert code(adjust(client, guest, group, "D2103")) == "ALLERGEN_VIOLATION"
    assert code(adjust(client, guest, group, quantity=2)) == "BUDGET_EXCEEDED"
    group = adjust(client, guest, group).json()
    assert (
        client.patch("/api/profile", headers=guest, json={"default_budget": "200"}).status_code
        == 200
    )
    reject = control(client, host, group, "finalize")
    assert code(reject) == "BUDGET_EXCEEDED" and "details" not in reject.json()["error"]
    assert client.get("/api/cart", headers=host).json() == original
    assert room(client, host, group)["version"] == group["version"]
    cart_add(client, host)
    assert code(control(client, host, group, "finalize")) == "GROUP_CART_CHANGED"


def test_host_combined_budget_and_expiration(lab):
    client, sessions = lab
    host = identity(client, allergens=["peanut"])
    guest = identity(client, diet="nonveg")
    cart_add(client, host, budget="550")
    created = create(client, host)
    group = join(client, guest, created["invitation"])
    assert code(adjust(client, guest, group, "D2103")) == "ALLERGEN_VIOLATION"
    assert code(adjust(client, guest, group, quantity=2)) == "BUDGET_EXCEEDED"
    assert code(adjust(client, guest, group, "D2121")) == "DIET_VIOLATION"
    group = adjust(client, guest, group).json()
    revoked = control(client, host, group, "revoke").json()
    third = identity(client)
    denied = client.post(BASE + "/join", headers=third, json={"invitation": created["invitation"]})
    assert denied.status_code == 410 and code(denied) == "INVITATION_REVOKED"
    assert room(client, guest, revoked)["invitation_revoked"]
    renewed = control(client, host, revoked, "invite").json()
    assert renewed["invitation"] != created["invitation"]
    assert (
        client.post(
            BASE + "/join", headers=third, json={"invitation": created["invitation"]}
        ).status_code
        == 404
    )
    group = join(client, third, renewed["invitation"])
    with sessions.begin() as db:
        db.get(SharedOrder, UUID(group["id"])).expires_at = datetime.now(UTC) - timedelta(minutes=1)
    assert room(client, host, group)["status"] == "expired"
    assert code(adjust(client, guest, group)) == "GROUP_EXPIRED"
    assert code(control(client, host, group, "finalize")) == "GROUP_EXPIRED"
    assert (
        client.post(
            BASE + "/join", headers=third, json={"invitation": renewed["invitation"]}
        ).status_code
        == 410
    )


def test_simultaneous_edits_and_import(lab):
    client, _ = lab
    host, first, second = (identity(client) for _ in range(3))
    cart_add(client, host)
    created = create(client, host)
    join(client, first, created["invitation"])
    group = join(client, second, created["invitation"])

    def run_race(actions):
        start = Barrier(2, timeout=10)

        def wait_and_run(action):
            start.wait()
            return action()

        with ThreadPoolExecutor(max_workers=2) as threads:
            return list(threads.map(wait_and_run, actions))

    responses = run_race(
        [lambda: adjust(client, first, group), lambda: adjust(client, second, group)]
    )
    assert sorted(response.status_code for response in responses) == [200, 409]
    current = room(client, host, group)
    assert current["version"] == group["version"] + 1
    assert Decimal(current["total"]) == 544
    results = run_race([lambda: control(client, host, current, "finalize")] * 2)
    assert sorted(response.status_code for response in results) == [200, 409]
    assert client.get("/api/cart", headers=host).json()["items"][0]["quantity"] == 2


def test_price_change_requires_new_review(lab):
    client, sessions = lab
    host, guest = identity(client), identity(client)
    cart_add(client, host)
    created = create(client, host)
    group = join(client, guest, created["invitation"])
    group = adjust(client, guest, group, "D2101").json()
    try:
        with sessions.begin() as db:
            db.get(Dish, "D2101").price = Decimal("273.00")
        result = control(client, host, group, "finalize")
        assert result.status_code == 409 and code(result) == "GROUP_PRICE_CHANGED"
        assert client.get("/api/cart", headers=host).json()["items"][0]["quantity"] == 1
        assert room(client, host, group)["status"] == "open"
    finally:
        with sessions.begin() as db:
            db.get(Dish, "D2101").price = Decimal("272.00")


@pytest.mark.parametrize("dialect", ["sqlite", "postgresql"])
def test_0005_upgrade_preserves_existing_cart(request, tmp_path, monkeypatch, dialect):
    if dialect == "postgresql":
        pg = request.getfixturevalue("commerce_pg")
        with pg.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.execute(text("CREATE DATABASE group_migration_test"))
        engine = create_engine(pg.url.set(database="group_migration_test"))
    else:
        engine = create_engine(f"sqlite:///{(tmp_path / 'upgrade.db').as_posix()}")
    try:
        migrate(engine, "0004_chat_request_idempotency")
        with Session(engine) as db:
            seed_database(db)
        # Backward-compatible rollout readiness accepts valid 0004 before migration.
        assert db_session.check_database_readiness(engine) == (True, None)
        with Session(engine) as db, db.begin():
            owner = User(is_eval=True)
            db.add(owner)
            db.flush()
            cart = Cart(
                user_id=owner.id,
                restaurant_id="R085",
                constraint_budget=Decimal("299.99"),
            )
            db.add(cart)
            db.flush()
            cart_id, cart_version = cart.id, cart.version
            db.add(CartItem(cart_id=cart_id, dish_id=DOSA, restaurant_id="R085", quantity=1))

        def legacy_readiness():
            with monkeypatch.context() as patch:
                patch.setattr(db_session, "REQUIRED_GROUP_TABLES", frozenset())
                patch.setattr(
                    db_session,
                    "COMPATIBLE_ALEMBIC_REVISIONS",
                    frozenset({"0004_chat_request_idempotency"}),
                )
                return db_session.check_database_readiness(engine)

        assert legacy_readiness() == (True, None)
        migrate(engine)
        assert legacy_readiness() == (False, "migration_incompatible")
        assert db_session.check_database_readiness(engine) == (True, None)
        assert {"shared_orders", "shared_order_members", "shared_order_lines"} <= set(
            inspect(engine).get_table_names()
        )
        with Session(engine) as db:
            assert (
                db.scalar(text("SELECT version_num FROM alembic_version")) == "0005_group_ordering"
            )
            cart = db.get(Cart, cart_id)
            assert cart.version == cart_version and cart.constraint_budget == Decimal("299.99")
            assert db.get(CartItem, (cart_id, DOSA)).quantity == 1
            assert db.scalar(select(SharedOrder.id).limit(1)) is None
    finally:
        engine.dispose()
