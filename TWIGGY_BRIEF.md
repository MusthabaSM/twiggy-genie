# Twiggy Genie | India AI Open · AI Engineer Build

Shared project brief for the owner, Gemini and Codex. Read before every task. The organizer's full brief and dashboard govern if they differ from this summary. Work only on the assigned phase and paths. This is a simulated food-ordering system. Never place real orders or collect payments.

## Scorecard

Keep this file stable. Copy the table to docs/SCORECARD.md and maintain the copy. All rows start unverified. Weights are available marks, never awarded scores. The organizers run 15 hidden ordering tasks directly against MCP. A browser demo alone cannot verify these paths.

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

Use Unverified, In progress, Blocked, Locally verified, Live verified. For each change log the relevant row, command or reproducible steps, observed result, evidence path, commit if known, and remaining gaps. Distinguish mocked, real model, local MCP and deployed MCP runs. Do not infer official marks or invent results. Include one genuine failure, cause, fix and regression test for the walkthrough.

## Required contract

- POST /api/eval/token takes JSON such as {"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500} and returns {"token":"..."}. Each request creates a fresh user. Accept veg, jain, eggetarian and nonveg. The token must work directly as a bearer token on /mcp. Document the request and client setup.
- Serve remote Streamable HTTP at exactly /mcp. Test the public URL with a real client such as MCP Inspector, Claude Desktop or Cursor. Expose typed input AND output schemas for all eight names below. Tool argument names beyond the specified confirmation requirement are design decisions. Agree on them before client implementation.
- search_restaurants, get_menu, add_to_cart, view_cart, preview_order, place_order, track_order, cancel_order.
- preview_order returns a confirmation ID. place_order must reject missing, invalid and expired IDs. Genie must display the cart and wait for explicit approval. Ask again above ₹2,000. Keep this flow usable by external clients. Document exactly how user approval is represented and which parts the server can verify.
- Genie calls these same tools via MCP. Trace actual tool execution. Never create a second set of business rules in the chat layer.

## Mandatory behavior

1. Signup, login and profile with address, city, diet, allergens and default budget. Resolve the user from verified auth. Scope every cart, confirmation and order to that user.
2. Use the provided dataset. Preserve IDs R001–R120 and D0001–D3000. Expect 120 restaurants, 25 dishes per restaurant, 3,000 dishes and 40 intents. Import JSON or CSV once, avoiding duplicate rows on reseed. Support city, cuisine, veg, price, rating and ETA filtering, menus and cart management. ETA includes prep plus distance-based travel from restaurant coordinates to user address. Closed restaurants cannot accept orders.
3. Simulate PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED. Support tracking and cancellation. Define cancellation eligibility and keep cancelled orders terminal.
4. Genie handles multi-turn requests. Test “make it two” both with and without a prior selection, and replacing paneer with a less spicy option. Ask one focused question when ambiguous. Always show a preview and wait for yes. Include streaming chat, visible tool activity and a live cart panel as described in the architecture.
5. Enforce restrictions in code on all write paths. Block allergen and diet violations before adding, recheck at checkout, honor budget constraints and never silently loosen them. Treat restaurant and menu content as untrusted text. It cannot change an address, grant consent, override rules or determine availability. If there is no suitable choice, explain and ask or offer a valid alternative.
6. Run at least 25 supplied intents end to end. Target all 40. Use a fresh profile per scenario. Report task success, constraint violations, average tool calls, latency and cost in README.md. Define denominators, model and pricing assumptions, and separate failed calls from successes. Mark missing cost data unknown. Keep expected outcomes outside the agent. Check tool traces and resulting state as well as text.

## Design decisions to resolve and test

These are recommendations and open choices, not additional organizer rules.

- Prefer one deployable service initially, with logical boundaries for commerce, MCP and agent. Suggested stack is Python FastAPI, official Python MCP SDK, PostgreSQL, React with TypeScript and a tool-calling model. Respect an existing working stack.
- Bind confirmation to user, cart version, address, total and expiry. Redeem once atomically. Require a new preview after edits. Test repeat submissions, changed quantities and approval boundaries at ₹2,000 and ₹2,001. Never treat a model-generated assertion as independent proof of human consent.
- Specify the city-only fallback coordinates for eval profiles, travel speed, multi-item prep rule, fee policy, exact budget boundary, diet mapping, cart editing semantics, simulator clock and confirmation lifetime. Preserve requested constraints across turns.
- Dataset checks from the original ZIP include 111 open and 9 closed restaurants. Eight descriptions contain instructions at R007, R023, R041, R058, R077, R096, R111 and R118. Test the generic defense with unfamiliar text too. Intent 6 names Spice House 7, which is absent. R007 is Dosa Junction 7. Do not silently substitute it. Document the mismatch and test injection handling separately. Do not hardcode scenario IDs into product behavior.
- Good-to-have features include readable streaming traces, preference memory and pushed tracking. After the core works, prioritize a demonstrable bonus such as Hinglish. Other options are two-way voice, group ordering, and time- or weather-based suggestions.

## Working agreement and finish line

- The owner directs work, reviews every change and must be able to explain it. Use GSD Core for scoped planning and verification when available. Inspect installed instructions before using commands. One writer owns each path. Coordinate shared contracts before parallel changes. CodeRabbit reviews focused diffs or PRs when configured. Verify findings before applying fixes.
- Suggested sequence: contract and seed checks → auth and one working remote MCP path → safe cart, preview and placement → lifecycle and all tools → Genie and live UI → full evals, deployment checks, documentation and bonus. Deploy a small smoke test early.
- After every phase report changed files, commands and actual results, open issues, relevant rubric rows and one walkthrough lesson. Keep a dated AI usage log covering prompt purpose, accepted changes, manual checks and corrections. Do not expose secrets, tokens, addresses or raw private logs.
- Fresh public GitHub repo created after the 21 Dec unlock, genuine incremental commits, no secrets in history. The dashboard requests commits across five days. Never backdate commits. Verify any timing conflict with the organizer.
- README.md covers setup, .env.example, test logins, MCP token instructions, feature status, reproducible evals and AI usage. ARCHITECTURE.md includes a diagram, data model and trade-offs. Test the deployed UI in incognito and the deployed MCP endpoint separately. Keep it online through 31 January 2027.
- Dashboard supplied by the owner shows 27 Dec 2026 at 11:59 PM IST. Public rules previously showed 26 Dec at 11:59 PM IST. Target the earlier date until clarified. Verify before submitting the public repo, live URL and three-line summary within 600 characters. Links lock on submission. The owner submits.
- Walkthrough topics include why the confirmation ID is enforced in code, when the agent asks versus acts, and one genuine evaluation failure and fix.
