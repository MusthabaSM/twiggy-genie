"""Real Streamable HTTP from eval-token issuance through simulated cancellation."""

import asyncio
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import sessionmaker
from test_mcp_cart import call, connect
from test_mcp_orders import error, persisted
from test_mcp_search import issue, serve_mcp
from test_mcp_search import live as live
from test_order_concurrency import commerce_pg as commerce_pg

from app.core.auth import authenticate_access_token
from app.models import Cart, CartItem, Order, OrderConfirmation
from app.schemas.cart import CartMutationResult, CartSnapshot, OrderConstraints
from app.schemas.checkout import PlaceOrderResult, PreviewOrderResult
from app.schemas.menu import MenuResult
from app.schemas.orders import CancelOrderResult, TrackOrderResult
from app.schemas.search import SearchResult


def approved_preview(preview):
    """Explicit simulated approval for this test's reviewed selection only."""
    assert preview.restaurant_id == "R001" and preview.total == Decimal("686.00")
    assert [(i.dish_id, i.quantity) for i in preview.items] == [("D0001", 2)]
    assert preview.delivery.source == "eval_fallback" and preview.delivery.city == "Bengaluru"
    assert preview.confirmation_required and not preview.requires_extra_approval
    assert preview.extra_approval_token is None and preview.delivery.uses_city_fallback
    return {"confirmation_id": str(preview.confirmation_id)}


def complete_flow(base, factory):
    token = issue(base, budget=1000, allergens=["peanut"])

    async def flow():
        async with connect(base, token) as client:
            tools = (await client.list_tools()).tools
            assert len(tools) == 8
            schemas = {tool.name: tool.inputSchema for tool in tools}
            assert schemas["place_order"]["required"] == ["confirmation_id"]
            assert schemas["place_order"]["properties"]["confirmation_id"]["format"] == "uuid"
            assert all(
                {"commit", "now", "user_id"}.isdisjoint(s["properties"]) for s in schemas.values()
            )
            found = await call(
                client,
                "search_restaurants",
                {"query": "Mysore Masala Dosa", "open_only": True, "limit": 20},
                SearchResult,
            )
            shop = next(r for r in found.restaurants if r.id == "R001")
            menu = await call(client, "get_menu", {"restaurant_id": shop.id}, MenuResult)
            dish = next(i for i in menu.items if i.dish_id == "D0001")
            assert dish.compatible_with_profile
            added = await call(
                client,
                "add_to_cart",
                {"dish_id": dish.dish_id, "quantity": 2, "budget": "700.00"},
                CartMutationResult,
            )
            cart = await call(client, "view_cart", {}, CartSnapshot)
            assert cart == added.cart and cart.effective_budget == 700
            preview = await call(
                client, "preview_order", {"special_instructions": "Ring once"}, PreviewOrderResult
            )
            assert preview.cart_id == cart.cart_id and preview.cart_version == cart.version
            assert preview.estimated_eta_minutes == cart.eta_minutes
            assert preview.effective_budget == 700 and preview.remaining_budget == 14
            with factory() as db:
                saved = db.get(OrderConfirmation, preview.confirmation_id)
                assert saved.redeemed_at is None and saved.expires_at > saved.created_at
                assert db.scalar(select(Order.id).where(Order.user_id == saved.user_id)) is None
            decision = approved_preview(preview)
            placed = await call(client, "place_order", decision, PlaceOrderResult)
            assert placed.status == "PLACED" and placed.total == preview.total
            assert (
                placed.cart_version == cart.version + 1
                and placed.delivery_address == preview.delivery.address
            )
            args = {"order_id": str(placed.order_id)}
            tracked = await call(client, "track_order", args, TrackOrderResult)
            assert (
                tracked.items == placed.items
                and tracked.total == placed.total
                and tracked.can_cancel
            )
            assert tracked.special_instructions == "Ring once"
            assert tracked.estimate.estimated_eta_minutes == placed.estimated_eta_minutes
            cancelled = await call(client, "cancel_order", args, CancelOrderResult)
            assert cancelled.status == "CANCELLED" and cancelled.order_id == placed.order_id
            await error(client, "place_order", decision, "CONFIRMATION_ALREADY_USED")
            await error(client, "cancel_order", args, "ALREADY_CANCELLED")
            cleared = await call(client, "view_cart", {}, CartSnapshot)
            assert cleared.is_empty and cleared.order_constraints == OrderConstraints()
            return preview, placed

    preview, placed = asyncio.run(flow())
    with factory() as db:
        owner = authenticate_access_token(token, db)
        saved = db.get(OrderConfirmation, preview.confirmation_id)
        (order,) = db.scalars(select(Order).where(Order.user_id == owner.user_id)).all()
        assert saved.redeemed_at is not None and saved.user_id == owner.user_id
        assert order.id == placed.order_id and order.confirmation_id == saved.id
        persisted(db, placed.order_id, ["PLACED", "CANCELLED"])
        assert db.get(Cart, saved.cart_id).version == placed.cart_version
        assert not db.scalars(select(CartItem).where(CartItem.cart_id == saved.cart_id)).all()


def test_all_eight_tools_sqlite(live):
    complete_flow(*live)


def test_all_eight_tools_postgres(commerce_pg):
    factory = sessionmaker(commerce_pg, expire_on_commit=False, autoflush=False)
    with serve_mcp(factory) as running:
        complete_flow(*running)
