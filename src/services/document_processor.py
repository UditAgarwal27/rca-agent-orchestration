"""
Document Processor — ingests business spec MDs into the Neo4j knowledge graph.

Pipeline (two-pass LLM approach):
    Pass 1 — CHUNKING:
        Send the full document to the LLM and ask it to produce
        semantically coherent, self-contained chunks. Each chunk groups
        tightly-related concepts together (e.g. a journey chunk includes
        the relevant endpoints AND the services they belong to, so
        cross-references are preserved).

    Pass 2 — EXTRACTION:
        For each chunk, the LLM extracts typed entities and relationships
        that map directly to the Neo4j graph schema:
        Service, Endpoint, Journey, DataFlow, ELKRecipe, and their edges.

    Pass 3 — UPSERT:
        MERGE every entity and relationship into Neo4j (idempotent).

Why LLM-based chunking?
    Business spec documents are NOT neatly isolated by heading.
    A journey section references endpoints defined elsewhere, which
    reference services from yet another section. Heading-based splitting
    breaks these cross-references. The LLM understands the semantic
    relationships and can group related content across sections.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone

import structlog

from prompts.document_processor import CHUNKING_SYSTEM_PROMPT, EXTRACTION_SYSTEM_PROMPT
from services.llm import llm_call_json
from services.neo4j import run_write, run_query

logger = structlog.get_logger()


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# Pass 1 — LLM-based semantic chunking
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

async def _llm_chunk_document(title: str, content: str) -> list[dict]:
    """
    Pass 1: Use the LLM to split the document into semantic chunks.

    Returns:
        List of {"chunk_type": str, "title": str, "content": str}
    """
    messages = [
        {"role": "system", "content": CHUNKING_SYSTEM_PROMPT},
        {"role": "user", "content": f"Document title: {title}\n\n{content}"},
    ]

    parsed = await llm_call_json(messages, model_tier="strong")

    if "error" in parsed:
        logger.error("chunking_llm_error", error=parsed["error"])
        # Fallback: treat the whole document as one chunk
        return [{"chunk_type": "mixed", "title": title, "content": content}]

    chunks = parsed.get("chunks", [])
    if not chunks:
        logger.warning("chunking_empty_result", title=title)
        return [{"chunk_type": "mixed", "title": title, "content": content}]

    logger.info("chunking_complete", title=title, num_chunks=len(chunks))
    return chunks


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# Pass 2 — Entity / relationship extraction
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

async def _llm_extract(chunk: dict) -> dict:
    """
    Pass 2: Extract entities and relationships from a single chunk.

    Returns: {"entities": [...], "relationships": [...]}
    """
    messages = [
        {"role": "system", "content": EXTRACTION_SYSTEM_PROMPT},
        {
            "role": "user",
            "content": (
                f"Chunk type: {chunk.get('chunk_type', 'mixed')}\n"
                f"Chunk title: {chunk.get('title', 'untitled')}\n\n"
                f"{chunk.get('content', '')}"
            ),
        },
    ]

    parsed = await llm_call_json(messages, model_tier="strong")

    if "error" in parsed:
        logger.warning("extraction_llm_error", chunk=chunk.get("title"), error=parsed["error"])
        return {"entities": [], "relationships": []}

    return parsed


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# Pass 3 — Neo4j upsert
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def _to_json_str(val) -> str:
    """Safely serialize a value to a JSON string for storage."""
    if val is None:
        return ""
    if isinstance(val, str):
        return val
    return json.dumps(val, default=str)


async def _upsert_entities(entities: list[dict]) -> None:
    """MERGE entities into Neo4j based on their type."""
    for e in entities:
        etype = e.get("type", "")
        if not etype:
            continue

        try:
            if etype == "Service":
                name = e.get("name", "").strip().lower()
                if not name:
                    continue
                await run_write(
                    "MERGE (s:Service {name: $name}) "
                    "SET s.type = $type_cat, s.role = $role, "
                    "    s.apm_service_name = $apm",
                    {
                        "name": name,
                        "type_cat": e.get("type_category", e.get("type_cat", "")),
                        "role": e.get("role", ""),
                        "apm": e.get("apm_service_name") or "",
                    },
                )

            elif etype == "Endpoint":
                eid = e.get("endpoint_id", "").strip()
                if not eid:
                    continue
                await run_write(
                    "MERGE (ep:Endpoint {endpoint_id: $eid}) "
                    "SET ep.service = $service, ep.method = $method, "
                    "    ep.path = $path, ep.purpose = $purpose, "
                    "    ep.request_schema = $req, ep.response_schema = $res",
                    {
                        "eid": eid,
                        "service": (e.get("service") or "").strip().lower(),
                        "method": e.get("method", ""),
                        "path": e.get("path", ""),
                        "purpose": e.get("purpose", ""),
                        "req": _to_json_str(e.get("request_schema")),
                        "res": _to_json_str(e.get("response_schema")),
                    },
                )

            elif etype == "Journey":
                jid = e.get("journey_id", "").strip()
                if not jid:
                    continue
                await run_write(
                    "MERGE (j:Journey {journey_id: $jid}) "
                    "SET j.name = $name, j.description = $desc, "
                    "    j.endpoints = $eps",
                    {
                        "jid": jid,
                        "name": e.get("name", ""),
                        "desc": e.get("description", ""),
                        "eps": e.get("endpoints", []),
                    },
                )

            elif etype == "DataFlow":
                dfid = e.get("dataflow_id", "").strip()
                if not dfid:
                    continue
                await run_write(
                    "MERGE (df:DataFlow {dataflow_id: $dfid}) "
                    "SET df.field = $field, df.produced_by = $pb, "
                    "    df.consumed_by = $cb, df.consumed_as = $ca",
                    {
                        "dfid": dfid,
                        "field": e.get("field", ""),
                        "pb": e.get("produced_by", ""),
                        "cb": e.get("consumed_by", ""),
                        "ca": e.get("consumed_as") or "",
                    },
                )

            elif etype == "ELKRecipe":
                rid = e.get("recipe_id", "").strip()
                if not rid:
                    continue
                await run_write(
                    "MERGE (r:ELKRecipe {recipe_id: $rid}) "
                    "SET r.purpose = $purpose, r.index_pattern = $idx, "
                    "    r.required_filters = $rf, r.optional_filters = $of",
                    {
                        "rid": rid,
                        "purpose": e.get("purpose", ""),
                        "idx": e.get("index_pattern", ""),
                        "rf": _to_json_str(e.get("required_filters")),
                        "of": _to_json_str(e.get("optional_filters")),
                    },
                )

        except Exception as exc:
            logger.warning("upsert_entity_error", entity_type=etype, error=str(exc))


async def _upsert_relationships(relationships: list[dict]) -> None:
    """MERGE relationships into Neo4j based on their type."""
    for rel in relationships:
        rtype = rel.get("type", "")
        from_id = str(rel.get("from", "")).strip()
        to_id = str(rel.get("to", "")).strip()
        if not rtype or not from_id or not to_id:
            continue

        try:
            if rtype == "EXPOSES":
                await run_write(
                    "MERGE (s:Service {name: $from}) "
                    "MERGE (ep:Endpoint {endpoint_id: $to}) "
                    "MERGE (s)-[:EXPOSES]->(ep)",
                    {"from": from_id.lower(), "to": to_id},
                )

            elif rtype == "DEPENDS_ON":
                await run_write(
                    "MERGE (a:Service {name: $from}) "
                    "MERGE (b:Service {name: $to}) "
                    "MERGE (a)-[r:DEPENDS_ON]->(b) "
                    "SET r.role = $role",
                    {"from": from_id.lower(), "to": to_id.lower(), "role": rel.get("role", "")},
                )

            elif rtype == "PART_OF":
                await run_write(
                    "MERGE (s:Service {name: $from}) "
                    "MERGE (j:Journey {journey_id: $to}) "
                    "MERGE (s)-[:PART_OF]->(j)",
                    {"from": from_id.lower(), "to": to_id},
                )

            elif rtype == "USES_ENDPOINT":
                await run_write(
                    "MERGE (j:Journey {journey_id: $from}) "
                    "MERGE (ep:Endpoint {endpoint_id: $to}) "
                    "MERGE (j)-[r:USES_ENDPOINT]->(ep) "
                    "SET r.step_order = $step",
                    {"from": from_id, "to": to_id, "step": rel.get("step_order", 0)},
                )

            elif rtype == "HAS_DATA_FLOW":
                await run_write(
                    "MERGE (j:Journey {journey_id: $from}) "
                    "MERGE (df:DataFlow {dataflow_id: $to}) "
                    "MERGE (j)-[:HAS_DATA_FLOW]->(df)",
                    {"from": from_id, "to": to_id},
                )

            elif rtype == "PRODUCED_BY":
                await run_write(
                    "MERGE (df:DataFlow {dataflow_id: $from}) "
                    "MERGE (ep:Endpoint {endpoint_id: $to}) "
                    "MERGE (df)-[:PRODUCED_BY]->(ep)",
                    {"from": from_id, "to": to_id},
                )

            elif rtype == "CONSUMED_BY":
                await run_write(
                    "MERGE (df:DataFlow {dataflow_id: $from}) "
                    "MERGE (ep:Endpoint {endpoint_id: $to}) "
                    "MERGE (df)-[:CONSUMED_BY]->(ep)",
                    {"from": from_id, "to": to_id},
                )

            elif rtype == "TARGETS":
                await run_write(
                    "MERGE (r:ELKRecipe {recipe_id: $from}) "
                    "MERGE (s:Service {name: $to}) "
                    "MERGE (r)-[:TARGETS]->(s)",
                    {"from": from_id, "to": to_id.lower()},
                )

        except Exception as exc:
            logger.warning("upsert_rel_error", rel_type=rtype, error=str(exc))


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# Main pipeline
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

async def process_document(title: str, content: str) -> dict:
    """
    Process an MD document and ingest into Neo4j.

    Pipeline:
        1. Check for duplicate (by content checksum)
        2. LLM Pass 1: chunk the document semantically
        3. LLM Pass 2: extract entities + relationships per chunk
        4. Upsert everything into Neo4j
        5. Record the Document node

    Returns:
        {"status": "ok", "title": ..., "chunks": N, "entities_count": N, "relationships_count": N}
        or {"status": "skipped", "reason": "duplicate"}
    """
    # ── Deduplication ──
    checksum = hashlib.sha256(content.encode()).hexdigest()

    existing = await run_query(
        "MATCH (d:Document {checksum: $checksum}) RETURN d.title AS title",
        {"checksum": checksum},
    )
    if existing:
        logger.info("document_already_processed", title=title)
        return {"status": "skipped", "reason": "duplicate", "title": title}

    # ── Pass 1: LLM-based semantic chunking ──
    chunks = await _llm_chunk_document(title, content)
    logger.info("document_chunked", title=title, num_chunks=len(chunks))

    # ── Pass 2 + 3: Extract and upsert per chunk ──
    total_entities = 0
    total_relationships = 0

    for i, chunk in enumerate(chunks):
        chunk_content = chunk.get("content", "")
        if len(chunk_content.strip()) < 20:
            continue

        extracted = await _llm_extract(chunk)

        entities = extracted.get("entities", [])
        relationships = extracted.get("relationships", [])

        await _upsert_entities(entities)
        await _upsert_relationships(relationships)

        total_entities += len(entities)
        total_relationships += len(relationships)

        logger.info(
            "chunk_processed",
            chunk_index=i,
            chunk_type=chunk.get("chunk_type"),
            chunk_title=chunk.get("title", ""),
            entities=len(entities),
            relationships=len(relationships),
        )

    # ── Record the Document node ──
    await run_write(
        "MERGE (d:Document {checksum: $checksum}) "
        "SET d.title = $title, d.uploaded_at = $ts",
        {
            "checksum": checksum,
            "title": title,
            "ts": datetime.now(timezone.utc).isoformat(),
        },
    )

    logger.info(
        "document_processed",
        title=title,
        chunks=len(chunks),
        total_entities=total_entities,
        total_relationships=total_relationships,
    )

    return {
        "status": "ok",
        "title": title,
        "chunks": len(chunks),
        "entities_count": total_entities,
        "relationships_count": total_relationships,
    }

