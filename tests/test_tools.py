# Copyright (c) Microsoft. All rights reserved.
# WanderLux Travel — Tools Module Tests

import json
import pytest
from tools.knowledge_base import (
    search_all,
    search_destinations,
    search_brand_info,
    search_trends,
    get_brand_guidelines,
    get_destinations,
    get_industry_trends,
)


class TestKnowledgeBaseLoader:
    """Tests for knowledge base JSON loading and caching."""

    def test_loads_brand_guidelines(self):
        data = get_brand_guidelines()
        assert isinstance(data, dict)
        assert len(data) > 0

    def test_loads_destinations(self):
        data = get_destinations()
        assert isinstance(data, list)
        assert len(data) > 0

    def test_loads_industry_trends(self):
        data = get_industry_trends()
        assert isinstance(data, dict)
        assert len(data) > 0


class TestDestinationSearch:
    """Tests for destination search and ranking."""

    def test_finds_matching_destinations(self):
        results = search_destinations("Santorini romantic sunset")
        assert len(results) > 0
        assert "destination" in results[0]
        assert "score" in results[0]

    def test_respects_top_k(self):
        results = search_destinations("travel adventure", top_k=2)
        assert len(results) <= 2

    def test_returns_empty_for_irrelevant_query(self):
        results = search_destinations("xyznonexistent12345")
        assert len(results) == 0


class TestBrandInfoSearch:
    """Tests for brand guidelines search."""

    def test_finds_brand_sections(self):
        results = search_brand_info("sustainability eco-friendly")
        assert isinstance(results, dict)


class TestTrendsSearch:
    """Tests for trends and campaigns search."""

    def test_finds_trends(self):
        results = search_trends("luxury wellness")
        assert isinstance(results, dict)


class TestUnifiedSearch:
    """Tests for the combined search_all function."""

    def test_returns_all_sections(self):
        results = search_all("Patagonia adventure")
        assert "query" in results
        assert "destinations" in results
        assert "brand_info" in results
        assert "trends_and_campaigns" in results

    def test_returns_correct_query(self):
        results = search_all("Maldives overwater villa")
        assert results["query"] == "Maldives overwater villa"
