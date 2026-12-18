"""Test Fixtures and Database Isolation for Unit & Contract Tests.

IMPORTANT POSTGIS VS. SQLITE NOTICE:
-------------------------------------
These unit tests utilize an in-memory SQLite database via FastAPI dependency overrides
(`app.dependency_overrides[get_db]`) to validate HTTP endpoints, Pydantic validation rules,
lifecycle status defaults, coordinate order, and GeoJSON structures in a fast, hermetic environment.

What SQLite validates:
- Request validation (latitude, longitude ranges, enum constraints, positive accuracy)
- Response structures and HTTP status codes (201, 200, 404, 422, 503)
- Lifecycle filtering (ensuring 'pending_review' records are omitted from public reads and GeoJSON)
- GeoJSON coordinate ordering ([longitude, latitude])
- Session cleanup and dependency injection lifecycle

What SQLite DOES NOT validate:
- Native PostGIS C-extensions (GEOS, Proj, GDAL)
- Spatial indexing (GiST / SP-GiST indexes)
- Native spatial operators (e.g., ST_DWithin, ST_Intersects, ST_Distance, ST_Contains)
- Server-side coordinate reprojection (e.g., ST_Transform)
- True spatial geometry binary storage in PostgreSQL TOAST tables

Production and staging deployments MUST run integration tests against a live
PostgreSQL instance with PostGIS enabled (CREATE EXTENSION postgis;).
"""

from typing import Generator
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base, get_db
from app.main import app

# In-memory SQLite engine isolated per test session
test_engine = create_engine(
    "sqlite:///:memory:",
    connect_args={"check_same_thread": False},
    poolclass=StaticPool,
)


@event.listens_for(test_engine, "connect")
def _enable_sqlite_foreign_keys(dbapi_connection, connection_record):
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.close()


TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=test_engine)


@pytest.fixture(scope="function")
def db_session() -> Generator[Session, None, None]:
    """Provides a fresh, clean database session for each test function."""
    Base.metadata.create_all(bind=test_engine)
    session = TestingSessionLocal()
    try:
        yield session
    finally:
        session.close()
        Base.metadata.drop_all(bind=test_engine)


@pytest.fixture(scope="function")
def client(db_session: Session) -> Generator[TestClient, None, None]:
    """TestClient configured with dependency override pointing to isolated test DB."""
    def override_get_db():
        try:
            yield db_session
        finally:
            pass

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()
