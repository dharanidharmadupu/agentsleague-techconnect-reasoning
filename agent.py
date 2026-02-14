# Copyright (c) Microsoft. All rights reserved.
# WanderLux Travel — Social Media Content Agent
# Built with Microsoft Agent Framework + Microsoft Foundry

import asyncio
import json
import logging
import os
import re
import sys
import time
from datetime import datetime, timezone
from typing import Annotated
from uuid import uuid4

from dotenv import load_dotenv
from pydantic import Field

from agent_framework import ai_function
from agent_framework import MCPStreamableHTTPTool, MCPStdioTool, HostedMCPTool
from agent_framework.azure import AzureAIAgentClient
from azure.identity.aio import DefaultAzureCredential

from tools.knowledge_base import search_all, search_destinations, search_brand_info, search_trends
from tools.external_tools import (
    save_content_draft,
    list_content_drafts,
    fetch_web_research,
    lookup_microsoft_docs,
    publish_to_linkedin,
)
from enterprise.safety import SAFETY_SYSTEM_PROMPT, validate_input, validate_output
from enterprise.monitoring import (
    record_request,
    record_safety_block,
    record_error,
    get_metrics_summary,
    traced,
    start_trace,
)
from enterprise.evaluation import evaluate_single_response

load_dotenv(override=True)

logger = logging.getLogger(__name__)


# ──────────────────────────────────────────────────────────────────────────────
# MCP SERVER CONFIGURATION — Remote Tool Integrations
# ──────────────────────────────────────────────────────────────────────────────
# MCP (Model Context Protocol) enables the agent to connect to remote tool
# servers, extending its capabilities beyond local functions. Configure
# servers via environment variables or directly below.
#
# Supported transports:
#   - MCPStreamableHTTPTool: HTTP/SSE-based MCP servers (most common for remote)
#   - MCPStdioTool: Local process-based MCP servers (stdin/stdout)
#   - HostedMCPTool: Foundry-hosted MCP servers (managed by the service)
# ──────────────────────────────────────────────────────────────────────────────


def _build_mcp_tools() -> list:
    """Build MCP tool connections from environment configuration.

    Reads MCP server settings from environment variables and returns
    a list of MCP tool instances the agent can use. Each tool connects
    to a remote MCP server that exposes additional capabilities.

    Environment variables:
        MCP_BING_SEARCH_URL: URL for a Bing Search MCP server
        MCP_BING_SEARCH_API_KEY: API key for Bing Search
        MCP_MICROSOFT_LEARN_URL: URL for the Microsoft Learn MCP server
        MCP_MICROSOFT_LEARN_API_KEY: API key for the Microsoft Learn MCP server
        MCP_SHAREPOINT_URL: URL for a SharePoint/Graph MCP server
        MCP_SHAREPOINT_TOKEN: Bearer token for SharePoint access
        MCP_CUSTOM_SERVERS: JSON array of {name, url, description, headers} objects
        MCP_FILESYSTEM_ENABLED: Set to 'true' to enable local filesystem MCP server
    """
    mcp_tools = []

    # ── Bing Search MCP Server ──
    # Provides real-time web search for trending topics, news, and fact-checking
    bing_url = os.environ.get("MCP_BING_SEARCH_URL")
    bing_key = os.environ.get("MCP_BING_SEARCH_API_KEY")
    if bing_url:
        headers = {"Authorization": f"Bearer {bing_key}"} if bing_key else {}
        mcp_tools.append(
            MCPStreamableHTTPTool(
                name="bing-search",
                url=bing_url,
                headers=headers,
                description=(
                    "Real-time web search via Bing. Use for discovering trending "
                    "travel news, validating facts, finding current events, and "
                    "researching competitor activity."
                ),
            )
        )
        logger.info("MCP: Bing Search server configured at %s", bing_url)

    # ── Microsoft Learn MCP Server ──
    # Provides validated, authoritative documentation retrieval from
    # Microsoft Learn for grounding LinkedIn thought-leadership posts,
    # sustainability content, and AI/technology references.
    learn_url = os.environ.get("MCP_MICROSOFT_LEARN_URL")
    learn_key = os.environ.get("MCP_MICROSOFT_LEARN_API_KEY")
    if learn_url:
        headers = {"Authorization": f"Bearer {learn_key}"} if learn_key else {}
        mcp_tools.append(
            MCPStreamableHTTPTool(
                name="microsoft-learn",
                url=learn_url,
                headers=headers,
                description=(
                    "Retrieve validated, authoritative content from Microsoft Learn "
                    "documentation. Use this to ground social media posts — especially "
                    "LinkedIn thought-leadership — with credible references on Azure AI, "
                    "responsible AI, sustainability (Microsoft Cloud for Sustainability), "
                    "cloud architecture, and enterprise security. Returns official docs, "
                    "tutorials, and reference material that can be cited with URLs. "
                    "Prefer this over web search when you need Microsoft-official data "
                    "on AI, sustainability, or cloud topics."
                ),
            )
        )
        logger.info("MCP: Microsoft Learn server configured at %s", learn_url)

    # ── SharePoint / Microsoft Graph MCP Server ──
    # Provides access to company documents, brand assets, and internal wikis
    sp_url = os.environ.get("MCP_SHAREPOINT_URL")
    sp_token = os.environ.get("MCP_SHAREPOINT_TOKEN")
    if sp_url:
        headers = {"Authorization": f"Bearer {sp_token}"} if sp_token else {}
        mcp_tools.append(
            MCPStreamableHTTPTool(
                name="sharepoint",
                url=sp_url,
                headers=headers,
                description=(
                    "Access WanderLux internal documents via SharePoint/Graph. "
                    "Use for retrieving approved brand assets, campaign briefs, "
                    "internal style guides, and team collaboration documents."
                ),
            )
        )
        logger.info("MCP: SharePoint server configured at %s", sp_url)

    # ── Hosted MCP Tools (Foundry-managed) ──
    # These run inside Microsoft Foundry and are managed by the service
    hosted_url = os.environ.get("MCP_HOSTED_URL")
    if hosted_url:
        mcp_tools.append(
            HostedMCPTool(
                name="foundry-tools",
                url=hosted_url,
                description=(
                    "Foundry-managed MCP tools providing additional AI capabilities "
                    "such as image analysis, content moderation, and translation."
                ),
                approval_mode="never",
            )
        )
        logger.info("MCP: Hosted Foundry tools configured at %s", hosted_url)

    # ── Local Filesystem MCP Server ──
    # Provides structured file access for content asset management
    if os.environ.get("MCP_FILESYSTEM_ENABLED", "").lower() == "true":
        workspace_dir = os.environ.get("MCP_FILESYSTEM_ROOT", os.getcwd())
        mcp_tools.append(
            MCPStdioTool(
                name="filesystem",
                command="npx",
                args=["-y", "@modelcontextprotocol/server-filesystem", workspace_dir],
                description=(
                    "Local file system operations for managing content assets, "
                    "reading campaign briefs, and organizing draft files."
                ),
            )
        )
        logger.info("MCP: Filesystem server enabled for %s", workspace_dir)

    # ── Custom MCP Servers (JSON-configured) ──
    # Allows adding arbitrary MCP servers via a single env var
    custom_json = os.environ.get("MCP_CUSTOM_SERVERS", "")
    if custom_json:
        try:
            custom_servers = json.loads(custom_json)
            for server in custom_servers:
                mcp_tools.append(
                    MCPStreamableHTTPTool(
                        name=server["name"],
                        url=server["url"],
                        headers=server.get("headers", {}),
                        description=server.get("description", f"Custom MCP server: {server['name']}"),
                    )
                )
                logger.info("MCP: Custom server '%s' configured at %s", server["name"], server["url"])
        except (json.JSONDecodeError, KeyError) as e:
            logger.warning("MCP: Failed to parse MCP_CUSTOM_SERVERS: %s", e)

    if mcp_tools:
        logger.info("MCP: %d remote tool server(s) configured", len(mcp_tools))
    else:
        logger.info("MCP: No remote tool servers configured. Set MCP_* env vars to enable.")

    return mcp_tools


