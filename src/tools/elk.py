"""
Elasticsearch (ELK) tool functions used by the ELK Investigator agent.

Provides three tools:
    elk_search_traces   — broad search for traces/spans by service, time, or free text
    elk_get_trace_detail — fetch the full distributed trace for a single trace ID
    elk_search_logs     — search application logs by service, time, and log level
"""

from __future__ import annotations

import json
import httpx
import structlog

from config import get_settings

logger = structlog.get_logger()


# ──────────────────────────────────────────────
# Shared HTTP client (reused across requests)
# ──────────────────────────────────────────────

_client: httpx.AsyncClient | None = None


def _get_client() -> httpx.AsyncClient:
    """Return a shared async HTTP client (created once, reused)."""
    global _client
    if _client is None or _client.is_closed:
        settings = get_settings()
        _client = httpx.AsyncClient(
            base_url=settings.elk_base_url,
            auth=(settings.elk_username, settings.elk_password),
            headers={"Content-Type": "application/json"},
            timeout=30.0,
        )
    return _client


async def close_elk_client():
    """Close the shared HTTP client on shutdown."""
    global _client
    if _client and not _client.is_closed:
        await _client.aclose()
        _client = None


async def _elk_request(method: str, path: str, body: dict | None = None) -> dict:
    """
    Make an HTTP request to Elasticsearch.

    Args:
        method: "GET" or "POST"
        path:   e.g. "/*apm*/_search"
        body:   request body (for POST)

    Returns:
        Parsed JSON response from Elasticsearch.
    """
    client = _get_client()
    response = await client.request(method=method, url=path, json=body)
    response.raise_for_status()
    return response.json()


# ──────────────────────────────────────────────
# Helper: extract useful fields from raw ES hits
# ──────────────────────────────────────────────

def _parse_span_hit(hit: dict) -> dict:
    """Extract useful fields from a raw Elasticsearch APM span/transaction hit."""
    source = hit.get("_source", {})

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
        "operation": transaction.get("name", "") or span.get("name", ""),
        "type": span.get("type", "") or transaction.get("type", ""),
        "duration_ms": (
            span.get("duration", {}).get("us", 0) / 1000
            or transaction.get("duration", {}).get("us", 0) / 1000
        ),
        "status_code": http.get("response", {}).get("status_code"),
        "outcome": event.get("outcome", ""),
        "timestamp": source.get("@timestamp", ""),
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
    service: str,
    time_start: str,
    time_end: str,
    trace_id: str | None = None,
    max_results: int = 20,
    **kwargs
) -> list[dict]:
    """
    Search ELK for failed transactions for a given service and time range.

    Args:
        service:      service name (e.g. 'voucherrx')
        time_start:   ISO 8601 start time
        time_end:     ISO 8601 end time
        trace_id:     optional trace ID to filter by
        max_results:  max results to return (default 20)
    """
    settings = get_settings()

    filter_clauses: list[dict] = [
        {"term": {"service.name": service}},
        {"term": {"processor.event": "transaction"}},
        {"range": {"@timestamp": {"gte": time_start, "lte": time_end}}},
        {"range": {"http.response.status_code": {"gte": 500 }}},
    ]

    if trace_id:
        filter_clauses.append({"term": {"trace.id": trace_id}})

    es_query = {
        "size": max_results,
        "sort": [{"@timestamp": {"order": "desc"}}],
        "query": {
            "bool": {
                "filter": filter_clauses,
            }
        },
    }

    logger.info(
        "elk_search_traces",
        service=service,
        time_start=time_start,
        time_end=time_end,
        trace_id=trace_id,
        es_query=json.dumps(es_query),
    )

    try:
        response = await _elk_request("POST", f"/{settings.elk_traces_index}/_search", body=es_query)
        hits = response.get("hits", {}).get("hits", [])
        results = [_parse_span_hit(hit) for hit in hits]
        logger.info("elk_search_traces_result", hit_count=len(results))
        return results

    except httpx.HTTPStatusError as e:
        logger.error("elk_search_traces_error", status=e.response.status_code, body=e.response.text[:500])
        return [{"error": f"Elasticsearch returned {e.response.status_code}"}]
    except Exception as e:
        logger.error("elk_search_traces_error", error=str(e))
        return [{"error": str(e)}]


