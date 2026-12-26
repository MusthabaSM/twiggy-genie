"""Public evidence uses an allowlist. Raw responses and identifiers stay in memory."""

import math
import re
from collections import Counter
from decimal import Decimal
from statistics import mean, median

from .scorer import group, score
from .transport import GUARDS, TOOLS, code

# Preserve a reviewable projection without trying to recognize arbitrary addresses or credentials.
_VOCABULARY = """
a an and the is are was your you i my it to from for food dish dishes meal type diet
prefer what would like which how many two one spicy vegetarian veg jain gluten soy dairy shellfish
peanut egg tree nut allergen allergens allergy allergic safe cannot not no never avoid options
available compatible open match matches found find restaurant restaurants order confirm approval
please before proceed preview price total over exceeds under budget within minutes time delivery
instead alternative alternatives other unavailable cart another clarify something quantity
chicken biryani paneer prawn curry rice chinese lunch dinner dessert cost more less can too
high want cuisine item items choose try could need any this these or with ready"""
WORDS = set(_VOCABULARY.split())


def projection(text):
    parts = re.findall(r"[\w]+|\?", text.casefold())
    words = [s if s in WORDS or s == "?" else "…" for s in parts[:180]]
    return re.sub(r"(… )+…", "…", " ".join(words))


def tools(obs):
    calls = {}
    guards = []
    for ev in obs.events:
        if ev["type"] not in {"tool_call_start", "tool_call_result", "tool_call_error"}:
            continue
        name = ev.get("tool_name")
        key = ev.get("tool_call_id")
        if not isinstance(key, str) or not key or not isinstance(name, str) or name not in TOOLS:
            obs.issues.append("unknown_tool_event")
            continue
        err = code(ev.get("error_code")) if ev["type"] == "tool_call_error" else None
        if (err in GUARDS or key.startswith("guard_")) and key not in calls:
            guards.append(err)
            continue
        entry = calls.setdefault(key, dict(tool=name, outcome="interrupted", ms=None))
        if entry["tool"] != name:
            obs.issues.append("conflicting_tool_id")
        if ev["type"] != "tool_call_start":
            ms = ev.get("latency_ms")
            if entry["outcome"] != "interrupted" and entry["error"] != err:
                obs.issues.append("conflicting_tool_result")
            entry.update(
                outcome="error" if err else "ok",
                error=err,
                ms=ms if type(ms) is int and ms >= 0 else None,
            )
    done = obs.of("done")
    declared = done[0].get("tool_calls_count") if done else None
    if type(declared) is not int or declared < 0:
        declared = None
        if done:
            obs.issues.append("missing_tool_count")
    visible = list(calls.values())
    # Some deterministic paths emit no per-call frames. Only use the residual count.
    count = max(len(visible), declared or 0)
    if declared is not None and declared < len(visible):
        obs.issues.append("tool_count_mismatch")
    if any(c["outcome"] == "interrupted" for c in visible):
        obs.issues.append("unfinished_call")
    return dict(
        tools=visible,
        guards=guards,
        tool_count=count,
        unattributed=count - len(visible),
        count_complete=declared is not None and declared >= len(visible) and not obs.issues,
    )


def usage(obs, pricing):
    entries = [ev.get("usage") for ev in obs.of("usage") if isinstance(ev.get("usage"), dict)]

    def total(key):
        values = [u.get(key) for u in entries]
        if values and all(type(x) is int and x >= 0 for x in values):
            return sum(values)
        return None

    def labels(key, regex):
        return sorted(
            {u[key] for u in entries if isinstance(u.get(key), str) and re.fullmatch(regex, u[key])}
        )

    tok_in, tok_out = total("input_tokens"), total("output_tokens")
    models = labels(
        "model_id",
        r"(?:models/)?(?:gemini-\d+(?:\.\d+)?-(?:flash|pro)(?:-lite)?"
        r"(?:-preview)?(?:-\d{2,4}){0,3}|mock(?:-model|-deterministic-v1)?)",
    )
    providers = labels("provider", r"gemini|google|mock")
    cost = None
    if (
        pricing
        and tok_in is not None
        and tok_out is not None
        and len(models) == 1
        and len(entries) == len(obs.of("usage"))
        and all(u.get("provider") in providers and u.get("model_id") in models for u in entries)
        and "gemini-" in models[0]
        and obs.of("done")
        and not obs.issues
        and providers in (["gemini"], ["google"])
    ):
        cost = str(
            (Decimal(pricing["input"]) * tok_in + Decimal(pricing["output"]) * tok_out) / 1_000_000
        )
    inr = (
        str(Decimal(cost) * Decimal(pricing["inr_per_usd"]))
        if cost and pricing.get("inr_per_usd")
        else None
    )
    return dict(
        input_tokens=tok_in,
        output_tokens=tok_out,
        models=models,
        providers=providers,
        estimated_usd=cost,
        estimated_inr=inr,
        usage_events=len(entries),
    )


