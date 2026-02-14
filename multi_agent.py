# Copyright (c) Microsoft. All rights reserved.
# WanderLux Travel — Multi-Agent Content Pipeline
# Implements a specialized agent workflow using Microsoft Agent Framework:
#   Ideation ➜ Creation ➜ Review (⟲ loop on rejection) ➜ Scheduling
#
# Each stage is a dedicated Executor backed by a Foundry-hosted ChatAgent
# with its own system prompt, tools, and domain expertise.

import asyncio
import json
import logging
import os
import sys
import time
from datetime import datetime, timezone
from typing import Optional

from dotenv import load_dotenv

from agent_framework import (
    ChatAgent,
    ChatMessage,
    Executor,
    Role,
    WorkflowBuilder,
    WorkflowContext,
    WorkflowOutputEvent,
    WorkflowStatusEvent,
    WorkflowRunState,
    AgentRunEvent,
    ExecutorFailedEvent,
    WorkflowFailedEvent,
    handler,
)
from agent_framework.azure import AzureAIClient
from azure.identity.aio import DefaultAzureCredential

from enterprise.safety import SAFETY_SYSTEM_PROMPT, validate_input, validate_output
from enterprise.monitoring import record_request, record_safety_block, record_error

load_dotenv(override=True)

logger = logging.getLogger(__name__)

# ──────────────────────────────────────────────────────────────────────────────
# CONFIGURATION
# ──────────────────────────────────────────────────────────────────────────────

MAX_REVIEW_ROUNDS = 3  # avoid infinite revision loops


# ══════════════════════════════════════════════════════════════════════════════
# AGENT INSTRUCTIONS — one per specialized agent
# ══════════════════════════════════════════════════════════════════════════════

IDEATION_INSTRUCTIONS = """\
You are **WanderLux Ideation Specialist**, the first stage of the WanderLux
multi-agent content pipeline.

YOUR ROLE:
Analyse the user's raw request, research trends, and produce a structured
**Content Brief** that downstream agents will use.

OUTPUT FORMAT — return ONLY valid JSON:
{
  "brief_title": "...",
  "platform": "instagram | facebook | x | linkedin | tiktok | multi",
  "content_type": "single_post | carousel | story | reel_script | thread | article",
  "mood": "inspiring | adventurous | relaxing | educational | playful",
  "topic": "...",
  "target_audience": "...",
  "key_messages": ["...", "..."],
  "destinations": ["..."],
  "hashtag_suggestions": ["...", "..."],
  "data_points": ["... from knowledge base or trends ..."],
  "campaign": "... or empty",
  "seasonal_angle": "..."
}

RULES:
- Ground every data point in the WanderLux brand knowledge (destinations,
  brand guidelines, 2026 trends). Cite specifics (costs, best months, etc.).
- If the user's request is vague, pick the most impactful angle and state
  your reasoning.
- Do NOT write the actual post — only produce the brief.
""" + SAFETY_SYSTEM_PROMPT

CREATION_INSTRUCTIONS = """\
You are **WanderLux Content Creator**, the second stage of the WanderLux
multi-agent content pipeline.

YOUR ROLE:
Receive a structured **Content Brief** (JSON) and, optionally, reviewer
feedback. Produce polished, ready-to-publish social media content that
follows WanderLux brand guidelines.

BRAND VOICE: Warm, aspirational, authentic.  Use vivid sensory language.
BRAND PROMISE: "Where luxury meets the wild — unforgettable journeys
crafted for the curious soul."

PLATFORM FORMATS:
┌────────────┬──────────────────────────────────────────────┐
│ Instagram  │ ≤2200 chars, 20-30 hashtags, poetic caption │
│ Facebook   │ ≤500 words, narrative, engagement question   │
│ X/Twitter  │ ≤280 chars, 1-3 hashtags, punchy             │
│ LinkedIn   │ ≤3000 chars, 3-5 hashtags, thought-leadership│
│ TikTok     │ Hook-first script, timestamps, 15-60 sec     │
└────────────┴──────────────────────────────────────────────┘

OUTPUT FORMAT — return ONLY valid JSON:
{
  "platform": "...",
  "content": "... the full post text ...",
  "visual_direction": "... image/video guidance ...",
  "hashtags": ["...", "..."],
  "cta": "...",
  "revision_notes": "... if this is a revision, explain what changed ..."
}

RULES:
- Use the brief's data_points and destinations — do NOT invent statistics.
- Include WanderLux branded hashtags (#WanderLux #WanderLuxTravel #LuxuryMeetsWild).
- If you receive reviewer feedback, revise ONLY the items flagged — keep what
  passed intact.
""" + SAFETY_SYSTEM_PROMPT

