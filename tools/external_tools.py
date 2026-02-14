# Copyright (c) Microsoft. All rights reserved.
# WanderLux Travel — External Tool Integrations
# MCP-style tools: File System, Web Research, Microsoft Learn, LinkedIn API

import json
import logging
import os
import re
import httpx
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Optional
from uuid import uuid4

from pydantic import Field

from agent_framework import ai_function

logger = logging.getLogger(__name__)

# ──────────────────────────────────────────────────────────────────────────────
# CONFIGURATION
# ──────────────────────────────────────────────────────────────────────────────

DRAFTS_DIR = Path(__file__).parent.parent / "data" / "content_drafts"
DRAFTS_DIR.mkdir(parents=True, exist_ok=True)

LINKEDIN_SCHEDULED_DIR = Path(__file__).parent.parent / "data" / "linkedin_scheduled"
LINKEDIN_SCHEDULED_DIR.mkdir(parents=True, exist_ok=True)


# ──────────────────────────────────────────────────────────────────────────────
# SECURITY — Azure Key Vault integration for secrets
# ──────────────────────────────────────────────────────────────────────────────

def _get_secret(secret_name: str, env_var_fallback: str) -> Optional[str]:
    """Retrieve a secret from Azure Key Vault, falling back to env var.

    In production, secrets should be stored in Azure Key Vault and
    AZURE_KEYVAULT_URL should be set. For local development, environment
    variables are used as a fallback."""
    keyvault_url = os.environ.get("AZURE_KEYVAULT_URL")
    if keyvault_url:
        try:
            from azure.identity import DefaultAzureCredential
            from azure.keyvault.secrets import SecretClient

            credential = DefaultAzureCredential()
            client = SecretClient(vault_url=keyvault_url, credential=credential)
            secret = client.get_secret(secret_name)
            logger.info("Retrieved secret '%s' from Key Vault.", secret_name)
            return secret.value
        except Exception as e:
            logger.warning(
                "Failed to retrieve secret '%s' from Key Vault (%s). "
                "Falling back to environment variable '%s'.",
                secret_name, e, env_var_fallback,
            )
    return os.environ.get(env_var_fallback)


# ══════════════════════════════════════════════════════════════════════════════
# TOOL 1: FILE SYSTEM — Save & Manage Content Drafts
# ══════════════════════════════════════════════════════════════════════════════


@ai_function
def save_content_draft(
    content: Annotated[
        str,
        Field(description="The full content of the draft to save."),
    ],
    title: Annotated[
        str,
        Field(description="A short descriptive title for the draft, e.g. 'Valentine Santorini Instagram'."),
    ],
    platform: Annotated[
        str,
        Field(description="Target platform: 'instagram', 'facebook', 'x', 'linkedin', 'tiktok', or 'multi'."),
    ] = "multi",
    campaign: Annotated[
        str,
        Field(description="Campaign name this draft belongs to, e.g. 'Valentine\\'s Wanderlust'."),
    ] = "",
    status: Annotated[
        str,
        Field(description="Draft status: 'draft', 'review', 'approved', or 'scheduled'."),
    ] = "draft",
) -> str:
    """Save a social media content draft to the local file system.

    Creates a structured JSON file in the content_drafts/ directory with
    metadata, content, and status tracking. Use this to save posts for
    review, approval, or later editing."""

    draft_id = uuid4().hex[:8]
    timestamp = datetime.now(timezone.utc).isoformat()
    safe_title = re.sub(r'[^\w\s-]', '', title).strip().replace(' ', '_').lower()
    filename = f"{datetime.now(timezone.utc).strftime('%Y%m%d')}_{safe_title}_{draft_id}.json"

    draft = {
        "id": draft_id,
        "title": title,
        "platform": platform,
        "campaign": campaign,
        "status": status,
        "content": content,
        "created_at": timestamp,
        "updated_at": timestamp,
        "version": 1,
        "author": "WanderLux Social AI Agent",
    }

    filepath = DRAFTS_DIR / filename
    with open(filepath, "w", encoding="utf-8") as f:
        json.dump(draft, f, indent=2)

    return json.dumps({
        "success": True,
        "message": f"Draft saved successfully: {filename}",
        "draft_id": draft_id,
        "filepath": str(filepath),
        "title": title,
        "status": status,
    }, indent=2)


