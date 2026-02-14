# Copyright (c) Microsoft. All rights reserved.
# WanderLux Travel — Web UI Server for Social Media Content Agent
# Enterprise-ready FastAPI backend with beautiful web interface

import asyncio
import json
import os
import sys
import time
import uuid
from datetime import datetime, timezone
from typing import Optional

from dotenv import load_dotenv
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from agent_framework.azure import AzureAIAgentClient
from azure.identity.aio import DefaultAzureCredential

# Import tools from agent.py
from agent import (
    AGENT_INSTRUCTIONS,
    generate_post,
    adapt_for_platform,
    get_trending_topics,
    get_content_calendar,
    search_knowledge_base,
    analyze_request,
    evaluate_content_quality,
    create_agent,
)

# Import external tools
from tools.external_tools import (
    save_content_draft,
    list_content_drafts,
    fetch_web_research,
    lookup_microsoft_docs,
    publish_to_linkedin,
)

# Enterprise readiness modules
from enterprise.safety import validate_input, validate_output
from enterprise.monitoring import (
    record_request,
    record_safety_block,
    record_error,
    get_metrics_summary,
    flush_metrics_to_file,
)
from enterprise.evaluation import evaluate_single_response, run_evaluation, generate_eval_dataset
from multi_agent import run_pipeline

load_dotenv(override=True)

# ──────────────────────────────────────────────────────────────────────────────
# FastAPI App
# ──────────────────────────────────────────────────────────────────────────────

app = FastAPI(
    title="WanderLux Social — AI Content Agent",
    description="Enterprise-ready AI-powered social media content agent for WanderLux Travel",
    version="1.0.0",
)


@app.on_event("shutdown")
async def shutdown_event():
    """Clean up resources on application shutdown."""
    global _credential, _client, _agent
    if _client is not None:
        await _client.close()
        _client = None
    if _credential is not None:
        await _credential.close()
        _credential = None
    _agent = None

# Global state
_credential: Optional[DefaultAzureCredential] = None
_client: Optional[AzureAIAgentClient] = None
_agent = None


async def get_agent():
    """Lazy-init the agent and return it."""
    global _credential, _client, _agent
    if _agent is None:
        _credential = DefaultAzureCredential()
        _client = AzureAIAgentClient(
            credential=_credential,
            project_endpoint=os.environ["FOUNDRY_PROJECT_ENDPOINT"],
            model_deployment_name=os.environ.get("FOUNDRY_MODEL_DEPLOYMENT_NAME", "gpt-4.1"),
        )
        _agent = await create_agent(_client)
    return _agent


# ──────────────────────────────────────────────────────────────────────────────
# REST API Endpoints
# ──────────────────────────────────────────────────────────────────────────────


class ChatRequest(BaseModel):
    message: str
    conversation_id: Optional[str] = None


class ChatResponse(BaseModel):
    reply: str
    conversation_id: str


@app.post("/api/chat", response_model=ChatResponse)
async def chat_endpoint(req: ChatRequest):
    """Send a message to the WanderLux agent and receive a response."""
    # Safety: validate input
    is_safe, safety_msg = validate_input(req.message)
    if not is_safe:
        record_safety_block("input", "prompt_injection_or_harmful")
        conv_id = req.conversation_id or str(uuid.uuid4())
        return ChatResponse(reply=safety_msg, conversation_id=conv_id)

    agent = await get_agent()
    conv_id = req.conversation_id or str(uuid.uuid4())

    _start = time.perf_counter()
    try:
        result = await agent.run(req.message)
        _elapsed = (time.perf_counter() - _start) * 1000

        # Safety: validate output
        safe_result = validate_output(str(result))
        if safe_result != str(result):
            record_safety_block("output", "unsafe_content")

        record_request(success=True, latency_ms=_elapsed)
        return ChatResponse(reply=safe_result, conversation_id=conv_id)
    except Exception as e:
        _elapsed = (time.perf_counter() - _start) * 1000
        record_request(success=False, latency_ms=_elapsed)
        record_error(type(e).__name__, str(e))
        return ChatResponse(
            reply=f"I encountered an error processing your request. Please try again.",
            conversation_id=conv_id,
        )


# ──────────────────────────────────────────────────────────────────────────────
# Multi-Agent Pipeline Endpoint
# ──────────────────────────────────────────────────────────────────────────────


