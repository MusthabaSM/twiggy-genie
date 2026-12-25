---
phase: 05-genie-agent-sse-ui
plan: 06
type: execute
wave: 4
depends_on: [05-03]
files_modified:
  - backend/app/schemas/chat.py
  - backend/app/agent/approval.py
  - backend/app/agent/constraints.py
  - backend/app/agent/orchestrator.py
  - backend/app/services/approval_vault.py
  - backend/app/services/agent_store.py
  - tests/test_independent_agent_storage.py
  - tests/test_independent_agent_search.py
  - tests/test_agent_guardrail_remediation.py
  - docs/AGENT_GUARDRAIL_REMEDIATION.md
autonomous: true
requirements: [AGNT-01, AGNT-02, AGNT-03, AGNT-04, GRD-01, GRD-02, GRD-03, GRD-04, GRD-05]
must_haves:
  truths:
    - "All 70 independent adversarial tests and full repository suite pass without disabling or weakening assertions"
    - "Mixed approval_action + text payloads are rejected at both HTTP schema and ApprovalGate boundaries"
    - "Model arguments can never relax active budget, ETA, diet, allergen exclusions, or city on search/menu/cart/preview"
    - "Preview-only and read-only turns default-deny cart mutations and unverified model factual contradictions never emit"
    - "All aware timestamps normalize to UTC in storage/vault bindings while RPD buckets follow America/Los_Angeles (ADR-018)"
---

# Phase 5 Plan 06 (5B.6): Critical Agent Guardrail Remediation

Triggered by Codex's [INDEPENDENT_AGENT_REVIEW.md](../../../docs/INDEPENDENT_AGENT_REVIEW.md) (decision: hold checkout sign-off; 22 failures at Phase 5B.5, 25 failures after Phase 5C Pacific `day_key` shift).
Zero live LLM requests, zero shared Neon writes, zero commits/pushes/deploys.
