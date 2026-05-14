from __future__ import annotations

import structlog
from neo4j import AsyncGraphDatabase, AsyncDriver

from config import get_settings
logger = structlog.get_logger()

_driver: AsyncDriver | None = None


async def get_neo4j_driver() -> AsyncDriver:
    """Get or create the Neo4j async driver singleton."""
    global _driver
    if _driver is None:
        settings = get_settings()
        _driver = AsyncGraphDatabase.driver(
            settings.neo4j_uri,
            auth=(settings.neo4j_username, settings.neo4j_password),
        )
        logger.info("neo4j_driver_created", uri=settings.neo4j_uri)
    return _driver


async def close_neo4j_driver():
    """Close the Neo4j driver on shutdown."""
    global _driver
    if _driver:
        await _driver.close()
        _driver = None
        logger.info("neo4j_driver_closed")


async def init_neo4j_schema():
    driver = await get_neo4j_driver()

    statements = [
        # ── Uniqueness constraints ──
        "CREATE CONSTRAINT IF NOT EXISTS FOR (s:Service)   REQUIRE s.name IS UNIQUE",
        "CREATE CONSTRAINT IF NOT EXISTS FOR (e:Endpoint)  REQUIRE e.endpoint_id IS UNIQUE",
        "CREATE CONSTRAINT IF NOT EXISTS FOR (j:Journey)   REQUIRE j.journey_id IS UNIQUE",
        "CREATE CONSTRAINT IF NOT EXISTS FOR (df:DataFlow) REQUIRE df.dataflow_id IS UNIQUE",
        "CREATE CONSTRAINT IF NOT EXISTS FOR (r:ELKRecipe) REQUIRE r.recipe_id IS UNIQUE",
        "CREATE CONSTRAINT IF NOT EXISTS FOR (d:Document)  REQUIRE d.checksum IS UNIQUE",

        # ── Text indexes for search ──
        "CREATE TEXT INDEX IF NOT EXISTS FOR (s:Service)   ON (s.name)",
        "CREATE TEXT INDEX IF NOT EXISTS FOR (s:Service)   ON (s.role)",
        "CREATE TEXT INDEX IF NOT EXISTS FOR (j:Journey)   ON (j.name)",
        "CREATE TEXT INDEX IF NOT EXISTS FOR (j:Journey)   ON (j.description)",
        "CREATE TEXT INDEX IF NOT EXISTS FOR (e:Endpoint)  ON (e.path)",
    ]

    async with driver.session() as session:
        for stmt in statements:
            try:
                await session.run(stmt)
            except Exception as e:
                # TEXT indexes may not be supported on all Neo4j editions
                logger.debug("neo4j_schema_stmt_skipped", stmt=stmt, error=str(e))

    logger.info("neo4j_schema_initialized")


async def run_query(cypher: str, params: dict | None = None) -> list[dict]:
    """Run a read query and return list of record dicts."""
    driver = await get_neo4j_driver()
    async with driver.session() as session:
        result = await session.run(cypher, params or {})
        return await result.data()


async def run_write(cypher: str, params: dict | None = None) -> None:
    """Run a write query."""
    driver = await get_neo4j_driver()
    async with driver.session() as session:
        await session.run(cypher, params or {})


async def fetch_journey_context(journey_type: str) -> dict | None:
    """
    Fuzzy-match the orchestrator's journey_type (e.g. 'voucher_application')
    against Journey nodes in Neo4j and return the journey info and services involved.
    """
    if not journey_type or journey_type == "unknown":
        return None

    search_terms = journey_type.replace("_", " ").replace("-", " ").split()

    where_clauses = " AND ".join(
        f"toLower(j.name) CONTAINS toLower($term{i})"
        for i in range(len(search_terms))
    )
    params = {f"term{i}": term for i, term in enumerate(search_terms)}

    journey_query = f"""
        MATCH (j:Journey)
        WHERE {where_clauses}
        MATCH (j)-[:INCLUDE_SERVICE]->(s:Service)
        RETURN j.name AS journey_name,
               j.description AS journey_description,
               collect(DISTINCT s.name) AS services
        LIMIT 1
    """
    rows = await run_query(journey_query, params)
    if not rows:
        return None

    row = rows[0]
    result = {
        "journey_name": row.get("journey_name"),
        "journey_description": row.get("journey_description", ""),
        "services": [s for s in row.get("services", []) if s],
    }

    logger.info(
        "neo4j_journey_found",
        journey_name=result["journey_name"],
        services_count=len(result["services"]),
    )
    return result