class PipelineRequest(BaseModel):
    message: str


@app.post("/api/pipeline")
async def pipeline_endpoint(req: PipelineRequest):
    """Run the full multi-agent content pipeline (Ideation → Creation ⇄ Review → Scheduling)."""
    result = await run_pipeline(req.message)
    return result


# ──────────────────────────────────────────────────────────────────────────────
# Enterprise Readiness Endpoints — Monitoring, Evaluation, Health
# ──────────────────────────────────────────────────────────────────────────────


@app.get("/api/health")
async def health_endpoint():
    """Health check endpoint with agent metrics summary."""
    return {"status": "healthy", "metrics": get_metrics_summary()}


@app.get("/api/metrics")
async def metrics_endpoint():
    """Return detailed agent performance metrics."""
    return get_metrics_summary()


@app.post("/api/metrics/flush")
async def flush_metrics_endpoint():
    """Flush current metrics to a local JSON file."""
    path = flush_metrics_to_file()
    return {"flushed_to": path}


class EvalRequest(BaseModel):
    query: str
    response: str
    context: str = ""


@app.post("/api/evaluate")
async def evaluate_endpoint(req: EvalRequest):
    """Evaluate a single agent response using custom evaluators."""
    return evaluate_single_response(
        query=req.query,
        response=req.response,
        context=req.context,
    )


@app.get("/api/trending")
async def trending_endpoint(month: str = "", category: str = "all"):
    """Get trending travel topics."""
    raw = get_trending_topics(month=month, category=category)
    return json.loads(raw)


@app.get("/api/calendar")
async def calendar_endpoint(week_start: str = "", destination: str = "", campaign: str = ""):
    """Get a content calendar."""
    raw = get_content_calendar(week_start=week_start, focus_destination=destination, campaign=campaign)
    return json.loads(raw)


class PostRequest(BaseModel):
    platform: str
    topic: str
    content_type: str = "single_post"
    mood: str = "inspiring"


@app.post("/api/generate")
async def generate_endpoint(req: PostRequest):
    """Generate a social media post template."""
    raw = generate_post(
        platform=req.platform,
        topic=req.topic,
        content_type=req.content_type,
        mood=req.mood,
    )
    return json.loads(raw)


class AdaptRequest(BaseModel):
    original_content: str
    source_platform: str
    target_platform: str


@app.post("/api/adapt")
async def adapt_endpoint(req: AdaptRequest):
    """Adapt a post from one platform to another."""
    raw = adapt_for_platform(
        original_content=req.original_content,
        source_platform=req.source_platform,
        target_platform=req.target_platform,
    )
    return json.loads(raw)


class KnowledgeSearchRequest(BaseModel):
    query: str
    source: str = "all"


@app.post("/api/knowledge")
async def knowledge_endpoint(req: KnowledgeSearchRequest):
    """Search the WanderLux knowledge base for grounding data."""
    raw = search_knowledge_base(query=req.query, source=req.source)
    return json.loads(raw)


# ──────────────────────────────────────────────────────────────────────────────
# Reasoning & Quality Assurance Endpoints
# ──────────────────────────────────────────────────────────────────────────────


class AnalyzeRequestModel(BaseModel):
    user_request: str
    identified_platform: str = "unclear"
    identified_goal: str = "unclear"


@app.post("/api/analyze")
async def analyze_endpoint(req: AnalyzeRequestModel):
    """Analyze a user request using structured reasoning (ReAct Pattern 1)."""
    raw = analyze_request(
        user_request=req.user_request,
        identified_platform=req.identified_platform,
        identified_goal=req.identified_goal,
    )
    return json.loads(raw)


class EvaluateContentRequest(BaseModel):
    content: str
    platform: str
    intended_goal: str = "awareness"
    intended_emotion: str = "inspiration"


@app.post("/api/evaluate/content")
async def evaluate_content_endpoint(req: EvaluateContentRequest):
    """Evaluate content quality using the self-reflection quality gate."""
    raw = evaluate_content_quality(
        content=req.content,
        platform=req.platform,
        intended_goal=req.intended_goal,
        intended_emotion=req.intended_emotion,
    )
    return json.loads(raw)


# ──────────────────────────────────────────────────────────────────────────────
# External Tool Endpoints — Drafts, Research, Docs, LinkedIn
# ──────────────────────────────────────────────────────────────────────────────


