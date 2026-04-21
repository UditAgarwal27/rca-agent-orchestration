"""
LLM Service — simple wrapper around LiteLLM for direct LLM calls.

When to use this vs agent_executor.py:

    llm.py (this file):
      - Direct one-shot LLM calls with NO tools
      - Used by: orchestrator_entry_node (analyze query, decide clarify/investigate)
                 finalize_node (rewrite summary for non-technical users)
      - Pattern: send messages → get response → done

    agent_executor.py:
      - LLM calls WITH tools in a loop
      - Used by: triage, elk_investigator, codebase_analyst, resolution
      - Pattern: send messages + tools → LLM calls a tool → execute tool →
                 send result back → LLM calls another tool → ... → final answer

    Both use LiteLLM under the hood. This file is simpler because it
    doesn't handle tool_calls, the loop, or tool execution.

What is LiteLLM?
    LiteLLM provides an OpenAI-compatible interface to 100+ LLM providers.
    You give it an API key and base URL for your custom gateway, and it
    handles the rest — same function signature regardless of whether the
    underlying model is GPT-4, Claude, Mistral, or a self-hosted model.

    Key function: litellm.acompletion() (async version of completion)
      - model: the model name (e.g. "gpt-4o")
      - messages: list of {role, content} dicts (OpenAI chat format)
      - api_key: your gateway API key
      - api_base: your gateway URL
      - temperature: 0.0 = deterministic, 1.0 = creative
      - response_format: {"type": "json_object"} to force JSON output

Model tiers:
    We use two model tiers to balance cost and quality:

    "strong" (llm_model_strong from config):
      - For tasks that need the best reasoning
      - Used by: Orchestrator (intent understanding), Codebase Analyst
        (code reasoning), Resolution (quality judgment)

    "medium" (llm_model_medium from config):
      - For simpler tasks that don't need top-tier reasoning
      - Used by: Triage (structured extraction), ELK Investigator
        (tool orchestration), Finalize (summary rewriting)

    You can set both to the same model if you only have one deployment.
    Or use a cheaper/faster model for medium to save cost and latency.
"""

from __future__ import annotations

import json

import structlog
from litellm import acompletion, set_verbose

from config import get_settings

logger = structlog.get_logger()


async def llm_call(
    messages: list[dict],
    model_tier: str = "strong",
    temperature: float = 1.0,
) -> str:
    """
    Simple LLM call. Returns the raw text response.

    Used when you need free-form text back (not structured JSON).
    Currently only finalize_node uses this — to rewrite the RCA
    summary in plain language for non-technical users.

    Args:
        messages: OpenAI chat format messages, e.g.:
            [
                {"role": "system", "content": "You simplify technical reports..."},
                {"role": "user", "content": "Root cause: voucherType mismatch..."},
            ]
        model_tier: "strong" or "medium" — maps to config
        temperature: 0.0 = deterministic, 1.0 = creative

    Returns:
        The LLM's text response as a string.

    Example:
        summary = await llm_call(
            messages=[
                {"role": "system", "content": "Simplify this for a business head..."},
                {"role": "user", "content": "Technical root cause: ..."},
            ],
            model_tier="medium",
        )
        # summary = "The voucher couldn't be applied because..."
    """
    settings = get_settings()

    # Pick model based on tier
    model = (
        settings.llm_model_strong
        if model_tier == "strong"
        else settings.llm_model_medium
    )

    logger.info("llm_call", model=model, messages=len(messages), tier=model_tier)

    response = await acompletion(
        model=model,
        messages=messages,
        temperature=temperature,
        api_key=settings.llm_api_key,
        api_base=settings.llm_base_url,
    )

    # acompletion returns an OpenAI-compatible response object:
    # response.choices[0].message.content = "the text response"
    content = response.choices[0].message.content or ""

    logger.info("llm_call_complete", response_length=len(content))
    return content


async def llm_call_json(
    messages: list[dict],
    model_tier: str = "strong",
    temperature: float = 1.0,
) -> dict:
    """
    LLM call that expects JSON output. Parses and returns a dict.

    Used by orchestrator_entry_node to get structured output like:
        {
            "needs_clarification": false,
            "plan": "Search voucher-service traces around 4PM",
            "identified_context": {"journey_type": "voucher_application", ...}
        }

    How JSON mode works:
        We pass response_format={"type": "json_object"} to the LLM.
        This tells the model to ONLY output valid JSON (no markdown,
        no explanation text before/after). Most models support this.

    Fence stripping:
        Some models still wrap JSON in markdown fences despite JSON mode:
            ```json
            {"key": "value"}
            ```
        We strip those fences before parsing. This handles:
            - ```json ... ```
            - ``` ... ```
            - Clean JSON (no fences)

    Error handling:
        If the response isn't valid JSON even after cleaning,
        we return {"error": "...", "raw": "..."} so the calling agent
        can handle it gracefully instead of crashing.

    Args:
        messages: OpenAI chat format messages
        model_tier: "strong" or "medium"
        temperature: 0.0 = deterministic

    Returns:
        Parsed dict from the LLM's JSON response.
        On parse failure: {"error": "...", "raw": "..."}.
    """
    settings = get_settings()

    model = (
        settings.llm_model_strong
        if model_tier == "strong"
        else settings.llm_model_medium
    )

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

    # ── Strip markdown fences ──
    #
    # Some models return:
    #   ```json
    #   {"needs_clarification": false, ...}
    #   ```
    #
    # We need to strip the fences to get clean JSON.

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
        cleaned = cleaned.rstrip()[:-3]

    cleaned = cleaned.strip()

    # ── Parse JSON ──

    try:
        parsed = json.loads(cleaned)
        logger.info("llm_call_json_complete", keys=list(parsed.keys())[:5])
        return parsed
    except json.JSONDecodeError as e:
        logger.error(
            "llm_call_json_parse_error",
            error=str(e),
            raw_preview=cleaned[:200],
        )
        # Return an error dict instead of crashing.
        # The calling agent (orchestrator) will see the "error" key
        # and can handle it — e.g. default to needs_clarification=True.
        return {"error": f"Failed to parse LLM response as JSON: {e}", "raw": cleaned}