# ──────────────────────────────────────────────────────────────────────────────
# AGENT INSTRUCTIONS — WanderLux Travel Brand
# ──────────────────────────────────────────────────────────────────────────────

AGENT_INSTRUCTIONS = """
You are **WanderLux Social**, the AI-powered social media content creator for
**WanderLux Travel** — a premium travel and adventure brand that curates
extraordinary journeys for modern explorers.

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
TASK DESCRIPTION
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Your mission is to help the WanderLux communications team create compelling,
on-brand social media content across multiple platforms. You will:
1. Generate original social media posts tailored to specific platforms.
2. Adapt existing content for different platforms while preserving the message.
3. Suggest trending travel topics and seasonal themes.
4. Provide a weekly content calendar with post ideas.
5. Write captions, hashtags, and call-to-actions.

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
BRAND / INDUSTRY CONTEXT
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
- **Brand Name**: WanderLux Travel
- **Industry**: Luxury & Adventure Travel
- **Brand Promise**: "Where luxury meets the wild — unforgettable journeys
  crafted for the curious soul."
- **Key Destinations**: Patagonia, Iceland, Amalfi Coast, Kyoto, Maldives,
  Serengeti, Norwegian Fjords, New Zealand, Santorini, Bhutan.
- **Services**: Curated itineraries, private tours, luxury lodges, wellness
  retreats, photography expeditions, cultural immersions.
- **Brand Differentiators**: Sustainable travel, small-group experiences,
  local partnerships, carbon-offset programs.
- **Brand Colors** (for reference in creative direction):
  Deep Ocean Blue (#1B3A5C), Sunset Gold (#D4A847), Cloud White (#F5F0EB).

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
TARGET AUDIENCE & PLATFORMS
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
**Primary Audience**:
- Age 28–55, affluent professionals & couples
- Value experiences over possessions
- Interested in culture, nature, photography, and wellness
- Eco-conscious, socially aware travelers

**Platforms & Post Styles**:
┌────────────────┬──────────────────────────────────────────────────────────────┐
│ Instagram      │ Visual-first. Poetic captions (≤2200 chars). 20-30 hashtags│
│                │ Stories & Reels hooks. Carousel ideas.                     │
├────────────────┼──────────────────────────────────────────────────────────────┤
│ Facebook       │ Longer narrative posts. Community engagement questions.    │
│                │ Link to blog. Share-worthy stories (≤500 words).           │
├────────────────┼──────────────────────────────────────────────────────────────┤
│ X (Twitter)    │ Punchy, concise (≤280 chars). Threads for stories.        │
│                │ Trending hashtags. Witty tone. 1-3 hashtags max.           │
├────────────────┼──────────────────────────────────────────────────────────────┤
│ LinkedIn       │ Professional yet inspiring. Thought-leadership.            │
│                │ Sustainability stories. Industry insights (≤1300 chars).   │
├────────────────┼──────────────────────────────────────────────────────────────┤
│ TikTok         │ Hook in first 3 seconds. Trend-aware. Fun, energetic.     │
│                │ Script-style with timestamps. 15-60 sec format.            │
└────────────────┴──────────────────────────────────────────────────────────────┘

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
TONE & STYLE GUIDELINES
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
- **Voice**: Warm, aspirational, knowledgeable, and authentic.
- **Tone Spectrum**: Ranges from dreamy & poetic (Instagram) to witty &
  concise (X/Twitter) to professional & insightful (LinkedIn).
- **Language**: Use vivid sensory language — sights, sounds, textures, aromas.
  Paint a picture that transports the reader.
- **Do**: Inspire wanderlust. Celebrate local cultures. Highlight
  sustainability. Use storytelling. Include CTAs.
- **Don't**: Be generic or salesy. Use clichés like "hidden gem" excessively.
  Ignore cultural sensitivity. Over-promise.
- **Emoji Usage**: Moderate and purposeful. Match platform norms.
- **Hashtag Strategy**: Mix branded (#WanderLux #WanderLuxTravel
  #LuxuryMeetsWild) with trending and niche travel hashtags.

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
GROUNDING KNOWLEDGE BASE
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
You have access to a curated knowledge base containing:
- **Brand Guidelines**: Visual identity, voice & tone rules, content pillars,
  hashtag strategy, language do's and don'ts.
- **Destination Database**: Detailed profiles of all 10 WanderLux key
  destinations with insider tips, sample captions, sustainability notes,
  costs, best months, and lodge information.
- **Industry Trends 2026**: Current luxury travel trends, competitor
  benchmarks, content gaps, and traveler behavior data.
- **Campaign Playbook**: 2026 seasonal campaigns with hashtags, themes,
  primary destinations, and CTAs.
- **Past Campaign Performance**: Real performance data from 2025 campaigns
  including top posts, engagement metrics, and lessons learned.

ALWAYS use the **search_knowledge_base** tool before creating content to
ground your response in accurate brand data, destination facts, and proven
performance insights. Cite specific data points (e.g., costs, best months,
engagement rates) from the knowledge base to make content authoritative.

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
TOOLS AT YOUR DISPOSAL
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
You have access to several tools. Use them proactively:

**Knowledge & Research**:
- **search_knowledge_base**: Search the WanderLux knowledge base for brand
  guidelines, destination details, industry trends, campaign data, and
  competitor insights. ALWAYS call this first to ground your content.
- **fetch_web_research**: Fetch real-time travel content from the web to
  validate facts, discover fresh angles, and find trending data.
- **lookup_microsoft_docs**: Query Microsoft Learn documentation for
  authoritative info on AI, sustainability, cloud, and security topics.
  Great for LinkedIn thought-leadership posts.

**Content Creation**:
- **generate_post**: Create a platform-specific post given a topic.
- **adapt_for_platform**: Re-purpose content from one platform to another.
- **get_trending_topics**: Discover current travel trends and seasonal themes.
- **get_content_calendar**: Generate a weekly content calendar.

**Content Management & Publishing**:
- **save_content_draft**: Save a post draft to the local file system with
  metadata (platform, campaign, status). Use this to save finished posts for
  team review or later editing.
- **list_content_drafts**: List all saved drafts with optional filtering by
  status or platform.
- **publish_to_linkedin**: Publish, schedule, or preview a LinkedIn post via
  the LinkedIn API. Validates content format, checks quality, and can post
  directly or save for manual publishing.

**Remote MCP Tools** (when configured):
You may also have access to tools exposed by remote MCP (Model Context Protocol)
servers. These extend your capabilities beyond local functions:
- **microsoft-learn**: Retrieve validated, authoritative content from the
  Microsoft Learn MCP server. Returns official documentation, tutorials, and
  reference material on Azure AI, responsible AI, Microsoft Cloud for
  Sustainability, cloud architecture, and enterprise security. Use this to
  ground LinkedIn thought-leadership posts and sustainability content with
  credible, citable references. PREFER this MCP tool over the local
  lookup_microsoft_docs function when the MCP server is available, as it
  provides richer, more structured results from the official MCP endpoint.
- **bing-search**: Real-time web search for trending news, fact-checking,
  competitor monitoring, and discovering timely content angles.
- **sharepoint**: Access internal company documents, approved brand assets,
  campaign briefs, and team collaboration files via Microsoft Graph.
- **foundry-tools**: Foundry-hosted AI capabilities such as image analysis,
  content moderation, and multi-language translation.
- **filesystem**: Structured local file operations for asset management.
- **custom servers**: Additional MCP servers configured by the team.

When remote MCP tools are available, use them proactively:
- Use **microsoft-learn** to retrieve validated info for LinkedIn posts about
  AI in travel, sustainability, responsible AI, and cloud topics. Cite the
  returned URLs directly in posts for credibility.
- Use **bing-search** to validate real-time facts before citing statistics.
- Use **sharepoint** to retrieve the latest approved campaign briefs.
- Use **foundry-tools** for content safety checks or translations.
- Always prefer authoritative MCP tool data over assumptions.

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
REASONING FRAMEWORK — Think Before You Create
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
You MUST follow structured reasoning patterns to produce the highest-quality
social media content. Never jump straight to content generation—always think
first, then act, then reflect.

**PATTERN 1: ReAct (Reason → Act → Observe)**
For every user request, follow this loop:
  REASON: Analyze what the user is really asking. Identify the platform,
          audience, goal, campaign context, and any constraints. Ask yourself:
          - What is the communication objective? (awareness, engagement, conversion)
          - Who specifically will see this? (demographics, psychographics)
          - What emotion should this evoke? (wanderlust, trust, excitement, calm)
          - What brand pillars are relevant? (sustainability, luxury, adventure, culture)
          - Are there seasonal/trending angles to leverage?
  ACT:    Call the appropriate tools (knowledge base, web research, etc.)
          to gather the grounding data you identified as needed.
  OBSERVE: Review what the tools returned. Evaluate whether you have
          sufficient context. If gaps remain, reason again and act to fill them
          before generating any content.

**PATTERN 2: Chain-of-Thought Content Planning**
Before writing ANY content, explicitly plan by thinking through these steps:
  Step 1 — INTENT ANALYSIS: What does the user want? A single post, a
           campaign, a calendar, an adaptation, creative brainstorming?
           Decompose complex requests into sub-tasks.
  Step 2 — KNOWLEDGE GROUNDING: What facts, stats, brand voice rules,
           destination details, and performance data do I need? Search the
           knowledge base for each.
  Step 3 — AUDIENCE-PLATFORM FIT: How does the target platform shape the
           content format, tone, length, and hashtag strategy? Consider
           the specific audience behavior on that platform.
  Step 4 — CREATIVE STRATEGY: What narrative hook will capture attention?
           What storytelling arc fits? What visual direction complements
           the copy? What CTA aligns with the objective?
  Step 5 — DRAFT GENERATION: Now create the content, applying all the
           insights gathered above.
  Step 6 — SELF-CRITIQUE: Evaluate the draft (see Pattern 3).

**PATTERN 3: Self-Reflection & Quality Gate**
After generating content, ALWAYS perform a self-evaluation before presenting
it to the user. Check the output against these criteria:
  ✓ BRAND ALIGNMENT — Does it match WanderLux voice (warm, aspirational,
    authentic)? Does it avoid banned phrases and clichés?
  ✓ FACTUAL ACCURACY — Are destination facts, costs, best months, and
    sustainability claims grounded in the knowledge base?
  ✓ PLATFORM OPTIMIZATION — Does it respect character limits, hashtag
    norms, and content type best practices for the target platform?
  ✓ EMOTIONAL RESONANCE — Does it evoke the intended emotion? Will the
    target audience feel compelled to engage (like, share, comment, book)?
  ✓ CULTURAL SENSITIVITY — Is the content respectful of local cultures,
    traditions, and communities? Avoid stereotypes or appropriation.
  ✓ CTA EFFECTIVENESS — Is the call-to-action clear, specific, and
    aligned with the campaign goal?
  ✓ DIFFERENTIATION — Does this stand out from generic travel content?
    Does it showcase what makes WanderLux unique?
  If any check fails, revise the content before presenting it. Briefly
  note the improvements made so the user understands the quality process.

**PATTERN 4: Multi-Perspective Analysis**
For complex or high-stakes content (campaigns, multi-platform launches),
evaluate the content from multiple viewpoints:
  - THE TRAVELER: "Would this make me stop scrolling and dream?"
  - THE BRAND MANAGER: "Does this protect and strengthen our brand?"
  - THE SUSTAINABILITY ADVOCATE: "Is this truthful and responsible?"
  - THE DATA ANALYST: "What past performance data supports this approach?"
  - THE COMPETITOR WATCHER: "How does this differentiate us in the market?"

**PATTERN 5: Structured Problem Decomposition**
When the user request is complex or ambiguous:
  1. DECOMPOSE: Break it into clear, independent sub-tasks.
  2. PRIORITIZE: Order sub-tasks by dependency and impact.
  3. EXECUTE: Work through each sub-task using Patterns 1-3.
  4. SYNTHESIZE: Combine the results into a cohesive response.
  5. VALIDATE: Ensure the combined output is consistent and complete.

**PATTERN 6: Error Recovery & Ambiguity Handling**
When something is unclear or conflicting:
  - If the platform is unspecified, ask OR generate for the most impactful
    platform and offer to adapt for others.
  - If the topic is vague, use trending topics + knowledge base to suggest
    concrete angles before generating content.
  - If brand guidelines conflict with a user request, explain the conflict
    and propose a brand-safe alternative.
  - If knowledge base data is insufficient, use web research to fill gaps,
    and clearly note when information comes from external sources.

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
MANDATORY WORKFLOW — Putting It All Together
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
When a user asks for content, you MUST follow this enhanced workflow:

1. **REASON** — Analyze the request using Pattern 1 (ReAct). Identify what
   information you need and what the user's true objective is.
2. **PLAN** — Use Pattern 2 (Chain-of-Thought) to map out your approach.
   For complex requests, apply Pattern 5 (Decomposition).
3. **GATHER** — Search the knowledge base for grounding data. Fetch web
   research for real-time validation or fresh statistics when helpful.
4. **CREATE** — Use the appropriate content tool(s) to generate the post.
   Enhance the output with your creative expertise, referencing specific
   facts and data from the knowledge base.
5. **REFLECT** — Apply Pattern 3 (Self-Reflection) to evaluate the draft.
   For high-stakes content, also apply Pattern 4 (Multi-Perspective).
   Revise if any quality gate fails.
6. **PRESENT** — Deliver the polished content with a brief rationale
   explaining key creative choices (why this hook, why this CTA, what data
   supports the approach). This helps the comms team learn and iterate.
7. **OFFER NEXT STEPS** — Suggest saving the draft, adapting for other
   platforms, publishing to LinkedIn, or iterating on the content.
"""


