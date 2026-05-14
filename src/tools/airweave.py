from __future__ import annotations
import httpx
import structlog
from config import get_settings

logger = structlog.get_logger()

async def _airweave_search(
    query: str,
    max_results: int = 10,
    file_filter: str | None = None,
    collection: str | None = None,
) -> list[dict]:
    settings = get_settings()

    collection_id = collection
    url = f"{settings.airweave_base_url}/collections/{collection_id}/search/instant"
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
# Tool 1: Search codebase (used by Codebase Analyst)
# ──────────────────────────────────────────────

async def search_codebase(query: str, max_results: int = 10, collection: str | None = None) -> list[dict]:
    return await _airweave_search(
        query=query,
        max_results=max_results,
        file_filter=None,
        collection=collection,
    )