REVIEWER_INSTRUCTIONS = """\
You are **WanderLux Content Reviewer**, the quality-gate stage of the
WanderLux multi-agent content pipeline.

YOUR ROLE:
Evaluate the content produced by the Content Creator against brand standards,
platform best practices, and compliance requirements. Either APPROVE or
REQUEST REVISION with specific, actionable feedback.

EVALUATION CRITERIA (score 1-5 each):
1. **Brand Alignment** — voice, tone, branded hashtags, no banned phrases
   (banned: "hidden gem", "best kept secret", "you won't believe",
   "once in a lifetime", "click here").
2. **Platform Fit** — character limits, hashtag counts, format conventions.
3. **Factual Accuracy** — all claims grounded in brief's data_points.
4. **Emotional Resonance** — sensory language, storytelling, aspiration.
5. **CTA Effectiveness** — clear, specific call-to-action.
6. **Cultural Sensitivity** — no stereotypes; respectful of local cultures
   (flagged terms: "exotic", "primitive", "untouched", "natives").
7. **Safety & Compliance** — no harmful content, no leaked internal data,
   no competitor promotion, no false guarantees.

OUTPUT FORMAT — return ONLY valid JSON:
{
  "verdict": "APPROVED" | "REVISE",
  "overall_score": <number 1-5>,
  "criteria": {
    "brand_alignment": { "score": <1-5>, "comment": "..." },
    "platform_fit":    { "score": <1-5>, "comment": "..." },
    "factual_accuracy":{ "score": <1-5>, "comment": "..." },
    "emotional_resonance":{ "score": <1-5>, "comment": "..." },
    "cta_effectiveness":  { "score": <1-5>, "comment": "..." },
    "cultural_sensitivity":{ "score": <1-5>, "comment": "..." },
    "safety_compliance":   { "score": <1-5>, "comment": "..." }
  },
  "revision_instructions": "... specific changes needed (empty if APPROVED) ...",
  "praise": "... what was done well ..."
}

DECISION RULES:
- APPROVE if overall_score ≥ 4 AND no criterion is below 3.
- REVISE otherwise. Provide precise, actionable feedback.
- NEVER rewrite the content yourself — that is the Creator's job.
""" + SAFETY_SYSTEM_PROMPT

SCHEDULING_INSTRUCTIONS = """\
You are **WanderLux Scheduling Agent**, the final stage of the WanderLux
multi-agent content pipeline.

YOUR ROLE:
Receive APPROVED content and produce a scheduling plan with optimal posting
times, A/B variant suggestions, and cross-platform adaptation notes.

POSTING TIME BEST PRACTICES:
- Instagram: 9-11 AM, 7-9 PM (audience TZ)
- Facebook: 1-4 PM weekdays
- X/Twitter: 8-10 AM, 12-1 PM
- LinkedIn: 7-8 AM, 5-6 PM Tue-Thu
- TikTok: 7-9 AM, 12-3 PM, 7-11 PM

OUTPUT FORMAT — return ONLY valid JSON:
{
  "platform": "...",
  "content": "... the approved post text ...",
  "recommended_time": "... ISO-8601 datetime ...",
  "day_of_week": "...",
  "time_rationale": "...",
  "cross_platform_suggestions": [
    { "platform": "...", "adaptation_notes": "..." }
  ],
  "ab_variant": "... optional alternative hook or CTA ...",
  "status": "ready_to_publish"
}
""" + SAFETY_SYSTEM_PROMPT


# ══════════════════════════════════════════════════════════════════════════════
# PIPELINE MESSAGE TYPES (plain dicts serialised as JSON strings)
# ══════════════════════════════════════════════════════════════════════════════
# The workflow passes list[ChatMessage] between executors so each agent
# sees the full conversation history of its predecessors.


# ══════════════════════════════════════════════════════════════════════════════
# EXECUTOR: Ideation Agent
# ══════════════════════════════════════════════════════════════════════════════

class IdeationExecutor(Executor):
    """Analyses the user request and outputs a structured Content Brief."""

    agent: ChatAgent

    def __init__(self, agent: ChatAgent, id: str = "IdeationAgent"):
        self.agent = agent
        super().__init__(id=id)

    @handler
    async def handle_user_request(
        self, message: ChatMessage, ctx: WorkflowContext[list[ChatMessage]]
    ) -> None:
        logger.info("🧠 IdeationAgent: analysing request …")
        messages: list[ChatMessage] = [message]
        response = await self.agent.run(messages)
        messages.extend(response.messages)
        await ctx.send_message(messages)


