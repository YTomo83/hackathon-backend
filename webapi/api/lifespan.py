"""FastAPIの起動時に依存関係を組み立て、終了時にリソースを解放する。"""

import logging
import os
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager

from fastapi import FastAPI
from firebase_admin import delete_app, initialize_app
from google.auth.exceptions import GoogleAuthError

from .application.account_items import AccountItems
from .application.cart import Cart
from .application.catalog import BrowseCatalog, EditItemAudio, PublishItem
from .application.co_viewed_items import CoViewedItems
from .application.follows import Follows
from .application.purchases import Purchases
from .application.recommendations import Recommendations, RecommendationUnavailable
from .application.users import GetPublicProfile, RegisterUser, UpdateProfile
from .database import create_db_engine
from .infrastructure.co_viewed_rules import load_co_viewed_rules
from .infrastructure.firebase_identity import FirebaseIdentityVerifier
from .infrastructure.gcs_item_images import GCSItemImageStorage
from .infrastructure.gemini_listing_descriptions import (
    DEFAULT_GEMINI_LOCATION, DEFAULT_LISTING_DESCRIPTION_MODEL, GeminiListingDescriptions,
)
from .infrastructure.lightgbm_recommendations import LightGBMCategoryPredictor
from .infrastructure.mysql_cart import MySQLCartRepository
from .infrastructure.mysql_catalog import MySQLCatalogRepository
from .infrastructure.mysql_chat import MySQLChatRepository
from .infrastructure.mysql_follows import MySQLFollowRepository
from .infrastructure.mysql_purchases import MySQLPurchaseRepository
from .infrastructure.mysql_users import MySQLUserRepository


logger = logging.getLogger(__name__)


def _open_image_storage(bucket_name: str) -> GCSItemImageStorage | None:
    if not bucket_name:
        return None
    try:
        return GCSItemImageStorage(bucket_name)
    except (GoogleAuthError, OSError) as error:
        # ストレージが使えなくても、写真なしの出品は受け付ける。
        logger.warning("Item image storage initialization failed: %s", type(error).__name__)
        return None


def _load_recommendation_model() -> LightGBMCategoryPredictor | None:
    try:
        return LightGBMCategoryPredictor.load()
    except RecommendationUnavailable as error:
        logger.warning("Recommendation model initialization failed: %s", error)
        return None


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    state = app.state
    # 初期化の途中で失敗しても、確保済みのリソースは逆順に解放する。
    async with AsyncExitStack() as resources:
        db = create_db_engine()
        resources.push_async_callback(db.dispose)
        state.db = db
        state.register_user = None
        state.listing_descriptions = None

        bucket_name = os.environ.get("ITEM_IMAGE_BUCKET", "").strip()
        image_storage = _open_image_storage(bucket_name)
        if image_storage is not None:
            resources.callback(image_storage.close)

        catalog_repository = MySQLCatalogRepository(db, bucket_name)
        state.browse_catalog = BrowseCatalog(catalog_repository)
        state.co_viewed_items = CoViewedItems(catalog_repository, load_co_viewed_rules())
        state.publish_item = PublishItem(catalog_repository, image_storage)
        state.edit_item_audio = EditItemAudio(catalog_repository, image_storage)
        state.account_items = AccountItems(catalog_repository)
        state.recommendations = Recommendations(catalog_repository, _load_recommendation_model())
        state.cart = Cart(MySQLCartRepository(db, bucket_name))
        state.follows = Follows(MySQLFollowRepository(db), catalog_repository)
        state.chat = MySQLChatRepository(db)
        state.purchases = Purchases(MySQLPurchaseRepository(db, bucket_name))
        user_repository = MySQLUserRepository(db)
        state.get_public_profile = GetPublicProfile(user_repository)
        state.update_profile = UpdateProfile(user_repository)

        project_id = os.environ.get("FIREBASE_PROJECT_ID", "").strip()
        if project_id:
            firebase_app = initialize_app(options={"projectId": project_id, "httpTimeout": 10})
            resources.callback(delete_app, firebase_app)
            state.register_user = RegisterUser(FirebaseIdentityVerifier(firebase_app), user_repository)

        gemini_project = os.environ.get("GEMINI_PROJECT_ID", "").strip()
        if gemini_project:
            gemini_location = os.environ.get("GEMINI_LOCATION", "").strip() or DEFAULT_GEMINI_LOCATION
            gemini_model = os.environ.get("GEMINI_MODEL", "").strip() or DEFAULT_LISTING_DESCRIPTION_MODEL
            listing_descriptions = GeminiListingDescriptions(gemini_project, gemini_location, gemini_model)
            resources.push_async_callback(listing_descriptions.close)
            state.listing_descriptions = listing_descriptions

        yield
