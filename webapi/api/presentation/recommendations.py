"""ログイン中の本人におすすめカテゴリを返すAPI。"""

from fastapi import APIRouter, Request
from pydantic import BaseModel

from ..application.catalog import CatalogUnavailable
from ..application.recommendations import RecommendationUnavailable
from ..domain.models import Category
from .errors import error_response
from .users import AuthenticatedRoute, CurrentUser, unauthenticated_response, unavailable_response


class RecommendationResponse(BaseModel):
    category: Category | None


class RecommendationRoute(AuthenticatedRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def handle(request: Request):
            try:
                response = await handler(request)
            except RecommendationUnavailable:
                response = error_response(503, "RECOMMENDATION_UNAVAILABLE", "おすすめを取得できませんでした。")
            except CatalogUnavailable:
                response = error_response(503, "DATABASE_UNAVAILABLE", "おすすめを取得できませんでした。")
            response.headers["Cache-Control"] = "private, no-store"
            return response

        return handle


router = APIRouter(
    prefix="/users/me",
    tags=["recommendations"],
    route_class=RecommendationRoute,
    responses={401: unauthenticated_response, 503: unavailable_response},
)


@router.get("/recommendations", response_model=RecommendationResponse, summary="本人におすすめのカテゴリを取得する")
async def get_recommendation(user: CurrentUser, request: Request) -> RecommendationResponse:
    category = await request.app.state.recommendations.recommend(user.id)
    return RecommendationResponse(category=category)
