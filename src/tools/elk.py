"""
ELK / Elasticsearch tool functions.

These tools make real HTTP calls to your Elasticsearch cluster
to search traces, fetch span trees, and search application logs.

Index patterns (configurable in .env):
  - elk_traces_index: "traces-apm-*"   → APM trace/span data
  - elk_logs_index:   "logs-*"         → application logs

Adjust index names and field mappings below to match your
actual ELK setup. The field names used here follow Elastic APM
conventions but your cluster may differ.
"""

from __future__ import annotations

import httpx
import structlog

from config import get_settings

logger = structlog.get_logger()


# ──────────────────────────────────────────────
# Shared HTTP client
# ──────────────────────────────────────────────

def _get_elk_headers() -> dict:
    """Build auth headers for Elasticsearch."""
    settings = get_settings()
    headers = {"Content-Type": "application/json"}
    if settings.elk_api_key:
        headers["Authorization"] = f"ApiKey {settings.elk_api_key}"
    if settings.elk_username && settings.elk_password:
        
    return headers


async def _elk_request(method: str, path: str, body: dict | None = None) -> dict:
    """
    Make an HTTP request to Elasticsearch.

    Args:
        method: "GET" or "POST"
        path: e.g. "/traces-apm-*/_search"
        body: request body (for POST)

    Returns:
        Parsed JSON response from Elasticsearch.
    """
    settings = get_settings()
    url = f"{settings.elk_base_url}{path}"

    async with httpx.AsyncClient(timeout=30.0) as client:
        response = await client.request(
            method=method,
            url=url,
            headers=_get_elk_headers(),
            json=body,
        )
        response.raise_for_status()
        return response.json()


# ──────────────────────────────────────────────
# Helper: extract useful fields from raw ES hits
# ──────────────────────────────────────────────

def _parse_span_hit(hit: dict) -> dict:
    """
    Extract useful fields from a raw Elasticsearch APM span/trace hit.

    Adjust the field paths here to match YOUR index mapping.
    These follow standard Elastic APM field conventions.
    """
    source = hit.get("_source", {})

    # Elastic APM nests data under these top-level keys
    trace = source.get("trace", {})
    span = source.get("span", {})
    transaction = source.get("transaction", {})
    service = source.get("service", {})
    http = source.get("http", {})
    error_info = source.get("error", {})
    event = source.get("event", {})

    return {
        "trace_id": trace.get("id", ""),
        "span_id": span.get("id", "") or transaction.get("id", ""),
        "parent_span_id": source.get("parent", {}).get("id", ""),
        "service_name": service.get("name", ""),
        "operation": (
            transaction.get("name", "")
            or span.get("name", "")
        ),
        "type": span.get("type", "") or transaction.get("type", ""),
        "duration_ms": (
            span.get("duration", {}).get("us", 0) / 1000
            or transaction.get("duration", {}).get("us", 0) / 1000
        ),
        "status_code": (
            http.get("response", {}).get("status_code")
        ),
        "outcome": event.get("outcome", ""),  # "success", "failure", "unknown"
        "timestamp": source.get("@timestamp", ""),
        # Error details if present
        "error_message": (
            error_info.get("exception", [{}])[0].get("message", "")
            if isinstance(error_info.get("exception"), list)
            else error_info.get("message", "")
        ),
        "error_type": (
            error_info.get("exception", [{}])[0].get("type", "")
            if isinstance(error_info.get("exception"), list)
            else ""
        ),
        "stack_trace": (
            error_info.get("exception", [{}])[0].get("stacktrace", "")
            if isinstance(error_info.get("exception"), list)
            else ""
        ),
    }


def _parse_log_hit(hit: dict) -> dict:
    """Extract useful fields from a log entry."""
    source = hit.get("_source", {})
    return {
        "timestamp": source.get("@timestamp", ""),
        "level": source.get("log", {}).get("level", source.get("level", "")),
        "service": source.get("service", {}).get("name", ""),
        "message": source.get("message", ""),
        "logger": source.get("log", {}).get("logger", ""),
        "trace_id": source.get("trace", {}).get("id", ""),
        "span_id": source.get("span", {}).get("id", ""),
        "error_stack_trace": source.get("error", {}).get("stack_trace", ""),
    }


# ──────────────────────────────────────────────
# Tool 1: Search for traces
# ──────────────────────────────────────────────