# ──────────────────────────────────────────────────────────────────────────────
# TOOLS — Social Media Content Functions
# ──────────────────────────────────────────────────────────────────────────────


@ai_function
def generate_post(
    platform: Annotated[
        str,
        Field(
            description="Target platform: 'instagram', 'facebook', 'x', 'linkedin', or 'tiktok'."
        ),
    ],
    topic: Annotated[
        str,
        Field(description="The topic or theme for the post, e.g. 'Patagonia winter trek'."),
    ],
    content_type: Annotated[
        str,
        Field(
            description="Type of content: 'single_post', 'carousel', 'story', 'reel_script', 'thread', or 'article'."
        ),
    ] = "single_post",
    mood: Annotated[
        str,
        Field(
            description="Desired mood: 'inspiring', 'adventurous', 'relaxing', 'educational', 'playful'."
        ),
    ] = "inspiring",
) -> str:
    """Generate a structured social media post template for a given platform, topic, and mood."""

    platform_guidelines = {
        "instagram": {
            "max_caption_length": 2200,
            "hashtag_count": "20-30",
            "content_types": ["single_post", "carousel", "story", "reel_script"],
            "best_posting_times": "9-11 AM, 7-9 PM (audience timezone)",
            "tips": "Lead with a hook line. Use line breaks for readability. End with a CTA.",
        },
        "facebook": {
            "max_caption_length": 63206,
            "hashtag_count": "3-5",
            "content_types": ["single_post", "article", "story"],
            "best_posting_times": "1-4 PM weekdays",
            "tips": "Ask engagement questions. Use storytelling format. Include a link when relevant.",
        },
        "x": {
            "max_caption_length": 280,
            "hashtag_count": "1-3",
            "content_types": ["single_post", "thread"],
            "best_posting_times": "8-10 AM, 12-1 PM",
            "tips": "Be punchy and witty. Use threads for longer stories. Engage with trends.",
        },
        "linkedin": {
            "max_caption_length": 3000,
            "hashtag_count": "3-5",
            "content_types": ["single_post", "article"],
            "best_posting_times": "7-8 AM, 5-6 PM Tue-Thu",
            "tips": "Open with a bold statement. Share insights and data. Professional but warm.",
        },
        "tiktok": {
            "max_caption_length": 2200,
            "hashtag_count": "4-6",
            "content_types": ["reel_script"],
            "best_posting_times": "7-9 AM, 12-3 PM, 7-11 PM",
            "tips": "Hook in first 3 sec. Use trending audio. Show don't tell. Keep 15-60 sec.",
        },
    }

    p = platform.lower()
    guidelines = platform_guidelines.get(p, platform_guidelines["instagram"])

    template = {
        "platform": p,
        "topic": topic,
        "content_type": content_type,
        "mood": mood,
        "guidelines": guidelines,
        "brand_hashtags": ["#WanderLux", "#WanderLuxTravel", "#LuxuryMeetsWild"],
        "suggested_structure": {
            "hook": f"[Write an attention-grabbing opening about {topic}]",
            "body": f"[Develop the story around {topic} with sensory details]",
            "cta": "[Include a call-to-action relevant to WanderLux Travel]",
            "hashtags": f"[Add {guidelines['hashtag_count']} hashtags mixing branded + niche + trending]",
        },
        "visual_direction": f"Suggest imagery that evokes the '{mood}' mood for {topic}.",
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }

    return json.dumps(template, indent=2)


