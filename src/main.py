from __future__ import annotations

from contextlib import asynccontextmanager

import structlog
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from config import get_settings
from graph.builder import compile_graph_in_memory
from services.investigation import set_compiled_graph
from services.neo4j import init_neo4j_schema, close_neo4j_driver
from tools.elk import close_elk_client
from api.routes import router

structlog.configure(
    processors=[
        structlog.dev.ConsoleRenderer(),
    ],
    wrapper_class=structlog.make_filtering_bound_logger(20),
)

logger = structlog.get_logger()


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()

    logger.info("compiling rca graph")

    compiled = compile_graph_in_memory()
    set_compiled_graph(compiled)

    try:
        await init_neo4j_schema()
        logger.info("neo4j schema initialized")
    except Exception as e:
        logger.warning("neo4j_init_skipped", error=str(e))

    logger.info("rca-agent ready")

    yield

    await close_elk_client()
    await close_neo4j_driver()
    logger.info("rca-agent shutdown")


app = FastAPI(
    title="RCA-AGENT",
    version="0.1.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(router, prefix="/api")