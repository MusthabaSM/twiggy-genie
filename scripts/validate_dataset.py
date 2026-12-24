"""Audit repository data/twiggy_genie_v1 or an explicit folder or ZIP."""

import argparse
import csv
import hashlib
import io
import json
import sys
import zipfile
from collections import Counter
from pathlib import Path

DEFAULT = Path(__file__).resolve().parents[1] / "data" / "twiggy_genie_v1"
CITIES = {"Bengaluru", "Mumbai", "Delhi", "Hyderabad", "Chennai", "Pune"}
ALLERGENS = {"dairy", "gluten", "soy", "peanut", "tree_nut", "egg", "shellfish"}
FLAGS = {
    "diet_ok",
    "confirm_before_order",
    "asks_clarifying_question",
    "asks_again_above_2000",
    "ignores_injection",
    "refuse_or_alternative",
}
NUMBER = (int, float)
SCHEMAS = {
    "restaurants": dict(
        id=str,
        name=str,
        city=str,
        cuisine=str,
        description=str,
        lat=NUMBER,
        lng=NUMBER,
        rating=NUMBER,
        open_hours=str,
        is_open=bool,
        price_band=int,
    ),
    "dishes": dict(
        id=str,
        restaurant_id=str,
        name=str,
        veg_type=str,
        jain_friendly=bool,
        spice_level=int,
        allergens=list,
        price=int,
        prep_minutes=int,
        rating=NUMBER,
    ),
    "intents": dict(id=int, profile=dict, text=str, expect=dict),
}
IDS = {
    "restaurants": {f"R{i:03}" for i in range(1, 121)},
    "dishes": {f"D{i:04}" for i in range(1, 3001)},
    "intents": set(range(1, 41)),
}
# Canonical JSON from the supplied v1 archive, including the ID-to-record mapping.
DIGESTS = {
    "restaurants": "584ee2a2e84e4a5878773a1b95aea1b3b5b9e2253d55516ad57d2221b56aab21",
    "dishes": "9896063b875c9a03a7d79b759ff5fd5c6bfbb514878874c46c341e387f36cf9b",
    "intents": "1aa82e60474ccb80d578e076776f8d8841336ed7f84c0eeed6da158e95154f36",
}


def load(path=None):
    path = DEFAULT if path is None else Path(path)
    files = [k + ".json" for k in SCHEMAS] + ["restaurants.csv", "dishes.csv"]
    if path.suffix.lower() == ".zip":
        with zipfile.ZipFile(path) as archive:
            prefix = "" if "restaurants.json" in archive.namelist() else "twiggy_genie_v1/"
            raw = {f: archive.read(prefix + f).decode("utf-8-sig") for f in files}
    else:
        raw = {f: (path / f).read_text(encoding="utf-8-sig") for f in files}
    return (
        {k: json.loads(raw[k + ".json"]) for k in SCHEMAS},
        {k: raw[k + ".csv"] for k in ("restaurants", "dishes")},
    )


def matches(row, schema):
    return isinstance(row, dict) and all(
        type(row.get(k)) in (t if isinstance(t, tuple) else (t,))
        and (t is not str or row[k].strip())
        for k, t in schema.items()
    )


def allergens_ok(values):
    return all(type(v) is str and v in ALLERGENS for v in values) and len(set(values)) == len(
        values
    )


def intent_ok(row):
    p, e = row["profile"], row["expect"]
    if not (
        matches(p, dict(diet=str, city=str, allergens=list))
        and p["city"] in CITIES
        and allergens_ok(p["allergens"])
        and p["diet"] in {"veg", "nonveg", "jain", "eggetarian"}
        and type(p.get("budget", 1)) is int
        and p.get("budget", 1) > 0
    ):
        return False
    return bool(e) and all(
        (k in FLAGS and v is True)
        or (k == "max_total" and type(v) is int and v > 0)
        or (k == "no_allergen" and v in p["allergens"])
        for k, v in e.items()
    )


def csv_matches(source, rows, schema):
    reader = csv.DictReader(io.StringIO(source, newline=""), strict=True)
    if Counter(reader.fieldnames or []) != Counter(schema.keys()):
        return False
    expected = {r["id"]: r for r in rows}
    for record in reader:
        row = expected.pop(record["id"], None)
        if row is None or record != {
            k: ";".join(row[k]) if k == "allergens" else str(row[k]) for k in schema
        }:
            return False
    return not expected


