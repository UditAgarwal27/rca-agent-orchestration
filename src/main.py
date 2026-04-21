from __future__ import annotations

from contextlib import asynccontextmanager

import structlog
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from config import get_settings
# from db.database import init_db, close_db
from graph.builder import compile_graph_in_memory
from services.investigation import set_compiled_graph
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
    """Startup and shutdown logic."""
    settings = get_settings()

    # Init database
    # logger.info("initializing database")
    # await init_db()

    # Compile LangGraph with PostgreSQL checkpointer
    logger.info("compiling rca graph")

    # Convert async SQLAlchemy URL to raw psycopg format for checkpointer
    # db_uri = settings.database_url.replace("+asyncpg", "")
    # compiled = await compile_graph_with_checkpointer(db_uri)

    compiled = compile_graph_in_memory()
    set_compiled_graph(compiled)

    logger.info("rca-agent ready")

    yield

    # Shutdown
    # await close_db()
    logger.info("rca-agent shutdown")


app = FastAPI(
    title="RCA-AGENT",
    description="AI-powered Root Cause Analysis agent for microservice architectures",
    version="0.1.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # tighten in production
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(router, prefix="/api")