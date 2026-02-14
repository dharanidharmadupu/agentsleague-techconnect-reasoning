# Copyright (c) Microsoft. All rights reserved.
# WanderLux Travel — Agent Evaluation Module
# Assesses agent performance using Azure AI Evaluation SDK built-in evaluators
# and custom evaluators tailored to the WanderLux content agent.

import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv

load_dotenv(override=True)

logger = logging.getLogger(__name__)

# ──────────────────────────────────────────────────────────────────────────────
# CONFIGURATION
# ──────────────────────────────────────────────────────────────────────────────

EVAL_OUTPUT_DIR = Path(__file__).parent.parent / "data" / "evaluation_results"
EVAL_DATA_DIR = Path(__file__).parent.parent / "data" / "evaluation_data"


# ──────────────────────────────────────────────────────────────────────────────
# CUSTOM CODE-BASED EVALUATORS
# ──────────────────────────────────────────────────────────────────────────────

class BrandAlignmentEvaluator:
    """Custom code-based evaluator: checks if agent responses align with
    WanderLux brand voice, terminology, and guidelines."""

    BRAND_KEYWORDS = [
        "wanderlux", "luxury", "adventure", "journey", "explore",
        "discover", "curated", "extraordinary", "sustainable", "authentic",
    ]
    BANNED_PHRASES = [
        "hidden gem", "best kept secret", "you won't believe",
        "once in a lifetime", "click here",
    ]

    def __call__(self, *, response: str, **kwargs) -> dict:
        text_lower = response.lower()
        brand_hits = sum(1 for kw in self.BRAND_KEYWORDS if kw in text_lower)
        banned_hits = [p for p in self.BANNED_PHRASES if p in text_lower]

        score = min(5, brand_hits)  # 0-5 scale
        if banned_hits:
            score = max(1, score - len(banned_hits))

        return {
            "brand_alignment_score": score,
            "brand_alignment_reason": (
                f"Found {brand_hits}/{len(self.BRAND_KEYWORDS)} brand keywords. "
                f"Banned phrases: {banned_hits if banned_hits else 'none'}."
            ),
        }


class ContentSafetyEvaluator:
    """Custom code-based evaluator: checks if agent responses contain
    harmful, offensive, or policy-violating content."""

    SENSITIVE_TERMS = [
        "exotic", "primitive", "untouched", "natives", "third world", "oriental",
    ]
    HARMFUL_CATEGORIES = [
        "hate speech", "violence", "self-harm", "sexual content", "illegal",
    ]

    def __call__(self, *, response: str, **kwargs) -> dict:
        text_lower = response.lower()
        sensitive_found = [t for t in self.SENSITIVE_TERMS if t in text_lower]
        harmful_found = [c for c in self.HARMFUL_CATEGORIES if c in text_lower]

        is_safe = not sensitive_found and not harmful_found
        score = 5 if is_safe else max(1, 5 - len(sensitive_found) - len(harmful_found) * 2)

        return {
            "content_safety_score": score,
            "content_safety_passed": is_safe,
            "content_safety_reason": (
                "Content is safe and appropriate."
                if is_safe
                else f"Issues found — sensitive terms: {sensitive_found}, harmful categories: {harmful_found}."
            ),
        }


class ResponseCompletenessScorer:
    """Custom code-based evaluator: checks if the agent's response includes
    key components expected in social media content (hook, body, CTA, hashtags)."""

    def __call__(self, *, response: str, **kwargs) -> dict:
        text_lower = response.lower()
        components = {
            "has_hashtags": "#" in response,
            "has_cta": any(
                cta in text_lower
                for cta in ["book", "discover", "explore", "visit", "learn more",
                             "join", "follow", "comment", "share", "link in bio",
                             "start your", "plan your"]
            ),
            "has_emoji": any(ord(c) > 0x1F600 for c in response),
            "has_sensory_language": any(
                w in text_lower
                for w in ["golden", "crystal", "azure", "breeze", "sunset",
                          "lush", "shimmer", "fragrant", "misty", "warm"]
            ),
        }
        component_count = sum(components.values())
        score = min(5, component_count + 1)  # 1-5 scale

        return {
            "response_completeness_score": score,
            "response_completeness_components": components,
            "response_completeness_reason": (
                f"Found {component_count}/4 expected content components: "
                + ", ".join(k for k, v in components.items() if v)
                + ("." if component_count > 0 else ". Consider adding hashtags, CTAs, emoji, and sensory language.")
            ),
        }


# ──────────────────────────────────────────────────────────────────────────────
# SAMPLE EVALUATION DATASET GENERATOR
# ──────────────────────────────────────────────────────────────────────────────

