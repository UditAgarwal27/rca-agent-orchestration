"""
Agent executor — runs the LLM ↔ tool loop used by every agent node.

Provides two entry points:
    run_agent_loop      → returns raw text
    run_agent_loop_json → returns parsed JSON dict
"""

from __future__ import annotations

import json
import asyncio
from typing import Callable, Any

import structlog
from litellm import acompletion

from config import get_settings

logger = structlog.get_logger()


async def run_agent_loop(
    messages: list[dict],
    tool_schemas: list[dict] | None = None,
    tool_handlers: dict[str, Callable[..., Any]] | None = None,
    model_tier: str = "medium",
    max_iterations: int = 8,
    temperature: float = 1.0,
) -> str:
    settings = get_settings()
    model = (
        settings.llm_model_strong
        if model_tier == "strong"
        else settings.llm_model_medium
    )

    schemas = tool_schemas or []
    handlers = tool_handlers or {}
    working_messages = list(messages)

    for iteration in range(max_iterations):
        logger.debug("agent_loop_iteration", iteration=iteration)

        kwargs: dict = {
            "model": model,
            "messages": working_messages,
            "temperature": temperature,
            "api_key": settings.llm_api_key,
            "api_base": settings.llm_base_url,
        }
        if schemas:
            kwargs["tools"] = schemas
            kwargs["tool_choice"] = "auto"

        response = await acompletion(**kwargs)
        assistant_message = response.choices[0].message

        working_messages.append(assistant_message.model_dump())

        tool_calls = getattr(assistant_message, "tool_calls", None)

        if not tool_calls:
            logger.info("agent_loop_complete", iterations=iteration + 1)
            return assistant_message.content or ""

        for tool_call in tool_calls:
            func_name = tool_call.function.name
            tool_call_id = tool_call.id

            try:
                func_args = json.loads(tool_call.function.arguments)
            except json.JSONDecodeError:
                func_args = {}

            logger.info("tool_call", tool=func_name, args=list(func_args.keys()))

            handler = handlers.get(func_name)
            if handler is None:
                tool_result = json.dumps({"error": f"Unknown tool: {func_name}"})
            else:
                try:
                    result = handler(**func_args)
                    if asyncio.iscoroutine(result):
                        result = await result
                    tool_result = json.dumps(result, default=str)
                except Exception as e:
                    logger.error("tool_error", tool=func_name, error=str(e))
                    tool_result = json.dumps({"error": str(e)})

            working_messages.append({
                "role": "tool",
                "tool_call_id": tool_call_id,
                "content": tool_result,
            })

    logger.warning("agent_loop_max_iterations", max_iterations=max_iterations)
    return working_messages[-1].get("content", "")


async def run_agent_loop_json(
    messages: list[dict],
    tool_schemas: list[dict] | None = None,
    tool_handlers: dict[str, Callable[..., Any]] | None = None,
    model_tier: str = "medium",
    max_iterations: int = 8,
) -> dict:
    """Same as run_agent_loop but parses the final response as JSON."""
    raw = await run_agent_loop(
        messages=messages,
        tool_schemas=tool_schemas,
        tool_handlers=tool_handlers,
        model_tier=model_tier,
        max_iterations=max_iterations,
    )

    cleaned = raw.strip()
    print(cleaned)
    # if cleaned.startswith("```"):
    #     cleaned = cleaned.split("\n", 1)[1]
    # if cleaned.endswith("```"):
    #     cleaned = cleaned.rsplit("```", 1)[0]

    try:
        parsed = json.loads(cleaned.strip())
        if not isinstance(parsed, dict):
            # logger.error("json_parse_not_dict", type=type(parsed).__name__, raw=cleaned)
            return {"error": "LLM returned non-object JSON", "raw": cleaned}
        return parsed
    except json.JSONDecodeError:
        logger.error("json_parse_error", raw=cleaned)
        return {"error": "Failed to parse LLM response as JSON", "raw": cleaned}