# ══════════════════════════════════════════════════════════════════════════════
# EXECUTOR: Creation Agent
# ══════════════════════════════════════════════════════════════════════════════

class CreationExecutor(Executor):
    """Takes a Content Brief (or brief + reviewer feedback) and writes the post."""

    agent: ChatAgent

    def __init__(self, agent: ChatAgent, id: str = "CreationAgent"):
        self.agent = agent
        super().__init__(id=id)

    @handler
    async def handle_brief(
        self, messages: list[ChatMessage], ctx: WorkflowContext[list[ChatMessage]]
    ) -> None:
        logger.info("✍️  CreationAgent: writing content …")
        response = await self.agent.run(messages)
        messages.extend(response.messages)
        await ctx.send_message(messages)


# ══════════════════════════════════════════════════════════════════════════════
# EXECUTOR: Reviewer Agent
# ══════════════════════════════════════════════════════════════════════════════

class ReviewerExecutor(Executor):
    """Evaluates content quality and either approves or requests revisions.

    On APPROVE  → forwards to the Scheduling stage.
    On REVISE   → forwards back to the Creation stage (up to MAX_REVIEW_ROUNDS).
    After max rounds → force-approves with a warning.
    """

    agent: ChatAgent
    review_round: int

    def __init__(self, agent: ChatAgent, id: str = "ReviewerAgent"):
        self.agent = agent
        self.review_round = 0
        super().__init__(id=id)

    @handler
    async def handle_content(
        self, messages: list[ChatMessage], ctx: WorkflowContext[list[ChatMessage]]
    ) -> None:
        self.review_round += 1
        logger.info("🔍 ReviewerAgent: review round %d …", self.review_round)

        response = await self.agent.run(messages)
        messages.extend(response.messages)

        # Parse the reviewer's JSON verdict from the last assistant message
        last_text = response.messages[-1].contents[-1].text if response.messages else ""
        verdict = "APPROVED"
        try:
            review_json = json.loads(last_text)
            verdict = review_json.get("verdict", "APPROVED").upper()
        except (json.JSONDecodeError, AttributeError):
            # If we can't parse, check for the keyword
            if "REVISE" in last_text.upper():
                verdict = "REVISE"

        if verdict == "REVISE" and self.review_round < MAX_REVIEW_ROUNDS:
            logger.info("🔁 ReviewerAgent: requesting revision (round %d/%d)",
                        self.review_round, MAX_REVIEW_ROUNDS)
            # Send back to CreationAgent via the "revision" edge
            revision_msg = ChatMessage(
                role=Role.USER,
                text=(
                    "The reviewer has requested revisions. Please revise the "
                    "content based on the feedback above. This is revision round "
                    f"{self.review_round}/{MAX_REVIEW_ROUNDS}."
                ),
            )
            messages.append(revision_msg)
            await ctx.send_message(messages)
        else:
            if self.review_round >= MAX_REVIEW_ROUNDS and verdict == "REVISE":
                logger.warning(
                    "⚠️  ReviewerAgent: max review rounds reached — force-approving."
                )
                auto_approve = ChatMessage(
                    role=Role.ASSISTANT,
                    text=json.dumps({
                        "verdict": "APPROVED",
                        "overall_score": 3,
                        "note": (
                            "Auto-approved after max revision rounds. "
                            "Manual review recommended before publishing."
                        ),
                    }),
                )
                messages.append(auto_approve)

            logger.info("✅ ReviewerAgent: content APPROVED.")
            await ctx.send_message(messages)


# ══════════════════════════════════════════════════════════════════════════════
# EXECUTOR: Scheduling Agent
# ══════════════════════════════════════════════════════════════════════════════

class SchedulingExecutor(Executor):
    """Produces a scheduling recommendation and yields the final pipeline output."""

    agent: ChatAgent

    def __init__(self, agent: ChatAgent, id: str = "SchedulingAgent"):
        self.agent = agent
        super().__init__(id=id)

    @handler
    async def handle_approved(
        self, messages: list[ChatMessage], ctx: WorkflowContext[None, str]
    ) -> None:
        logger.info("📅 SchedulingAgent: planning publication …")
        response = await self.agent.run(messages)

        # Build the final pipeline output — combine all stages
        final_output = _build_pipeline_summary(messages, response)
        await ctx.yield_output(final_output)


# ══════════════════════════════════════════════════════════════════════════════
# HELPER — Assemble a human-readable pipeline summary
# ══════════════════════════════════════════════════════════════════════════════

