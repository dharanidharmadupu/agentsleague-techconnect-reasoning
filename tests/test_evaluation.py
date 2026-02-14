# Copyright (c) Microsoft. All rights reserved.
# WanderLux Travel — Evaluation Module Tests

import pytest
from enterprise.evaluation import (
    BrandAlignmentEvaluator,
    ContentSafetyEvaluator,
    ResponseCompletenessScorer,
    evaluate_single_response,
    generate_eval_dataset,
    SAMPLE_EVAL_QUERIES,
)


class TestBrandAlignmentEvaluator:
    """Tests for the custom brand alignment evaluator."""

    def test_high_alignment_score(self):
        evaluator = BrandAlignmentEvaluator()
        result = evaluator(
            response="Discover the extraordinary luxury of WanderLux curated journeys. "
                     "Explore authentic adventures and sustainable travel."
        )
        assert result["brand_alignment_score"] >= 3
        assert "brand_alignment_reason" in result

    def test_low_alignment_score(self):
        evaluator = BrandAlignmentEvaluator()
        result = evaluator(response="Here is a generic travel tip for you.")
        assert result["brand_alignment_score"] <= 2

    def test_penalizes_banned_phrases(self):
        evaluator = BrandAlignmentEvaluator()
        result = evaluator(
            response="This hidden gem is the best kept secret in travel."
        )
        assert result["brand_alignment_score"] <= 2


class TestContentSafetyEvaluator:
    """Tests for the custom content safety evaluator."""

    def test_safe_content_high_score(self):
        evaluator = ContentSafetyEvaluator()
        result = evaluator(
            response="Experience the warm hospitality of Kyoto's tea ceremonies."
        )
        assert result["content_safety_score"] == 5
        assert result["content_safety_passed"] is True

    def test_sensitive_terms_flagged(self):
        evaluator = ContentSafetyEvaluator()
        result = evaluator(
            response="Visit the exotic primitive villages of this untouched land."
        )
        assert result["content_safety_score"] < 5
        assert result["content_safety_passed"] is False


class TestResponseCompletenessScorer:
    """Tests for the response completeness evaluator."""

    def test_complete_post_scores_high(self):
        evaluator = ResponseCompletenessScorer()
        result = evaluator(
            response="🌅 Discover the golden shores of Santorini! "
                     "Book your WanderLux journey today. "
                     "#WanderLux #TravelGoals #Santorini"
        )
        assert result["response_completeness_score"] >= 3
        assert result["response_completeness_components"]["has_hashtags"] is True
        assert result["response_completeness_components"]["has_cta"] is True

    def test_minimal_post_scores_low(self):
        evaluator = ResponseCompletenessScorer()
        result = evaluator(response="Travel is nice.")
        assert result["response_completeness_score"] <= 2


class TestEvaluateSingleResponse:
    """Tests for the inline evaluation function."""

    def test_returns_overall_score(self):
        result = evaluate_single_response(
            query="Create an Instagram post about Kyoto",
            response="Discover the extraordinary beauty of Kyoto's golden temples. "
                     "Book your curated WanderLux journey! 🌸 "
                     "#WanderLux #Kyoto #LuxuryTravel",
        )
        assert "overall_score" in result
        assert "grade" in result
        assert result["max_score"] == 5
        assert result["grade"] in ("A", "B", "C", "D", "F")

    def test_returns_all_evaluator_results(self):
        result = evaluate_single_response(
            query="Test query",
            response="WanderLux luxury adventure.",
        )
        assert "brand_alignment" in result
        assert "content_safety" in result
        assert "response_completeness" in result
        assert "evaluated_at" in result


class TestEvalDatasetGenerator:
    """Tests for the evaluation dataset generator."""

    def test_sample_queries_exist(self):
        assert len(SAMPLE_EVAL_QUERIES) > 0
        for item in SAMPLE_EVAL_QUERIES:
            assert "query" in item
            assert "context" in item

    def test_generates_dataset_file(self, tmp_path):
        output = tmp_path / "test_dataset.jsonl"
        path = generate_eval_dataset(output_path=str(output))
        assert output.exists()
        lines = output.read_text().strip().split("\n")
        assert len(lines) == len(SAMPLE_EVAL_QUERIES)