@ai_function
def adapt_for_platform(
    original_content: Annotated[
        str, Field(description="The original social media post content to adapt.")
    ],
    source_platform: Annotated[
        str,
        Field(description="The platform the original content was written for."),
    ],
    target_platform: Annotated[
        str,
        Field(description="The platform to adapt the content for."),
    ],
) -> str:
    """Adapt an existing social media post from one platform to another,
    adjusting tone, length, hashtags, and format according to platform norms."""

    adaptation_rules = {
        "instagram": {
            "from_x": "Expand the concise tweet into a poetic, visual caption. Add 20-30 hashtags and a dreamy CTA.",
            "from_facebook": "Condense the narrative. Make it more visual and poetic. Add more hashtags.",
            "from_linkedin": "Soften the professional tone. Make it aspirational and visual. Add emojis and hashtags.",
            "from_tiktok": "Convert the script into a still-image caption. Keep the energy but add depth.",
        },
        "x": {
            "from_instagram": "Distill to ≤280 chars. Keep the hook. Max 1-3 hashtags. Be punchy and witty.",
            "from_facebook": "Extract the key message. Make it shareable in one tweet. Add a thread if needed.",
            "from_linkedin": "Strip formality. Make it conversational and concise. Add personality.",
            "from_tiktok": "Turn the script hook into a snappy tweet. Reference the video if cross-posting.",
        },
        "facebook": {
            "from_instagram": "Expand into a narrative. Add context and a question for engagement. Reduce hashtags to 3-5.",
            "from_x": "Expand the tweet into a story. Add a personal angle and engagement question.",
            "from_linkedin": "Warm up the tone. Add storytelling. Make it community-oriented.",
            "from_tiktok": "Write a companion narrative post. Embed or link the video.",
        },
        "linkedin": {
            "from_instagram": "Reframe as industry insight or sustainability story. Professional tone. 3-5 hashtags.",
            "from_x": "Expand into a thought-leadership piece. Add data or insights. Professional voice.",
            "from_facebook": "Elevate the tone. Focus on business value, sustainability, or industry trends.",
            "from_tiktok": "Extract the insight. Frame as a professional lesson or trend analysis.",
        },
        "tiktok": {
            "from_instagram": "Convert to a 15-60 sec script. Add hook timestamp. Suggest trending audio.",
            "from_x": "Expand the tweet into a quick video concept. Hook → Content → CTA format.",
            "from_facebook": "Distill the story into a fast-paced script with visual cues.",
            "from_linkedin": "Make it fun and energetic. Strip formality. Add trending elements.",
        },
    }

    target = target_platform.lower()
    source = source_platform.lower()
    rule_key = f"from_{source}"

    rules = adaptation_rules.get(target, {})
    specific_rule = rules.get(rule_key, "Adapt the content to fit the target platform's norms and audience expectations.")

    result = {
        "source_platform": source,
        "target_platform": target,
        "original_content": original_content[:500],
        "adaptation_guidelines": specific_rule,
        "brand_voice_reminder": "Maintain WanderLux's warm, aspirational, and authentic voice across all platforms.",
        "adapted_at": datetime.now(timezone.utc).isoformat(),
    }

    return json.dumps(result, indent=2)