# ──────────────────────────────────────────────
# Tool 2: Get full trace detail by trace ID
# ──────────────────────────────────────────────

async def elk_get_trace_detail(trace_id: str, max_spans: int = 100) -> dict:
    """
    Fetch the complete distributed trace for a given trace ID.

    Returns all spans/transactions in the trace, sorted chronologically,
    with a summary of failed spans and the parent-child span tree.
    """
    settings = get_settings()

    es_query = {
        "size": max_spans,
        "sort": [{"@timestamp": {"order": "asc"}}],
        "query": {
            "bool": {
                "filter": [{"term": {"trace.id": trace_id}}]
            }
        },
    }

    logger.info("elk_get_trace_detail", trace_id=trace_id, es_query=json.dumps(es_query))

    try:
        response = await _elk_request("POST", f"/{settings.elk_traces_index}/_search", body=es_query)
        hits = response.get("hits", {}).get("hits", [])
        spans = [_parse_span_hit(hit) for hit in hits]

        # Separate failed spans for easy consumption
        failed_spans = [
            s for s in spans
            if s.get("outcome") == "failure"
            or (s.get("status_code") and s["status_code"] >= 400)
            or s.get("error_message")
        ]

        # Build a service call chain summary
        services_seen = list(dict.fromkeys(s["service_name"] for s in spans if s["service_name"]))

        result = {
            "trace_id": trace_id,
            "total_spans": len(spans),
            "services_in_trace": services_seen,
            "spans": spans,
            "failed_spans": failed_spans,
        }

        logger.info(
            "elk_get_trace_detail_result",
            trace_id=trace_id,
            total_spans=len(spans),
            failed_count=len(failed_spans),
            services=services_seen,
        )
        return result

    except httpx.HTTPStatusError as e:
        logger.error("elk_get_trace_detail_error", trace_id=trace_id, status=e.response.status_code, body=e.response.text[:500])
        return {"error": f"Elasticsearch returned {e.response.status_code}", "trace_id": trace_id}
    except Exception as e:
        logger.error("elk_get_trace_detail_error", trace_id=trace_id, error=str(e))
        return {"error": str(e), "trace_id": trace_id}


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

    Args:
        service:     service name (e.g. "voucher-service")
        time_start:  ISO 8601 start time
        time_end:    ISO 8601 end time
        level:       minimum log level — "ERROR", "WARN", "INFO", "DEBUG"
        query:       optional free-text filter on log messages
        max_results: max log entries to return
    """
    settings = get_settings()

    level_priority = {"DEBUG": 0, "INFO": 1, "WARN": 2, "ERROR": 3}
    min_priority = level_priority.get(level, 2)
    allowed_levels = [lvl for lvl, p in level_priority.items() if p >= min_priority]

    filter_clauses: list[dict] = [
        {"term": {"service.name": service}},
        {"range": {"@timestamp": {"gte": time_start, "lte": time_end}}},
        {"terms": {"log.level": [lvl.lower() for lvl in allowed_levels]}},
    ]

    must_clauses: list[dict] = []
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
                "must": must_clauses or [{"match_all": {}}],
                "filter": filter_clauses,
            }
        },
    }

    logger.info(
        "elk_search_logs",
        service=service,
        level=level,
        time_start=time_start,
        time_end=time_end,
        query=query,
        es_query=json.dumps(es_query),
    )

    try:
        response = await _elk_request("POST", f"/{settings.elk_logs_index}/_search", body=es_query)
        hits = response.get("hits", {}).get("hits", [])
        results = [_parse_log_hit(hit) for hit in hits]
        logger.info("elk_search_logs_result", hit_count=len(results))
        return results

    except httpx.HTTPStatusError as e:
        logger.error("elk_search_logs_error", status=e.response.status_code, body=e.response.text[:500])
        return [{"error": f"Elasticsearch returned {e.response.status_code}"}]
    except Exception as e:
        logger.error("elk_search_logs_error", error=str(e))
        return [{"error": str(e)}]