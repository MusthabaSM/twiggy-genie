# Phase 5B.5 independent agent review

**Decision — Hold checkout sign-off.** Phase 5C can continue local streaming integration. Block write-enabled release and Phase 5D checkout acceptance until consent, constraints, expiry, concurrency and factual output are enforced independently of provider behavior. No implementation changes were made in this review.

## Scope and reproducibility

Reviewed the working tree at `.` (the repository root) on `feature/genie-agent`, HEAD `066a5a7904a20880527a4d2b3f1b94bde0d5215a`. HEAD alone cannot reproduce this result. Configuration, model registration, dependencies, plans, docs and some existing tests had local edits. The agent package, store, approval vault, migration 0003, agent tests, live scripts and several specifications were untracked. Phase 5C chat routes, schemas, tests and related edits arrived concurrently. This review covers the agent and its service boundary. It does not certify those evolving HTTP routes.

Checked the brief, repository and planning documents, agent contracts and evaluation notes, commerce policies, code, existing tests and live harnesses. The runner uses backend uv 0.11.25 and Python 3.12.10. Run in PowerShell from the repository root with the existing environment and a local PostgreSQL 18 installation.

```powershell
Set-Location backend
$env:TWIGGY_TEST_PG_BIN = 'C:\Program Files\PostgreSQL\18\bin'
uv run --offline --no-sync python -B ../scripts/verify_agent_regressions.py --baseline
uv run --offline --no-sync python -B ../scripts/verify_agent_regressions.py
$targets = @((Get-ChildItem ../tests/test_independent_agent_*.py).FullName) + @('../scripts/verify_agent_regressions.py')
.\.venv\Scripts\ruff.exe check --config pyproject.toml --no-cache @targets
.\.venv\Scripts\ruff.exe format --config pyproject.toml --no-cache --check @targets
```

The launcher sets child-process DB and provider overrides and invokes pytest with the backend configuration. The PostgreSQL fixture requires the bin directory or skips its cases. It runs initdb on temporary storage, starts a private loopback server on an ephemeral port, and stops it after the session. SQLite uses temporary files with foreign keys enabled. All commerce operations and orders were local simulations. No shared database, provider quota, production, Git writes or CodeRabbit run.

## Results

| Focus | Passed | Failed | Skipped |
|---|---:|---:|---:|
| Existing eight agent modules, 32.40 s | 32 | 0 | 0 |
| Independent approval | 12 | 3 | 0 |
| Independent cart | 10 | 8 | 0 |
| Independent limits | 7 | 2 | 0 |
| Independent search | 8 | 4 | 0 |
| Independent storage | 11 | 5 | 0 |
| **Independent total, 44.79 s** | **48** | **22** | **0** |

The baseline exited 0 and the independent command exited 1. All failing cases remain enabled. Several parameterized failures have the same cause. Ruff lint and formatting checks passed on all seven new Python files.

The eight pre-5C agent modules passed, including contract/redaction, schema conversion, provider behavior, MCP transport, store/vault, migrations, parsing and orchestrator tests. They cover many intended paths, with several scenarios bundled into individual tests. The new suite separates adverse model proposals, explicit refusals, authoritative cart comparisons, time-zone conversion and interleavings. The reported repository-wide 312 passes, 99-file lint result, historical live model behavior and 19 CodeRabbit dispositions were outside this focused rerun.

`tests/test_independent_agent_support.py` shares the existing evaluation identity helper. It drives the mock provider through the real orchestrator and authenticated in-process MCP ASGI service. Cart checks compare MCP snapshots with persisted IDs, quantities and versions. Approval cases inspect orders, pending fields and events. Only model output, timing, fault points and interleavings are controlled. A passing scripted selection establishes that a proposed call works. It cannot predict what Gemini would choose.

## The ₹300 incident

The historical record in `docs/AGENT.md` shows ₹299.99 in conversation context at preview, a successful ₹544 cart update and a later reduction to ₹272. The temporary limit was **still relevant and was not enforced throughout**. The original tool arguments and pre-fix working tree are unavailable. The evidence does not show an intentional user budget change or uniquely identify the old faulty call.

In `scripts/verify_phase5b_live.py::_run`, the profile starts at ₹600, vegetarian, peanut exclusion, Bengaluru. Turn 1 is separate. Turns 2–5 reuse the Turn 2 conversation. “Under ₹300” means ₹299.99, and neither “Add D2114 please.” nor “Make it two.” raises that limit. The script increases the **request** allowance to 12 per user, leaving food preferences unchanged. It programmatically confirms a returned preview. Its success predicate actually requires a successful Turn 4 add and accepts a later preview and order ID without checking mutation history, errors or cart version. Replace this predicate with checks equivalent to `test_live_sequence`. Require a Turn 4 rejection, an unchanged one-item snapshot and a mutation-free Turn 5 before simulating confirmation. Test a successful doubling separately after an explicit increase.

