"""Application Configuration Module.

Uses Pydantic BaseSettings to load environment variables and .env configuration
with safe, sensible defaults for the CORS Community Mapping project.
"""

from functools import lru_cache
from typing import List, Optional
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Configuration settings for the CORS Community Mapping API."""

    PROJECT_NAME: str = "CORS Community Mapping API"
    PROJECT_DESCRIPTION: str = (
        "Backend API for CORS Community Mapping Tool - National AI Hackathon on CORS. "
        "Enables community infrastructure reporting, positioning provenance tracking, "
        "and moderation workflows with CORS/GNSS precision readiness."
    )
    VERSION: str = "0.2.0"
    API_PREFIX: str = "/api"
    ENVIRONMENT: str = "development"
    DEBUG: bool = True

    # Frontend CORS origins allowed to communicate with this backend API
    CORS_ORIGINS: List[str] = [
        "http://localhost:3000",
        "http://localhost:5173",
        "http://127.0.0.1:3000",
        "http://127.0.0.1:5173",
    ]

    # Database configuration for PostgreSQL with PostGIS (Phase 2)
    # Example: postgresql+psycopg://cors_user:cors_password@localhost:5432/cors_mapping_db
    DATABASE_URL: Optional[str] = None

    # Connection pool tuning
    DB_POOL_PRE_PING: bool = True
    DB_POOL_RECYCLE: int = 3600
    DB_ECHO: bool = False

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",
    )


@lru_cache
def get_settings() -> Settings:
    """Returns a cached singleton instance of application settings."""
    return Settings()
