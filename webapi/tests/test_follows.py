import unittest
from datetime import UTC, datetime
from unittest.mock import AsyncMock
from uuid import UUID

from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.application.catalog import ItemCursor, ItemSummary
from api.application.follows import FollowedUser, FollowedUserCursor, FollowRepository, FollowingCatalog, Follows
from api.application.users import InvalidIdentityToken, UserNotFound
from api.domain.models import Category, User
from api.presentation.follows import router


class FollowsTests(unittest.TestCase):
    def setUp(self):
        self.viewer = User(id=UUID(int=1), firebase_uid="viewer")
        self.seller = User(id=UUID(int=2), firebase_uid="seller")
        self.when = datetime(2026, 12, 8, microsecond=123456, tzinfo=UTC)
        self.repository = AsyncMock(spec=FollowRepository)
        self.catalog = AsyncMock(spec=FollowingCatalog)
        app = FastAPI()
        app.state.follows = Follows(self.repository, self.catalog)
        app.state.register_user = AsyncMock()
        app.state.register_user.execute.side_effect = self.verify
        app.include_router(router)
        self.client = TestClient(app)
        self.addCleanup(self.client.close)
        self.headers = {"Authorization": "Bearer viewer"}

    def verify(self, token):
        if token == self.viewer.firebase_uid:
            return self.viewer
        if token == self.seller.firebase_uid:
            return self.seller
        raise InvalidIdentityToken

    def test_follow_operations_scope_writes_and_status_to_the_authenticated_viewer(self):
        target = f"/users/me/following/{self.seller.id}"
        self.repository.is_following.side_effect = lambda viewer, seller: (viewer, seller) == (self.viewer.id, self.seller.id)
        for request in (self.client.get, self.client.put, self.client.delete):
            with self.subTest(method=request.__name__):
                self.assertEqual(request(target).status_code, 401)
        self.repository.add.assert_not_awaited()
        self.repository.remove.assert_not_awaited()

        self.assertEqual(self.client.put(f"/users/me/following/{self.viewer.id}", headers=self.headers).status_code, 403)
        self.repository.add.assert_not_awaited()
        self.assertEqual(self.client.put(target, headers=self.headers).status_code, 204)
        self.repository.add.assert_awaited_once_with(self.viewer.id, self.seller.id)
        status = self.client.get(target, headers=self.headers)
        self.assertEqual(status.json(), {"following": True})
        self.assertEqual(status.headers["Cache-Control"], "no-store")
        reverse = self.client.get(f"/users/me/following/{self.viewer.id}", headers={"Authorization": "Bearer seller"})
        self.assertEqual(reverse.json(), {"following": False})
        self.assertEqual(self.client.delete(target, headers=self.headers).status_code, 204)
        self.repository.remove.assert_awaited_once_with(self.viewer.id, self.seller.id)

        self.repository.add.side_effect = UserNotFound
        self.assertEqual(self.client.put(target, headers=self.headers).status_code, 404)

    def test_list_cursors_are_scoped_to_the_account_and_listing_type(self):
        users_path = "/users/me/following"
        items_path = "/users/me/following-items"
        for path in (users_path, items_path):
            self.assertEqual(self.client.get(path).status_code, 401)
        followed = FollowedUser(self.seller.id, "出品者", self.when)
        self.repository.list_users.side_effect = [[followed, FollowedUser(UUID(int=3), None, self.when)], []]
        items = [
            ItemSummary(UUID(int=number), "ギター", Category(1, "guitar", "ギター"), 5000,
                        "good", "seller", "listed", self.when)
            for number in (5, 4)
        ]
        self.catalog.list_listed_items.side_effect = [items, [items[1]]]

        users = self.client.get(users_path, headers=self.headers, params={"limit": 1})
        self.assertEqual(users.status_code, 200)
        self.assertEqual([user["id"] for user in users.json()["users"]], [str(followed.id)])
        user_cursor = users.json()["next_cursor"]
        first = self.client.get(items_path, headers=self.headers, params={"limit": 1})
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.headers["Cache-Control"], "no-store")
        self.assertEqual([item["id"] for item in first.json()["items"]], [str(items[0].id)])
        item_cursor = first.json()["next_cursor"]

        for path, foreign_cursor, own_cursor in ((users_path, item_cursor, user_cursor), (items_path, user_cursor, item_cursor)):
            with self.subTest(path=path):
                mismatched_list = self.client.get(path, headers=self.headers, params={"cursor": foreign_cursor})
                self.assertEqual(mismatched_list.status_code, 422)
                mismatched_owner = self.client.get(
                    path, headers={"Authorization": "Bearer seller"}, params={"cursor": own_cursor},
                )
                self.assertEqual(mismatched_owner.status_code, 422)

        second = self.client.get(items_path, headers=self.headers, params={"limit": 1, "cursor": item_cursor})
        self.assertEqual([item["id"] for item in second.json()["items"]], [str(items[1].id)])
        self.assertIsNone(second.json()["next_cursor"])
        self.catalog.list_listed_items.assert_awaited_with(
            None, 2, ItemCursor(self.when, items[0].id, None), followed_by=self.viewer.id,
        )
        last_users = self.client.get(users_path, headers=self.headers, params={"limit": 1, "cursor": user_cursor})
        self.assertEqual(last_users.json(), {"users": [], "next_cursor": None})
        self.repository.list_users.assert_awaited_with(self.viewer.id, 2, FollowedUserCursor(self.when, followed.id))
