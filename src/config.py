"""
Application Configuration — all settings in one place.

How it works:
    Uses pydantic-settings which automatically reads values from:
      1. Environment variables (highest priority)
      2. A .env file in the project root (fallback)

    For example, if you set LLM_API_KEY=abc123 in your .env file,
    settings.llm_api_key will be "abc123".

    Pydantic handles the naming convention:
      .env file:     LLM_API_KEY=abc123      (UPPER_SNAKE_CASE)
      Python code:   settings.llm_api_key     (lower_snake_case)

Which files use this:
    Almost everything imports get_settings(). Here's the map:

    settings.llm_*            → services/llm.py, services/agent_executor.py
    settings.database_url     → db/database.py, graph/builder.py (checkpointer)
    settings.elk_*            → tools/elk.py
    settings.airweave_*       → tools/airweave.py
    settings.swagger_repo_*   → tools/contract_validator.py
    settings.max_retry_cycles → graph/routers.py, agents/resolution.py

Required vs Optional:
    Fields WITHOUT a default value are REQUIRED — the app won't start
    without them. Fields WITH a default value are optional.

    Required: llm_api_key, llm_base_url, database_url, elk_base_url
    Optional: everything else (has sensible defaults)
"""

from functools import lru_cache

from pydantic_settings import BaseSettings


