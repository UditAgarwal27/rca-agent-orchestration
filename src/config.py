from functools import lru_cache

from pydantic_settings import BaseSettings


class Settings(BaseSettings):

    llm_api_key: str = 'sk-ZAMV84Q-xotUQKmtaAJ4rw'
    llm_base_url: str = 'https://ai-gateway-uat.healthrx.co.in'
    llm_model_strong: str = "gpt-5-nano"
    llm_model_medium: str = "gpt-4o-mini"

    elk_base_url: str = 'http://20.235.120.238:9200'
    elk_username: str = "elk_monitoring_user"
    elk_password: str = "pDQXQiNdbb"
    elk_traces_index: str = "*apm*"
    elk_logs_index: str = "logs-*"

    airweave_base_url: str = "https://ai-wiki-builder-dev.healthrx.co.in/api"
    airweave_api_key: str = "u8LVjL1VgacdhrAc-htt9-Sf1bP0amvTXWg7dkh59pU"

    neo4j_uri: str = "bolt://localhost:7687"
    neo4j_username: str = "neo4j"
    neo4j_password: str = "neo4jpass"

    app_env: str = "development"
    log_level: str = "INFO"

    model_config = {"env_file": ".env", "env_file_encoding": "utf-8"}


@lru_cache
def get_settings() -> Settings:
    return Settings()