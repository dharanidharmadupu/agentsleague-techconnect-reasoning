# Copyright (c) Microsoft. All rights reserved.
# WanderLux Travel — Knowledge Base Retrieval Module
# Provides grounding data to the AI agent from synthetic brand datasets

import json
import threading
from pathlib import Path
from typing import Any, Optional, Union

# ──────────────────────────────────────────────────────────────────────────────
# KNOWLEDGE BASE LOADER
# ──────────────────────────────────────────────────────────────────────────────

KNOWLEDGE_DIR = Path(__file__).parent.parent / "data" / "knowledge"

_cache_lock = threading.Lock()
_cache: dict[str, Any] = {}


def _load_json(filename: str) -> Union[dict, list]:
    """Load and cache a JSON knowledge file."""
    with _cache_lock:
        if filename not in _cache:
            filepath = KNOWLEDGE_DIR / filename
            if not filepath.exists():
                raise FileNotFoundError(f"Knowledge file not found: {filepath}")
            with open(filepath, "r", encoding="utf-8") as f:
                _cache[filename] = json.load(f)
        return _cache[filename]


def get_brand_guidelines() -> dict:
    """Return the full brand guidelines dataset."""
    return _load_json("brand_guidelines.json")


def get_destinations() -> list[dict]:
    """Return the full destinations dataset."""
    data = _load_json("destinations.json")
    return data.get("destinations", data)


def get_industry_trends() -> dict:
    """Return the full industry trends dataset."""
    return _load_json("industry_trends.json")


# ──────────────────────────────────────────────────────────────────────────────
# RETRIEVAL FUNCTIONS — keyword-based search across knowledge base
# ──────────────────────────────────────────────────────────────────────────────


def _text_match_score(query_terms: list[str], text: str) -> int:
    """Count how many query terms appear in the text (case-insensitive)."""
    text_lower = text.lower()
    return sum(1 for term in query_terms if term in text_lower)


def _flatten_to_text(obj: Any, prefix: str = "") -> str:
    """Recursively flatten a dict/list to a searchable text string."""
    parts = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            parts.append(_flatten_to_text(v, prefix=f"{prefix}.{k}" if prefix else k))
    elif isinstance(obj, list):
        for item in obj:
            parts.append(_flatten_to_text(item, prefix))
    else:
        parts.append(str(obj))
    return " ".join(parts)


def search_destinations(query: str, top_k: int = 3) -> list[dict]:
    """Search destinations by keyword relevance.

    Returns the top-k matching destinations with relevance scores.
    """
    terms = [t.strip().lower() for t in query.split() if len(t.strip()) > 2]
    destinations = get_destinations()

    scored = []
    for dest in destinations:
        text = _flatten_to_text(dest)
        score = _text_match_score(terms, text)
        if score > 0:
            scored.append({"score": score, "destination": dest})

    scored.sort(key=lambda x: x["score"], reverse=True)
    return scored[:top_k]


def search_brand_info(query: str) -> dict:
    """Search brand guidelines for relevant sections.

    Returns matching sections from the brand guidelines.
    """
    terms = [t.strip().lower() for t in query.split() if len(t.strip()) > 2]
    brand = get_brand_guidelines()
    results = {}

    for section_key, section_data in brand.items():
        text = _flatten_to_text(section_data)
        score = _text_match_score(terms, text)
        if score > 0:
            results[section_key] = {
                "relevance_score": score,
                "data": section_data,
            }

    return results


def search_trends(query: str, category: Optional[str] = None) -> dict:
    """Search industry trends, campaigns, and performance data.

    Returns matching trends, campaigns, and past performance insights.
    """
    terms = [t.strip().lower() for t in query.split() if len(t.strip()) > 2]
    trends_data = get_industry_trends()
    results = {}

    # Search industry trends
    matching_trends = []
    for trend in trends_data.get("industry_trends_2026", []):
        if category and trend.get("category", "").lower() != category.lower():
            continue
        text = _flatten_to_text(trend)
        score = _text_match_score(terms, text)
        if score > 0:
            matching_trends.append({"score": score, "trend": trend})
    matching_trends.sort(key=lambda x: x["score"], reverse=True)
    if matching_trends:
        results["industry_trends"] = matching_trends

    # Search campaigns
    matching_campaigns = []
    for campaign in trends_data.get("seasonal_campaigns_2026", []):
        text = _flatten_to_text(campaign)
        score = _text_match_score(terms, text)
        if score > 0:
            matching_campaigns.append({"score": score, "campaign": campaign})
    matching_campaigns.sort(key=lambda x: x["score"], reverse=True)
    if matching_campaigns:
        results["campaigns"] = matching_campaigns

    # Search past performance
    matching_perf = []
    for perf in trends_data.get("past_campaign_performance", []):
        text = _flatten_to_text(perf)
        score = _text_match_score(terms, text)
        if score > 0:
            matching_perf.append({"score": score, "performance": perf})
    matching_perf.sort(key=lambda x: x["score"], reverse=True)
    if matching_perf:
        results["past_performance"] = matching_perf

    # Include competitor landscape if relevant
    competitor = trends_data.get("competitor_landscape", {})
    text = _flatten_to_text(competitor)
    score = _text_match_score(terms, text)
    if score > 0:
        results["competitor_insights"] = competitor

    return results


def search_all(query: str) -> dict:
    """Unified search across all knowledge base files.

    Combines results from destinations, brand guidelines, and industry trends
    into a single response ranked by relevance.
    """
    return {
        "query": query,
        "destinations": search_destinations(query),
        "brand_info": search_brand_info(query),
        "trends_and_campaigns": search_trends(query),
    }
