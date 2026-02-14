# 🌍 WanderLux Social — AI Social Media Content Agent

An AI-powered social media content agent built with **Microsoft Agent Framework** and **Microsoft Foundry SDK** (`AzureAIAgentClient`) that helps the **WanderLux Travel** communications team create compelling, on-brand social media content across **Instagram, Facebook, X (Twitter), LinkedIn, and TikTok**.

The agent is created **server-side in Microsoft Foundry** using the Foundry Agent Service — it leverages Azure-hosted models and supports both interactive CLI and HTTP server modes (compatible with the AI Toolkit Agent Inspector).

## ✨ Features

| Tool | Description |
|------|-------------|
| **`generate_post`** | Creates platform-specific posts with configurable mood, content type (carousel, reel, thread, etc.), hooks, captions, hashtags, and CTAs |
| **`adapt_for_platform`** | Repurposes content from one platform to another with platform-specific adaptation rules for tone, length, and format |
| **`get_trending_topics`** | Returns seasonal travel trends, evergreen content ideas by category (destinations, experiences, wellness, culture, sustainability), and hashtag suggestions |
| **`get_content_calendar`** | Generates a full 7-day content calendar with themed daily posts across all 5 platforms, with optional destination focus and campaign tie-in |

## 🧠 Brand Context

- **Brand**: WanderLux Travel — premium luxury & adventure travel
- **Brand Promise**: *"Where luxury meets the wild — unforgettable journeys crafted for the curious soul."*
- **Audience**: Affluent professionals (28–55), experience-driven, eco-conscious
- **Voice**: Warm, aspirational, knowledgeable, authentic
- **Key Destinations**: Patagonia, Iceland, Amalfi Coast, Kyoto, Maldives, Serengeti, Norwegian Fjords, New Zealand, Santorini, Bhutan
- **Brand Colors**: Deep Ocean Blue (`#1B3A5C`), Sunset Gold (`#D4A847`), Cloud White (`#F5F0EB`)
- **Differentiators**: Sustainable travel, small-group experiences, local partnerships, carbon-offset programs

## 📋 Prerequisites

- **Python 3.10+**
- **Azure CLI** — logged in via `az login`
- **Microsoft Foundry** — a project with a deployed model (e.g., `gpt-4.1`)
- **VS Code** with **Python** and **AI Toolkit** extensions (recommended)

## 🚀 Getting Started

### 1. Create a virtual environment & install dependencies

```bash
python -m venv .venv
.venv\Scripts\activate        # Windows
# source .venv/bin/activate   # macOS/Linux
pip install -r requirements.txt
```

### 2. Configure your environment

Create or edit the `.env` file with your Foundry project details:

```env
FOUNDRY_PROJECT_ENDPOINT=https://your-project.services.ai.azure.com/api/projects/your-project-name
FOUNDRY_MODEL_DEPLOYMENT_NAME=gpt-4.1
```

> **Tip**: You can deploy a model from the AI Toolkit extension → Model Catalog → Microsoft Foundry.

### 3. Authenticate with Azure

```bash
az login
```

The agent uses `DefaultAzureCredential` for authentication — no API keys required.
This automatically works with Managed Identity (production), Azure CLI (`az login` for local dev), and other credential providers.

### 4. Run the agent

**HTTP Server mode** (default — works with AI Toolkit Agent Inspector):
```bash
python agent.py
```

**CLI mode** (interactive terminal chat):
```bash
python agent.py --cli
```

## 🐞 Debugging (F5)

Two launch configurations are included in `.vscode/launch.json`:

| Config | Description |
|--------|-------------|
| **Debug Agent HTTP Server** | Starts the HTTP server via `agentdev` on port 8087, attaches debugger on port 5679, opens the Agent Inspector |
| **Debug Agent CLI** | Launches the agent in interactive CLI mode with debugger attached on port 5679 |

Press **F5** in VS Code and select the desired configuration. Tasks in `.vscode/tasks.json` handle prerequisite validation and port management automatically.

## 💬 Example Prompts

Try these with the agent:

1. **Generate a post**:
   > "Create an inspiring Instagram carousel post about cherry blossom season in Kyoto."

2. **Adapt content**:
   > "Take this Instagram caption and adapt it for X (Twitter) and LinkedIn."

3. **Get trending topics**:
   > "What are the trending travel topics for February? Focus on destinations."

4. **Content calendar**:
   > "Generate a weekly content calendar starting Feb 17 featuring the Maldives for our Valentine's campaign."