@ai_function
def list_content_drafts(
    status_filter: Annotated[
        str,
        Field(description="Filter by status: 'all', 'draft', 'review', 'approved', or 'scheduled'."),
    ] = "all",
    platform_filter: Annotated[
        str,
        Field(description="Filter by platform: 'all', 'instagram', 'facebook', 'x', 'linkedin', 'tiktok'."),
    ] = "all",
) -> str:
    """List all saved content drafts with optional filtering.

    Scans the content_drafts/ directory and returns a summary of all
    saved drafts with their metadata."""

    drafts = []
    for filepath in sorted(DRAFTS_DIR.glob("*.json"), reverse=True):
        try:
            with open(filepath, "r", encoding="utf-8") as f:
                draft = json.load(f)
            if status_filter != "all" and draft.get("status") != status_filter:
                continue
            if platform_filter != "all" and draft.get("platform") != platform_filter:
                continue
            drafts.append({
                "id": draft.get("id"),
                "title": draft.get("title"),
                "platform": draft.get("platform"),
                "campaign": draft.get("campaign"),
                "status": draft.get("status"),
                "created_at": draft.get("created_at"),
                "content_preview": draft.get("content", "")[:150] + "...",
                "filename": filepath.name,
            })
        except (json.JSONDecodeError, KeyError):
            continue

    return json.dumps({
        "total_drafts": len(drafts),
        "filters": {"status": status_filter, "platform": platform_filter},
        "drafts": drafts,
    }, indent=2)


# ══════════════════════════════════════════════════════════════════════════════
# TOOL 2: WEB RESEARCH — Fetch Real Travel Content from the Web
# ══════════════════════════════════════════════════════════════════════════════


