"""Reproducible India AI Open M6 runner. Default mode validates inputs without HTTP."""

import argparse
import hashlib
import json
import math
import re
import time
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from .catalogue import HASHES, ROOT, Catalogue, load_cases
from .metrics import evaluate
from .offline import Fixture
from .report import encode, now, summary, write
from .scorer import Rules
from .transport import Observation, execute

RUNS = ROOT / "docs/evaluations/runs"


def arguments(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("dry-run", "offline", "live"), default="dry-run")
    parser.add_argument(
        "--confirm-live",
        action="store_true",
        help="Authorize actual HTTP and possible model usage for this invocation",
    )
    parser.add_argument(
        "--base-url", help="HTTPS backend origin or loopback HTTP, without credentials"
    )
    parser.add_argument(
        "--revision", default="unknown", help="Tested backend commit, 7 to 40 hex characters"
    )
    pick = parser.add_mutually_exclusive_group()
    pick.add_argument("--ids", help="Comma-separated original IDs, in desired order")
    pick.add_argument("--limit", type=int, help="First N original scenarios (default all 40)")
    parser.add_argument(
        "--timeout", type=float, default=150, help="HTTP operation timeout in seconds"
    )
    parser.add_argument(
        "--pace", type=float, help="Seconds between serial scenarios (default live 45, offline 0)"
    )
    parser.add_argument("--run", help="New run folder name under docs/evaluations/runs")
    parser.add_argument(
        "--resume", help="Existing run name. Repeat the same mode, target and selection"
    )
    parser.add_argument("--input-usd", help="Assumed USD per million input tokens")
    parser.add_argument("--output-usd", help="Assumed USD per million output tokens")
    parser.add_argument("--pricing-date", help="Date rates verified, YYYY-MM-DD")
    parser.add_argument(
        "--pricing-source", help="Public pricing reference label, letters, spaces and hyphens"
    )
    parser.add_argument("--inr-per-usd", help="Optional conversion assumption for INR estimates")
    a = parser.parse_args(argv)
    if a.resume and a.run:
        parser.error("Choose --run or --resume")
    if a.mode == "dry-run" and (a.run or a.resume):
        parser.error("Dry runs do not write or resume reports")
    name = a.resume or a.run or f"{a.mode}-{time.time_ns()}"
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,72}", name):
        parser.error("Use a simple run name")
    if a.mode == "live":
        if not a.confirm_live or not a.base_url:
            parser.error("Live HTTP requires --confirm-live and --base-url")
        u = urlsplit(a.base_url)
        if (
            not u.hostname
            or u.username is not None
            or u.password is not None
            or u.query
            or u.fragment
            or u.path not in ("", "/")
            or not re.fullmatch(r"[a-zA-Z0-9.\-:\[\]]+", u.netloc)
        ):
            parser.error("Use a clean backend origin")
        if u.scheme != "https" and not (
            u.scheme == "http" and u.hostname in {"localhost", "127.0.0.1", "::1"}
        ):
            parser.error("Use HTTPS outside loopback")
        base = a.base_url.rstrip("/")
    else:
        if a.base_url or a.confirm_live:
            parser.error("Only live mode accepts a backend or confirmation")
        base = "https://fixture.invalid"
    if a.revision != "unknown" and not re.fullmatch(r"[0-9a-fA-F]{7,40}", a.revision):
        parser.error("Invalid revision")
    pace = a.pace if a.pace is not None else (45 if a.mode == "live" else 0)
    if not math.isfinite(pace) or not math.isfinite(a.timeout) or pace < 0 or a.timeout <= 0:
        parser.error("Require finite pace >=0 and timeout >0")
    pricing = None
    if any(
        x is not None
        for x in (a.input_usd, a.output_usd, a.pricing_date, a.pricing_source, a.inr_per_usd)
    ):
        if not all(
            re.fullmatch(r"\d{1,5}(?:\.\d{1,9})?", v or "") for v in [a.input_usd, a.output_usd]
        ) or not re.fullmatch(r"[A-Za-z -]{2,60}", a.pricing_source or ""):
            parser.error("Supply both nonnegative decimal rates, date and public pricing source")
        try:
            date.fromisoformat(a.pricing_date or "")
        except ValueError:
            parser.error("Supply --pricing-date YYYY-MM-DD")
        if a.inr_per_usd is not None and (
            not re.fullmatch(r"\d{1,5}(?:\.\d{1,9})?", a.inr_per_usd) or float(a.inr_per_usd) <= 0
        ):
            parser.error("Supply a positive decimal for INR per USD")
        pricing = dict(
            input=a.input_usd,
            output=a.output_usd,
            source=a.pricing_source,
            date=a.pricing_date,
            inr_per_usd=a.inr_per_usd,
        )
    if a.ids is not None:
        try:
            ids = list(map(int, a.ids.split(",")))
        except ValueError:
            parser.error("Expected comma-separated IDs")
    else:
        if a.limit is not None and not 1 <= a.limit <= 40:
            parser.error("--limit must be 1 to 40")
        ids = list(range(1, (a.limit or 40) + 1))
    if len(ids) != len(set(ids)) or not set(ids) <= set(range(1, 41)):
        parser.error("Select unique IDs from 1 to 40")
    config = dict(
        mode=a.mode,
        ids=ids,
        base_url=base,
        revision=a.revision,
        timeout=a.timeout,
        pace=pace,
        pricing=pricing,
    )
    return config, name, bool(a.resume)