class Settings(BaseSettings):

    # ─────────────────────────────────────────────
    # LLM Configuration (LiteLLM)
    # ─────────────────────────────────────────────
    #
    # Used by: services/llm.py, services/agent_executor.py
    #
    # LiteLLM provides an OpenAI-compatible interface to any LLM.
    # You point it at your custom gateway using api_key + base_url.
    #
    # Two model tiers:
    #   strong → used by Orchestrator, Codebase Analyst, Resolution
    #            (user-facing reasoning, code analysis, quality judgment)
    #   medium → used by Triage, ELK Investigator
    #            (structured extraction, tool orchestration)
    #
    # You can point both tiers at the same model if you only have one,
    # or use a cheaper model for medium to save cost.


    llm_api_key: str = 'sk-ZAMV84Q-xotUQKmtaAJ4rw'                          # REQUIRED — your gateway API key
    llm_base_url: str = 'https://ai-gateway-uat.healthrx.co.in'                         # REQUIRED — e.g. https://your-gateway.com/v1
    llm_model_strong: str = "gpt-5-nano"          # model for complex reasoning
    llm_model_medium: str = "gpt-4o-mini"     # model for simpler tasks

    # ─────────────────────────────────────────────
    # PostgreSQL Database
    # ─────────────────────────────────────────────
    #
    # Used by: db/database.py (tables), graph/builder.py (checkpointer)
    #
    # Single database for everything:
    #   - past_rcas table (vector embeddings of past RCA reports)
    #   - known_issues table (vector embeddings of known bugs)
    #   - conversations table (chat session history)
    #   - LangGraph checkpoint tables (graph state persistence)
    #
    # Must be PostgreSQL with pgvector extension installed:
    #   CREATE EXTENSION IF NOT EXISTS vector;
    #
    # The URL uses the asyncpg driver for async SQLAlchemy:
    #   postgresql+asyncpg://user:password@host:port/dbname
    #
    # For the LangGraph checkpointer, we strip "+asyncpg" and use
    # raw psycopg (handled in main.py at startup).

    # database_url: str                         # REQUIRED — async PostgreSQL URL

    # ─────────────────────────────────────────────
    # ELK / Elasticsearch
    # ─────────────────────────────────────────────
    #
    # Used by: tools/elk.py
    #
    # The ELK Investigator agent searches your Elasticsearch cluster
    # for APM traces and application logs.
    #
    # elk_base_url: the Elasticsearch HTTP endpoint
    #   e.g. https://elk.yourcompany.com:9200
    #
    # elk_api_key: Elasticsearch API key for authentication
    #   If empty, requests are sent without auth (e.g. local dev).
    #   Format: the raw API key string (NOT base64 encoded).
    #   tools/elk.py sends it as: Authorization: ApiKey <key>
    #
    # elk_traces_index: the index pattern for APM trace/span data
    #   Default "traces-apm-*" matches Elastic APM conventions.
    #   Adjust to match YOUR cluster's index naming.
    #
    # elk_logs_index: the index pattern for application logs
    #   Default "logs-*" is a common pattern.
    #   Adjust to match your setup (e.g. "filebeat-*", "app-logs-*").

    elk_base_url: str = 'http://20.235.120.238:9200'                         # REQUIRED — Elasticsearch URL
    elk_username: str = "elk_monitoring_user"
    elk_password: str = "pDQXQiNdbb"
    elk_traces_index: str = "*apm*"    # APM trace index pattern
    elk_logs_index: str = "logs-*"            # application log index pattern

    # ─────────────────────────────────────────────
    # Airweave (Semantic Codebase Search)
    # ─────────────────────────────────────────────
    #
    # Used by: tools/airweave.py
    #
    # Airweave indexes your code repositories and allows semantic
    # (natural language) search. Two agents use it:
    #
    #   Triage Agent → searches flow.md files to find service chains
    #   Codebase Analyst → searches source code to find relevant files
    #
    # airweave_base_url: the Airweave API endpoint
    #   tools/airweave.py calls: POST {base_url}/api/v1/search
    #
    # airweave_api_key: Bearer token for Airweave authentication

    airweave_base_url: str = "https://ai-wiki-builder-dev.healthrx.co.in/api"                   # REQUIRED — Airweave API URL
    airweave_api_key: str = "u8LVjL1VgacdhrAc-htt9-Sf1bP0amvTXWg7dkh59pU"                # optional — empty = no auth

    # ─────────────────────────────────────────────
    # Swagger / OpenAPI Repository (Azure Repos)
    # ─────────────────────────────────────────────
    #
    # Used by: tools/contract_validator.py
    #
    # The Codebase Analyst fetches OpenAPI specs from Azure Repos
    # to validate API contracts between services.
    #
    # swagger_repo_base_url: Azure Repos REST API base URL
    #   Format: https://dev.azure.com/{org}/{project}/_apis/git/repositories
    #   The tool appends: /{service_name}/items?path=/swagger.json&api-version=7.1
    #
    # swagger_repo_pat: Azure DevOps Personal Access Token
    #   Used for Basic auth (the PAT is the password, username is empty).
    #   tools/contract_validator.py encodes it as: Basic base64(":PAT")
    #
    # Both are optional — if not configured, fetch_openapi_spec returns
    # an error dict and the Codebase Analyst works without contract validation.

    # swagger_repo_base_url: str = ""           # optional — Azure Repos base URL
    # swagger_repo_pat: str = ""                # optional — Azure PAT

    # ─────────────────────────────────────────────
    # Application Settings
    # ─────────────────────────────────────────────
    #
    # app_env: "development", "staging", or "production"
    #   Currently used for logging context only.
    #
    # log_level: minimum log level for structlog
    #   Options: "DEBUG", "INFO", "WARNING", "ERROR"
    #
    # max_retry_cycles: how many times the Resolution agent can
    #   request retries before the graph forces finalization.
    #   Used by: graph/routers.py (quality_gate_router),
    #            agents/resolution.py
    #
    #   Default 3 means:
    #     First run: Triage → ELK → Code → Resolution (count 0→1)
    #     Retry 1:   ELK → Code → Resolution (count 1→2)
    #     Retry 2:   ELK → Code → Resolution (count 2→3)
    #     Count 3 == max → finalize regardless of score

    app_env: str = "development"
    log_level: str = "INFO"
    max_retry_cycles: int = 3

    # ─────────────────────────────────────────────
    # Pydantic Settings Config
    # ─────────────────────────────────────────────
    #
    # Tells pydantic-settings to read from a .env file.
    # The .env file should be in the project root (next to main.py).
    # Environment variables always override .env values.

    model_config = {"env_file": ".env", "env_file_encoding": "utf-8"}


@lru_cache
def get_settings() -> Settings:
    """
    Get the application settings (cached singleton).

    Why lru_cache?
      Settings are read from .env and environment variables.
      We only need to read them once — after that, the same
      Settings object is reused across all imports.

      Every file that needs config does:
        from app.config import get_settings
        settings = get_settings()  ← returns the cached instance

    Why a function instead of a module-level variable?
      Because environment variables might not be set at import time
      (e.g. in tests, we set them in conftest.py BEFORE importing).
      The function defers construction until first call.
    """
    return Settings()