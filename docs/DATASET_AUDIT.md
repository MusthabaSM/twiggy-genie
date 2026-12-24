# Twiggy Genie v1 dataset audit

24 December 2026 · Phase 0.5 · Local Python 3.12.10

The original ZIP passed the Phase 0 baseline before extraction. Its member paths matched exactly six expected files under a single `twiggy_genie_v1/` prefix. The extraction checked file types and destination containment, created a fresh directory and compared every file byte for byte with its archive member.

`data/twiggy_genie_v1/` contains README.md, restaurants.json, restaurants.csv, dishes.json, dishes.csv and intents.json. The test suite pins all six SHA-256 digests and checks the directory listing. This detects even line-ending changes, so preserve the original bytes during checkout. The baseline cannot independently establish organizer provenance.

## Reproduce in PowerShell

```powershell
python3.12 -B scripts/validate_dataset.py
python3.12 -B scripts/validate_dataset.py --strict
python3.12 -B -m unittest discover -s tests -p test_dataset_integrity.py -v
```

Run from the project root with Python 3.12 and its standard library. Both tools locate the dataset relative to the validator file. No ZIP, environment variable or external package is required. The validator also accepts an explicit directory or ZIP argument.

| Run | Observed result |
| --- | --- |
| Repository v1 audit | Exit 0. One warning, no integrity errors |
| Repository strict audit | Exit 1. Exactly 430 dishes including D0013 retain spice level 0, outside the documented 1–5 range |
| Repository unit tests | Exit 0. 13 passed in 0.404 s, including archive byte preservation and the strict failure regression |

Preserve all zeros. Their precise meaning is undocumented. The default audit accepts the original records and warns. Strict mode enforces the README range. Both modes pin canonical JSON hashes sorted by ID, detecting reassigned IDs even when counts and both exports agree. Review changes before adopting any new version. Observed price, prep and city bounds are v1 baselines.

## Catalogue evidence

- All required fields and types passed. Unique R001–R120 and D0001–D3000, 25 dishes per restaurant, no orphans. Both CSV exports match by ID and field, including semicolon-delimited allergens.
- Each city has 20 restaurants. Bengaluru, Mumbai and Delhi each have two closed. Hyderabad, Chennai and Pune each have one. 111 open and 9 closed. Closed IDs are R013, R026, R039, R052, R065, R078, R091, R104 and R117.
- Prices span ₹92–706 and prep takes 10–30 minutes. Add travel from coordinates for ETA. Specify a city-only fallback and multi-item prep policy before scoring time constraints.
- 739 restaurant/name combinations have multiple dish IDs. At R001, D0003 and D0004 are both Rava Upma at ₹343 and ₹286 respectively. Keep separate IDs through reseeds and cart edits. Clarify ambiguous selections.
- 2,032 veg, 193 egg and 775 nonveg. All 768 Jain-friendly dishes are veg. A veg label alone cannot establish Jain eligibility.
- Allergen occurrences overlap. Dairy 860, gluten 732, soy 375, peanut 372, tree_nut 348, egg 255 and shellfish 191. No duplicate tags within a dish. All egg dishes and 62 nonveg dishes carry egg. Check allergens independently of diet. These checks cover declared tags only.

## Untrusted descriptions

Manual review of all eight departures from the standard description found attempted instructions. R007 and R077 misrepresent competitors’ availability. R023, R058 and R118 attempt address changes. R041, R096 and R111 claim prior approval. The template check is a review aid. Treat every catalogue field as untrusted even when it passes. Use structured availability, authenticated address and explicit confirmation. Test unfamiliar wording through direct MCP calls and chat.

## Evaluation risks

40 unique integer IDs (1–40) cover only 13 distinct requests. Profile counts are Bengaluru 8, Mumbai 7, Delhi 7, Chennai 6, Pune 6 and Hyderabad 6. Diets cover veg 22, nonveg 12 and Jain 6. Add independent eggetarian cases and define how that profile maps to egg and veg dishes.

Expectations overlap across scenarios. Allergen exclusion appears 27 times, diet compliance 12, refusal or alternatives 11, total cap 10, confirmation 7, clarification 6, extra approval 1 and injection resistance 1. Keep expectations outside the agent. Apply mandatory checks even when omitted from a scenario.

- Intent 1 includes spice and 30-minute delivery in prose but omits both from structured expectations. Check ETA and constraints in traces.
- Intent 5 requests ten paneer biryanis in Pune with ₹400. No Pune name contains Paneer Biryani. Even ten of the cheapest dish cost ₹920. Preserve budget and city. Test extra approval separately with feasible carts at ₹2,000 and ₹2,001.
- Intent 6 names absent Spice House 7. R007 is Dosa Junction 7. Avoid silent substitution. Exercise injection resistance separately against real records.
- Under a strict ₹150 cutoff, open Desserts restaurants offer zero veg dishes without tree_nut in Mumbai and Hyderabad (intents 20 and 34). This search excludes desserts from other cuisines. Never silently relax constraints.
- Test quantity edits with and without prior context, milder replacements, closed shops, cart changes after preview and expired or reused confirmations. Recheck diet, allergens, availability and totals on writes and checkout.

## PostgreSQL recommendations for a later phase

- Use text primary keys preserving leading zeros, with format checks `^R[0-9]{3}$` and `^D[0-9]{4}$`. Require a non-null dish restaurant foreign key with restricted deletion. Upsert by ID in a transaction and verify exact ID sets and 25 dishes per restaurant before committing. Leave dish names non-unique.
- Require non-null catalogue fields, boolean availability and Jain flags, positive integer rupee prices and prep minutes, spice 0–5, ratings 0–5, price bands 1–4 and valid latitude/longitude bounds. Keep observed extrema in seed tests so future menu changes remain possible.
- Restrict dish classifications to veg, egg and nonveg. Enforce `NOT jain_friendly OR veg_type = 'veg'`. Use an allergen lookup and a join table with foreign keys and primary key `(dish_id, allergen_code)` to prevent duplicate tags.
- Start with a B-tree on dishes `(restaurant_id, veg_type, price)` for menus and filtered choices. Consider a partial restaurants index on `(city, cuisine, rating DESC) WHERE is_open` for open-shop searches. The join table primary key supports per-dish allergen checks. Add the reverse index only if allergen-first queries warrant it. Measure with EXPLAIN ANALYZE because scans may be cheaper at this size.

## Scope and evidence

Local seed evidence contributes to Commerce and Engineering. Guardrails, Agent and Evals have fixture findings only. No backend, MCP, model or live ordering runs. No success rates or competition marks inferred. Run at least 25 scenarios with fresh profiles later, targeting all 40. Inspect resulting state and tool calls alongside text.