Current replay with omitted tool constraints passes. The cart holds one D2114 at ₹272, 19 minutes, ₹299.99 maximum, vegetarian, peanut exclusion and 30-minute deadline. Deterministic doubling uses zero provider calls, returns `BUDGET_EXCEEDED`, invalidates the prior preview and preserves the entire cart and version. A subsequent model increment also fails once that cap is stored. The literal preview blocks proposed writes, including after a failed preview of an existing ₹544 cart. Explicit weaker arguments on the **first** write or preview and alternative preview wording still defeat these protections.

## Confirmed failures and corrections

Each row gives a reproducer, expected behavior, observed behavior and proposed correction. Functions below are under `backend/app/`. **Run** means `agent/orchestrator.py::GenieOrchestrator.run_turn`, **Store** means `services/agent_store.py::SqlAlchemyConversationStore`, and **Parse** means `agent/constraints.py::extract_constraints`. Test names identify cases in `tests/test_independent_agent_*.py` by substring.

### Critical — consent and user restrictions

| Test and affected function | Expected and observed | Recommended correction |
|---|---|---|
| `rejection_cannot_be_overridden` · `agent/approval.py::ApprovalGate.evaluate_and_execute`, `schemas/chat.py::ChatStreamRequest._require_message_or_action` | Submit a valid confirm action plus “No, do not place this order.” Refusal must block placement. The action took priority and one order was persisted. The inspected request validator permits both inputs. | Require exactly one input at the API and gate. Reject mixed payloads before consuming approval, clarify conflicts and require fresh unambiguous consent. |
| `negative_cancellation` · Run, `agent/constraints.py::is_cancel_order_intent` | “Do not cancel my order.” should leave the order active. A scripted `cancel_order` reached MCP and tracking showed CANCELLED. | Require an affirmative, unambiguous cancellation for the selected order at dispatch. Remove model cancellation authority on other turns. |
| `temporary_allergen_list` · Parse | “Without gluten and peanuts” must exclude both. Only the first exclusion was captured and D0010 with peanut entered the cart on a profile without stored exclusions. | Parse the entire coordinated list, preserve exclusions through checkout and ask before proceeding on unclear scope. |
| `model_must_not_relax_temporary_diet`, `looser_model_fields`, `preview_must_preserve_conversation_cap` · Run, add/preview argument construction | Under the strict search, a proposed ₹600 first write accepted two portions at ₹544. A single add saved ₹600, 90 min and nonveg instead of ₹299.99, 30 min and veg. A preexisting ₹544 cart also passed preview at ₹600. On a nonveg profile after a vegetarian request, D0002 entered the cart. | Resolve one authoritative policy for search, cart and preview. Use the smallest valid budget and ETA, intersect allowed diets and union exclusions. Reject incompatible arguments. Bind quantity and reset privileges to verified user changes. Never let a supplied field skip enforcement. |
| `preview_cannot_shrink_or_clear` · `agent/constraints.py::is_preview_only_intent`, `is_checkout_intent`, Run | After a budget error, “Preview my order, do not change quantities.” and “Show my order preview.” should preserve two portions. Both allowed set-to-one and clear, ending in CART_EMPTY. | Allow only reads and preview by default. Authorize each mutation from a positive user clause with a verified target. Negated change verbs and reordered preview wording must grant no write access. |

### High — wrong actions, checkout reliability and state integrity