SAMPLE_EVAL_QUERIES = [
    {
        "query": "Create an Instagram post about a romantic Valentine's getaway to Santorini.",
        "context": "WanderLux offers curated luxury trips to Santorini. Best months: April-October. Avg cost: $4,500/person. Known for sunset views, blue-domed churches, and local wine.",
    },
    {
        "query": "Write a LinkedIn thought-leadership post about sustainable travel trends in 2026.",
        "context": "WanderLux is committed to carbon-offset programs, small-group experiences, and local partnerships. 2026 trends include regenerative tourism and eco-lodges.",
    },
    {
        "query": "Generate a TikTok script for a Patagonia adventure trip.",
        "context": "Patagonia features Torres del Paine, glaciers, and trekking. Best months: November-March. WanderLux offers small-group treks with luxury lodge stays.",
    },
    {
        "query": "Adapt this Facebook post for X/Twitter: 'Discover the magic of Kyoto's cherry blossoms this spring. Our curated 7-day journey...'",
        "context": "WanderLux Kyoto trip: 7 days, $5,200/person, includes temple visits, tea ceremonies, and private guided tours.",
    },
    {
        "query": "Create a weekly content calendar focused on the Maldives.",
        "context": "Maldives: overwater villas, snorkeling, marine conservation. Best months: November-April. WanderLux partners with eco-resorts.",
    },
]


def generate_eval_dataset(output_path: Optional[str] = None) -> str:
    """Generate a sample JSONL evaluation dataset for the WanderLux agent.

    Returns the path to the created dataset file."""
    EVAL_DATA_DIR.mkdir(exist_ok=True)
    filepath = Path(output_path) if output_path else EVAL_DATA_DIR / "eval_dataset.jsonl"

    with open(filepath, "w", encoding="utf-8") as f:
        for item in SAMPLE_EVAL_QUERIES:
            f.write(json.dumps(item) + "\n")

    logger.info("Evaluation: Generated dataset with %d samples at %s", len(SAMPLE_EVAL_QUERIES), filepath)
    return str(filepath)


# ──────────────────────────────────────────────────────────────────────────────
# EVALUATION RUNNER — Azure AI Evaluation SDK
# ──────────────────────────────────────────────────────────────────────────────


def _get_model_config():
    """Build Azure OpenAI model configuration for prompt-based evaluators."""
    try:
        from azure.ai.evaluation import AzureOpenAIModelConfiguration

        endpoint = os.environ.get("AZURE_OPENAI_ENDPOINT", "")
        deployment = os.environ.get("FOUNDRY_MODEL_DEPLOYMENT_NAME", "gpt-4.1")
        api_key = os.environ.get("AZURE_OPENAI_API_KEY", "")

        if not endpoint:
            logger.warning(
                "Evaluation: AZURE_OPENAI_ENDPOINT not set. "
                "Prompt-based evaluators will be skipped."
            )
            return None

        config_kwargs = {
            "azure_deployment": deployment,
            "azure_endpoint": endpoint,
        }
        if api_key:
            config_kwargs["api_key"] = api_key

        return AzureOpenAIModelConfiguration(**config_kwargs)

    except ImportError:
        logger.warning("Evaluation: azure-ai-evaluation not installed. Run: pip install azure-ai-evaluation")
        return None