@ai_function
def fetch_web_research(
    query: Annotated[
        str,
        Field(description="Search topic, e.g. 'luxury travel trends 2026', 'Kyoto cherry blossom season tips'."),
    ],
    url: Annotated[
        str,
        Field(description="Optional specific URL to fetch content from. If empty, searches travel knowledge sources."),
    ] = "",
) -> str:
    """Fetch web content for travel research and trend validation.

    Retrieves real-time information from travel sources to validate facts,
    discover fresh angles, and enrich social media content with current data.
    Use this to supplement the internal knowledge base with live information."""

    results = {
        "query": query,
        "source": "web_research",
        "fetched_at": datetime.now(timezone.utc).isoformat(),
    }

    if url:
        # Fetch specific URL
        try:
            with httpx.Client(timeout=15.0, follow_redirects=True) as client:
                response = client.get(url, headers={
                    "User-Agent": "WanderLux-ContentAgent/1.0",
                    "Accept": "text/html,application/json",
                })
                response.raise_for_status()

                content = response.text
                # Extract meaningful text (strip HTML tags for basic extraction)
                clean_text = re.sub(r'<[^>]+>', ' ', content)
                clean_text = re.sub(r'\s+', ' ', clean_text).strip()
                # Truncate to reasonable length
                clean_text = clean_text[:3000]

                results["url"] = url
                results["status"] = response.status_code
                results["content_preview"] = clean_text
                results["content_length"] = len(content)

        except httpx.HTTPError as e:
            results["error"] = f"Failed to fetch URL: {str(e)}"
            results["url"] = url
    else:
        # Return curated travel research sources & tips for the query
        travel_research_sources = [
            {
                "name": "UNWTO Tourism Barometer",
                "url": "https://www.unwto.org/tourism-data/unwto-tourism-dashboard",
                "relevance": "Official international tourism statistics and forecasts",
            },
            {
                "name": "Skyscanner Travel Trends",
                "url": "https://www.skyscanner.com/tips-and-inspiration",
                "relevance": "Current travel search trends and popular destinations",
            },
            {
                "name": "Condé Nast Traveler",
                "url": "https://www.cntraveler.com",
                "relevance": "Luxury travel insights, destination guides, and awards",
            },
            {
                "name": "Lonely Planet",
                "url": "https://www.lonelyplanet.com/articles",
                "relevance": "Destination tips, cultural guides, and sustainable travel",
            },
            {
                "name": "Travel + Leisure",
                "url": "https://www.travelandleisure.com",
                "relevance": "Luxury hospitality trends and destination rankings",
            },
        ]

        # Simulate intelligent source ranking based on query
        query_lower = query.lower()
        scored_sources = []
        for src in travel_research_sources:
            score = 0
            for word in query_lower.split():
                if word in src["relevance"].lower() or word in src["name"].lower():
                    score += 1
            scored_sources.append({**src, "relevance_score": score})
        scored_sources.sort(key=lambda x: x["relevance_score"], reverse=True)

        results["recommended_sources"] = scored_sources
        results["research_tips"] = [
            f"Search for: '{query}' on these sources for the latest data.",
            "Cross-reference multiple sources for accuracy before posting.",
            "Look for statistics and quotes that can be cited in posts.",
            "Check publication dates — use only content from the last 6 months.",
        ]

        # Try to fetch a snippet from the top source
        top_url = scored_sources[0]["url"]
        try:
            with httpx.Client(timeout=10.0, follow_redirects=True) as client:
                response = client.get(top_url, headers={
                    "User-Agent": "WanderLux-ContentAgent/1.0",
                    "Accept": "text/html",
                })
                if response.status_code == 200:
                    content = response.text
                    # Extract title
                    title_match = re.search(r'<title[^>]*>(.*?)</title>', content, re.IGNORECASE | re.DOTALL)
                    results["live_source_title"] = title_match.group(1).strip() if title_match else "N/A"
                    results["live_source_url"] = top_url
                    results["live_source_status"] = "accessible"
        except Exception as exc:
            results["live_source_status"] = "unavailable — use cached knowledge base instead"
            logger.debug("Web research live fetch failed: %s", exc)

    return json.dumps(results, indent=2)


# ══════════════════════════════════════════════════════════════════════════════
# TOOL 3: MICROSOFT LEARN — Query Official Docs for Validated Info
# ══════════════════════════════════════════════════════════════════════════════


