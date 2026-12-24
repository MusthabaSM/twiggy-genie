"""Failure and approval cases across real authenticated HTTP calls."""

import asyncio
from datetime import timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import select
from test_mcp_cart import call, connect
from test_mcp_orders import error
from test_mcp_search import issue
from test_mcp_search import live as live

from app.models import Order, OrderConfirmation, UserAllergen, UserProfile
from app.schemas.cart import CartMutationResult, CartSnapshot
from app.schemas.checkout import PlaceOrderResult, PreviewOrderResult
from app.services.orders import get_database_now


async def add(client, key="D0001", **kwargs):
    result = await call(client, "add_to_cart", {"dish_id": key, **kwargs}, CartMutationResult)
    return result.cart


async def preview(client, **kwargs):
    return await call(client, "preview_order", kwargs, PreviewOrderResult)


def reference(review):
    return {"confirmation_id": str(review.confirmation_id)}


def unspent(factory, review):
    with factory() as db:
        row = db.get(OrderConfirmation, review.confirmation_id)
        assert row.redeemed_at is None
        assert db.scalar(select(Order.id).where(Order.user_id == row.user_id)) is None


def test_required_fields_and_ownership(live):
    base, factory = live
    owner, other = issue(base), issue(base)

    async def run():
        async with connect(base, owner) as client, connect(base, other) as stranger:
            await error(client, "preview_order", {}, "CART_EMPTY")
            await error(client, "place_order", {}, "CONFIRMATION_MISSING")
            await error(
                client, "place_order", {"confirmation_id": "invalid"}, "CONFIRMATION_INVALID"
            )
            for name in ("preview_order", "place_order"):
                for args in (
                    {"now": "later"},
                    {"user_id": str(uuid4())},
                    {"commit": False},
                    {"total": 1},
                ):
                    await error(client, name, args, "VALIDATION_ERROR")
            await add(client)
            review = await preview(client, delivery_address="Test drop point")
            args = reference(review)
            foreign = await error(stranger, "place_order", args, "CONFIRMATION_INVALID")
            missing = await error(
                stranger, "place_order", {"confirmation_id": str(uuid4())}, "CONFIRMATION_INVALID"
            )
            assert foreign["message"] == missing["message"] and "details" not in foreign
            await error(
                client, "place_order", dict(args, delivery_address="Changed"), "ADDRESS_CHANGED"
            )
            await error(
                client,
                "place_order",
                dict(args, extra_approval_confirmed="true"),
                "VALIDATION_ERROR",
            )
            unspent(factory, review)

    asyncio.run(run())


def test_adjustment_atomic_replacement_and_stale_previews(live):
    base, factory = live
    token = issue(base, city="Hyderabad")

    async def run():
        async with connect(base, token) as client:
            before = await add(client, "D0079")
            first = await preview(client)
            two = await add(client, "D0079", mode="set", quantity=2)
            assert two.version == before.version + 1
            await error(client, "place_order", reference(first), "CART_MODIFIED")
            second = await preview(client)
            milder = await add(client, "D0076", mode="replace", replace_dish_id="D0079")
            assert len(milder.items) == 1 and milder.items[0].quantity == 2
            assert milder.items[0].spice_level < two.items[0].spice_level
            assert milder.version == two.version + 1
            await error(client, "place_order", reference(second), "CART_MODIFIED")
            unspent(factory, first)
            unspent(factory, second)
            reviewed = await preview(client)
            assert reviewed.items[0].dish_id == "D0076" and reviewed.total == milder.total
            assert not reviewed.requires_extra_approval
            placed = await call(client, "place_order", reference(reviewed), PlaceOrderResult)
            assert placed.items[0].dish_id == "D0076" and placed.items[0].quantity == 2

    asyncio.run(run())


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ("expiry", "CONFIRMATION_EXPIRED"),
        ("diet", "DIET_VIOLATION"),
        ("allergen", "ALLERGEN_VIOLATION"),
        ("budget", "BUDGET_EXCEEDED"),
        ("address", "ADDRESS_CHANGED"),
    ],
)
def test_checkout_rechecks_live_state(live, change, code):
    base, factory = live
    token = issue(base)

    async def run():
        async with connect(base, token) as client:
            dish_id = "D0001" if change == "diet" else "D0010"
            await add(client, dish_id)
            review = await preview(client)
            with factory.begin() as db:
                row = db.get(OrderConfirmation, review.confirmation_id)
                profile = db.get(UserProfile, row.user_id)
                if change == "expiry":
                    row.created_at = get_database_now(db) - timedelta(minutes=20)
                    row.expires_at = row.created_at + timedelta(minutes=10)
                elif change == "diet":
                    profile.diet = "jain"
                elif change == "allergen":
                    db.add(UserAllergen(user_id=row.user_id, allergen_code="peanut"))
                elif change == "budget":
                    profile.default_budget = Decimal("227.99")
                else:
                    profile.address = "New simulated delivery point"
            await error(client, "place_order", reference(review), code)
            unspent(factory, review)
            cart = await call(client, "view_cart", {}, CartSnapshot)
            assert cart.version == review.cart_version and cart.items[0].dish_id == dish_id

    asyncio.run(run())