def run(config, folder, resume, cases, cat, client):
    manifest = folder / "manifest.json"
    source = hashlib.sha256()
    for path in sorted(Path(__file__).parent.glob("*.py")):
        source.update(path.read_bytes())
    settings = dict(
        config=config, dataset="twiggy_genie_v1", sha256=HASHES, runner_sha256=source.hexdigest()
    )
    if resume:
        saved = json.loads(manifest.read_text(encoding="utf8"))
        if any(saved.get(k) != v for k, v in settings.items()):
            raise ValueError("Resume settings mismatch")
    else:
        folder.mkdir(parents=True, exist_ok=False)
        write(manifest, encode(dict(**settings, started_ist=now())))
    rows = []
    users, conversations = set(), set()
    first = True
    for case in cases:
        key = case["id"]
        marker = folder / f"{key:02}.started"
        path = folder / f"{key:02}.json"
        if path.exists():
            rows.append(json.loads(path.read_text(encoding="utf8")))
            continue
        if marker.exists():
            obs = Observation(issues=["interrupted_before_checkpoint"])
        else:
            if not first:
                time.sleep(config["pace"])
            first = False
            with marker.open("x", encoding="utf8") as stream:
                stream.write(now())
            try:
                obs = execute(client, case["profile"], case["text"], users, conversations)
                if config["mode"] == "live" and any(
                    ev.get("usage", {}).get("provider") == "mock"
                    for ev in obs.of("usage")
                    if isinstance(ev.get("usage"), dict)
                ):
                    obs.issues.append("mock_provider")
                    obs.halt = True
            except KeyboardInterrupt:
                obs = Observation(issues=["operator_interrupt"], halt=True)
        row = evaluate(case, cat, obs, config["pricing"])
        row["started_ist"] = marker.read_text(encoding="utf8")
        write(path, encode(row))
        rows.append(row)
        summary(folder, config, rows)
        print(f"ID {key:02}  {row['status']}  {row['reason']}")
        if obs.halt:
            break
    return summary(folder, config, rows)


def main(argv=None):
    config, name, resume = arguments(argv)
    cases = load_cases()
    cat = Catalogue()
    chosen = [cases[i - 1] for i in config["ids"]]
    print(
        f"v1 validated: {len(cases)} scenarios, "
        f"{len({c['text'] for c in cases})} distinct utterances, {len(chosen)} selected"
    )
    if config["mode"] == "dry-run":
        for case in chosen:
            rules = Rules(case, cat)
            print(f"{case['id']:02} {rules.kind} {case['profile']['city']} cap={rules.cap}")
        print("Dry run only. No HTTP or model calls.")
        return 0
    offline = config["mode"] == "offline"
    print(
        "OFFLINE synthetic fixtures only"
        if offline
        else "LIVE HTTP requested. Check provider evidence."
    )
    folder = RUNS / name
    print(f"Run {name}")
    with httpx.Client(
        transport=httpx.MockTransport(Fixture()) if offline else None,
        base_url=config["base_url"],
        timeout=config["timeout"],
        trust_env=False,
        follow_redirects=False,
    ) as client:
        result = run(config, folder, resume, chosen, cat, client)
    print(
        f"Reports in {folder.relative_to(ROOT)}. Attempted {result['attempted']} of {len(chosen)}."
    )
    if result["remaining_selected"] or result["incomplete_counts"]:
        return 2
    if not offline and (result["failed"] or result["indeterminate"]):
        return 1
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print("Interrupted. Resume with the same settings and run name.")
        raise SystemExit(130) from None
    except (ValueError, OSError, httpx.HTTPError) as error:
        print(f"Evaluation stopped ({type(error).__name__}). Check inputs and resume settings.")
        raise SystemExit(2) from None