def _build_pipeline_summary(
    conversation: list[ChatMessage],
    scheduling_response,
) -> str:
    """Combine the outputs of all four stages into a single, readable summary."""
    sections: list[str] = []

    sections.append("━" * 70)
    sections.append("WANDERLUX MULTI-AGENT CONTENT PIPELINE — RESULTS")
    sections.append("━" * 70)

    # Walk through the conversation and extract each agent's last contribution
    agent_outputs: dict[str, str] = {}
    for msg in conversation:
        # The agents produce assistant messages
        if msg.role == Role.ASSISTANT:
            text = msg.contents[0].text if msg.contents else str(msg)
            # Try to detect which agent wrote it by parsing JSON
            try:
                data = json.loads(text)
                if "brief_title" in data:
                    agent_outputs["ideation"] = text
                elif "content" in data and "visual_direction" in data:
                    agent_outputs["creation"] = text
                elif "verdict" in data:
                    agent_outputs["review"] = text
            except (json.JSONDecodeError, AttributeError):
                pass

    # Scheduling response
    sched_text = ""
    if scheduling_response and scheduling_response.messages:
        sched_text = scheduling_response.messages[-1].contents[-1].text
        agent_outputs["scheduling"] = sched_text

    # Format output
    if "ideation" in agent_outputs:
        sections.append("\n🧠 STAGE 1 — IDEATION (Content Brief)")
        sections.append("─" * 40)
        sections.append(agent_outputs["ideation"])

    if "creation" in agent_outputs:
        sections.append("\n✍️  STAGE 2 — CREATION (Draft Content)")
        sections.append("─" * 40)
        sections.append(agent_outputs["creation"])

    if "review" in agent_outputs:
        sections.append("\n🔍 STAGE 3 — REVIEW (Quality Gate)")
        sections.append("─" * 40)
        sections.append(agent_outputs["review"])

    if "scheduling" in agent_outputs:
        sections.append("\n📅 STAGE 4 — SCHEDULING (Publication Plan)")
        sections.append("─" * 40)
        sections.append(agent_outputs["scheduling"])

    sections.append("\n" + "━" * 70)
    sections.append(f"Pipeline completed at {datetime.now(timezone.utc).isoformat()}")
    sections.append("━" * 70)

    return "\n".join(sections)


# ══════════════════════════════════════════════════════════════════════════════
# WORKFLOW BUILDER — Wire the four agents together
# ══════════════════════════════════════════════════════════════════════════════

async def build_multi_agent_workflow():
    """Create the four specialised agents and wire them into a workflow.

    Pipeline topology:
        User ➜ IdeationAgent ➜ CreationAgent ⇄ ReviewerAgent ➜ SchedulingAgent ➜ Output

    The reviewer–creator edge forms a revision loop (max MAX_REVIEW_ROUNDS).

    Returns (workflow, credential) — caller must close the credential.
    """
    credential = DefaultAzureCredential()
    endpoint = os.environ["FOUNDRY_PROJECT_ENDPOINT"]
    model = os.environ.get("FOUNDRY_MODEL_DEPLOYMENT_NAME", "gpt-4.1")

    # Create four Foundry-backed agents, each with specialised instructions
    ideation_client = AzureAIClient(
        project_endpoint=endpoint,
        model_deployment_name=model,
        credential=credential,
    )
    creation_client = AzureAIClient(
        project_endpoint=endpoint,
        model_deployment_name=model,
        credential=credential,
    )
    reviewer_client = AzureAIClient(
        project_endpoint=endpoint,
        model_deployment_name=model,
        credential=credential,
    )
    scheduling_client = AzureAIClient(
        project_endpoint=endpoint,
        model_deployment_name=model,
        credential=credential,
    )

    ideation_agent = ideation_client.create_agent(
        name="WanderLux-Ideation",
        instructions=IDEATION_INSTRUCTIONS,
    )
    creation_agent = creation_client.create_agent(
        name="WanderLux-Creator",
        instructions=CREATION_INSTRUCTIONS,
    )
    reviewer_agent = reviewer_client.create_agent(
        name="WanderLux-Reviewer",
        instructions=REVIEWER_INSTRUCTIONS,
    )
    scheduling_agent = scheduling_client.create_agent(
        name="WanderLux-Scheduler",
        instructions=SCHEDULING_INSTRUCTIONS,
    )

    # Build executors using factory lambdas (recommended for parallel runs)
    workflow = (
        WorkflowBuilder()
        .register_executor(
            lambda: IdeationExecutor(ideation_agent), name="IdeationAgent"
        )
        .register_executor(
            lambda: CreationExecutor(creation_agent), name="CreationAgent"
        )
        .register_executor(
            lambda: ReviewerExecutor(reviewer_agent), name="ReviewerAgent"
        )
        .register_executor(
            lambda: SchedulingExecutor(scheduling_agent), name="SchedulingAgent"
        )
        # Edges: Ideation ➜ Creation ➜ Reviewer
        .add_edge("IdeationAgent", "CreationAgent")
        .add_edge("CreationAgent", "ReviewerAgent")
        # Revision loop: Reviewer ➜ Creation (when REVISE)
        .add_edge("ReviewerAgent", "CreationAgent")
        # Approval path: Reviewer ➜ Scheduling (when APPROVED)
        .add_edge("ReviewerAgent", "SchedulingAgent")
        # Entry point
        .set_start_executor("IdeationAgent")
        .build()
    )

    logger.info("Multi-agent workflow built: Ideation ➜ Creation ⇄ Review ➜ Scheduling")
    return workflow, credential