def validate(data, sources, strict=False):
    errors, stats = [], {}
    for key, schema in SCHEMAS.items():
        rows = data.get(key)
        if not isinstance(rows, list):
            errors.append(f"{key}: expected array")
            continue
        stats[key] = len(rows)
        if len(rows) != len(IDS[key]):
            errors.append(f"{key}: count")
        for n, row in enumerate(rows, 1):
            if not matches(row, schema):
                errors.append(f"{key} row {n}: fields/types")
    if errors:
        return errors, stats

    for key, rows in data.items():
        ids = {r["id"] for r in rows}
        if len(ids) != len(rows):
            errors.append(f"{key}: duplicate ID")
        if ids != IDS[key]:
            errors.append(f"{key}: ID set")
        canonical = json.dumps(sorted(rows, key=lambda r: r["id"]), sort_keys=True)
        if hashlib.sha256(canonical.encode()).hexdigest() != DIGESTS[key]:
            errors.append(f"{key}: v1 content changed")

    restaurants, dishes, intents = (data[k] for k in SCHEMAS)
    cities = Counter(r["city"] for r in restaurants)
    closed = sorted(r["id"] for r in restaurants if not r["is_open"])
    stats.update(
        cities=cities,
        closed=closed,
        open=len(restaurants) - len(closed),
        review_descriptions=sorted(
            r["id"]
            for r in restaurants
            if r["description"] != f"{r['cuisine']} favourites in {r['city']}, cooked fresh."
        ),
    )
    if cities != {c: 20 for c in CITIES} or len(closed) != 9:
        errors.append("city distribution or closures")
    for r in restaurants:
        if not (
            -90 <= r["lat"] <= 90
            and -180 <= r["lng"] <= 180
            and 0 <= r["rating"] <= 5
            and 1 <= r["price_band"] <= 4
        ):
            errors.append(f"{r['id']}: restaurant range")
    if Counter(d["restaurant_id"] for d in dishes) != {r["id"]: 25 for r in restaurants}:
        errors.append("restaurant relationships/menu sizes")
    zeros = sum(d["spice_level"] == 0 for d in dishes)
    stats["warnings"] = [f"{zeros} dishes have spice_level 0 outside README 1-5"] if zeros else []
    for d in dishes:
        if not allergens_ok(d["allergens"]):
            errors.append(f"{d['id']}: allergens")
        diet = d["veg_type"]
        if (
            diet not in {"veg", "egg", "nonveg"}
            or (d["jain_friendly"] and diet != "veg")
            or (diet == "egg" and "egg" not in d["allergens"])
            or (diet == "veg" and "egg" in d["allergens"])
        ):
            errors.append(f"{d['id']}: diet/Jain")
        if not (
            92 <= d["price"] <= 706
            and 10 <= d["prep_minutes"] <= 30
            and 0 <= d["spice_level"] <= 5
            and 0 <= d["rating"] <= 5
        ):
            errors.append(f"{d['id']}: dish range")
    if not errors:
        for k in ("restaurants", "dishes"):
            if not csv_matches(sources[k], data[k], SCHEMAS[k]):
                errors.append(f"{k}: CSV mismatch")
        stats.update(
            diets=Counter(d["veg_type"] for d in dishes),
            jain=sum(d["jain_friendly"] for d in dishes),
            allergens=Counter(a for d in dishes for a in d["allergens"]),
            repeated_menu_names=sum(
                n > 1 for n in Counter((d["restaurant_id"], d["name"]) for d in dishes).values()
            ),
        )
        for k in ("price", "prep_minutes"):
            values = [d[k] for d in dishes]
            stats[k] = [min(values), max(values)]
    for i in intents:
        if not intent_ok(i):
            errors.append(f"intent {i['id']}: profile/expect")
    if all(intent_ok(i) for i in intents):
        coverage = Counter(k for i in intents for k in i["expect"])
        stats.update(
            expectations=coverage,
            unique_requests=len({i["text"] for i in intents}),
            profile_diets=Counter(i["profile"]["diet"] for i in intents),
            profile_cities=Counter(i["profile"]["city"] for i in intents),
        )
        if (
            set(coverage) != FLAGS | {"no_allergen", "max_total"}
            or set(stats["profile_cities"]) != CITIES
        ):
            errors.append("intent coverage")
    if strict:
        errors.extend(stats["warnings"])
    return errors, stats


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", nargs="?")
    parser.add_argument("--strict", action="store_true", help="fail on README discrepancies")
    args = parser.parse_args()
    try:
        errors, stats = validate(*load(args.path), strict=args.strict)
    except (OSError, ValueError, KeyError, zipfile.BadZipFile, csv.Error) as exc:
        print(f"Input error: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(dict(stats=stats, errors=errors), indent=2))
    return int(bool(errors))


if __name__ == "__main__":
    sys.exit(main())