def test_persistent_restrictions_and_preview_rollback(live):
    base, factory = live
    token = issue(base, allergens=["peanut"])

    async def run():
        async with connect(base, token) as client:
            for key, code in [
                ("D0002", "DIET_VIOLATION"),
                ("D0010", "ALLERGEN_VIOLATION"),
                ("D0301", "CLOSED_RESTAURANT"),
            ]:
                await error(client, "add_to_cart", {"dish_id": key}, code)
            initial = await add(
                client, budget=686, exclude_allergens=["tree_nut"], preferences="Mild"
            )
            await error(client, "add_to_cart", {"dish_id": "D0003"}, "ALLERGEN_VIOLATION")
            await error(
                client, "add_to_cart", {"dish_id": "D0001", "quantity": 2}, "BUDGET_EXCEEDED"
            )
            await error(client, "preview_order", {"budget": "342.99"}, "BUDGET_EXCEEDED")
            await error(client, "preview_order", {"max_eta_minutes": 1}, "ETA_EXCEEDED")
            assert await call(client, "view_cart", {}, CartSnapshot) == initial
            first = await preview(client)
            tightened = await preview(client, budget=500, max_eta_minutes=240)
            assert tightened.cart_version == first.cart_version + 1
            await error(client, "place_order", reference(first), "CART_MODIFIED")
            current = await call(client, "view_cart", {}, CartSnapshot)
            assert (
                current.effective_budget == 500 and current.order_constraints.max_eta_minutes == 240
            )
            assert current.order_constraints.preferences == "Mild"
            unspent(factory, tightened)

    asyncio.run(run())


@pytest.mark.parametrize(("counts", "total"), [((2, 3, 2), 2000), ((1, 5, 1), 2001)])
def test_real_catalogue_approval_boundary(live, counts, total):
    base, factory = live
    token = issue(base, budget=2500)

    async def run():
        async with connect(base, token) as client:
            for key, qty in zip(["D0001", "D0005", "D0009"], counts, strict=True):
                await add(client, key, quantity=qty)
            review = await preview(client)
            assert review.total == total and review.requires_extra_approval == (total > 2000)
            assert [item.quantity for item in review.items] == list(counts)
            # This fixture approves the exact reviewed basket, then separately approves
            # the high-value branch only after testing denied combinations.
            decision = reference(review)
            if total > 2000:
                second = await preview(client)
                assert review.extra_approval_token and second.extra_approval_token
                for partial in (
                    {},
                    {"extra_approval_confirmed": True},
                    {"extra_approval_token": review.extra_approval_token},
                    {
                        "extra_approval_confirmed": True,
                        "extra_approval_token": second.extra_approval_token,
                    },
                ):
                    await error(
                        client, "place_order", dict(decision, **partial), "EXTRA_APPROVAL_REQUIRED"
                    )
                unspent(factory, review)
                decision.update(
                    extra_approval_confirmed=True, extra_approval_token=review.extra_approval_token
                )
            else:
                assert review.extra_approval_token is None
            placed = await call(client, "place_order", decision, PlaceOrderResult)
            assert placed.total == total and placed.extra_approval_confirmed == (total > 2000)
            await error(client, "place_order", decision, "CONFIRMATION_ALREADY_USED")
            with factory() as db:
                row = db.get(OrderConfirmation, review.confirmation_id)
                assert row.redeemed_at is not None
                assert db.get(Order, placed.order_id).extra_approval_confirmed == (total > 2000)

    asyncio.run(run())
