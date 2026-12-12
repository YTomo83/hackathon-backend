import unittest
from base64 import urlsafe_b64decode
from datetime import UTC, datetime
from json import loads
from unittest.mock import AsyncMock
from uuid import UUID

from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.application.catalog import BrowseCatalog, CatalogReadRepository, ItemSummary, normalize_search_text
from api.domain.models import MAX_CATEGORY_ID, Category
from api.presentation.catalog import router


class CatalogSearchTests(unittest.TestCase):
    def setUp(self):
        self.synthesizers = Category(MAX_CATEGORY_ID, "synthesizers", "シンセサイザー")
        self.keyboards = Category(1, "keyboards", "キーボード")
        self.items = [
            self.make_item(number, "KORG", self.synthesizers) for number in range(108, 3, -1)
        ] + [
            self.make_item(3, "Roland Juno", self.synthesizers),
            self.make_item(2, "ＲＯＬＡＮＤ SH-101", self.synthesizers),
            self.make_item(1, "Roland RD", self.keyboards),
        ]
        self.repository = AsyncMock(spec=CatalogReadRepository)
        self.repository.list_listed_items.side_effect = self.list_listed_items
        self.repository.category_exists.side_effect = (MAX_CATEGORY_ID, 1).__contains__
        app = FastAPI()
        app.state.browse_catalog = BrowseCatalog(self.repository)
        app.include_router(router)
        self.client = TestClient(app)
        self.addCleanup(self.client.close)

    @staticmethod
    def make_item(number, title, category):
        return ItemSummary(
            id=UUID(int=number), title=title, category=category, price=5000,
            item_condition="good", shipping_fee_payer="seller", status="listed",
            created_at=datetime(2026, 12, 4, 1, 2, 3, 456789, tzinfo=UTC),
        )

    def list_listed_items(self, category_id, limit, cursor, *, search_terms):
        return [
            item for item in self.items
            if (category_id is None or item.category.id == category_id)
            and (cursor is None or (item.created_at, item.id) < (cursor.created_at, cursor.item_id))
            and all(term in normalize_search_text(f"{item.title} {item.category.name}") for term in search_terms)
        ][:limit]

    def test_search_finds_older_matches_and_pages_by_matching_items(self):
        params = {"q": "Ｒｏｌａｎｄ　ｼﾝｾ", "category_id": MAX_CATEGORY_ID, "limit": 1}
        first = self.client.get("/items", params=params)
        self.assertEqual(first.status_code, 200)
        self.assertEqual([item["title"] for item in first.json()["items"]], ["Roland Juno"])
        self.repository.list_listed_items.assert_awaited_once_with(
            MAX_CATEGORY_ID, 2, None, search_terms=("roland", "シンセ"),
        )
        cursor = first.json()["next_cursor"]
        self.assertIsNotNone(cursor)
        self.assertLessEqual(len(cursor), 256)

        second = self.client.get("/items", params={**params, "q": "roland シンセ", "cursor": cursor})
        self.assertEqual(second.status_code, 200)
        self.assertEqual([item["title"] for item in second.json()["items"]], ["ＲＯＬＡＮＤ SH-101"])
        self.assertIsNone(second.json()["next_cursor"])

        for changes in ({"q": "KORG"}, {"q": ""}, {"category_id": 1}):
            with self.subTest(changes=changes):
                response = self.client.get("/items", params={**params, **changes, "cursor": cursor})
                self.assertEqual(response.status_code, 422)
                self.assertEqual(response.json()["error"]["fields"][0]["field"], "cursor")

    def test_blank_search_uses_legacy_listing_and_cursor(self):
        first = self.client.get("/items", params={"limit": 1})
        self.assertEqual(first.status_code, 200)
        cursor = first.json()["next_cursor"]
        payload = loads(urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
        self.assertEqual(set(payload), {"created_at", "item_id", "category_id"})
        self.repository.list_listed_items.assert_awaited_once_with(None, 2, None, search_terms=())

        second = self.client.get("/items", params={"q": "　 ", "limit": 1, "cursor": cursor})
        self.assertEqual(second.status_code, 200)
        self.assertEqual(second.json()["items"][0]["id"], str(self.items[1].id))

    def test_empty_search_results_and_input_errors_are_distinct(self):
        empty = self.client.get("/items", params={"q": "Roland シンセ", "category_id": 1})
        self.assertEqual(empty.status_code, 200)
        self.assertEqual(empty.json(), {"items": [], "next_cursor": None})

        for params, field in (({"category_id": 2, "q": "Roland"}, "category_id"), ({"q": "あ" * 201}, "q")):
            with self.subTest(field=field):
                response = self.client.get("/items", params=params)
                self.assertEqual(response.status_code, 422)
                self.assertEqual(response.json()["error"]["fields"][0]["field"], field)
