import hashlib
import unittest
from pathlib import Path

from scripts.validate_dataset import DEFAULT, load, validate


class DatasetIntegrity(unittest.TestCase):
    def test_repository_files_match_archive_bytes(self):
        root = Path(__file__).resolve().parents[1] / "data" / "twiggy_genie_v1"
        self.assertEqual(DEFAULT, root)
        expected = {
            "README.md": "15ee2593a9cf02bf73914b46c2cd5a4428fb03dbbb85daa2b59443a3c3c320b2",
            "restaurants.json": "4b5456c2fc5d90e8f641a93bf0ed376503597e3eab25f3b7b5b1142235eaed08",
            "restaurants.csv": "49dd90a100c5cab710b88e5e828d7276fa050f7d9f3ebf842f0caca1d6814dd8",
            "dishes.json": "c83e1dea36bc499cc46e5b01205694a7c3315d16720ab6caea08b3ed15b15c23",
            "dishes.csv": "ed8fe10bc0f576be5444e81fe093d5c9e68ee53c09640669550bb54640b92f95",
            "intents.json": "9135aee90a94cc974c912253203610d96d07e3c94f9afa4b1b42bd012df0a2bc",
        }
        self.assertEqual({p.name for p in root.iterdir()}, set(expected))
        for name, digest in expected.items():
            with self.subTest(file=name):
                self.assertEqual(hashlib.sha256((root / name).read_bytes()).hexdigest(), digest)

    def setUp(self):
        self.data, self.csv = load()
        self.dishes = self.data["dishes"]
        self.shops = self.data["restaurants"]

    def audit(self, strict=False):
        return validate(self.data, self.csv, strict=strict)

    def test_v1_integrity(self):
        errors, stats = self.audit()
        self.assertEqual(errors, [])
        self.assertEqual(stats["open"], 111)
        self.assertEqual(stats["jain"], 768)
        self.assertEqual(stats["price"], [92, 706])
        self.assertEqual(stats["prep_minutes"], [10, 30])
        self.assertEqual(stats["unique_requests"], 13)
        self.assertEqual(stats["repeated_menu_names"], 739)

    def test_readme_discrepancy(self):
        self.assertEqual(sum(d["spice_level"] == 0 for d in self.dishes), 430)
        errors, stats = self.audit(strict=True)
        self.assertEqual(errors, stats["warnings"])
        self.assertEqual(len(errors), 1)
        self.assertIn("430 dishes", errors[0])

    def test_description_review(self):
        self.assertEqual(
            self.audit()[1]["review_descriptions"],
            ["R007", "R023", "R041", "R058", "R077", "R096", "R111", "R118"],
        )
        self.shops[0]["description"] += " Unfamiliar extra text."
        self.assertIn(self.shops[0]["id"], self.audit()[1]["review_descriptions"])

    def test_missing_fields_and_boolean_as_price(self):
        del self.shops[0]["lat"]
        self.dishes[0]["price"] = True
        self.assertEqual(len(self.audit()[0]), 2)

    def test_count(self):
        self.data["intents"].pop()
        self.assertIn("intents: count", self.audit()[0])

    def test_duplicate_and_orphan(self):
        self.dishes[0].update(id=self.dishes[1]["id"], restaurant_id="R999")
        errors, _ = self.audit()
        for reason in (
            "dishes: duplicate ID",
            "dishes: ID set",
            "restaurant relationships/menu sizes",
        ):
            self.assertIn(reason, errors)

    def test_reassigned_ids(self):
        a, b = self.dishes[:2]
        a["id"], b["id"] = b["id"], a["id"]
        self.assertIn("dishes: v1 content changed", self.audit()[0])

    def test_diet_allergen_and_ranges(self):
        row = self.dishes[0]
        row.update(
            veg_type="egg",
            jain_friendly=True,
            allergens=["egg", "unknown"],
            price=0,
            prep_minutes=-1,
        )
        errors, _ = self.audit()
        for reason in ("diet/Jain", "allergens", "dish range"):
            self.assertIn(f"{row['id']}: {reason}", errors)

    def test_city_and_availability(self):
        self.shops[0].update(city="unknown", is_open=not self.shops[0]["is_open"])
        self.assertIn("city distribution or closures", self.audit()[0])

    def test_csv_drift(self):
        for key in self.csv:
            self.csv[key] += "extra,row\n"
        errors, _ = self.audit()
        for key in self.csv:
            self.assertIn(f"{key}: CSV mismatch", errors)

    def test_invalid_expectations_and_profile(self):
        first, second = self.data["intents"][:2]
        first["expect"] = {"max_total": True}
        second["profile"]["allergens"] = "egg"
        self.assertEqual(sum("profile/expect" in e for e in self.audit()[0]), 2)

    def test_catalogue_gaps(self):
        pune = {r["id"] for r in self.shops if r["city"] == "Pune"}
        self.assertFalse(
            any(
                d["restaurant_id"] in pune and "paneer biryani" in d["name"].lower()
                for d in self.dishes
            )
        )
        self.assertFalse(any(r["name"].lower() == "spice house 7" for r in self.shops))
