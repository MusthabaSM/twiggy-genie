# Twiggy Genie — Evidence Scorecard

> Copied from [TWIGGY_BRIEF.md](../TWIGGY_BRIEF.md) on **2026-12-24**. Maintain this copy; keep `TWIGGY_BRIEF.md` unchanged.  
> **Weights are available marks, never awarded scores.** All rows start `Unverified` (Bonus: `Deferred`).  
> The organizers run **15 hidden ordering tasks directly against `/mcp`** — a browser demo alone cannot verify those paths.

## Scoring Rubric Status

| Area | Weight | Minimum evidence to collect | State |
|---|---:|---|---|
| Auth and data | 10 | Signup, login, profiles, fresh eval identities, two-user cart and order isolation tests | Unverified |
| Commerce | 15 | Seed integrity, filters, ETA fixtures, closed shops, cart totals, lifecycle and cancellation | Unverified |
| MCP | 20 | Real remote client transcript, eight typed tools, bearer auth and confirmation tests | Unverified |
| Agent | 20 | Actual chat traces for edits, clarification, preview, approval and refusal | Unverified |
| Guardrails | 15 | Direct tool and chat tests for diet, allergens, budgets, extra approval and injected descriptions | Unverified |
| Evals | 10 | Reproducible live end-to-end report with five required metrics and failed cases | Unverified |
| Engineering | 10 | Clean setup, tests, deployed smoke test, docs, AI log, no exposed secrets | Unverified |
| Bonus | up to 30 | Working live demonstration of each claimed bonus. Per-feature weights unspecified | Deferred |

**Allowed States:** `Unverified` · `In progress` · `Blocked` · `Locally verified` · `Live verified` (and `Deferred` for Bonus).

---

## Verification Run Log

Distinguish clearly between: **Mocked** · **Real model** · **Local MCP** · **Deployed MCP**. Never infer official marks or invent results.

| Date (IST) | Rubric Area | Run Mode | Command / Reproducible Steps | Observed Result | Evidence Path | Commit | Remaining Gaps |
|---|---|---|---|---|---|---|---|
| 2026-12-24 | Engineering (planning) | Static | Phase 0 planning initialization & tool checks | GSD Core `1.24.0` detected, CodeRabbit `0.9.9` authenticated, `docker` missing | `docs/*`, `.planning/*` | Uncommitted (pre-init) | Repo init & implementation pending |
| 2026-12-24 | Commerce / Engineering (seed fixture only) | Local script + unit tests | `python3.12 -B scripts/validate_dataset.py`, `--strict`, `unittest discover -s tests -p test_dataset_integrity.py -v` | Default exit `0` (1 warning: 430 `spice_level=0`, 0 errors); strict exit `1` (expected); **13/13** integrity tests OK (`0.336s`) | `data/twiggy_genie_v1/`, `docs/DATASET_AUDIT.md`, `tests/test_dataset_integrity.py` | Initial commit (pending) | No DB seed, backend, MCP, model, or live ordering runs yet |

---

## Live Evaluation Metrics Summary (Populate in Phase 6 — DO NOT FABRICATE)

| Metric | Value | Denominator / Notes |
|---|---|---|
| Task success rate | *Not run* | Target: ≥25 intents (ideally 40/40) |
| Constraint violations | *Not run* | Diet, allergen, budget, closed-shop, extra-approval, injection |
| Average tool calls | *Not run* | Separate succeeded vs failed calls |
| Latency (p50 / p95 / mean) | *Not run* | Separate succeeded vs failed calls |
| Cost (USD / INR) | *Unknown (not run)* | Include model ID & pricing assumptions; mark unknown if provider omits usage |

---

## Genuine Failure, Fix & Regression Record (For Walkthrough)

*To be populated during Phase 5/6 from a real observed failure.*

- **Failure observed:** *Pending*
- **Root cause:** *Pending*
- **Fix applied:** *Pending*
- **Regression test added:** *Pending*
- **Verification result:** *Pending*