async def elk_search_traces(
    trace_id: str | None = None,
    service: str | None = None,
    time_start: str | None = None,
    time_end: str | None = None,
    query: str | None = None,
    max_results: int = 20,
) -> list[dict]:
    """
    Search ELK for traces matching the given criteria.

    At least one of trace_id, service, query, or time range should
    be provided. Returns a list of matching trace/span summaries.

    How it works:
    - Builds an Elasticsearch bool query with filters
    - Searches the APM traces index
    - Parses hits into a clean format
    """
    settings = get_settings()

    # ── Build Elasticsearch bool query ──
    must_clauses = []
    filter_clauses = []

    # Filter by trace ID (exact match)
    if trace_id:
        filter_clauses.append({"term": {"trace.id": trace_id}})

    # Filter by service name
    if service:
        filter_clauses.append({"term": {"service.name": service}})

    # Filter by time range
    if time_start or time_end:
        time_range = {}
        if time_start:
            time_range["gte"] = time_start
        if time_end:
            time_range["lte"] = time_end
        filter_clauses.append({"range": {"@timestamp": time_range}})

    # Free-text search across multiple fields
    if query:
        must_clauses.append({
            "multi_match": {
                "query": query,
                "fields": [
                    "transaction.name",
                    "span.name",
                    "error.exception.message",
                    "http.request.body.original",
                    "labels.*",
                ],
                "type": "best_fields",
            }
        })

    # If nothing was provided, match all (not recommended but safe)
    if not must_clauses and not filter_clauses:
        must_clauses.append({"match_all": {}})

    es_query = {
        "size": max_results,
        "sort": [{"@timestamp": {"order": "desc"}}],
        "query": {
            "bool": {
                "must": must_clauses if must_clauses else [{"match_all": {}}],
                "filter": filter_clauses,
            }
        },
    }

    logger.info(
        "elk_search_traces",
        trace_id=trace_id,
        service=service,
        time_start=time_start,
        query=query,
    )

    try:
        response = await _elk_request(
            "POST",
            f"/{settings.elk_traces_index}/_search",
            body=es_query,
        )

        hits = response.get("hits", {}).get("hits", [])
        results = [_parse_span_hit(hit) for hit in hits]

        logger.info("elk_search_traces_result", hit_count=len(results))
        return results

    except httpx.HTTPStatusError as e:
        logger.error("elk_search_traces_error", status=e.response.status_code)
        return [{"error": f"Elasticsearch returned {e.response.status_code}"}]
    except Exception as e:
        logger.error("elk_search_traces_error", error=str(e))
        return [{"error": str(e)}]


# ──────────────────────────────────────────────
# Tool 2: Get full trace detail (span tree)
# ──────────────────────────────────────────────

async def elk_get_trace_detail(trace_id: str) -> dict:
    """
    Given a trace ID, retrieve ALL spans belonging to that trace
    and reconstruct the parent-child span tree.

    How it works:
    - Queries for all documents with this trace.id
    - Sorts them chronologically
    - Builds a tree structure using parent.id references
    - Identifies which spans failed (outcome=failure or HTTP 4xx/5xx)

    Returns:
        {
            "trace_id": "abc-123",
            "total_spans": 12,
            "duration_ms": 450,
            "spans": [...],         # flat list, chronological
            "failed_spans": [...],  # only the ones that errored
            "span_tree": {...},     # nested tree structure
        }
    """
    settings = get_settings()

    es_query = {
        "size": 500,  # traces rarely have more than 500 spans
        "sort": [{"@timestamp": {"order": "asc"}}],
        "query": {
            "bool": {
                "filter": [{"term": {"trace.id": trace_id}}]
            }
        },
    }

    logger.info("elk_get_trace_detail", trace_id=trace_id)

    try:
        response = await _elk_request(
            "POST",
            f"/{settings.elk_traces_index}/_search",
            body=es_query,
        )

        hits = response.get("hits", {}).get("hits", [])
        spans = [_parse_span_hit(hit) for hit in hits]

        if not spans:
            return {
                "trace_id": trace_id,
                "total_spans": 0,
                "spans": [],
                "failed_spans": [],
                "span_tree": {},
                "error": "No spans found for this trace ID",
            }

        # Identify failed spans
        failed_spans = [
            s for s in spans
            if s.get("outcome") == "failure"
            or (s.get("status_code") and int(s["status_code"]) >= 400)
            or s.get("error_message")
        ]

        # Build the span tree (nested dict)
        span_tree = _build_span_tree(spans)

        # Calculate total trace duration
        timestamps = [s["timestamp"] for s in spans if s["timestamp"]]
        total_duration = max(s["duration_ms"] for s in spans) if spans else 0

        result = {
            "trace_id": trace_id,
            "total_spans": len(spans),
            "duration_ms": total_duration,
            "spans": spans,
            "failed_spans": failed_spans,
            "span_tree": span_tree,
        }

        logger.info(
            "elk_get_trace_detail_result",
            total_spans=len(spans),
            failed_spans=len(failed_spans),
        )
        return result

    except httpx.HTTPStatusError as e:
        logger.error("elk_get_trace_detail_error", status=e.response.status_code)
        return {"trace_id": trace_id, "error": f"Elasticsearch returned {e.response.status_code}"}
    except Exception as e:
        logger.error("elk_get_trace_detail_error", error=str(e))
        return {"trace_id": trace_id, "error": str(e)}


