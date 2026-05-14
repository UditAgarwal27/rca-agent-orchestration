"""
Thin wrappers around LiteLLM for plain-text and JSON LLM calls.
"""

from __future__ import annotations

import json
import structlog
from litellm import acompletion

from config import get_settings

logger = structlog.get_logger()


def _resolve_model(model_tier: str) -> str:
    """Return the model name for the given tier ('strong' or 'medium')."""
    settings = get_settings()
    return settings.llm_model_strong if model_tier == "strong" else settings.llm_model_medium

async def llm_call(
    messages: list[dict],
    model_tier: str = "strong",
    temperature: float = 1.0,
) -> str:
    """Send messages to the LLM and return the plain-text response."""
    settings = get_settings()
    model = _resolve_model(model_tier)

    logger.info("llm_call", model=model, messages=len(messages), tier=model_tier)

    response = await acompletion(
        model=model,
        messages=messages,
        temperature=temperature,
        api_key=settings.llm_api_key,
        api_base=settings.llm_base_url,
    )
    content = response.choices[0].message.content or ""

    logger.info("llm_call_complete", response_length=len(content))
    return content


async def llm_call_json(
    messages: list[dict],
    model_tier: str = "strong",
    temperature: float = 1.0,
) -> dict:
    """Send messages to the LLM and parse the response as JSON."""
    settings = get_settings()
    model = _resolve_model(model_tier)

    logger.info("llm_call_json", model=model, messages=len(messages), tier=model_tier)

    response = await acompletion(
        model=model,
        messages=messages,
        temperature=temperature,
        api_key=settings.llm_api_key,
        api_base=settings.llm_base_url,
        response_format={"type": "json_object"},
    )

    raw = response.choices[0].message.content or "{}"
    cleaned = raw.strip()

    if cleaned.startswith("```"):
        # Remove opening fence: "```json\n{...}" → "{...}"
        first_newline = cleaned.find("\n")
        if first_newline != -1:
            cleaned = cleaned[first_newline + 1:]
        else:
            cleaned = cleaned[3:]  # just strip "```"

    if cleaned.rstrip().endswith("```"):
        # Remove closing fence: "{...}\n```" → "{...}"
        cleaned = cleaned.rstrip()

    cleaned = cleaned.strip()

    try:
        parsed = json.loads(cleaned)
        logger.info("llm_call_json_complete", keys=list(parsed.keys()))
        return parsed
    except json.JSONDecodeError as e:
        logger.error(
            "llm_call_json_parse_error",
            error=str(e),
            raw_preview=cleaned,
        )
        # Return an error dict instead of crashing.
        # The calling agent (orchestrator) will see the "error" key
        # and can handle it — e.g. default to needs_clarification=True.
        return {"error": f"Failed to parse LLM response as JSON: {e}", "raw": cleaned}