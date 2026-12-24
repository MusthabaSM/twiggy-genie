# Phase 1.5 integrated backend review

24 December 2026 · `feature/backend-foundation` · Local FastAPI and owner-confirmed development Neon

**Phase 2 authentication work can start.** The schema supports it. Readiness still reports success with an empty database, so a green probe alone cannot establish deployment readiness. Keep ENG-01 open. No application, dependency, migration or shared documentation changes were made.

## Evidence

Reviewed TWIGGY_BRIEF.md, REQUIREMENTS.md, DECISIONS.md, DATABASE.md, the shared settings and session code, FastAPI entrypoint, handlers, models, migration, seed service, scripts and tests. The full suite ran from backend in the existing uv environment with no dependency sync.

| Run | Observed result |
| --- | --- |
| Initial discovery | 13 dataset integrity, 9 configuration, 11 health/application, 5 database. All 38 collected |
| Original combined suite | 38 passed in 3.87 s |
| Expanded suite, default | 40 passed, 2 live tests skipped in 3.82 s |
| Expanded suite, development opt-in | 42 passed in 14.49 s, no skips |
| Alembic current and check | 0001_commerce at head, no new upgrade operations detected |
| Ruff lint | Exit 1. Eight findings in two files, unchanged after adding tests |
| Ruff format check | Exit 1. Same two files need formatting. 19 originally clean, 20 clean after adding tests |

All three suite runs reported two Starlette deprecations. One concerns the httpx TestClient adapter and the other the HTTP 422 constant. The four new checks are in [test_phase1_integration.py](../tests/test_phase1_integration.py). The initial sandbox denied access to the uv cache. Running the same environment with approved cache access succeeded.

### Reproduce from backend/

Use the existing root configuration. The shared engine initializes during import, so even local collection needs a valid URL. A settings instance without a configured URL produced ValueError when creating the engine. Local tests can use an in-memory SQLite URL in an isolated process.

```powershell
uv run --no-sync --offline python -B -m pytest -p no:cacheprovider -q --collect-only
uv run --no-sync --offline python -B -m pytest -p no:cacheprovider -q
.\.venv\Scripts\ruff.exe check --no-cache --config pyproject.toml app migrations ../scripts ../tests
.\.venv\Scripts\ruff.exe format --no-cache --config pyproject.toml --check app migrations ../scripts ../tests
```

Only after the owner has confirmed the current root configuration targets development, use a fresh PowerShell process with no DATABASE_URL override. The opt-in records that confirmation. A hostname or environment label alone cannot identify the Neon branch.

```powershell
uv run --no-sync --offline python -B -m alembic current
uv run --no-sync --offline python -B -m alembic check
$env:TWIGGY_REVIEW_TARGET = 'owner-confirmed-development'
try {
    uv run --no-sync --offline python -B -m pytest -p no:cacheprovider -q --tb=line --show-capture=no
} finally {
    Remove-Item Env:TWIGGY_REVIEW_TARGET -ErrorAction SilentlyContinue
}
```

## Integration and PostgreSQL findings

- All 14 ORM mappers configured. The exact table set matches shared Base metadata, which Alembic imports through app.models. SessionLocal binds to the shared engine and its URL matches normalized settings. The application, migrations and seed CLI share this configuration. Alembic comparison alone cannot validate trigger behavior.
- FastAPI TestClient entered the real application lifespan and shut down successfully. Startup logging was suppressed to keep connection details private. GET /health returned 200 and ok. GET /ready returned 200 and ready with the actual development connection. Both responses carried request IDs. This was in-process ASGI verification. The existing 503 test mocks a connection failure.
- After changing to an unrelated temporary directory, the default settings and repository-relative seed path still located the same catalogue. A read-only shared session matched every row in the four catalogue tables to the approved JSON projections. Counts were 120 restaurants, 111 open, 9 closed, 3,000 dishes, 120 menus of 25, 768 Jain-friendly, 430 spice zeros, zero orphans, 7 allergens and 3,133 links. No reseed or migration ran during review.
- The PostgreSQL test used random UUIDs, a single outer transaction, statement and lock timeouts and savepoints for expected failures. Mutations targeted synthetic records only. The connection rolled back in a finally block. A subsequent read-only session found none of the four users or the test cart, order or confirmation. No production target, reset, table drop or truncation was used.
- PostgreSQL rejected invalid allergen, mixed-restaurant cart, wrong-owner preview and wrong-owner or wrong-total order references (23503). Duplicate cart, confirmation reuse for a second order and duplicate status failed (23505). Zero quantity, invalid expiry-bound redemption, inconsistent approval flags and cancellation without a timestamp failed (23514).
- PostgreSQL rejected line price updates, line deletion and an order subtotal/fee rewrite that preserved the total. Valid status changes still worked. Dish price returned Decimal. A synthetic order with ₹2,000 subtotal and ₹0.01 tax round-tripped exactly as Decimal("2000.01"). A ₹2,000 preview accepted no extra approval. ₹2,000.01 required it. These are storage tests, independent of future fee computations.

