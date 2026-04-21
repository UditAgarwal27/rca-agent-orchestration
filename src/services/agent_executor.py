"""
Agent Executor — runs the LLM ↔ tool calling loop.

This is the core engine that every tool-using agent relies on.
The loop:
    1. Send messages + tool definitions to LLM
    2. LLM responds with either final text OR tool_calls
    3. If tool_calls → execute each tool → append results → go to 1
    4. If final text → parse and return
    5. Stop after max_iterations to prevent infinite loops
"""

from __future__ import annotations

import json
import asyncio
from typing import Callable, Any

import structlog
from litellm import acompletion

from config import get_settings

logger = structlog.get_logger()


# ──────────────────────────────────────────────
# Tool wrapper
# ──────────────────────────────────────────────


class Tool:
    """
    Wraps a Python function so the LLM can call it.

    Each Tool has:
      - name: function name (used by LLM to reference it)
      - func: the actual Python function to execute
      - description: tells the LLM what this tool does
      - parameters: JSON Schema describing the function's arguments
    """

    def __init__(self, func: Callable, description: str, parameters: dict):
        self.name = func.__name__
        self.func = func
        self.description = description
        self.parameters = parameters

    def to_openai_schema(self) -> dict:
        """Convert to OpenAI function-calling format."""
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }

    async def execute(self, **kwargs) -> Any:
        """Run the tool function. Handles both sync and async functions."""
        result = self.func(**kwargs)
        if asyncio.iscoroutine(result):
            result = await result
        return result


# ──────────────────────────────────────────────
# The loop
# ──────────────────────────────────────────────


async def run_agent_loop(
    messages: list[dict],
    tools: list[Tool],
    model_tier: str = "medium",
    max_iterations: int = 8,
    temperature: float = 1.0,
) -> str:
    """
    Run the LLM ↔ tool loop. Returns the final text response.

    What happens inside:
        Iteration 1:
          → Send prompt + tool schemas to LLM
          ← LLM: "I want to call elk_search_traces(service='voucher-service')"
          → Execute elk_search_traces, get real data
          → Append tool result to messages

        Iteration 2:
          → Send everything to LLM again
          ← LLM: "Now I want to call elk_get_trace_detail(trace_id='abc-123')"
          → Execute, append result

        Iteration 3:
          → Send everything to LLM
          ← LLM: "Here's my final analysis: {...}"  (no tool calls)
          → Loop ends, return the text
    """
    settings = get_settings()
    model = (
        settings.llm_model_strong
        if model_tier == "strong"
        else settings.llm_model_medium
    )

    tool_schemas = [t.to_openai_schema() for t in tools]
    tool_map = {t.name: t for t in tools}
    working_messages = list(messages)  # don't mutate caller's list

    for iteration in range(max_iterations):
        logger.debug("agent_loop_iteration", iteration=iteration)

        # Build the LLM call
        kwargs: dict = {
            "model": model,
            "messages": working_messages,
            "temperature": temperature,
            "api_key": settings.llm_api_key,
            "api_base": settings.llm_base_url,
        }
        if tool_schemas:
            kwargs["tools"] = tool_schemas
            kwargs["tool_choice"] = "auto"

        response = await acompletion(**kwargs)
        assistant_message = response.choices[0].message

        # Add assistant's message to the conversation
        working_messages.append(assistant_message.model_dump())

        # Check: did the LLM request tool calls?
        tool_calls = getattr(assistant_message, "tool_calls", None)

        if not tool_calls:
            # No tool calls → LLM is done → return final content
            logger.info("agent_loop_complete", iterations=iteration + 1)
            return assistant_message.content or ""

        # Execute each tool call
        for tool_call in tool_calls:
            func_name = tool_call.function.name
            tool_call_id = tool_call.id

            try:
                func_args = json.loads(tool_call.function.arguments)
            except json.JSONDecodeError:
                func_args = {}

            logger.info("tool_call", tool=func_name, args=list(func_args.keys()))

            # Execute the actual Python function
            tool = tool_map.get(func_name)
            if tool is None:
                tool_result = json.dumps({"error": f"Unknown tool: {func_name}"})
            else:
                try:
                    result = await tool.execute(**func_args)
                    tool_result = json.dumps(result, default=str)
                except Exception as e:
                    logger.error("tool_error", tool=func_name, error=str(e))
                    tool_result = json.dumps({"error": str(e)})

            # Append tool result — the LLM will see this in the next iteration
            working_messages.append({
                "role": "tool",
                "tool_call_id": tool_call_id,
                "content": tool_result,
            })

    # Exhausted iterations — return whatever we have
    logger.warning("agent_loop_max_iterations", max_iterations=max_iterations)
    return working_messages[-1].get("content", "")


async def run_agent_loop_json(
    messages: list[dict],
    # tools: list[Tool],
    model_tier: str = "medium",
    max_iterations: int = 8,
) -> dict:
    """Same as run_agent_loop but parses the final response as JSON."""
    raw = await run_agent_loop(
        messages=messages,
        tools=[],
        model_tier=model_tier,
        max_iterations=max_iterations,
    )

    cleaned = raw.strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.split("\n", 1)[1]
    if cleaned.endswith("```"):
        cleaned = cleaned.rsplit("```", 1)[0]

    try:
        return json.loads(cleaned.strip())
    except json.JSONDecodeError:
        logger.error("json_parse_error", raw=cleaned[:200])
        return {"error": "Failed to parse LLM response as JSON", "raw": cleaned}