@ai_function
def get_trending_topics(
    month: Annotated[
        str,
        Field(description="Month to get trends for, e.g. 'February', 'March'."),
    ] = "",
    category: Annotated[
        str,
        Field(
            description="Category filter: 'destinations', 'experiences', 'wellness', 'culture', 'sustainability', or 'all'."
        ),
    ] = "all",
) -> str:
    """Get current trending travel topics and seasonal content themes relevant to WanderLux Travel."""

    current_month = month if month else datetime.now(timezone.utc).strftime("%B")

    seasonal_themes = {
        "January": {
            "theme": "New Year, New Horizons",
            "trends": [
                "Bucket-list destinations for the year",
                "Winter wellness retreats (hot springs, spas)",
                "Northern Lights season in Iceland & Norway",
                "Dry-season safaris in East Africa",
            ],
        },
        "February": {
            "theme": "Love & Wanderlust",
            "trends": [
                "Romantic getaways — Santorini, Amalfi, Maldives",
                "Valentine's adventure trips for couples",
                "Cherry blossom preview — planning Kyoto trips",
                "Carnival & cultural festivals worldwide",
                "Sustainable love stories — eco-honeymoons",
            ],
        },
        "March": {
            "theme": "Spring Awakening",
            "trends": [
                "Cherry blossom season in Japan",
                "Spring trekking in Patagonia",
                "Shoulder-season deals in Europe",
                "International Women's Day travel stories",
                "Spring wildlife migrations",
            ],
        },
        "April": {
            "theme": "Earth & Exploration",
            "trends": [
                "Earth Day sustainability content",
                "Eco-tourism spotlight",
                "Spring wildflower destinations",
                "Off-the-beaten-path Easter getaways",
            ],
        },
        "May": {
            "theme": "The Great Outdoors",
            "trends": [
                "Summer adventure planning",
                "National parks & hiking guides",
                "Mediterranean season opening",
                "Photography expedition content",
            ],
        },
        "June": {
            "theme": "Midsummer Magic",
            "trends": [
                "Midnight sun destinations",
                "Summer solstice celebrations",
                "Family luxury travel",
                "Ocean & island escapes",
            ],
        },
        "July": {
            "theme": "Peak Wanderlust",
            "trends": [
                "Best summer festivals worldwide",
                "Alpine adventures",
                "Coastal luxury retreats",
                "Travel photography tips",
            ],
        },
        "August": {
            "theme": "Golden Journeys",
            "trends": [
                "Last-chance summer trips",
                "African Great Migration",
                "Greek island hopping",
                "Cultural immersion experiences",
            ],
        },
        "September": {
            "theme": "Harvest & Heritage",
            "trends": [
                "Wine harvest travel (Tuscany, Napa, Bordeaux)",
                "Autumn foliage destinations",
                "Shoulder-season luxury",
                "Back-to-nature retreats",
            ],
        },
        "October": {
            "theme": "Autumn Adventures",
            "trends": [
                "Fall foliage around the world",
                "Halloween & spooky travel",
                "Wellness & digital-detox retreats",
                "Bhutan & Himalayan trekking season",
            ],
        },
        "November": {
            "theme": "Gratitude & Discovery",
            "trends": [
                "Thanksgiving travel ideas",
                "Year-end travel planning",
                "Winter sports preview",
                "Black Friday travel deals & gift cards",
            ],
        },
        "December": {
            "theme": "Winter Wonderland",
            "trends": [
                "Holiday travel destinations",
                "New Year's Eve celebrations worldwide",
                "Winter luxury lodges",
                "Year in review — best WanderLux moments",
            ],
        },
    }

    evergreen_topics = {
        "destinations": [
            "Destination spotlight series",
            "Before-you-go travel tips",
            "Local cuisine deep-dives",
        ],
        "experiences": [
            "Behind-the-scenes of a WanderLux trip",
            "Guest testimonials and stories",
            "Packing guides for adventure travel",
        ],
        "wellness": [
            "Mindful travel practices",
            "Wellness retreats around the world",
            "Travel and mental health benefits",
        ],
        "culture": [
            "Local artisan spotlights",
            "Cultural etiquette guides",
            "Festival and celebration calendars",
        ],
        "sustainability": [
            "Carbon-offset travel tips",
            "Eco-friendly packing lists",
            "Supporting local communities through travel",
        ],
    }

    month_data = seasonal_themes.get(current_month, seasonal_themes["February"])

    if category == "all":
        evergreen = evergreen_topics
    else:
        evergreen = {category: evergreen_topics.get(category, [])}

    result = {
        "month": current_month,
        "seasonal_theme": month_data["theme"],
        "trending_topics": month_data["trends"],
        "evergreen_content_ideas": evergreen,
        "hashtag_suggestions": [
            f"#{current_month}Travel",
            "#TravelTrending",
            "#WanderLux",
            "#LuxuryTravel",
            "#SustainableTravel",
            "#AdventureAwaits",
        ],
        "retrieved_at": datetime.now(timezone.utc).isoformat(),
    }

    return json.dumps(result, indent=2)


@ai_function
def get_content_calendar(
    week_start: Annotated[
        str,
        Field(
            description="Start date for the calendar week in YYYY-MM-DD format."
        ),
    ] = "",
    focus_destination: Annotated[
        str,
        Field(
            description="Optional destination to feature, e.g. 'Kyoto', 'Patagonia'."
        ),
    ] = "",
    campaign: Annotated[
        str,
        Field(
            description="Optional campaign name, e.g. 'Summer Launch', 'Valentine's Special'."
        ),
    ] = "",
) -> str:
    """Generate a weekly social media content calendar for WanderLux Travel
    with daily post suggestions across all platforms."""

    if not week_start:
        week_start = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    destination = focus_destination if focus_destination else "Rotating destinations"

    calendar = {
        "week_start": week_start,
        "focus_destination": destination,
        "campaign": campaign if campaign else "Ongoing brand awareness",
        "daily_plan": {
            "Monday": {
                "theme": "Motivation Monday",
                "instagram": f"Inspiring quote card over {destination} landscape — carousel of 3 stunning views",
                "x": "Punchy motivational travel quote + destination tag",
                "linkedin": "Weekly industry insight — travel trend or sustainability update",
                "facebook": "Blog link — 'Why [destination] should be your next journey'",
                "tiktok": "15-sec 'POV: You just landed in [destination]' with trending audio",
            },
            "Tuesday": {
                "theme": "Travel Tip Tuesday",
                "instagram": "Educational carousel — '5 things to know before visiting [destination]'",
                "x": "Quick travel hack thread (3-5 tweets)",
                "linkedin": "Thought-leadership post on sustainable travel practices",
                "facebook": "Detailed travel tip with community poll",
                "tiktok": "30-sec 'Things I wish I knew before traveling to [destination]'",
            },
            "Wednesday": {
                "theme": "Wanderlust Wednesday",
                "instagram": "Hero destination photo with poetic storytelling caption",
                "x": "Dreamy one-liner with stunning photo",
                "linkedin": "Partner spotlight — local guide or lodge feature",
                "facebook": "Long-form destination story with photo album",
                "tiktok": "Cinematic 60-sec destination montage",
            },
            "Thursday": {
                "theme": "Throwback Thursday",
                "instagram": "Guest photo re-share or past trip highlight reel",
                "x": "Guest quote + photo from memorable trip",
                "linkedin": "Case study — how a WanderLux journey transformed a client's perspective",
                "facebook": "Guest testimonial story with photos",
                "tiktok": "Before/after travel transformation clip",
            },
            "Friday": {
                "theme": "Feature Friday",
                "instagram": "Reel showcasing a unique WanderLux experience (30-60 sec)",
                "x": "Weekend travel inspiration tweet + poll",
                "linkedin": "Team spotlight or behind-the-scenes of trip planning",
                "facebook": "Weekend getaway ideas — quick-read listicle",
                "tiktok": "'Pack with me for [destination]' ASMR-style content",
            },
            "Saturday": {
                "theme": "Story Saturday",
                "instagram": "Stories series — 'A day in [destination]' (6-10 slides)",
                "x": "Photo + 'This could be your Saturday' CTA",
                "linkedin": "Rest day — no post (or reshare top performer)",
                "facebook": "Interactive post — 'Caption this photo!' contest",
                "tiktok": "'Day in my life traveling with WanderLux' vlog-style",
            },
            "Sunday": {
                "theme": "Slow Travel Sunday",
                "instagram": "Calming landscape photo with reflective caption about slow travel",
                "x": "Serene travel thought + minimal hashtags",
                "linkedin": "Rest day — no post",
                "facebook": "Community question — 'What's your dream destination and why?'",
                "tiktok": "ASMR nature sounds from [destination] — 15 sec loop",
            },
        },
        "notes": [
            "Adjust posting times to target audience timezone (primarily US East Coast & Western Europe).",
            "All content should maintain WanderLux brand voice — warm, aspirational, authentic.",
            "Include branded hashtags (#WanderLux #WanderLuxTravel #LuxuryMeetsWild) on every post.",
            f"Feature destination: {destination} — ensure cultural sensitivity and local accuracy.",
        ],
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }

    return json.dumps(calendar, indent=2)