## Open findings by severity

No critical blocker to beginning Phase 2 was observed.

| Severity | Evidence and impact | Recommended correction |
| --- | --- | --- |
| High for deployment | REQUIREMENTS §1.2 requires seed counts. app/db/session.py checks only SELECT 1. Pointing the readiness helper at empty in-memory SQLite reproduced HTTP 200 ready without any tables. | Require expected restaurant and dish counts. Return sanitized 503 for absent or incomplete seed data. Test empty, partial, complete and unreachable databases. |
| Medium | ADR-003 calls for six city fallback coordinates in Phase 1. Profiles can omit coordinates but no centroid mapping was found. | Document and test deterministic coordinates for all six cities and an unknown-city policy before ETA work. |
| Medium | ENG-01 expects Docker packaging. No Dockerfile or Compose file was present. | Add packaging and run a fresh checkout build and smoke test before deployment. No repository history secret scan or container build was performed here. |
| Medium | A synthetic unhandled RuntimeError returned 500 without the supplied request ID in either the response header or error body. The middleware resets its context before the outer handler responds. | Preserve the ID on request state and include it in the 500 header and body. Add a regression assertion alongside the sanitization test. |
| Low | scripts/validate_dataset.py has five findings and tests/test_dataset_integrity.py has three. Total I001 ×2, SIM905 ×4, E501 ×2. Both files fail format check. | Sort imports, replace literal split calls, wrap long lines and format both files in a separate change. |
| Low | tests/test_config.py assumes the checkout directory is named twiggy-genie. Two Starlette deprecations remain. | Compare resolved root locations without asserting the directory name. Update the 422 constant and review TestClient compatibility during dependency maintenance. |

## Architecture assessment and intentionally deferred behavior

| Area | Verified support | Remaining work |
| --- | --- | --- |
| Phase 2 identity | Four distinct evaluation users accepted city-only profiles for veg, jain, eggetarian and nonveg. Nullable address and coordinate pair, exact budget, user allergen links, unique token hash, expiry and revocation fields exist. | Implement fresh user creation per token request, password and token handling, profile validation, bearer resolution and two-user isolation. Foreign keys alone do not scope reads. |
| Search and menu | Structured city, cuisine, availability, coordinate, rating, price, preparation, diet, Jain flag and allergen fields support both tools. | Apply filters, travel time, budget, allergy checks and untrusted-text handling in services. |
| Cart edits and viewing | Unique cart owner, composite restaurant constraints and positive quantities worked. Explicit parent version advance from 1 to 2 succeeded. | Item-only edits do not automatically advance parent version. Atomically update parent on every edit, including removal, then test stale previews. |
| Preview and placement | Owner/cart binding, timezone-aware expiry, redemption window, unique order per confirmation, exact totals and extra approval checks exist. | Lock and revalidate current cart, restaurant, address, amount, live TTL and restrictions. Conditionally redeem once in the placement transaction. A stored redemption timestamp check cannot establish current validity or human consent. |
| Tracking and cancellation | PLACED and CANCELLED events, cancellation timestamp and unique status per order worked. | Implement legal progression, cutoff and terminal-state behavior. Prevent later line additions, verify line sums and define event ordering when timestamps tie. |

The eight MCP operations have underlying storage support. Endpoint availability, user authorization, agent behavior and actual checkout remain unverified. Use a disposable PostgreSQL database for competing committed checkouts, stale concurrent cart edits, empty-database migration and seed failure/retry tests. The rollback-only test proves sequential database constraints and transaction isolation from persistent records. It does not demonstrate two-session race handling or PostgreSQL seed recovery. Existing SQLite tests cover the seed failure path. No score or production readiness is inferred.
