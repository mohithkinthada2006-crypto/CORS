"""Database Table Initialization Script.

Connects to the database specified by DATABASE_URL in environment or .env,
enables the PostGIS extension if connected to PostgreSQL, and creates
all tables defined in the SQLAlchemy models.

Usage:
    cd backend
    python -m app.init_db
"""

import sys
from sqlalchemy import text
from app.config import get_settings
from app.database import Base, check_database_connection, get_engine
import app.models  # Register all models with Base.metadata


def init_db() -> None:
    """Initializes PostGIS extension (if PostgreSQL) and creates database tables."""
    settings = get_settings()
    if not settings.DATABASE_URL:
        print("[ERROR] DATABASE_URL is not configured. Please set DATABASE_URL in your .env file.")
        sys.exit(1)

    engine = get_engine()
    if engine is None:
        print("[ERROR] Could not build database engine from DATABASE_URL.")
        sys.exit(1)

    print(f"Connecting to database dialect: {engine.dialect.name}...")

    # If PostgreSQL, verify or attempt to enable PostGIS extension
    if engine.dialect.name == "postgresql":
        try:
            with engine.connect() as conn:
                conn.execute(text("CREATE EXTENSION IF NOT EXISTS postgis;"))
                conn.commit()
            print("[INFO] PostGIS extension verified or enabled successfully.")
        except Exception as exc:
            print(
                f"[WARNING] Could not enable PostGIS extension automatically: {exc}\n"
                "Ensure your PostgreSQL user has CREATE EXTENSION privileges, or execute:\n"
                "  CREATE EXTENSION IF NOT EXISTS postgis;\n"
                "manually as a PostgreSQL superuser."
            )

    try:
        Base.metadata.create_all(bind=engine)
        print("[SUCCESS] All database tables successfully initialized.")
    except Exception as exc:
        print(f"[ERROR] Failed to create tables: {exc}")
        sys.exit(1)


if __name__ == "__main__":
    init_db()