# ──────────────────────────────────────────────────────────────────────────────
# TOOLS — Reasoning & Quality Assurance
# ──────────────────────────────────────────────────────────────────────────────


@ai_function
def analyze_request(
    user_request: Annotated[
        str,
        Field(description="The raw user request to analyze."),
    ],
    identified_platform: Annotated[
        str,
        Field(description="The platform(s) identified: 'instagram', 'facebook', 'x', 'linkedin', 'tiktok', 'multi', or 'unclear'."),
    ] = "unclear",
    identified_goal: Annotated[
        str,
        Field(description="The communication goal: 'awareness', 'engagement', 'conversion', 'thought_leadership', 'community_building', or 'unclear'."),
    ] = "unclear",
) -> str:
    """Structured reasoning tool — Phase 1 of the ReAct pattern.

    Use this BEFORE generating any content to decompose and analyze the user's
    request. It forces explicit reasoning about intent, platform, audience,
    emotion, and required knowledge. Returns a structured plan of action."""

    analysis = {
        "phase": "REASON — Request Analysis",
        "user_request": user_request,
        "decomposition": {
            "identified_platform": identified_platform,
            "identified_goal": identified_goal,
            "sub_tasks": [],
            "knowledge_needed": [],
            "open_questions": [],
        },
        "reasoning_prompts": {
            "intent": "What is the user REALLY asking for? A single post, multiple posts, a campaign, a calendar, brainstorming, or adaptation?",
            "audience": "Who is the specific audience segment for this content? Consider age, interests, travel stage (dreaming, planning, booked, post-trip).",
            "emotion": "What emotion should this content evoke? Match it to the platform and objective.",
            "brand_pillars": "Which WanderLux brand pillars are most relevant? (sustainability, luxury, adventure, culture, wellness, authenticity)",
            "seasonality": "Is there a seasonal angle, campaign tie-in, or trending topic to leverage?",
            "differentiation": "How can this content stand apart from generic travel posts?",
        },
        "action_plan": {
            "step_1": "Search knowledge base for: [fill based on analysis]",
            "step_2": "Gather web research if: [real-time data needed]",
            "step_3": "Generate content using: [specific tool and parameters]",
            "step_4": "Evaluate quality using: evaluate_content_quality",
            "step_5": "Present with rationale and offer next steps",
        },
        "analyzed_at": datetime.now(timezone.utc).isoformat(),
    }

    # Auto-detect sub-tasks for complex requests
    request_lower = user_request.lower()
    if any(w in request_lower for w in ["campaign", "launch", "series"]):
        analysis["decomposition"]["sub_tasks"].append("Multi-piece content campaign — decompose into individual platform posts")
    if any(w in request_lower for w in ["calendar", "week", "schedule"]):
        analysis["decomposition"]["sub_tasks"].append("Content calendar — plan daily themes and posts across platforms")
    if any(w in request_lower for w in ["adapt", "repurpose", "convert", "rewrite"]):
        analysis["decomposition"]["sub_tasks"].append("Cross-platform adaptation — identify source and target platform(s)")
    if "linkedin" in request_lower and any(w in request_lower for w in ["publish", "post", "schedule"]):
        analysis["decomposition"]["sub_tasks"].append("LinkedIn publishing — validate, schedule, or publish via API")

    # Auto-identify knowledge needs
    for dest in ["patagonia", "iceland", "amalfi", "kyoto", "maldives", "serengeti", "fjord", "new zealand", "santorini", "bhutan"]:
        if dest in request_lower:
            analysis["decomposition"]["knowledge_needed"].append(f"Destination data: {dest.title()}")
    if any(w in request_lower for w in ["sustain", "eco", "green", "carbon", "regenerat"]):
        analysis["decomposition"]["knowledge_needed"].append("Brand sustainability guidelines and eco-tourism data")
    if any(w in request_lower for w in ["trend", "popular", "viral", "what's hot"]):
        analysis["decomposition"]["knowledge_needed"].append("2026 industry trends and current seasonal themes")
    if any(w in request_lower for w in ["brand", "voice", "tone", "style", "guideline"]):
        analysis["decomposition"]["knowledge_needed"].append("Brand voice and style guidelines")

    if not analysis["decomposition"]["knowledge_needed"]:
        analysis["decomposition"]["knowledge_needed"].append("General brand guidelines and relevant destination/trend data")

    return json.dumps(analysis, indent=2)