5. **Multi-step creative flow**:
   > "Create a full social media campaign for our Patagonia winter trekking package — give me posts for all 5 platforms."

## 📁 Project Structure

```
HackerFestR/
├── agent.py                      # Main agent — instructions, tools, MCP config, CLI & HTTP entry points
├── web_ui.py                     # FastAPI web server with REST + WebSocket endpoints
├── multi_agent.py                # Multi-agent pipeline (Ideation ➡ Creation ⇄ Review ➡ Scheduling)
├── requirements.txt              # Pinned dependencies
├── README.md                     # This file
├── .env                          # Foundry connection settings (not committed)
├── .env.example                  # Template for environment configuration
│
├── tools/                        # Tool integrations package
│   ├── __init__.py               # Re-exports all tool functions
│   ├── external_tools.py         # File system drafts, web research, MS Learn, LinkedIn API
│   └── knowledge_base.py         # Knowledge base retrieval (destinations, brand, trends)
│
├── enterprise/                   # Enterprise readiness package
│   ├── __init__.py               # Re-exports safety, monitoring, evaluation APIs
│   ├── safety.py                 # Prompt injection detection, content filtering, guardrails
│   ├── monitoring.py             # OpenTelemetry tracing + Azure Application Insights metrics
│   └── evaluation.py             # Custom evaluators + Azure AI Evaluation SDK runner
│
├── data/                         # All data directories (static + runtime-generated)
│   ├── knowledge/                # Brand guidelines, destination profiles, industry trends
│   │   ├── brand_guidelines.json
│   │   ├── destinations.json
│   │   └── industry_trends.json
│   ├── content_drafts/           # Saved content drafts (runtime-generated)
│   └── linkedin_scheduled/       # Scheduled LinkedIn posts (runtime-generated)
│
├── static/                       # Static web assets
│   └── index.html
│
├── tests/                        # Test suite
│   ├── test_safety.py            # Safety module unit tests
│   ├── test_evaluation.py        # Evaluator unit tests
│   └── test_tools.py             # Knowledge base & tool tests
│
└── .vscode/
    ├── launch.json               # Debug configurations (HTTP Server & CLI)
    └── tasks.json                # Tasks: validate prereqs, run server, open inspector, CLI
```

## 📦 Key Dependencies

| Package | Purpose |
|---------|---------|
| `agent-framework-core` | Microsoft Agent Framework (core) |
| `agent-framework-azure-ai` | Azure AI integration for Agent Framework |
| `azure-ai-agentserver-core` | Foundry Agent Server runtime |
| `azure-ai-agentserver-agentframework` | Bridge between Agent Framework and Agent Server |
| `azure-identity` | Azure authentication (`DefaultAzureCredential`) |
| `azure-keyvault-secrets` | Retrieve secrets from Azure Key Vault |
| `python-dotenv` | Load `.env` configuration |
| `debugpy` | Python debugger for VS Code |
| `agent-dev-cli` | `agentdev` CLI for local HTTP server & inspector |

## 🔧 Model Recommendation

| Model | Best For | Cost |
|-------|----------|------|
| **gpt-4.1** ⭐ | High-quality creative writing, long context | $3.50/1M tokens |
| **gpt-4.1-mini** | Good quality at lower cost | $0.70/1M tokens |
| **gpt-5-mini** | Top quality, latest generation | $0.69/1M tokens |

> `gpt-4.1` is recommended for its excellent balance of creative writing quality, long context (1M tokens), and cost efficiency.

## 🏗️ Architecture

```
User ──► agent.py ──► AzureAIAgentClient ──► Microsoft Foundry Agent Service
                          │                         │
                          │  DefaultAzureCredential  │  Server-side agent with
                          │  (ManagedId / az login)  │  tools & instructions
                          │                         │
                     4 local tools ◄────────────── Tool calls routed back
                     (generate_post,                to local Python functions
                      adapt_for_platform,
                      get_trending_topics,
                      get_content_calendar)
```

## 📝 Next Steps

- **Add tracing**: Integrate Azure Monitor tracing for production monitoring
- **Deploy**: Use the AI Toolkit command *"Microsoft Foundry: Deploy Hosted Agent"* to deploy to Foundry
- **Evaluate**: Add evaluation metrics to measure content quality and brand consistency
- **Add image generation**: Integrate DALL-E for auto-generating post visuals
- **Connect to real APIs**: Pull live trending data from social media platform APIs

---

*Built with ❤️ using Microsoft Agent Framework & Microsoft Foundry*