def _build_span_tree(spans: list[dict]) -> dict:
    """
    Build a nested tree from a flat list of spans using parent_span_id.

    The root span (no parent) becomes the tree root.
    Each node has a "children" list containing its child spans.
    """
    # Index spans by their span_id
    span_map: dict[str, dict] = {}
    for span in spans:
        span_with_children = {**span, "children": []}
        span_map[span["span_id"]] = span_with_children

    # Build tree by linking children to parents
    roots = []
    for span_id, span_node in span_map.items():
        parent_id = span_node.get("parent_span_id", "")
        if parent_id and parent_id in span_map:
            span_map[parent_id]["children"].append(span_node)
        else:
            roots.append(span_node)

    # Usually there's one root (the entry transaction)
    if len(roots) == 1:
        return roots[0]
    return {"roots": roots}


# ──────────────────────────────────────────────
# Tool 3: Search application logs
# ──────────────────────────────────────────────

async def elk_search_logs(
    service: str,
    time_start: str,
    time_end: str,
    level: str = "ERROR",
    query: str | None = None,
    max_results: int = 50,
) -> list[dict]:
    """
    Search application logs for a specific service and time range.

    Useful when:
    - Trace data doesn't have enough detail
    - You need stack traces or debug-level context
    - You want to see what else was happening around the error time

    Args:
        service: service name (e.g. "voucher-service")
        time_start: ISO 8601 start time
        time_end: ISO 8601 end time
        level: minimum log level — "ERROR", "WARN", "INFO", "DEBUG"
        query: optional free-text filter on log messages
        max_results: max log entries to return
    """
    settings = get_settings()

    # Map log level to a "should match any of these levels" filter
    level_priority = {"DEBUG": 0, "INFO": 1, "WARN": 2, "ERROR": 3}
    min_priority = level_priority.get(level, 2)
    allowed_levels = [
        lvl for lvl, priority in level_priority.items()
        if priority >= min_priority
    ]

    filter_clauses = [
        {"term": {"service.name": service}},
        {"range": {"@timestamp": {"gte": time_start, "lte": time_end}}},
        {"terms": {"log.level": [l.lower() for l in allowed_levels]}},
    ]

    must_clauses = []
    if query:
        must_clauses.append({
            "multi_match": {
                "query": query,
                "fields": ["message", "error.stack_trace", "error.message"],
            }
        })

    es_query = {
        "size": max_results,
        "sort": [{"@timestamp": {"order": "desc"}}],
        "query": {
            "bool": {
                "must": must_clauses if must_clauses else [{"match_all": {}}],
                "filter": filter_clauses,
            }
        },
    }

    logger.info(
        "elk_search_logs",
        service=service,
        level=level,
        time_start=time_start,
        query=query,
    )

    try:
        response = await _elk_request(
            "POST",
            f"/{settings.elk_logs_index}/_search",
            body=es_query,
        )

        hits = response.get("hits", {}).get("hits", [])
        results = [_parse_log_hit(hit) for hit in hits]

        logger.info("elk_search_logs_result", hit_count=len(results))
        return results

    except httpx.HTTPStatusError as e:
        logger.error("elk_search_logs_error", status=e.response.status_code)
        return [{"error": f"Elasticsearch returned {e.response.status_code}"}]
    except Exception as e:
        logger.error("elk_search_logs_error", error=str(e))
        return [{"error": str(e)}]