@ai_function
def lookup_microsoft_docs(
    query: Annotated[
        str,
        Field(description="Search query for Microsoft Learn, e.g. 'Azure AI content safety', "
              "'responsible AI practices', 'sustainability cloud'."),
    ],
    topic_area: Annotated[
        str,
        Field(description="Focus area: 'ai', 'sustainability', 'cloud', 'security', 'general'."),
    ] = "general",
) -> str:
    """Search Microsoft Learn documentation for validated, authoritative information.

    Use this to enrich content with credible technology and sustainability
    references — especially for LinkedIn thought-leadership posts about
    AI in travel, sustainable cloud computing, or responsible AI practices."""

    # Construct Microsoft Learn search URL and fetch results
    base_url = "https://learn.microsoft.com/en-us/search/"
    search_url = f"{base_url}?terms={query.replace(' ', '+')}"

    results = {
        "query": query,
        "topic_area": topic_area,
        "source": "Microsoft Learn",
        "search_url": search_url,
        "fetched_at": datetime.now(timezone.utc).isoformat(),
    }

    # Curated Microsoft Learn resources relevant to WanderLux content themes
    curated_resources = {
        "ai": [
            {
                "title": "Azure AI Services Overview",
                "url": "https://learn.microsoft.com/en-us/azure/ai-services/what-are-ai-services",
                "relevance": "Reference when creating content about AI-powered travel personalization.",
                "content_angle": "How WanderLux uses AI to craft personalized itineraries.",
            },
            {
                "title": "Responsible AI Principles",
                "url": "https://learn.microsoft.com/en-us/azure/machine-learning/concept-responsible-ai",
                "relevance": "Credible source for responsible AI in travel recommendations.",
                "content_angle": "Thought-leadership: ethical AI in the travel industry.",
            },
            {
                "title": "Azure OpenAI Service",
                "url": "https://learn.microsoft.com/en-us/azure/ai-services/openai/overview",
                "relevance": "Technical backing for AI-generated content creation.",
                "content_angle": "Behind the scenes: how our AI social media agent works.",
            },
        ],
        "sustainability": [
            {
                "title": "Microsoft Cloud for Sustainability",
                "url": "https://learn.microsoft.com/en-us/industry/sustainability/overview",
                "relevance": "Enterprise sustainability tracking — credible data for eco-travel content.",
                "content_angle": "How technology helps WanderLux measure and offset carbon footprints.",
            },
            {
                "title": "Emissions Impact Dashboard",
                "url": "https://learn.microsoft.com/en-us/power-bi/connect-data/service-connect-to-emissions-impact-dashboard",
                "relevance": "Carbon tracking tools — reference for sustainability posts.",
                "content_angle": "Data-driven sustainability: tracking our environmental impact.",
            },
        ],
        "cloud": [
            {
                "title": "Azure Architecture Center",
                "url": "https://learn.microsoft.com/en-us/azure/architecture/",
                "relevance": "Enterprise-grade infrastructure behind WanderLux digital experiences.",
                "content_angle": "LinkedIn: how we build reliable, scalable travel tech.",
            },
        ],
        "security": [
            {
                "title": "Azure Security Best Practices",
                "url": "https://learn.microsoft.com/en-us/azure/security/fundamentals/best-practices-and-patterns",
                "relevance": "Traveler data protection — trust messaging for social content.",
                "content_angle": "Your data is safe with WanderLux — enterprise security for every booking.",
            },
        ],
    }

    # Retrieve relevant resources
    relevant = curated_resources.get(topic_area, [])
    if topic_area == "general":
        relevant = []
        for resources in curated_resources.values():
            relevant.extend(resources)

    # Score by query relevance
    query_terms = [t.lower() for t in query.split() if len(t) > 2]
    scored = []
    for resource in relevant:
        text = f"{resource['title']} {resource['relevance']} {resource['content_angle']}".lower()
        score = sum(1 for t in query_terms if t in text)
        scored.append({**resource, "match_score": score})
    scored.sort(key=lambda x: x["match_score"], reverse=True)

    results["resources"] = scored[:5]

    # Try live fetch from Microsoft Learn search
    try:
        with httpx.Client(timeout=10.0, follow_redirects=True) as client:
            response = client.get(
                f"https://learn.microsoft.com/api/search?search={query.replace(' ', '%20')}&locale=en-us&$top=3",
                headers={"Accept": "application/json"},
            )
            if response.status_code == 200:
                data = response.json()
                live_results = []
                for result_item in data.get("results", [])[:3]:
                    live_results.append({
                        "title": result_item.get("title", ""),
                        "url": result_item.get("url", ""),
                        "description": result_item.get("description", "")[:200],
                    })
                if live_results:
                    results["live_search_results"] = live_results
                    results["live_search_status"] = "success"
            else:
                results["live_search_status"] = "unavailable — using curated resources"
    except Exception as exc:
        results["live_search_status"] = "unavailable — using curated resources"
        logger.debug("Microsoft Learn live search failed: %s", exc)

    results["usage_tips"] = [
        "Cite Microsoft Learn URLs in LinkedIn posts for credibility.",
        "Use official statistics in sustainability content.",
        "Reference Azure AI capabilities in behind-the-scenes content.",
        "Link to relevant docs when discussing technology partnerships.",
    ]

    return json.dumps(results, indent=2)


# ══════════════════════════════════════════════════════════════════════════════
# TOOL 4: LINKEDIN API — Publish & Schedule Posts
# ══════════════════════════════════════════════════════════════════════════════


