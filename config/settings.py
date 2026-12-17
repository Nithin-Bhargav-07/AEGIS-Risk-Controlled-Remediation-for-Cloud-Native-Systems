from __future__ import annotations

from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import Field
from typing import Optional


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # LLM provider selection: gemini | groq | ollama | openai_compatible | mock
    llm_provider: str = Field(default="gemini", alias="LLM_PROVIDER")

    # Google Gemini
    gemini_api_key: Optional[str] = Field(default=None, alias="GEMINI_API_KEY")
    gemini_model: str = Field(default="gemini-2.5-flash", alias="GEMINI_MODEL")

    # Groq
    groq_api_key: Optional[str] = Field(default=None, alias="GROQ_API_KEY")
    groq_model: str = Field(default="llama-3.3-70b-versatile", alias="GROQ_MODEL")

    # Ollama (local) — uses the OpenAI-compatible HTTP protocol
    ollama_base_url: str = Field(default="http://localhost:11434", alias="OLLAMA_BASE_URL")
    ollama_model: str = Field(default="qwen3:4b", alias="OLLAMA_MODEL")

    # Any OpenAI-compatible-protocol server: vLLM, LM Studio, llama.cpp, OpenRouter, Together
    openai_compatible_base_url: str = Field(
        default="http://localhost:11434/v1",
        alias="OPENAI_COMPATIBLE_BASE_URL",
    )
    openai_compatible_api_key: str = Field(
        default="ollama",
        alias="OPENAI_COMPATIBLE_API_KEY",
    )
    openai_compatible_model: str = Field(
        default="qwen3:4b",
        alias="OPENAI_COMPATIBLE_MODEL",
    )

    # Embeddings: local | gemini | mock
    embedding_provider: str = Field(default="local", alias="EMBEDDING_PROVIDER")
    embedding_dimensions: int = Field(default=384, alias="EMBEDDING_DIMENSIONS")
    local_embedding_model: str = Field(
        default="BAAI/bge-small-en-v1.5",
        alias="LOCAL_EMBEDDING_MODEL",
    )
    gemini_embedding_model: str = Field(
        default="gemini-embedding-001",
        alias="GEMINI_EMBEDDING_MODEL",
    )

    # LangSmith
    langchain_tracing_v2: bool = Field(default=True, alias="LANGCHAIN_TRACING_V2")
    langchain_api_key: Optional[str] = Field(default=None, alias="LANGCHAIN_API_KEY")
    langchain_project: str = Field(default="aegis-prod", alias="LANGCHAIN_PROJECT")

    # PostgreSQL
    # Defaults match docker-compose.yml so the API and tests start without a .env.
    database_url: str = Field(
        default="postgresql://aegis:supersecretpassword@localhost:5432/aegis",
        alias="DATABASE_URL",
    )
    postgres_host: str = Field(default="localhost", alias="POSTGRES_HOST")
    postgres_port: int = Field(default=5432, alias="POSTGRES_PORT")
    postgres_db: str = Field(default="aegis", alias="POSTGRES_DB")
    postgres_user: str = Field(default="aegis", alias="POSTGRES_USER")
    postgres_password: str = Field(default="supersecretpassword", alias="POSTGRES_PASSWORD")

    # Email
    sendgrid_api_key: Optional[str] = Field(default=None, alias="SENDGRID_API_KEY")
    alert_email_from: str = Field(default="alerts@aegis.internal", alias="ALERT_EMAIL_FROM")
    alert_email_to: str = Field(default="oncall@aegis.internal", alias="ALERT_EMAIL_TO")

    # Notion
    notion_api_key: Optional[str] = Field(default=None, alias="NOTION_API_KEY")
    notion_incident_database_id: Optional[str] = Field(default=None, alias="NOTION_INCIDENT_DATABASE_ID")

    # Slack
    slack_bot_token: Optional[str] = Field(default=None, alias="SLACK_BOT_TOKEN")
    slack_alert_channel: str = Field(default="#k8s-incidents", alias="SLACK_ALERT_CHANNEL")

    # Application
    app_env: str = Field(default="development", alias="APP_ENV")
    app_host: str = Field(default="0.0.0.0", alias="APP_HOST")
    app_port: int = Field(default=8000, alias="APP_PORT")
    log_level: str = Field(default="INFO", alias="LOG_LEVEL")

    # RAG
    rag_chunk_size: int = Field(default=800, alias="RAG_CHUNK_SIZE")
    rag_chunk_overlap: int = Field(default=150, alias="RAG_CHUNK_OVERLAP")
    rag_top_k: int = Field(default=5, alias="RAG_TOP_K")
    # 0.55 is calibrated for local bge-small-en-v1.5 cosine scores. Hosted
    # embedding models can use a stricter 0.70. Tune per embedding model.
    rag_similarity_threshold: float = Field(default=0.55, alias="RAG_SIMILARITY_THRESHOLD")
    rag_max_retrieval_hops: int = Field(default=3, alias="RAG_MAX_RETRIEVAL_HOPS")

    # Memory
    short_term_ttl_seconds: int = Field(default=3600, alias="SHORT_TERM_TTL_SECONDS")
    long_term_max_incidents: int = Field(default=10000, alias="LONG_TERM_MAX_INCIDENTS")

    # Simulation
    log_stream_interval_seconds: float = Field(default=2.0, alias="LOG_STREAM_INTERVAL_SECONDS")
    incident_probability: float = Field(default=0.15, alias="INCIDENT_PROBABILITY")
    noise_ratio: float = Field(default=0.30, alias="NOISE_RATIO")

    @property
    def chat_model(self) -> str:
        """Name of the model selected by the active chat provider."""
        provider = (self.llm_provider or "").strip().lower()
        return {
            "gemini": self.gemini_model,
            "groq": self.groq_model,
            "ollama": self.ollama_model,
            "openai_compatible": self.openai_compatible_model,
            "mock": "mock",
        }.get(provider, self.openai_compatible_model)


settings = Settings()
