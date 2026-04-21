"""
Airweave Tools — Semantic search over your codebase and journey flows.

Airweave is a service that indexes your code repositories and allows
semantic (natural language) search over them. Think of it like Google
but for your codebase.

Two tools here:

1. search_journey_flows
   - Used by: Triage agent
   - Purpose: find which microservices are involved in a business journey
   - Searches: flow.md files that map journeys to service chains
   - Example: "voucher application" → finds the flow.md that describes
     voucher-service → pricing-engine → user-eligibility-service

2. search_codebase
   - Used by: Codebase Analyst agent (later in the graph)
   - Purpose: find actual source code files related to an error
   - Searches: all code files across all repos
   - Example: "voucher validation logic in voucher-service" → finds
     the file and function that validates vouchers
"""

from __future__ import annotations

import httpx
import structlog

from config import get_settings

logger = structlog.get_logger()


# ──────────────────────────────────────────────
# Shared HTTP client for Airweave
# ──────────────────────────────────────────────

async def _airweave_search(
    query: str,
    max_results: int = 10,
    file_filter: str | None = None,
) -> list[dict]:
    """
    Core function that makes the actual HTTP call to Airweave's search API.

    Args:
        query: natural language search query
        max_results: how many results to return
        file_filter: optional filter to restrict search to specific file types
                     e.g. "flow.md" to only search journey flow files

    Returns:
        List of search results, each containing:
        - file_path: path to the file in the repo
        - content: the matching content/snippet
        - score: relevance score
        - metadata: repo name, service name, etc.

    NOTE: Adjust the URL, headers, and request body to match your
    actual Airweave API. The structure below is a common pattern
    but your deployment may differ.
    """
    settings = get_settings()

    url = f"{settings.airweave_base_url}/api/v1/search"
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {settings.airweave_api_key}",
    }

    # Build request body
    body: dict = {
        "query": query,
        "max_results": max_results,
    }

    # If we want only specific file types (like flow.md), add a filter
    if file_filter:
        body["filters"] = {"file_name": file_filter}

    logger.info("airweave_search", query=query, file_filter=file_filter)

    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            response = await client.post(url, headers=headers, json=body)
            response.raise_for_status()
            data = response.json()

        # Parse results into a clean format
        # Adjust these field names to match your Airweave response structure
        results = []
        for item in data.get("results", []):
            results.append({
                "file_path": item.get("file_path", ""),
                "content": item.get("content", ""),
                "score": item.get("score", 0.0),
                "metadata": {
                    "repo": item.get("repo", ""),
                    "service": item.get("service", ""),
                    "file_name": item.get("file_name", ""),
                },
            })

        logger.info("airweave_search_result", hit_count=len(results))
        return results

    except httpx.HTTPStatusError as e:
        logger.error("airweave_search_error", status=e.response.status_code)
        return [{"error": f"Airweave returned {e.response.status_code}"}]
    except httpx.ConnectError:
        logger.error("airweave_search_error", error="Connection failed")
        return [{"error": "Could not connect to Airweave"}]
    except Exception as e:
        logger.error("airweave_search_error", error=str(e))
        return [{"error": str(e)}]


# ──────────────────────────────────────────────
# Tool 1: Search journey flows (used by Triage)
# ──────────────────────────────────────────────

async def search_journey_flows(query: str) -> list[dict]:
    """
    Search over flow.md files to find how a business journey
    maps to microservices.

    What are flow.md files?
    - Written by your team, stored in repos alongside code
    - Describe the business journey step by step:
        "Customer clicks Apply Voucher → frontend calls voucher-service
        → voucher-service validates with pricing-engine → ..."
    - Airweave indexes these files so we can search them semantically

    Args:
        query: natural language description of the journey
               e.g. "voucher application journey"
               e.g. "doctor booking flow"
               e.g. "lab test booking"

    Returns:
        List of matching flow.md content with service chain info.

    Example return:
        [
            {
                "file_path": "voucher-service/docs/flow.md",
                "content": "## Voucher Application Flow\n1. User clicks Apply...",
                "score": 0.92,
                "metadata": {"repo": "voucher-service", "service": "voucher-service"}
            }
        ]
    """
    return await _airweave_search(
        query=query,
        max_results=5,
        file_filter="flow.md",
    )


# ──────────────────────────────────────────────
# Tool 2: Search codebase (used by Codebase Analyst)
# ──────────────────────────────────────────────

async def search_codebase(query: str, max_results: int = 10) -> list[dict]:
    """
    Semantic search across ALL code files in all repos.

    Used by the Codebase Analyst agent to find the actual source code
    related to an error — the handler function, validation logic,
    API route, etc.

    Args:
        query: natural language description of the code you're looking for
               e.g. "voucher validation logic in voucher-service"
               e.g. "applyVoucher function in booking-orchestrator"
               e.g. "error handling in pricing-engine calculateDiscount"

    Returns:
        List of matching code files with snippets.
    """
    return await _airweave_search(
        query=query,
        max_results=max_results,
        file_filter=None,  # search all files, not just flow.md
    )