"""Database Engine, Session Management, and PostGIS Connectivity.

Provides:
- Synchronous SQLAlchemy engine connecting to PostgreSQL + PostGIS.
- Session factory (`SessionLocal`) and FastAPI dependency (`get_db`) with reliable cleanup.
- Safe health connectivity checks without leaking connection secrets.
- Graceful degradation when the database is unconfigured or unreachable.

PostGIS Setup in PostgreSQL:
    Before running migrations or table creation, connect to your PostgreSQL database
    as superuser or database owner and execute:
        CREATE EXTENSION IF NOT EXISTS postgis;
"""

import logging
from typing import Generator, Tuple
from fastapi import HTTPException, status
from sqlalchemy import create_engine, event, text
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import get_settings

logger = logging.getLogger(__name__)


class Base(DeclarativeBase):
    """Base declarative class for all SQLAlchemy ORM models."""
    pass


_engine = None
_sessionmaker = None


def get_engine():
    """Returns the SQLAlchemy engine, initializing lazily from settings."""
    global _engine
    if _engine is not None:
        return _engine

    settings = get_settings()
    if not settings.DATABASE_URL:
        return None

    # Handle standard postgresql:// prefixes to ensure psycopg compatibility
    db_url = settings.DATABASE_URL
    if db_url.startswith("postgresql://") and not db_url.startswith("postgresql+"):
        db_url = db_url.replace("postgresql://", "postgresql+psycopg://", 1)

    connect_args = {}
    if "sqlite" in db_url:
        connect_args["check_same_thread"] = False

    _engine = create_engine(
        db_url,
        pool_pre_ping=settings.DB_POOL_PRE_PING if "sqlite" not in db_url else False,
        pool_recycle=settings.DB_POOL_RECYCLE if "sqlite" not in db_url else -1,
        echo=settings.DB_ECHO,
        connect_args=connect_args,
    )
    if "sqlite" in db_url:
        @event.listens_for(_engine, "connect")
        def _set_sqlite_pragma(dbapi_connection, connection_record):
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()
    return _engine


def get_sessionmaker():
    """Returns the sessionmaker factory bound to the active engine."""
    global _sessionmaker
    if _sessionmaker is not None:
        return _sessionmaker

    engine = get_engine()
    if engine is None:
        return None

    _sessionmaker = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    return _sessionmaker


def get_db() -> Generator[Session, None, None]:
    """FastAPI dependency yielding a managed database session with guaranteed cleanup.

    Raises:
        HTTPException(503): If the database is not configured or fails to connect.
    """
    SessionLocal = get_sessionmaker()
    if SessionLocal is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database is not configured. Set DATABASE_URL in environment or .env",
        )

    db: Session = SessionLocal()
    try:
        yield db
    except OperationalError as exc:
        logger.error("Database operational error during request: %s", str(exc))
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database service is currently unavailable.",
        )
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def check_database_connection() -> Tuple[bool, str, str]:
    """Safely verifies database connectivity without leaking credentials.

    Returns:
        Tuple of (is_connected: bool, message: str, database_type: str)
    """
    engine = get_engine()
    if engine is None:
        return False, "Database URL is not configured", "unconfigured"

    db_type = engine.dialect.name
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return True, "Database connection healthy", db_type
    except OperationalError:
        return False, "Database server unreachable or connection refused", db_type
    except SQLAlchemyError as exc:
        logger.warning("Database ping failed: %s", type(exc).__name__)
        return False, "Database communication error", db_type
    except Exception as exc:
        logger.warning("Unexpected error checking database: %s", type(exc).__name__)
        return False, "Database check encountered an error", db_type