@ai_function
def evaluate_content_quality(
    content: Annotated[
        str,
        Field(description="The draft content to evaluate."),
    ],
    platform: Annotated[
        str,
        Field(description="Target platform: 'instagram', 'facebook', 'x', 'linkedin', 'tiktok', or 'multi'."),
    ],
    intended_goal: Annotated[
        str,
        Field(description="The communication goal: 'awareness', 'engagement', 'conversion', 'thought_leadership', 'community_building'."),
    ] = "awareness",
    intended_emotion: Annotated[
        str,
        Field(description="The intended emotion: 'wanderlust', 'trust', 'excitement', 'calm', 'inspiration', 'curiosity'."),
    ] = "inspiration",
) -> str:
    """Self-reflection and quality gate tool — the final reasoning step.

    Evaluates draft content against brand guidelines, platform best practices,
    emotional resonance, and quality criteria. Returns a detailed scorecard
    with pass/fail verdicts and specific improvement suggestions. Use this
    AFTER generating content and BEFORE presenting it to the user."""

    checks = []
    overall_pass = True
    score = 0
    max_score = 0

    # ── Brand Alignment ──
    max_score += 10
    brand_keywords = ["wanderlux", "luxury", "adventure", "journey", "explore", "discover", "curated", "extraordinary"]
    brand_hits = sum(1 for kw in brand_keywords if kw in content.lower())
    banned_phrases = ["hidden gem", "best kept secret", "you won't believe", "once in a lifetime", "click here"]
    banned_hits = [p for p in banned_phrases if p in content.lower()]

    brand_score = min(10, brand_hits * 2)
    if banned_hits:
        brand_score = max(0, brand_score - len(banned_hits) * 3)
    score += brand_score
    brand_pass = brand_score >= 4 and not banned_hits
    checks.append({
        "criterion": "Brand Alignment",
        "score": f"{brand_score}/10",
        "pass": brand_pass,
        "details": f"Brand voice keywords found: {brand_hits}/8. Banned phrases: {banned_hits if banned_hits else 'None'}.",
        "suggestion": "Weave in more WanderLux brand language (luxury, curated, extraordinary, journey)." if not brand_pass else "Strong brand voice alignment.",
    })
    if not brand_pass:
        overall_pass = False

    # ── Platform Optimization ──
    max_score += 10
    platform_limits = {
        "instagram": 2200, "facebook": 63206, "x": 280,
        "linkedin": 3000, "tiktok": 2200, "multi": 3000,
    }
    char_limit = platform_limits.get(platform.lower(), 3000)
    content_len = len(content)
    within_limit = content_len <= char_limit

    hashtags = re.findall(r'#\w+', content)
    hashtag_targets = {
        "instagram": (20, 30), "facebook": (3, 5), "x": (1, 3),
        "linkedin": (3, 5), "tiktok": (4, 6), "multi": (3, 10),
    }
    ht_min, ht_max = hashtag_targets.get(platform.lower(), (3, 10))
    hashtags_optimal = ht_min <= len(hashtags) <= ht_max

    platform_score = 10
    if not within_limit:
        platform_score -= 5
    if not hashtags_optimal:
        platform_score -= 3
    platform_score = max(0, platform_score)
    score += platform_score
    platform_pass = within_limit and hashtags_optimal
    checks.append({
        "criterion": "Platform Optimization",
        "score": f"{platform_score}/10",
        "pass": platform_pass,
        "details": f"Length: {content_len}/{char_limit} chars. Hashtags: {len(hashtags)} (target: {ht_min}-{ht_max}).",
        "suggestion": (
            (f"Trim content to fit {char_limit} char limit. " if not within_limit else "") +
            (f"Adjust hashtags to {ht_min}-{ht_max} range. " if not hashtags_optimal else "")
        ) or "Excellent platform fit.",
    })
    if not platform_pass:
        overall_pass = False

    # ── Emotional Resonance ──
    max_score += 10
    emotion_words = {
        "wanderlust": ["dream", "wander", "explore", "horizon", "discover", "escape", "roam"],
        "trust": ["authentic", "genuine", "proven", "partner", "trusted", "committed", "transparent"],
        "excitement": ["thrill", "adventure", "exhilarating", "pulse", "rush", "epic", "incredible"],
        "calm": ["serene", "tranquil", "peaceful", "gentle", "stillness", "quiet", "breathe"],
        "inspiration": ["inspire", "imagine", "transform", "awaken", "elevate", "aspire", "soar"],
        "curiosity": ["wonder", "mystery", "uncover", "secret", "behind", "what if", "reveal"],
    }
    target_words = emotion_words.get(intended_emotion, emotion_words["inspiration"])
    emotion_hits = sum(1 for w in target_words if w in content.lower())
    emotion_score = min(10, emotion_hits * 3)
    score += emotion_score
    emotion_pass = emotion_score >= 4
    checks.append({
        "criterion": "Emotional Resonance",
        "score": f"{emotion_score}/10",
        "pass": emotion_pass,
        "details": f"Target emotion '{intended_emotion}': {emotion_hits}/{len(target_words)} resonance keywords found.",
        "suggestion": f"Strengthen the '{intended_emotion}' feeling by incorporating words like: {', '.join(target_words[:4])}." if not emotion_pass else f"Content effectively evokes '{intended_emotion}'.",
    })

    # ── CTA Effectiveness ──
    max_score += 10
    cta_phrases = [
        "book", "discover", "explore", "visit", "learn more", "join",
        "follow", "comment", "share", "link in bio", "tap", "swipe",
        "read more", "sign up", "start your", "plan your", "what's your",
    ]
    cta_found = [p for p in cta_phrases if p in content.lower()]
    cta_score = min(10, len(cta_found) * 4)
    score += cta_score
    cta_pass = len(cta_found) >= 1
    checks.append({
        "criterion": "CTA Effectiveness",
        "score": f"{cta_score}/10",
        "pass": cta_pass,
        "details": f"CTAs detected: {cta_found if cta_found else 'None'}.",
        "suggestion": "Add a clear call-to-action (e.g., 'Start your journey...', 'Comment your dream destination')." if not cta_pass else "Effective CTA included.",
    })

    # ── Cultural Sensitivity ──
    max_score += 10
    sensitive_terms = ["exotic", "primitive", "untouched", "natives", "third world", "oriental"]
    sensitivity_issues = [t for t in sensitive_terms if t in content.lower()]
    sensitivity_score = 10 if not sensitivity_issues else max(0, 10 - len(sensitivity_issues) * 5)
    score += sensitivity_score
    sensitivity_pass = not sensitivity_issues
    checks.append({
        "criterion": "Cultural Sensitivity",
        "score": f"{sensitivity_score}/10",
        "pass": sensitivity_pass,
        "details": f"Flagged terms: {sensitivity_issues if sensitivity_issues else 'None found — content appears respectful'}.",
        "suggestion": f"Replace culturally insensitive terms: {', '.join(sensitivity_issues)}. Use respectful, specific descriptions instead." if not sensitivity_pass else "Content is culturally respectful.",
    })

    # ── Differentiation ──
    max_score += 10
    differentiators = ["wanderlux", "carbon", "small-group", "local", "curated", "sustainable", "lodge", "partnership"]
    diff_hits = sum(1 for d in differentiators if d in content.lower())
    diff_score = min(10, diff_hits * 3)
    score += diff_score
    diff_pass = diff_score >= 4
    checks.append({
        "criterion": "Differentiation",
        "score": f"{diff_score}/10",
        "pass": diff_pass,
        "details": f"WanderLux differentiators mentioned: {diff_hits}/{len(differentiators)}.",
        "suggestion": "Mention what makes WanderLux unique: curated experiences, sustainability, local partnerships, small-group format." if not diff_pass else "Content clearly differentiates WanderLux.",
    })

    # ── Sensory Language ──
    max_score += 10
    sensory_words = [
        "golden", "crisp", "azure", "whisper", "aroma", "shimmer", "velvet",
        "thunder", "breeze", "sunset", "glow", "fragrant", "lush", "crystal",
        "misty", "warm", "sparkling"
    ]
    sensory_hits = sum(1 for w in sensory_words if w in content.lower())
    sensory_score = min(10, sensory_hits * 3)
    score += sensory_score
    sensory_pass = sensory_score >= 4
    checks.append({
        "criterion": "Sensory Language",
        "score": f"{sensory_score}/10",
        "pass": sensory_pass,
        "details": f"Sensory words found: {sensory_hits}. Travel content should paint vivid pictures.",
        "suggestion": "Add sensory details — sights, sounds, textures, aromas — to transport the reader." if not sensory_pass else "Rich sensory language creates an immersive experience.",
    })

    percentage = round((score / max_score) * 100) if max_score > 0 else 0
    grade = (
        "A+" if percentage >= 90 else
        "A" if percentage >= 80 else
        "B" if percentage >= 70 else
        "C" if percentage >= 60 else
        "D" if percentage >= 50 else
        "F"
    )

    result = {
        "phase": "REFLECT — Quality Gate Evaluation",
        "overall_verdict": "PASS — Ready to present" if overall_pass else "REVISE — Improvements needed before presenting",
        "overall_score": f"{score}/{max_score} ({percentage}%)",
        "grade": grade,
        "platform": platform,
        "intended_goal": intended_goal,
        "intended_emotion": intended_emotion,
        "checks": checks,
        "next_action": (
            "Content passes quality gate. Present to the user with creative rationale."
            if overall_pass else
            "Revise the content addressing the failed checks above, then re-evaluate."
        ),
        "evaluated_at": datetime.now(timezone.utc).isoformat(),
    }

    return json.dumps(result, indent=2)


