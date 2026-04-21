"""
Knowledge Base Tools — past RCAs and known issues via PostgreSQL + pgvector.

These tools embed a query and run cosine similarity search
against stored RCA reports and known issues.

Uses LiteLLM's embedding API to generate vectors.
"""

from __future__ import annotations

import uuid
import json

import structlog
from litellm import aembedding
from sqlalchemy import text

from config import get_settings

logger = structlog.get_logger()

# We need the db session factory. Import lazily to avoid circular deps.
_session_factory = None


def set_session_factory(factory):
    global _session_factory
    _session_factory = factory


async def _get_embedding(text_input: str) -> list[float]:
    """Generate an embedding vector for the given text using LiteLLM."""
    settings = get_settings()
    response = await aembedding(
        model="text-embedding-ada-002",  # adjust to your embedding model
        input=[text_input],
        api_key=settings.llm_api_key,
        api_base=settings.llm_base_url,
    )
    return response.data[0]["embedding"]


async def search_past_rcas(query: str, limit: int = 5) -> list[dict]:
    """
    Similarity search over past RCA reports using pgvector.
    Embeds the query, then finds the closest past RCAs by cosine distance.
    """
    if not _session_factory:
        logger.warning("search_past_rcas: no db session configured")
        return []

    logger.info("search_past_rcas", query=query[:80])

    try:
        embedding = await _get_embedding(query)
        embedding_str = str(embedding)

        async with _session_factory() as session:
            result = await session.execute(
                text("""
                    SELECT id, summary, root_cause, affected_services,
                           suggested_fix, confidence,
                           1 - (embedding <=> :vec::vector) AS similarity
                    FROM past_rcas
                    ORDER BY embedding <=> :vec::vector
                    LIMIT :lim
                """),
                {"vec": embedding_str, "lim": limit},
            )
            rows = result.mappings().all()

        return [
            {
                "id": row["id"],
                "summary": row["summary"],
                "root_cause": row["root_cause"],
                "affected_services": row["affected_services"],
                "suggested_fix": row["suggested_fix"],
                "confidence": row["confidence"],
                "similarity": round(row["similarity"], 3),
            }
            for row in rows
        ]
    except Exception as e:
        logger.error("search_past_rcas_error", error=str(e))
        return [{"error": str(e)}]


async def search_known_issues(query: str, limit: int = 5) -> list[dict]:
    """Similarity search over known bugs and their resolutions."""
    if not _session_factory:
        logger.warning("search_known_issues: no db session configured")
        return []

    logger.info("search_known_issues", query=query[:80])

    try:
        embedding = await _get_embedding(query)
        embedding_str = str(embedding)

        async with _session_factory() as session:
            result = await session.execute(
                text("""
                    SELECT id, title, description, resolution, services,
                           1 - (embedding <=> :vec::vector) AS similarity
                    FROM known_issues
                    ORDER BY embedding <=> :vec::vector
                    LIMIT :lim
                """),
                {"vec": embedding_str, "lim": limit},
            )
            rows = result.mappings().all()

        return [
            {
                "id": row["id"],
                "title": row["title"],
                "description": row["description"],
                "resolution": row["resolution"],
                "services": row["services"],
                "similarity": round(row["similarity"], 3),
            }
            for row in rows
        ]
    except Exception as e:
        logger.error("search_known_issues_error", error=str(e))
        return [{"error": str(e)}]


async def store_rca_report(report: dict) -> str:
    """Persist a completed RCA report for future similarity matching."""
    if not _session_factory:
        logger.warning("store_rca_report: no db session configured")
        return ""

    rca_id = str(uuid.uuid4())
    summary = report.get("summary", "")
    root_cause = report.get("root_cause", "")

    try:
        # Embed the summary + root cause for similarity search
        embed_text = f"{summary}\n{root_cause}"
        embedding = await _get_embedding(embed_text)
        embedding_str = str(embedding)

        async with _session_factory() as session:
            await session.execute(
                text("""
                    INSERT INTO past_rcas
                    (id, summary, root_cause, affected_services,
                     suggested_fix, confidence, report_json, embedding)
                    VALUES
                    (:id, :summary, :root_cause, :services,
                     :fix, :conf, :report, :emb::vector)
                """),
                {
                    "id": rca_id,
                    "summary": summary,
                    "root_cause": root_cause,
                    "services": json.dumps(report.get("affected_services", [])),
                    "fix": report.get("suggested_fix", ""),
                    "conf": report.get("confidence", 0.0),
                    "report": json.dumps(report),
                    "emb": embedding_str,
                },
            )
            await session.commit()

        logger.info("store_rca_report", id=rca_id)
        return rca_id
    except Exception as e:
        logger.error("store_rca_report_error", error=str(e))
        return ""