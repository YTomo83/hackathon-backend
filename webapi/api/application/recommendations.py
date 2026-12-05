"""本人の閲覧履歴からおすすめカテゴリを選ぶ。"""

from typing import Protocol
from uuid import UUID

from ..domain.models import Category


class RecommendationUnavailable(Exception):
    """推薦モデルを利用できない。"""


class RecommendationRepository(Protocol):
    async def recent_viewed_category_codes(self, user_id: UUID, limit: int) -> list[str]:
        """直近の閲覧カテゴリを古い順に返す。"""
        ...

    async def list_categories_with_listings(self) -> list[Category]: ...


class CategoryPredictor(Protocol):
    @property
    def max_history(self) -> int: ...

    async def rank(self, history: list[str]) -> list[str]: ...


class Recommendations:
    def __init__(self, repository: RecommendationRepository, predictor: CategoryPredictor | None):
        self.repository = repository
        self.predictor = predictor

    async def recommend(self, user_id: UUID) -> Category | None:
        if self.predictor is None:
            raise RecommendationUnavailable

        history = await self.repository.recent_viewed_category_codes(user_id, self.predictor.max_history)
        if not history:
            return None

        ranked_codes = await self.predictor.rank(history)
        available = {category.code: category for category in await self.repository.list_categories_with_listings()}
        return next((available[code] for code in ranked_codes if code in available), None)
