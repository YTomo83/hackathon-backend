import json
import unittest
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.application.catalog import CatalogUnavailable, ItemSummary
from api.application.co_viewed_items import CoViewedItemRepository, CoViewedItems
from api.domain.models import Category
from api.infrastructure.co_viewed_rules import load_co_viewed_rules
from api.presentation.catalog import router


class CoViewedRuleTests(unittest.TestCase):
    def test_packaged_rules_include_both_directions(self):
        rules = load_co_viewed_rules()

        self.assertEqual(len(rules), 11)
        self.assertEqual(sum(map(len, rules.values())), 24)
        self.assertEqual(rules["dtm"], ("synthesizers", "other-instruments", "drums-percussion"))
        self.assertEqual(rules["synthesizers"], ("dtm",))

    def test_loader_orders_by_lift_then_count_then_code(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "rules.json"
            path.write_text(json.dumps({
                "schema_version": 1,
                "rule_version": "test",
                "rules_by_source_category": {"dtm": [
                    {"category_code": "effects", "lift": 2.0, "co_view_sessions": 21},
                    {"category_code": "zither", "lift": 3.0, "co_view_sessions": 14},
                    {"category_code": "bass", "lift": 3.0, "co_view_sessions": 14},
                    {"category_code": "keyboards", "lift": 3.0, "co_view_sessions": 17},
                ]},
            }), encoding="utf-8")

            self.assertEqual(load_co_viewed_rules(path)["dtm"], ("keyboards", "bass", "zither", "effects"))

    def test_unavailable_rules_degrade_to_no_recommendations(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "rules.json"
            with self.assertLogs("api.infrastructure.co_viewed_rules", level="WARNING"):
                self.assertEqual(load_co_viewed_rules(path), {})
            path.write_text("{bad json", encoding="utf-8")
            with self.assertLogs("api.infrastructure.co_viewed_rules", level="WARNING"):
                self.assertEqual(load_co_viewed_rules(path), {})


class CoViewedRouteTests(unittest.TestCase):
    def setUp(self):
        self.item_id = uuid4()
        self.repository = AsyncMock(spec=CoViewedItemRepository)
        app = FastAPI()
        app.include_router(router)
        app.state.co_viewed_items = CoViewedItems(self.repository, load_co_viewed_rules())
        self.client = TestClient(app)
        self.path = f"/items/{self.item_id}/co-viewed"

    def test_returns_three_items_in_rule_order_skipping_categories_without_stock(self):
        self.repository.find_item_category_code.return_value = "guitars"
        self.repository.list_latest_listed_items_by_category.return_value = {
            code: ItemSummary(
                id=uuid4(), title=code, category=Category(number, code, code), price=12000,
                item_condition="good", shipping_fee_payer="seller", status="listed", created_at=datetime.now(UTC),
            )
            for number, code in enumerate(("ukuleles", "racks-cases", "guitar-amps", "guitar-accessories"), start=1)
        }

        response = self.client.get(self.path)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertEqual(list(response.json()), ["items"])
        self.assertEqual(
            [item["category"]["code"] for item in response.json()["items"]],
            ["guitar-amps", "racks-cases", "guitar-accessories"],
        )

    def test_category_without_rules_returns_an_empty_list_without_checking_inventory(self):
        self.repository.find_item_category_code.return_value = "microphones"

        response = self.client.get(self.path)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"items": []})
        self.repository.list_latest_listed_items_by_category.assert_not_awaited()

    def test_reports_item_not_found_and_database_errors(self):
        self.repository.find_item_category_code.return_value = None
        missing = self.client.get(self.path)
        self.assertEqual(missing.status_code, 404)
        self.assertEqual(missing.json()["error"]["code"], "ITEM_NOT_FOUND")

        self.repository.find_item_category_code.side_effect = CatalogUnavailable
        unavailable = self.client.get(self.path)
        self.assertEqual(unavailable.status_code, 503)
        self.assertEqual(unavailable.json()["error"]["code"], "DATABASE_UNAVAILABLE")
