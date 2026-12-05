import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import numpy as np

from api.application.recommendations import (
    CategoryPredictor, RecommendationRepository, RecommendationUnavailable, Recommendations,
)
from api.domain.models import Category
from api.infrastructure.lightgbm_recommendations import LightGBMCategoryPredictor


class PredictorTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.predictor = LightGBMCategoryPredictor.load()

    async def test_matches_colab_encoding_and_ranking(self):
        metadata = self.predictor._metadata
        booster = self.predictor._model
        histories = (
            ["synthesizers"],
            ["synthesizers", "dtm", "stage-truss"],
            ["dtm"] * 10 + ["guitars"],
        )
        for history in histories:
            with self.subTest(history=history):
                codes = [metadata.category_to_int.get(code, -1) for code in history[-10:][::-1]]
                expected_features = np.array([codes + [0] * (10 - len(codes))], dtype=np.int32)
                expected_scores = booster.predict(expected_features, num_threads=2)
                with patch.object(booster, "predict", wraps=booster.predict) as predict:
                    result = await self.predictor.rank(history)

                np.testing.assert_array_equal(predict.call_args.args[0], expected_features)
                actual_scores = booster.predict(predict.call_args.args[0], **predict.call_args.kwargs)
                np.testing.assert_allclose(actual_scores, expected_scores)
                expected = [metadata.target_classes[index] for index in np.argsort(-expected_scores[0], kind="stable")]
                self.assertEqual(result, expected)

    async def test_returns_fallback_for_unknown_history(self):
        with patch.object(self.predictor._model, "predict") as predict:
            self.assertEqual(await self.predictor.rank(["stage-truss"]), ["headphones-earphones"])
        predict.assert_not_called()

    def test_missing_artifacts_report_model_unavailability(self):
        with TemporaryDirectory() as directory, self.assertRaises(RecommendationUnavailable):
            LightGBMCategoryPredictor.load(Path(directory))


class RecommendationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.repository = AsyncMock(spec=RecommendationRepository)
        self.predictor = AsyncMock(spec=CategoryPredictor)
        self.predictor.max_history = 10
        self.recommendations = Recommendations(self.repository, self.predictor)

    async def test_selects_highest_ranked_category_with_listings(self):
        user_id = uuid4()
        category = Category(4, "dtm", "DTM")
        history = ["synthesizers", "synthesizers", "dtm"]
        self.repository.recent_viewed_category_codes.return_value = history
        self.repository.list_categories_with_listings.return_value = [Category(5, "guitars", "ギター"), category]
        self.predictor.rank.return_value = ["synthesizers", "dtm", "guitars"]

        self.assertEqual(await self.recommendations.recommend(user_id), category)
        self.repository.recent_viewed_category_codes.assert_awaited_once_with(user_id, 10)
        self.predictor.rank.assert_awaited_once_with(history)

    async def test_empty_history_skips_prediction(self):
        self.repository.recent_viewed_category_codes.return_value = []

        self.assertIsNone(await self.recommendations.recommend(uuid4()))
        self.predictor.rank.assert_not_awaited()
        self.repository.list_categories_with_listings.assert_not_awaited()