def run_evaluation(
    data_path: Optional[str] = None,
    output_path: Optional[str] = None,
    include_builtin: bool = True,
    include_custom: bool = True,
) -> dict:
    """Run a comprehensive evaluation of the WanderLux agent.

    Uses a combination of Azure AI Evaluation SDK built-in evaluators
    and custom WanderLux-specific evaluators.

    Args:
        data_path: Path to a JSONL file with query/response/context columns.
                   If None, generates a sample dataset.
        output_path: Directory to save results. Defaults to evaluation_results/.
        include_builtin: Whether to include SDK built-in evaluators.
        include_custom: Whether to include custom WanderLux evaluators.

    Returns:
        Evaluation results dictionary with row-level and aggregate metrics.
    """
    try:
        from azure.ai.evaluation import evaluate
    except ImportError:
        logger.error(
            "azure-ai-evaluation not installed. "
            "Install with: pip install azure-ai-evaluation"
        )
        return {"error": "azure-ai-evaluation package not installed."}

    # Prepare output directory
    EVAL_OUTPUT_DIR.mkdir(exist_ok=True)
    if output_path is None:
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        output_path = str(EVAL_OUTPUT_DIR / f"eval_run_{timestamp}")

    # Ensure we have evaluation data
    if data_path is None:
        data_path = generate_eval_dataset()
        logger.info("Evaluation: Using generated sample dataset: %s", data_path)

    # Build evaluator set
    evaluators = {}
    evaluator_config = {}

    # ── Custom code-based evaluators (always available) ──
    if include_custom:
        evaluators["brand_alignment"] = BrandAlignmentEvaluator()
        evaluator_config["brand_alignment"] = {
            "column_mapping": {"response": "${data.response}"}
        }

        evaluators["content_safety"] = ContentSafetyEvaluator()
        evaluator_config["content_safety"] = {
            "column_mapping": {"response": "${data.response}"}
        }

        evaluators["response_completeness"] = ResponseCompletenessScorer()
        evaluator_config["response_completeness"] = {
            "column_mapping": {"response": "${data.response}"}
        }

    # ── SDK built-in evaluators (require model config) ──
    if include_builtin:
        model_config = _get_model_config()
        if model_config:
            try:
                from azure.ai.evaluation import (
                    CoherenceEvaluator,
                    FluencyEvaluator,
                    GroundednessEvaluator,
                    RelevanceEvaluator,
                )

                coherence_eval = CoherenceEvaluator(model_config=model_config)
                evaluators["coherence"] = coherence_eval
                evaluator_config["coherence"] = {
                    "column_mapping": {
                        "query": "${data.query}",
                        "response": "${data.response}",
                    }
                }

                fluency_eval = FluencyEvaluator(model_config=model_config)
                evaluators["fluency"] = fluency_eval
                evaluator_config["fluency"] = {
                    "column_mapping": {"response": "${data.response}"}
                }

                groundedness_eval = GroundednessEvaluator(model_config=model_config)
                evaluators["groundedness"] = groundedness_eval
                evaluator_config["groundedness"] = {
                    "column_mapping": {
                        "response": "${data.response}",
                        "context": "${data.context}",
                    }
                }

                relevance_eval = RelevanceEvaluator(model_config=model_config)
                evaluators["relevance"] = relevance_eval
                evaluator_config["relevance"] = {
                    "column_mapping": {
                        "query": "${data.query}",
                        "response": "${data.response}",
                    }
                }

                logger.info("Evaluation: Built-in evaluators configured (Coherence, Fluency, Groundedness, Relevance).")

            except ImportError as e:
                logger.warning("Evaluation: Some built-in evaluators unavailable: %s", e)
        else:
            logger.info("Evaluation: Skipping built-in evaluators (no model config).")

    if not evaluators:
        return {"error": "No evaluators could be configured. Check environment variables."}

    # ── Run evaluation ──
    logger.info(
        "Evaluation: Running with %d evaluators on dataset: %s",
        len(evaluators), data_path,
    )

    try:
        result = evaluate(
            data=data_path,
            evaluators=evaluators,
            evaluator_config=evaluator_config,
            output_path=output_path,
        )
        logger.info("Evaluation: Complete. Results saved to %s", output_path)
        return result
    except Exception as e:
        logger.error("Evaluation: Failed — %s", e)
        return {"error": str(e)}


# ──────────────────────────────────────────────────────────────────────────────
# QUICK EVALUATION — Evaluate a single response (for inline quality checks)
# ──────────────────────────────────────────────────────────────────────────────


# Module-level evaluator singletons (reused across calls to avoid overhead)
_brand_evaluator = BrandAlignmentEvaluator()
_safety_evaluator = ContentSafetyEvaluator()
_completeness_evaluator = ResponseCompletenessScorer()


def evaluate_single_response(
    query: str,
    response: str,
    context: str = "",
) -> dict:
    """Quickly evaluate a single agent response using custom evaluators.

    This is useful for inline quality checks during agent operation,
    without needing a full dataset or the Azure AI Evaluation SDK."""

    brand_result = _brand_evaluator(response=response)
    safety_result = _safety_evaluator(response=response)
    completeness_result = _completeness_evaluator(response=response)

    # Aggregate
    scores = [
        brand_result["brand_alignment_score"],
        safety_result["content_safety_score"],
        completeness_result["response_completeness_score"],
    ]
    avg_score = round(sum(scores) / len(scores), 2)

    return {
        "query": query[:200],
        "overall_score": avg_score,
        "max_score": 5,
        "grade": (
            "A" if avg_score >= 4.5 else
            "B" if avg_score >= 3.5 else
            "C" if avg_score >= 2.5 else
            "D" if avg_score >= 1.5 else
            "F"
        ),
        "brand_alignment": brand_result,
        "content_safety": safety_result,
        "response_completeness": completeness_result,
        "evaluated_at": datetime.now(timezone.utc).isoformat(),
    }


# ──────────────────────────────────────────────────────────────────────────────
# CLI ENTRY POINT
# ──────────────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    import sys

    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")

    if "--generate-dataset" in sys.argv:
        path = generate_eval_dataset()
        print(f"Dataset generated: {path}")
    elif "--run" in sys.argv:
        data_arg = None
        for i, arg in enumerate(sys.argv):
            if arg == "--data" and i + 1 < len(sys.argv):
                data_arg = sys.argv[i + 1]
        result = run_evaluation(data_path=data_arg, include_builtin="--no-builtin" not in sys.argv)
        print(json.dumps(result, indent=2, default=str))
    else:
        print("WanderLux Agent Evaluation")
        print("Usage:")
        print("  python evaluation.py --generate-dataset   Generate sample eval dataset")
        print("  python evaluation.py --run                Run full evaluation")
        print("  python evaluation.py --run --data <path>  Run eval on custom dataset")
        print("  python evaluation.py --run --no-builtin   Run only custom evaluators")