@app.get("/api/drafts")
async def drafts_endpoint(status: str = "all", platform: str = "all"):
    """List saved content drafts."""
    raw = list_content_drafts(status_filter=status, platform_filter=platform)
    return json.loads(raw)


class DraftSaveRequest(BaseModel):
    content: str
    title: str
    platform: str = "multi"
    campaign: str = ""
    status: str = "draft"


@app.post("/api/drafts")
async def save_draft_endpoint(req: DraftSaveRequest):
    """Save a content draft to the file system."""
    raw = save_content_draft(
        content=req.content,
        title=req.title,
        platform=req.platform,
        campaign=req.campaign,
        status=req.status,
    )
    return json.loads(raw)


class WebResearchRequest(BaseModel):
    query: str
    url: str = ""


@app.post("/api/research")
async def research_endpoint(req: WebResearchRequest):
    """Fetch web research for travel content."""
    raw = fetch_web_research(query=req.query, url=req.url)
    return json.loads(raw)


class DocsSearchRequest(BaseModel):
    query: str
    topic_area: str = "general"


@app.post("/api/docs")
async def docs_endpoint(req: DocsSearchRequest):
    """Search Microsoft Learn documentation."""
    raw = lookup_microsoft_docs(query=req.query, topic_area=req.topic_area)
    return json.loads(raw)


class LinkedInPublishRequest(BaseModel):
    content: str
    action: str = "preview"
    scheduled_time: str = ""
    visibility: str = "public"


@app.post("/api/linkedin")
async def linkedin_endpoint(req: LinkedInPublishRequest):
    """Publish, schedule, or preview a LinkedIn post."""
    raw = publish_to_linkedin(
        content=req.content,
        action=req.action,
        scheduled_time=req.scheduled_time,
        visibility=req.visibility,
    )
    return json.loads(raw)


# ──────────────────────────────────────────────────────────────────────────────
# WebSocket for streaming chat
# ──────────────────────────────────────────────────────────────────────────────


@app.websocket("/ws/chat")
async def websocket_chat(websocket: WebSocket):
    await websocket.accept()
    agent = await get_agent()
    try:
        while True:
            data = await websocket.receive_text()
            msg = json.loads(data)
            user_message = msg.get("message", "")

            # Safety: validate input before processing
            is_safe, safety_msg = validate_input(user_message)
            if not is_safe:
                record_safety_block("input", "prompt_injection_or_harmful")
                await websocket.send_text(json.dumps({
                    "type": "response",
                    "reply": safety_msg,
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                }))
                continue

            # Send typing indicator
            await websocket.send_text(json.dumps({"type": "typing", "status": True}))
            result = await agent.run(user_message)

            # Safety: validate output before returning
            safe_result = validate_output(str(result))
            if safe_result != str(result):
                record_safety_block("output", "unsafe_content")

            await websocket.send_text(json.dumps({
                "type": "response",
                "reply": safe_result,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            }))
    except WebSocketDisconnect:
        pass


# ──────────────────────────────────────────────────────────────────────────────
# Serve the UI
# ──────────────────────────────────────────────────────────────────────────────


@app.get("/", response_class=HTMLResponse)
async def serve_ui():
    with open(os.path.join(os.path.dirname(__file__), "static", "index.html"), "r", encoding="utf-8") as f:
        return HTMLResponse(content=f.read())


@app.get("/health")
async def health():
    return {"status": "healthy", "service": "WanderLux Social Agent", "timestamp": datetime.now(timezone.utc).isoformat()}


# ──────────────────────────────────────────────────────────────────────────────
# Static Files (must be after routes so / isn't shadowed)
# ──────────────────────────────────────────────────────────────────────────────

app.mount("/static", StaticFiles(directory=os.path.join(os.path.dirname(__file__), "static")), name="static")


# ──────────────────────────────────────────────────────────────────────────────
# Entry point
# ──────────────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    import uvicorn

    port = int(sys.argv[sys.argv.index("--port") + 1]) if "--port" in sys.argv else 8088
    print(f"\n🌍 WanderLux Social — AI Content Agent")
    print(f"{'=' * 50}")
    print(f"  UI:     http://localhost:{port}")
    print(f"  API:    http://localhost:{port}/api")
    print(f"  Health: http://localhost:{port}/health")
    print(f"{'=' * 50}\n")
    uvicorn.run(app, host="0.0.0.0", port=port, log_level="info")