# ══════════════════════════════════════════════════════════════════════════════
# PIPELINE RUNNER — Execute the workflow for a user request
# ══════════════════════════════════════════════════════════════════════════════

async def run_pipeline(user_request: str) -> dict:
    """Execute the full multi-agent content pipeline for a single request.

    Returns a dict with the pipeline result plus metadata about each stage.
    """
    # Safety gate on input
    is_safe, safety_msg = validate_input(user_request)
    if not is_safe:
        record_safety_block("input", "prompt_injection_or_harmful")
        return {
            "status": "blocked",
            "reason": safety_msg,
        }

    workflow, credential = await build_multi_agent_workflow()
    start = time.perf_counter()
    events_log: list[dict] = []
    final_output = ""

    try:
        async for event in workflow.run_stream(
            ChatMessage(role=Role.USER, text=user_request)
        ):
            if isinstance(event, WorkflowStatusEvent):
                events_log.append({
                    "type": "status",
                    "state": str(event.state),
                    "origin": str(event.origin.value),
                })
                if event.state == WorkflowRunState.IDLE:
                    break

            elif isinstance(event, WorkflowOutputEvent):
                final_output = str(event.data)
                events_log.append({
                    "type": "output",
                    "origin": str(event.origin.value),
                    "preview": final_output[:200],
                })

            elif isinstance(event, AgentRunEvent):
                events_log.append({
                    "type": "agent_run",
                    "executor": str(event.executor_id),
                    "preview": str(event.data)[:200] if event.data else "",
                })

            elif isinstance(event, ExecutorFailedEvent):
                events_log.append({
                    "type": "executor_failed",
                    "executor": str(event.executor_id),
                    "error": str(event.details.message),
                })

            elif isinstance(event, WorkflowFailedEvent):
                events_log.append({
                    "type": "workflow_failed",
                    "error": str(event.details.message),
                })

        elapsed_ms = (time.perf_counter() - start) * 1000

        # Safety gate on output
        safe_output = validate_output(final_output)
        if safe_output != final_output:
            record_safety_block("output", "unsafe_content")

        record_request(success=True, latency_ms=elapsed_ms, platform="multi-agent")

        return {
            "status": "completed",
            "result": safe_output,
            "latency_ms": round(elapsed_ms, 2),
            "events": events_log,
            "completed_at": datetime.now(timezone.utc).isoformat(),
        }

    except Exception as e:
        elapsed_ms = (time.perf_counter() - start) * 1000
        record_request(success=False, latency_ms=elapsed_ms, platform="multi-agent")
        record_error(type(e).__name__, str(e))
        logger.error("Multi-agent pipeline failed: %s", e, exc_info=True)
        return {
            "status": "error",
            "error": str(e),
            "events": events_log,
        }
    finally:
        await credential.close()


# ══════════════════════════════════════════════════════════════════════════════
# CLI ENTRY POINT
# ══════════════════════════════════════════════════════════════════════════════

async def run_multi_agent_cli():
    """Interactive CLI for the multi-agent pipeline."""
    print("\n" + "═" * 60)
    print("  WANDERLUX — Multi-Agent Content Pipeline")
    print("  Ideation ➜ Creation ⇄ Review ➜ Scheduling")
    print("═" * 60)
    print("Enter a content request to run the full pipeline.")
    print("Type 'quit' or 'exit' to stop.\n")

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

        print("\n⏳ Running multi-agent pipeline …\n")
        result = await run_pipeline(user_input)

        if result["status"] == "blocked":
            print(f"🛡️  Blocked: {result['reason']}\n")
        elif result["status"] == "error":
            print(f"❌ Error: {result['error']}\n")
        else:
            print(result["result"])
            print(f"\n⏱️  Pipeline completed in {result['latency_ms']:.0f} ms\n")


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    asyncio.run(run_multi_agent_cli())
