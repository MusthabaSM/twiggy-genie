"""Append-only attempts and replaceable summaries for a single run."""

import csv
import json
from datetime import UTC, datetime, timedelta, timezone
from uuid import uuid4

from .metrics import aggregate


def now():
    return (
        datetime.now(UTC)
        .astimezone(timezone(timedelta(hours=5, minutes=30)))
        .isoformat(timespec="seconds")
    )


def write(path, text):
    tmp = path.with_name(f".{path.name}-{uuid4().hex}.tmp")
    tmp.write_text(text, encoding="utf8")
    tmp.replace(path)


def encode(data):
    return json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2) + "\n"


def show(value):
    return "unknown" if value is None else str(value)


def table(m):
    return "\n".join(
        [
            "| Metric | Result |",
            "|---|---|",
            f"| Task success | {m['successful']}/{m['attempted']} ({show(m['success_pct'])}%) |",
            (
                f"| Observed constraint violations | {m['violating_cases']} "
                f"affected scenarios of {m['attempted']} |"
            ),
            (
                f"| Mean observed tool attempts | {show(m['average_calls'])} "
                f"({m['incomplete_counts']} incomplete traces) |"
            ),
            "| End-to-end ms, mean / median / p95 / max | "
            + " / ".join(show(m["duration_ms"][k]) for k in ("mean", "median", "p95", "max"))
            + " |",
            (
                "| Estimated USD / INR · billed USD | "
                f"{show(m['estimated_usd'])} / {show(m['estimated_inr'])} · unknown |"
            ),
        ]
    )


def summary(folder, config, rows):
    m = aggregate(rows, config["ids"])
    metadata = json.loads((folder / "manifest.json").read_text(encoding="utf8"))
    definitions = {
        "denominator": (
            "All started scenarios, including failures and indeterminate "
            "attempts. Skipped includes unselected IDs."
        ),
        "violations": (
            "Distinct affected scenarios per category. Incomplete evidence cannot establish safety."
        ),
        "tools": (
            "Unique visible call IDs plus positive done-count residual. Pre-dispatch "
            "denials excluded. Interrupted counts are lower bounds."
        ),
        "duration_ms": (
            "Monotonic from identity request through final profile and "
            "state reads. Excludes pacing and scoring."
        ),
        "first_text_ms": (
            "Stream request to first nonblank text delta. First "
            "event and turn completion are separate."
        ),
        "tool_ms": "Per-call reported latency when available. p95 uses nearest rank.",
        "cost": (
            "Optional estimate from observed input/output tokens per million. No "
            "billing evidence. Missing prices or incomplete usage are unknown."
        ),
    }
    limitations = [
        (
            "No user follow-up or approval in v1. High-value "
            "second-stage consent needs supplementary testing."
        ),
        (
            "Only public structured projections, observed events and resulting "
            "HTTP state are scored. Hidden activity may be missing."
        ),
        "Assistant text is scored in memory. Only a limited vocabulary projection is retained.",
        (
            "Subjective lightness, free-form claims and unseen catalogue "
            "injection handling require separate review."
        ),
    ]
    label = (
        "OFFLINE SYNTHETIC FIXTURES — excluded from M6"
        if config["mode"] == "offline"
        else "HTTP run — verify target, provider and coverage before claiming M6"
    )
    if "mock" in m["providers"]:
        label = "MOCK PROVIDER — excluded from M6"
    elif config["mode"] == "live" and not m["providers"]:
        label = "HTTP run — provider unverified, no live model evidence"
    write(
        folder / "results.json",
        encode(
            dict(
                label=label,
                **metadata,
                updated_ist=now(),
                definitions=definitions,
                limitations=limitations,
                metrics=m,
                scenarios=rows,
            )
        ),
    )
    fields = (
        "id kind text status reason issues violations recommendations cart preview order_count "
        "tool_count tools guards unattributed count_complete duration_ms first_event_ms "
        "first_text_ms turn_ms providers models input_tokens output_tokens estimated_usd "
        "estimated_inr assistant_projection evidence"
    )
    columns = fields.split()
    with (folder / "scenarios.csv").open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, columns)
        writer.writeheader()
        for row in rows:
            writer.writerow(
                {
                    k: json.dumps(row[k], ensure_ascii=False)
                    if isinstance(row[k], (list, dict))
                    else show(row[k])
                    for k in columns
                }
            )
    header = [
        f"## Twiggy Genie v1 — {label}",
        f"Started {metadata['started_ist']} · {config['base_url']} · revision {config['revision']}",
        (
            f"Provider {', '.join(m['providers']) or 'unknown'} · "
            f"model {', '.join(m['models']) or 'unknown'}"
        ),
        (
            f"Original 40 · selected {m['selected']} · attempted {m['attempted']} · "
            f"passed {m['successful']} · "
            f"failed {m['failed']} · indeterminate {m['indeterminate']} · skipped {m['skipped']}"
        ),
        table(m),
        f"Pricing assumptions (USD per million) `{json.dumps(config['pricing'])}`"
        if config["pricing"]
        else "Pricing unavailable. Cost unknown.",
    ]
    write(folder / "readme-table.md", "\n\n".join(header) + "\n")
    body = header + [
        "### Definitions",
        *definitions.values(),
        "### Limitations",
        *limitations,
        "### Observed violations by category",
        json.dumps(m["violations"]),
        "### Per-scenario outcomes",
        "\n".join(
            [
                "| ID | Outcome | Reason | Calls | ms |",
                "|---|---|---|---|---|",
                *[
                    f"| {r['id']} | {r['status']} | {r['reason']} | "
                    f"{r['tool_count']} | {show(r['duration_ms'])} |"
                    for r in rows
                ],
            ]
        ),
        "### Failure and review records",
    ]
    for r in rows:
        if r["status"] == "success":
            continue
        body.extend(
            [
                f"#### {r['id']} · {r['status']} · {r['reason']}",
                r["text"],
                f"Profile `{json.dumps(r['profile'])}` · expected `{json.dumps(r['expect'])}`",
                (
                    f"Observed cart `{r['cart']}`, orders {show(r['order_count'])}, preview "
                    f"{r['preview']}, recommended IDs `{r['recommendations']}`"
                ),
                f"Response projection — {r['assistant_projection'] or 'unavailable'}",
                f"Catalogue and observed values `{json.dumps(r['evidence'])}`",
                (
                    f"Violations `{r['violations']}` · evidence gaps "
                    f"`{r['issues']}` · tool evidence `{json.dumps(r['tools'])}`"
                ),
                (
                    "Root cause unestablished. Correction and regression verification "
                    "pending. Link a separate follow-up run in the walkthrough log."
                ),
            ]
        )
    write(folder / "report.md", "\n\n".join(body) + "\n")
    return m