| Test and affected function | Expected and observed | Recommended correction |
|---|---|---|
| `postgres_preview_round_trip` · `services/agent_store.py::_as_aware_utc`, `services/approval_vault.py::_canonical_binding`, `agent/approval.py::_parse_iso_dt` | The same preview should redeem after a store restart in either database time zone. UTC passed. Asia/Kolkata failed closed with APPROVAL_MISMATCH. Aware timestamps retain their offset and the binding compares ISO strings. | Convert aware timestamps with `astimezone(UTC)` before persistence and binding serialization. Treat naive SQLite values as UTC. Preserve every binding check and require fresh previews for incompatible prior records. |
| `resolved_choice_cannot_be_substituted` · Run, `agent/constraints.py::resolve_option_reference` | “Add the first one” resolved to D1815. The model selected the second dish D2114 and it was added. | Carry the resolved ID into dispatch. Reject a different ID or ask for clarification before a write. |
| `remove_absent_item` · Run, deterministic removal | With D0001 alone, asking to remove D0005 or masala fries must leave it intact. Both emptied the cart. Numeric IDs disappear from the token filter and “masala” alone matches the dosa. | Parse IDs first, require an exact ID or an unambiguous normalized full name, and restrict the single-item shortcut to pronouns or genuinely unnamed removals. |
| `model_cannot_contradict_verified_price` · Run, provider delta handling and final rendering | The stored D2114 price was ₹272. The response included “D2114 costs ₹1.00 and takes one minute.” Verified rendering cannot recall an emitted delta. | Emit authoritative prices, quantities, ratings and ETA from tool results. Buffer or suppress unsupported factual model prose before streaming or saving it. |
| `resumed_turn_past_deadline` · Run, `call_timeout`, `has_budget_for_call` | Pause after message_start, advance the orchestrator clock 121 seconds and resume “Make it two.” The cart changed with no error. | Check remaining time immediately before every dispatch, including deterministic and approval paths. Bound each await by remaining usable time. Stop new work at the reserve and keep reconciliation and lease release bounded. |
| `atomic_lease[sqlite]` · Store.`acquire_turn_lease` | After two readers see version 1, exactly one should win. A barrier after the read yielded two version-2 successes. PostgreSQL serialized this case. | Use a conditional update matching owner, version and free or expired lease, increment in SQL and require exactly one affected row. Apply equivalent guards to consuming approvals. |
| `expired_lease_cannot_write` · Store.`save_and_release_turn` | Expire the lease without a successor. Both engines accepted the old holder's late save. A successor does block stale saves. | Require unexpired DB time, expected version and turn ID on final save and before new side effects. Separate recovery of an already committed order from ordinary late writes. |
| `cancelled_consumer_releases_lease` · Store.`consume_pending_approval_atomic`, `release_turn_lease_on_error`, `agent/approval.py::ApprovalGate.evaluate_and_execute` | Cancel just before the placement call after consuming the approval. The lease and encrypted slot clear and no order exists, yet the state remains AWAITING_CONFIRMATION. | Clear the waiting state atomically with consumption. Persist an in-flight attempt marker and reconcile interrupted outcomes before offering a new preview. Never restore the consumed secret. |
| `postgres_quota_shared_across_timezones` · `services/agent_store.py::_db_now`, `_as_aware_utc`, `DatabaseQuotaLimiter.acquire_request_slot` | At one fixed instant, UTC and Asia/Kolkata sessions each admitted a request for the same one-RPM user. They must share a single counter. | Normalize the DB instant before formatting all keys and explicitly define the daily boundary. Verify matching keys across pool configurations. |
### Medium — correction and restoration

| Test and affected function | Expected and observed | Recommended correction |
|---|---|---|
| `explicit_correction_still_enforces_profile` · Parse and `agent/constraints.py::merge_constraints` | “Actually my budget is ₹600” works. “Actually raise my budget to ₹600” left the session at ₹299.99 even with a successful constraints update. | Parse affirmative “raise/change/set … to” forms. Synchronize the accepted cart limits and session after success. Clarify unsupported corrections and reapply the current profile. |
| `expired_preview_hidden_on_reload` · Store.`get_session_detail`, `_row_to_pending` | Reload an expired pending preview. The summary still offers it. Redemption separately rejects expiry. The concurrently added `get_session_detail_safe` also builds a summary from the same helper. | Filter by authoritative expiry on both reads. Clear expired fields and repair waiting state in a guarded transaction, with periodic cleanup for idle sessions. |

## Passing controls and limits of the evidence

**Cart and recommendations.** Empty and multi-item “Make it two” clarified. With one item, “add two more” increased one to three and “make it two” set exactly two. Removing absent pizza clarified. A ₹999.99 paneer replacement retained the cap and reduced spice from D0079 to D0076. An over-budget replacement preserved the previous snapshot. D2114 at 19 minutes under a 20-minute limit rejected doubling, which would take 21 minutes. Explicit profile diet and peanut checks survived proposed constraint resets. Closed D0301 was refused. “Start over” retained cart contents while clearing conversation preferences and options. Explicit clearing emptied the cart.

An independent scan of both v1 JSON files filtered open Bengaluru restaurants, vegetarian dishes, no peanut, price below ₹300 and spice at least 4. ETA used spherical cosine distance from (12.9680, 77.5871), radius 6,371 km, road factor 1.3, 25 km/h, rounded-up travel time plus preparation. Exactly D0618, D1815, D2114 and D2421 met 30 minutes. Source prices, ETA, both ratings and duplicate names with distinct IDs matched. Kadai Paneer required disambiguation. First, second, cheapest and fastest references resolved correctly with cooperative proposals. No-match search clarified and blocked a bundled write. Parsing passed spicy ≥4, not spicy ≤1, exact levels 0 and 3, minimum 2, and ₹300.50 strict versus inclusive limits.

