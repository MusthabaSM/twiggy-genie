"""Insert only missing v1 rows. Fail closed on any source or database drift."""

import hashlib
import json
from decimal import Decimal
from pathlib import Path

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.models import Allergen, Dish, DishAllergen, Restaurant

DATA = Path(__file__).resolve().parents[3] / "data" / "twiggy_genie_v1"
# Canonical v1 JSON fingerprints from the independent Phase 0 audit.
DIGESTS = {
    "restaurants": "584ee2a2e84e4a5878773a1b95aea1b3b5b9e2253d55516ad57d2221b56aab21",
    "dishes": "9896063b875c9a03a7d79b759ff5fd5c6bfbb514878874c46c341e387f36cf9b",
}


def read_rows(directory: Path, name: str) -> list[dict]:
    raw = (directory / f"{name}.json").read_text(encoding="utf-8-sig")
    canonical = json.dumps(sorted(json.loads(raw), key=lambda r: r["id"]), sort_keys=True)
    if hashlib.sha256(canonical.encode()).hexdigest() != DIGESTS[name]:
        raise ValueError(f"{name} does not match approved v1")
    return json.loads(raw, parse_float=Decimal)


def catalogue(directory: Path):
    shops = read_rows(directory, "restaurants")
    dishes = read_rows(directory, "dishes")
    links = [dict(dish_id=d["id"], allergen_code=a) for d in dishes for a in d.pop("allergens")]
    codes = [dict(code=c) for c in sorted({r["allergen_code"] for r in links})]
    return [(Restaurant, shops), (Allergen, codes), (Dish, dishes), (DishAllergen, links)]


def snapshot(session: Session, table):
    return {tuple(row) for row in session.execute(select(table))}


def counts(session: Session) -> dict:
    def count(model, *filters):
        return session.scalar(select(func.count()).select_from(model).where(*filters))

    menus = (
        select(func.count().label("size"))
        .group_by(Restaurant.id)
        .select_from(Dish)
        .join(Restaurant, Restaurant.id == Dish.restaurant_id)
        .subquery()
    )
    return dict(
        restaurants=count(Restaurant),
        dishes=count(Dish),
        menus_of_25=session.scalar(
            select(func.count()).select_from(menus).where(menus.c.size == 25)
        ),
        open=count(Restaurant, Restaurant.is_open),
        closed=count(Restaurant, ~Restaurant.is_open),
        jain=count(Dish, Dish.jain_friendly),
        spice_zero=count(Dish, Dish.spice_level == 0),
        orphans=count(Dish, ~Dish.restaurant_id.in_(select(Restaurant.id))),
        allergens=count(Allergen),
        links=count(DishAllergen),
    )


def seed_database(session: Session, directory: Path = DATA) -> dict:
    """Own the transaction on a fresh session. Never overwrite changed rows."""
    sources = catalogue(directory)
    inserted = {}
    with session.begin():
        if session.get_bind().dialect.name == "postgresql":
            session.execute(
                text(
                    "LOCK TABLE restaurants, allergens, dishes, dish_allergens "
                    "IN SHARE ROW EXCLUSIVE MODE"
                )
            )
        for model, rows in sources:
            table = model.__table__
            before = snapshot(session, table)
            expected = {tuple(r[c.name] for c in table.columns): r for r in rows}
            if before.difference(expected):
                raise ValueError(f"Unexpected existing rows in {table.name}")
            missing = [r for key, r in expected.items() if key not in before]
            inserted[table.name] = len(missing)
            for start in range(0, len(missing), 500):
                session.execute(table.insert().values(missing[start : start + 500]))
            if snapshot(session, table) != expected.keys():
                raise ValueError(f"Verification failed for {table.name}")
        result = counts(session)
        if result != dict(
            restaurants=120,
            dishes=3000,
            menus_of_25=120,
            open=111,
            closed=9,
            jain=768,
            spice_zero=430,
            orphans=0,
            allergens=7,
            links=3133,
        ):
            raise ValueError("Unexpected v1 counts")
    return {"inserted": inserted, "verified": result}
