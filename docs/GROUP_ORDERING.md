# Shared group ordering

A host adds dishes from one restaurant, opens **Group orders** from the workspace navigation, and chooses **Start group from cart**. The resulting group shows the host's starting selections and an invitation with copy and native share controls. A friend opens the invitation, signs in or creates an account, finishes preference setup and explicitly chooses **Join group**. Each guest can add portions or remove their own lines. The group shows anonymous guest numbers, individual subtotals and the all-inclusive basket total.

The host reviews that total and confirms **Import reviewed selections**. This closes the group and refreshes the host cart. The host then chooses **Review order** in the normal cart. The normal checkout still requires a fresh preview, an unexpired confirmation and separate additional approval for a total strictly above ₹2,000.

## Invitation and selection rules

- Invitation secrets have 256 bits of randomness. Only a digest is stored server-side. The shared URL keeps the secret in its fragment. The sign-in handoff stores it in the current tab until join. The join endpoint takes it in the POST body. The host can revoke it or generate a replacement.
- Each group has a fixed 24-hour editing window. Rotating its invitation preserves that deadline and invalidates the previous link. Revocation blocks new joins while existing members retain access through the group page. An imported or expired group is read-only.
- The group allows up to 12 guests and up to 50 portions per dish per contribution. The list shows the 25 most recent groups for the signed-in member. Group projections contain catalogue data and numbered contributions. Participant account IDs, profile data and delivery coordinates stay server-side. The invitation is returned only when the host generates it.
- A guest's profile diet, exclusions and budget apply to that guest's contribution. The host's profile and persisted cart restrictions apply to the entire group basket. Guests may join from another city because delivery uses the host's location. Individual guest carts are separate.
- Group prices are quoted from the current catalogue when a line is saved. A changed quote blocks import until the affected guest reselects the dish or the host creates a new group. A host cart edit, order placement or cart version change also requires a fresh group. Participant restrictions are rechecked at import. After import, regular checkout revalidates the host cart under the existing commerce rules.

## Persistence and deployment

Run Alembic through `0005_group_ordering` before starting this build. The migration adds `shared_orders`, `shared_order_members` and `shared_order_lines` to revision `0004_chat_request_idempotency`. It leaves previous table data in place. Revision 0005 and the three tables are part of readiness. The forward-only migration follows the existing policy. The recorded production build (01f1fae) recognizes only 0004. Its readiness check rejects 0005, and this build requires the three group tables and revision 0005.

1. Rehearse the new build and 0005 against a disposable copy at 0004 with populated catalogue and cart data. Verify readiness, a group import and ordinary checkout.
2. Before a future authorized production rollout, take a database recovery snapshot. Keep the current service on 0004 until a coordinated cutover. Pause writes during the production migration and build switch because the two readiness checks have no schema revision in common.
3. Run the 0005 upgrade, switch traffic to the new build, then verify /ready reports compatible schema and a ready catalogue and configuration before resuming traffic.
4. For application-only rollback on a 0005 database, prepare and verify a rollback build that accepts 0005 and checks the legacy tables. Otherwise a coordinated database restore is needed to run the exact old build. Preserve post-cutover writes when planning recovery.

Mutations are short database transactions. A conditional revision update serializes group changes. Import acquires the group write lock and then the host cart lock, checks the pinned cart revision, revalidates prices and restrictions and writes the combined cart once before marking the group imported in the same transaction. Concurrent or duplicate imports cannot apply again. Frontend polling runs while viewing the group, and stale writes prompt a refresh and a new review. A group is durable across serverless instances. Group actions use the authenticated REST API and leave the existing MCP tool interfaces intact.

Shared integration points are the main router and readiness revision, cart/menu service helpers, model registration, the workspace navigation and post-onboarding redirect. If Phase 6B adds a migration, coordinate the Alembic head before merging. The browser requires clipboard/native share capabilities for those controls, with a selectable link as the manual fallback.

## Local verification

Run `tests/test_group_order.py` with Python from the backend environment and `DATABASE_URL=sqlite://`. Set `TWIGGY_TEST_PG_BIN` to a local PostgreSQL 18 bin directory to run the full two-dialect suite against a disposable cluster. It covers isolated host and guest accounts, invitation lifecycle, ownership, guest profiles, host cart restrictions, migration preservation, competing writes and additional checkout approval. Frontend coverage lives in `frontend/src/tests/groupOrdering.test.tsx`. The Phase 7A tests still run alongside it.
