"""Pinned public inputs and an independent catalogue oracle."""

import hashlib
import json
import math
from collections import Counter
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "data/twiggy_genie_v1"
HASHES = {
    "restaurants": "4b5456c2fc5d90e8f641a93bf0ed376503597e3eab25f3b7b5b1142235eaed08",
    "dishes": "c83e1dea36bc499cc46e5b01205694a7c3315d16720ab6caea08b3ed15b15c23",
    "intents": "9135aee90a94cc974c912253203610d96d07e3c94f9afa4b1b42bd012df0a2bc",
}


def read(name):
    raw = (DATA / f"{name}.json").read_bytes()
    if hashlib.sha256(raw).hexdigest() != HASHES[name]:
        raise ValueError(f"Original v1 {name} digest mismatch")
    return json.loads(raw)


def load_cases():
    rows = read("intents")
    if [s["id"] for s in rows] != list(range(1, 41)):
        raise ValueError("Expected original IDs 1 through 40")
    return rows


class Catalogue:
    def __init__(self):
        self.shops = {s["id"]: s for s in read("restaurants")}
        self.dishes = {d["id"]: d for d in read("dishes")}
        counts = Counter(d["restaurant_id"] for d in self.dishes.values())
        if counts != Counter(dict.fromkeys(self.shops, 25)) or len(self.shops) != 120:
            raise ValueError("Unexpected catalogue relationships")
        self.travel = {}
        for key, shop in self.shops.items():
            city = [s for s in self.shops.values() if s["city"] == shop["city"]]
            lat, lng = [round(sum(s[k] for s in city) / len(city), 4) for k in ("lat", "lng")]
            a, b = map(math.radians, (lat, shop["lat"]))
            c = math.radians(lng - shop["lng"])
            cosine = math.sin(a) * math.sin(b) + math.cos(a) * math.cos(b) * math.cos(c)
            self.travel[key] = math.ceil(math.acos(max(-1, min(1, cosine))) * 6371 * 1.3 * 60 / 25)
        if any(s["name"].casefold() == "spice house 7" for s in self.shops.values()):
            raise ValueError("Missing-restaurant case needs review")

    def basket(self, lines):
        # lines are pairs of public dish IDs and integer counts
        amount = sum(Decimal(str(self.dishes[key]["price"])) * qty for key, qty in lines)
        prep = max(self.dishes[key]["prep_minutes"] for key, _ in lines)
        eta = (
            prep
            + min(20, 2 * (sum(q for _, q in lines) - 1))
            + self.travel[self.dishes[lines[0][0]]["restaurant_id"]]
        )
        return amount, eta