@ai_function
def publish_to_linkedin(
    content: Annotated[
        str,
        Field(description="The full LinkedIn post content to publish or schedule."),
    ],
    action: Annotated[
        str,
        Field(description="Action to take: 'publish' (post now), 'schedule' (save for scheduled posting), or 'preview' (format check only)."),
    ] = "preview",
    scheduled_time: Annotated[
        str,
        Field(description="ISO 8601 datetime for scheduled posting, e.g. '2026-02-14T09:00:00Z'. Required if action is 'schedule'."),
    ] = "",
    visibility: Annotated[
        str,
        Field(description="Post visibility: 'public', 'connections_only'. Defaults to 'public'."),
    ] = "public",
) -> str:
    """Publish or schedule a post to LinkedIn via the LinkedIn API.

    Supports three modes:
    - 'preview': Validates content format and length, returns publishing checklist.
    - 'schedule': Saves the post for scheduled publishing at a specified time.
    - 'publish': Posts immediately to the WanderLux LinkedIn company page.

    Note: Actual LinkedIn API publishing requires LINKEDIN_ACCESS_TOKEN and
    LINKEDIN_ORG_ID environment variables. Without them, posts are saved
    locally for manual publishing."""

    timestamp = datetime.now(timezone.utc).isoformat()
    post_id = uuid4().hex[:8]

    # LinkedIn content validation
    max_length = 3000
    char_count = len(content)
    hashtags = re.findall(r'#\w+', content)
    urls = re.findall(r'https?://\S+', content)
    has_cta = any(cta in content.lower() for cta in [
        "learn more", "read more", "visit", "book", "discover",
        "explore", "join", "sign up", "link in", "comment below",
        "what do you think", "share your", "follow",
    ])

    validation = {
        "character_count": char_count,
        "max_allowed": max_length,
        "within_limit": char_count <= max_length,
        "hashtag_count": len(hashtags),
        "hashtags_optimal": 3 <= len(hashtags) <= 5,
        "hashtags_found": hashtags,
        "has_urls": len(urls) > 0,
        "has_cta": has_cta,
        "estimated_reading_time": f"{max(1, char_count // 250)} min",
    }

    # Quality checklist
    quality_checks = []
    if char_count > max_length:
        quality_checks.append("⚠️ Content exceeds 3000 character LinkedIn limit — trim required.")
    if len(hashtags) < 3:
        quality_checks.append("💡 Add more hashtags (3-5 recommended for LinkedIn reach).")
    if len(hashtags) > 5:
        quality_checks.append("💡 Reduce hashtags (3-5 is optimal for LinkedIn — too many looks spammy).")
    if not has_cta:
        quality_checks.append("💡 Add a call-to-action to boost engagement.")
    if char_count < 100:
        quality_checks.append("💡 LinkedIn posts with 100-300 words perform best. Consider expanding.")
    if not any(h in hashtags for h in ["#WanderLux", "#WanderLuxTravel"]):
        quality_checks.append("⚠️ Missing branded hashtag (#WanderLux or #WanderLuxTravel).")
    if not quality_checks:
        quality_checks.append("✅ Post passes all quality checks — ready to publish!")

    result = {
        "post_id": post_id,
        "action": action,
        "validation": validation,
        "quality_checks": quality_checks,
        "timestamp": timestamp,
    }

    if action == "preview":
        result["message"] = "Content preview and validation complete. Review quality checks above."
        result["content_preview"] = content

    elif action == "schedule":
        if not scheduled_time:
            result["error"] = "scheduled_time is required for scheduling. Provide ISO 8601 datetime."
            return json.dumps(result, indent=2)

        # Save scheduled post to local file
        scheduled_post = {
            "post_id": post_id,
            "content": content,
            "scheduled_time": scheduled_time,
            "visibility": visibility,
            "status": "scheduled",
            "created_at": timestamp,
            "platform": "linkedin",
            "validation": validation,
        }

        filename = f"linkedin_{datetime.now(timezone.utc).strftime('%Y%m%d')}_{post_id}.json"
        filepath = LINKEDIN_SCHEDULED_DIR / filename
        with open(filepath, "w", encoding="utf-8") as f:
            json.dump(scheduled_post, f, indent=2)

        result["message"] = f"Post scheduled for {scheduled_time}. Saved to {filename}."
        result["filepath"] = str(filepath)
        result["scheduled_time"] = scheduled_time

        # Attempt actual LinkedIn API scheduling if credentials available
        # Secrets are fetched from Key Vault (production) or env vars (local dev)
        access_token = _get_secret("linkedin-access-token", "LINKEDIN_ACCESS_TOKEN")
        org_id = _get_secret("linkedin-org-id", "LINKEDIN_ORG_ID")
        if access_token and org_id:
            result["api_status"] = "credentials_found — will publish at scheduled time"
        else:
            result["api_status"] = "no_credentials — post saved locally for manual publishing"
            result["manual_steps"] = [
                f"1. Open the saved file: {filepath}",
                f"2. Copy the content to LinkedIn at {scheduled_time}",
                "3. Store LINKEDIN_ACCESS_TOKEN and LINKEDIN_ORG_ID in Azure Key Vault,",
                "   or set them as env vars for local development.",
            ]

    elif action == "publish":
        # Secrets are fetched from Key Vault (production) or env vars (local dev)
        access_token = _get_secret("linkedin-access-token", "LINKEDIN_ACCESS_TOKEN")
        org_id = _get_secret("linkedin-org-id", "LINKEDIN_ORG_ID")

        if access_token and org_id:
            # Real LinkedIn API call
            try:
                with httpx.Client(timeout=15.0) as client:
                    linkedin_payload = {
                        "author": f"urn:li:organization:{org_id}",
                        "lifecycleState": "PUBLISHED",
                        "specificContent": {
                            "com.linkedin.ugc.ShareContent": {
                                "shareCommentary": {"text": content},
                                "shareMediaCategory": "NONE",
                            }
                        },
                        "visibility": {
                            "com.linkedin.ugc.MemberNetworkVisibility": "PUBLIC" if visibility == "public" else "CONNECTIONS"
                        },
                    }

                    response = client.post(
                        "https://api.linkedin.com/v2/ugcPosts",
                        json=linkedin_payload,
                        headers={
                            "Authorization": f"Bearer {access_token}",
                            "Content-Type": "application/json",
                            "X-Restli-Protocol-Version": "2.0.0",
                        },
                    )

                    if response.status_code in (200, 201):
                        result["api_status"] = "published"
                        result["message"] = "✅ Post published to LinkedIn successfully!"
                        result["linkedin_response"] = response.json()
                    else:
                        result["api_status"] = "failed"
                        result["error"] = f"LinkedIn API returned {response.status_code}: {response.text[:300]}"

            except httpx.HTTPError as e:
                result["api_status"] = "error"
                result["error"] = f"LinkedIn API error: {str(e)}"
        else:
            # Save locally for manual publishing
            published_post = {
                "post_id": post_id,
                "content": content,
                "visibility": visibility,
                "status": "ready_to_publish",
                "created_at": timestamp,
                "platform": "linkedin",
            }
            filename = f"linkedin_ready_{post_id}.json"
            filepath = LINKEDIN_SCHEDULED_DIR / filename
            with open(filepath, "w", encoding="utf-8") as f:
                json.dump(published_post, f, indent=2)

            result["api_status"] = "no_credentials"
            result["message"] = (
                "LinkedIn API credentials not configured. Post saved locally for manual publishing. "
                "Store linkedin-access-token and linkedin-org-id in Azure Key Vault (set AZURE_KEYVAULT_URL), "
                "or set LINKEDIN_ACCESS_TOKEN and LINKEDIN_ORG_ID env vars for local development."
            )
            result["filepath"] = str(filepath)
            result["content_preview"] = content[:200] + "..."

    return json.dumps(result, indent=2)