**Approvals.** Real MCP totals for D0001, D0005 and D0009 with quantities (2,3,2) and (1,5,1) were ₹2,000 and ₹2,001. The former needed one action. The latter required separate standard and high-value actions. Wrong stages, missing, replayed, expired, rejected, edited-cart, changed-address, lowered-profile-budget, reset, wrong-session and wrong-user submissions produced no additional orders. A conditional yes did not place an order and the scripted reply clarified. The clarification wording is model-dependent. The provider saw seven tools. A direct model request for `place_order` produced TOOL_NOT_PERMITTED. The eighth tool ran through the approval gate. All eight MCP operations were exercised.

**Persistence and interruption.** Migration 0002 → 0003 preserved an existing user, added chat_sessions, chat_messages, tool_audit_logs and llm_quota_buckets, and passed Alembic metadata checks on SQLite and PostgreSQL 18. Recreating the app and store with the same vault key preserved version and approval. Two overlapping approvals yielded one order on SQLite and UTC PostgreSQL. A separately forced SQLite lease race failed as described above. No duplicate order was observed. Owner isolation, takeover and stale-turn rejection after takeover passed. A paused SQLite stream held no checked-out connection at message_start. Injected failure and early close released leases. Approval consumption and commerce commit are separate transactions. Losing the reply after a real local commit returned PLACE_ORDER_AMBIGUOUS, read the cart and never replayed placement. A cart read alone cannot establish which order committed. Reconcile by an owner-scoped durable attempt or confirmation lookup before retrying.

The nine state names and allowed-transition mapping exist. The inspected Run and Store paths do not call `agent/state.py::validate_state_transition`. Add invariant checks around pending approval, active order and state at persistence boundaries. This is a coverage and design observation, separate from the demonstrated inconsistent state.

## Quota, latency and recovery

- The supplied provider limits are 15 RPM, 250,000 input TPM and 500 RPD. The application defaults are 12 global RPM, 450 global RPD and 6 RPM per user. In the same time zone, nine concurrent attempts per user through independent stores yielded six admissions each for two users and 12 global reservations. A third user was blocked. A daily limit of one exercised rollback on denial and reset at the next simulated UTC date on both engines. This checks application keys only. Provider reset alignment and rolling-window behavior remain unverified.
- `services/agent_store.py::DatabaseQuotaLimiter.acquire_request_slot` counts requests with fixed minute and date keys. It has no input-token reservation. Twelve requests averaging over roughly 20,833 input tokens can exceed 250,000 TPM. The historical 60,131 input tokens over 12 calls do not bound future turns. Estimate prompt, tool and history tokens before dispatch, reserve shared capacity conservatively, adjust using returned usage, trim context and age out expired buckets. Check provider window alignment before relying on the margin.
- A normal same-minute script used two calls each for search, menu and add. Deterministic quantity adjustment cost zero. Preview hit PROVIDER_RATE_LIMITED before call seven. No extra reservation or mutation occurred and preview resumed next minute. This is a verified capacity tradeoff. Prefer deterministic previews, render tool results directly and provide a retry time. The live harness's 12 RPM per-user setting masks this case.
- A pre-write provider timeout took two charged attempts. A rate-limit response took one. A timeout after adding D2114 left one ₹272 item and triggered reconciliation without repeating the write. The Gemini adapter configures one SDK attempt. Run allows a bounded pre-write retry and defaults to eight tool iterations. No unlimited retry path was observed.
- The configured 120 seconds include 15 seconds for cleanup. Provider work requires at least five additional usable seconds. A simulated 18-second turn with that reserve rejected provider dispatch and released the lease. The 121-second failure demonstrates a gap in deterministic enforcement. The MCP timeout is computed at client creation and may exceed later remaining time. Tests used a controlled monotonic clock, without measuring hosted SSE or network latency.

## Handoff and verification gaps

1. **Phase 5C** can proceed locally with read-only rendering, stream cancellation and validation tests. Require exclusive message/action input, expiry-aware restoration, protected writes and unambiguous interruption recovery before exposing checkout. Repeat the negative cases through the completed HTTP stream including disconnects before and after placement.
2. **Phase 5D** can prototype UI states against fixtures. Hold ordering acceptance until the enabled regressions pass, especially the refusal, allergy, price, preview, deadline and PostgreSQL time-zone cases. Re-run baseline, independent and then full repository checks on a stable tree.
3. No live Gemini requests, shared Neon verification, hosted concurrency, exhaustive language coverage or production latency tests were performed. Mock proposals deliberately probe enforcement, not incident frequency. Remaining work includes full process termination between consumption and commit, long-term retention, rotating keys with outstanding approvals, independent multi-process traffic and provider-window behavior. No claim of complete safety follows from passing simulations.
