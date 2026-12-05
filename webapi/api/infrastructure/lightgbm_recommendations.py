"""Colabで学習したLightGBMモデルと前処理を読み込む。"""

import logging
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Literal, Self

from anyio import CapacityLimiter, to_thread
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from ..application.recommendations import RecommendationUnavailable

if TYPE_CHECKING:
    from lightgbm import Booster


logger = logging.getLogger(__name__)
MODEL_DIRECTORY = Path(__file__).resolve().parents[2] / "models" / "recommendations" / "v1"
CategoryCode = Annotated[str, Field(min_length=1, max_length=40)]
CategoryNumber = Annotated[int, Field(ge=1, le=2**31 - 1)]


class ModelMetadata(BaseModel):
    model_config = ConfigDict(strict=True)

    lightgbm_version: str
    max_history: Annotated[int, Field(ge=1, le=10)]
    history_order: Literal["oldest_to_newest"]
    feature_columns: list[str]
    pad_code: Literal[0]
    unknown_code: Literal[-1]
    category_to_int: Annotated[dict[CategoryCode, CategoryNumber], Field(min_length=1)]
    target_classes: Annotated[list[CategoryCode], Field(min_length=2)]
    fallback_category: CategoryCode

    @model_validator(mode="after")
    def validate_encoding(self) -> Self:
        if self.feature_columns != [f"lag_{position}" for position in range(1, self.max_history + 1)]:
            raise ValueError("Unexpected feature order")
        if len(set(self.category_to_int.values())) != len(self.category_to_int):
            raise ValueError("Duplicate category numbers")
        if len(set(self.target_classes)) != len(self.target_classes) or self.fallback_category not in self.target_classes:
            raise ValueError("Invalid target classes or fallback category")
        return self


class LightGBMCategoryPredictor:
    def __init__(self, model: "Booster", metadata: ModelMetadata):
        self._model = model
        self._metadata = metadata
        # 同じ Booster の予測を直列化し、APIのイベントループは占有しない。
        self._prediction_limit = CapacityLimiter(1)

    @classmethod
    def load(cls, directory: Path = MODEL_DIRECTORY) -> Self:
        try:
            from lightgbm import Booster, __version__
            from lightgbm.basic import LightGBMError
        except (ImportError, OSError) as error:
            raise RecommendationUnavailable("LightGBM import failed") from error

        try:
            metadata = ModelMetadata.model_validate_json((directory / "lightgbm_metadata.json").read_bytes())
            if metadata.lightgbm_version != __version__:
                raise RecommendationUnavailable("LightGBM version mismatch")
            model = Booster(model_file=str(directory / "lightgbm_model.txt"))
        except (OSError, ValidationError, LightGBMError) as error:
            raise RecommendationUnavailable("LightGBM artifacts could not be loaded") from error

        if model.feature_name() != metadata.feature_columns:
            raise RecommendationUnavailable("LightGBM feature names do not match metadata")
        if model.num_model_per_iteration() != len(metadata.target_classes):
            raise RecommendationUnavailable("LightGBM class count does not match metadata")
        return cls(model, metadata)

    @property
    def max_history(self) -> int:
        return self._metadata.max_history

    async def rank(self, history: list[str]) -> list[str]:
        return await to_thread.run_sync(self._rank, history, limiter=self._prediction_limit)

    def _rank(self, history: list[str]) -> list[str]:
        import numpy as np
        from lightgbm.basic import LightGBMError

        metadata = self._metadata
        codes = [
            metadata.category_to_int.get(code, metadata.unknown_code)
            for code in reversed(history[-metadata.max_history:])
        ]
        if not any(code > metadata.pad_code for code in codes):
            return [metadata.fallback_category]

        codes.extend([metadata.pad_code] * (metadata.max_history - len(codes)))
        features = np.array([codes], dtype=np.int32)
        try:
            scores = self._model.predict(features, num_threads=1)
        except (LightGBMError, ValueError) as error:
            logger.warning("LightGBM recommendation prediction failed: %s", type(error).__name__)
            raise RecommendationUnavailable from error

        if scores.shape != (1, len(metadata.target_classes)) or not np.isfinite(scores).all():
            logger.warning("LightGBM returned invalid recommendation scores")
            raise RecommendationUnavailable

        ranked = np.argsort(-scores[0], kind="stable")
        return [metadata.target_classes[index] for index in ranked]