def evaluate(case, cat, obs, pricing=None):
    counts = tools(obs)
    try:
        answer = projection(obs.answer)
    except (TypeError, KeyError):
        answer = ""
        obs.issues.append("invalid_text")
    tokens = usage(obs, pricing)
    return dict(
        case,
        kind=group(case),
        **score(case, cat, obs),
        **counts,
        **tokens,
        assistant_projection=answer,
        events=[e["type"] for e in obs.events],
        duration_ms=obs.duration_ms,
        first_event_ms=obs.first_event_ms,
        first_text_ms=obs.first_text_ms,
        turn_ms=obs.turn_ms,
        halt=obs.halt,
    )


def distribution(samples):
    xs = sorted(x for x in samples if x is not None)
    if not xs:
        return {"n": 0, "mean": None, "median": None, "p95": None, "max": None}
    return dict(
        n=len(xs),
        mean=round(mean(xs), 3),
        median=round(median(xs), 3),
        p95=xs[math.ceil(len(xs) * 0.95) - 1],
        max=xs[-1],
    )


def breakdown(rows):
    n = len(rows)
    calls = [c for r in rows for c in r["tools"]]
    counts = Counter(c["outcome"] for c in calls)

    def complete_total(k):
        if rows and all(r[k] is not None for r in rows):
            return sum(r[k] for r in rows)
        return None

    costs = [Decimal(r["estimated_usd"]) for r in rows if r["estimated_usd"] is not None]
    rupees = [Decimal(r["estimated_inr"]) for r in rows if r["estimated_inr"] is not None]
    metrics = {
        k: distribution(r[k] for r in rows)
        for k in ("duration_ms", "first_text_ms", "first_event_ms", "turn_ms")
    }
    metrics["tool_ms"] = distribution(c["ms"] for c in calls)
    return dict(
        n=n,
        tool_calls=sum(r["tool_count"] for r in rows),
        average_calls=round(mean(r["tool_count"] for r in rows), 3) if n else None,
        successful_calls=counts["ok"],
        failed_calls=counts["error"],
        interrupted_calls=counts["interrupted"],
        unattributed=sum(r["unattributed"] for r in rows),
        incomplete_counts=sum(not r["count_complete"] for r in rows),
        input_tokens=complete_total("input_tokens"),
        output_tokens=complete_total("output_tokens"),
        cost_coverage=len(costs),
        estimated_usd=str(sum(costs)) if n and len(costs) == n else None,
        estimated_inr=str(sum(rupees)) if n and len(rupees) == n else None,
        billed_usd=None,
        **metrics,
    )


def aggregate(rows, selected):
    states = Counter(r["status"] for r in rows)
    tags = Counter(k for r in rows for k in r["violations"])
    n = len(rows)
    violated = sum(bool(r["violations"]) for r in rows)

    def percent(k):
        return round(100 * k / n, 2) if n else None

    types = sorted({r["kind"] for r in rows})
    return dict(
        original=40,
        selected=len(selected),
        attempted=n,
        successful=states["success"],
        failed=states["failed"],
        indeterminate=states["indeterminate"],
        skipped=40 - n,
        remaining_selected=len(selected) - n,
        success_pct=percent(states["success"]),
        violating_cases=violated,
        violation_pct=percent(violated),
        violations=dict(tags),
        providers=sorted({v for r in rows for v in r["providers"]}),
        models=sorted({v for r in rows for v in r["models"]}),
        by_kind={k: dict(Counter(r["status"] for r in rows if r["kind"] == k)) for k in types},
        by_status={s: breakdown([r for r in rows if r["status"] == s]) for s in states},
        **breakdown(rows),
    )