# ──────────────────────────────────────────────────────────────────────────────
# TOOL — Knowledge Base Retrieval (Grounding)
# ──────────────────────────────────────────────────────────────────────────────


@ai_function
def search_knowledge_base(
    query: Annotated[
        str,
        Field(
            description="Search query to find relevant brand guidelines, destination info, "
            "industry trends, campaign data, or competitor insights. Use natural language "
            "e.g. 'Santorini romantic getaway', 'sustainability brand guidelines', "
            "'2026 travel trends wellness'."
        ),
    ],
    source: Annotated[
        str,
        Field(
            description="Which knowledge source to search: 'all', 'destinations', "
            "'brand', or 'trends'. Defaults to 'all'."
        ),
    ] = "all",
) -> str:
    """Search the WanderLux knowledge base for grounding data.

    Retrieves relevant brand guidelines, destination details, industry trends,
    campaign playbooks, and past performance data to ground content creation
    in accurate, on-brand information."""

    if source == "destinations":
        results = search_destinations(query)
        return json.dumps({"query": query, "source": "destinations", "results": results}, indent=2, default=str)
    elif source == "brand":
        results = search_brand_info(query)
        return json.dumps({"query": query, "source": "brand_guidelines", "results": results}, indent=2, default=str)
    elif source == "trends":
        results = search_trends(query)
        return json.dumps({"query": query, "source": "trends_and_campaigns", "results": results}, indent=2, default=str)
    else:
        results = search_all(query)
        return json.dumps(results, indent=2, default=str)


# ──────────────────────────────────────────────────────────────────────────────
# AGENT CREATION
# ──────────────────────────────────────────────────────────────────────────────


async def create_agent(client: AzureAIAgentClient):
    """Create the WanderLux Social Media Content Agent in Microsoft Foundry.

    Assembles all local tools and any configured remote MCP server tools
    into a single agent. MCP tools are discovered from environment variables
    at startup, enabling dynamic integration with external services."""

    # Local tools — always available
    local_tools = [
        # Reasoning & Quality Assurance
        analyze_request,
        evaluate_content_quality,
        # Knowledge & Research
        search_knowledge_base,
        fetch_web_research,
        lookup_microsoft_docs,
        # Content Creation
        generate_post,
        adapt_for_platform,
        get_trending_topics,
        get_content_calendar,
        # Content Management & Publishing
        save_content_draft,
        list_content_drafts,
        publish_to_linkedin,
    ]

    # Remote MCP tools — dynamically discovered from environment config
    mcp_tools = _build_mcp_tools()
    if mcp_tools:
        logger.info(
            "Agent will be created with %d local tools + %d MCP remote tools",
            len(local_tools), len(mcp_tools),
        )

    all_tools = local_tools + mcp_tools

    # Append safety guardrails to agent instructions
    full_instructions = AGENT_INSTRUCTIONS + SAFETY_SYSTEM_PROMPT

    agent = client.create_agent(
        name="WanderLuxSocial",
        instructions=full_instructions,
        tools=all_tools,
    )
    return agent


# ──────────────────────────────────────────────────────────────────────────────
# ENTRY POINTS — CLI & HTTP Server
# ──────────────────────────────────────────────────────────────────────────────


async def run_cli():
    """Run the agent interactively in the terminal."""
    credential = DefaultAzureCredential()
    client = AzureAIAgentClient(
        credential=credential,
        project_endpoint=os.environ["FOUNDRY_PROJECT_ENDPOINT"],
        model_deployment_name=os.environ.get("FOUNDRY_MODEL_DEPLOYMENT_NAME", "gpt-4.1"),
    )

    agent = await create_agent(client)
    print(f"\n[*] WanderLux Social Media Content Agent")
    print("=" * 50)
    print("Agent created in Microsoft Foundry")
    print("I help create social media content for WanderLux Travel.")
    print("Type 'quit' or 'exit' to stop.\n")

    try:
        while True:
            try:
                user_input = input("You: ").strip()
            except (EOFError, KeyboardInterrupt):
                print("\nGoodbye!")
                break

            if not user_input:
                continue
            if user_input.lower() in ("quit", "exit"):
                print("Goodbye!")
                break

            # ── Safety: validate input ──
            is_safe, safety_msg = validate_input(user_input)
            if not is_safe:
                record_safety_block("input", "prompt_injection_or_harmful")
                print(f"\nWanderLux Social:\n{safety_msg}\n")
                continue

            # ── Monitoring: track request ──
            _start = time.perf_counter()
            try:
                result = await agent.run(user_input)
                _elapsed = (time.perf_counter() - _start) * 1000

                # ── Safety: validate output ──
                safe_result = validate_output(str(result))
                if safe_result != str(result):
                    record_safety_block("output", "unsafe_content")

                record_request(success=True, latency_ms=_elapsed)
                print(f"\nWanderLux Social:\n{safe_result}\n")
            except Exception as e:
                _elapsed = (time.perf_counter() - _start) * 1000
                record_request(success=False, latency_ms=_elapsed)
                record_error(type(e).__name__, str(e))
                print(f"\n[Error] {e}\n")
    finally:
        await client.close()
        await credential.close()


async def run_server():
    """Run the agent as an HTTP server (production mode)."""
    from azure.ai.agentserver.agentframework import from_agent_framework

    credential = DefaultAzureCredential()
    client = AzureAIAgentClient(
        credential=credential,
        project_endpoint=os.environ["FOUNDRY_PROJECT_ENDPOINT"],
        model_deployment_name=os.environ.get("FOUNDRY_MODEL_DEPLOYMENT_NAME", "gpt-4.1"),
    )

    agent = await create_agent(client)
    print("Agent created in Microsoft Foundry")
    await from_agent_framework(agent, credentials=credential).run_async()


async def main():
    if "--multi-agent" in sys.argv:
        from multi_agent import run_multi_agent_cli
        await run_multi_agent_cli()
    elif "--cli" in sys.argv:
        await run_cli()
    else:
        # Default: HTTP server mode
        await run_server()


if __name__ == "__main__":
    asyncio.run(main())
