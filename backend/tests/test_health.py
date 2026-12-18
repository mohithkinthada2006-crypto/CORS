"""Automated Tests for Health and Root Endpoints.

Uses FastAPI TestClient and pytest to verify:
1. GET /health returns HTTP 200 with expected JSON schema.
2. GET / returns HTTP 200 with service metadata and documentation links.
3. OpenAPI schema (/openapi.json) and Swagger UI (/docs) are accessible.
"""

from fastapi.testclient import TestClient
from app.main import app

client = TestClient(app)


def test_health_endpoint_status():
    """Verify that GET /health responds with HTTP 200 OK."""
    response = client.get("/health")
    assert response.status_code == 200


def test_health_endpoint_payload():
    """Verify that GET /health returns the expected keys and health status."""
    response = client.get("/health")
    data = response.json()

    assert data["status"] == "healthy"
    assert data["service"] == "CORS Community Mapping API"
    assert "version" in data
    assert "environment" in data
    assert "timestamp" in data


def test_root_endpoint():
    """Verify that GET / returns HTTP 200 and discovery links."""
    response = client.get("/")
    assert response.status_code == 200
    data = response.json()

    assert "message" in data
    assert data["service"] == "CORS Community Mapping API"
    assert data["docs_url"] == "/docs"
    assert data["openapi_url"] == "/openapi.json"
    assert data["health_url"] == "/health"


def test_openapi_schema_endpoint():
    """Verify that /openapi.json generates valid OpenAPI 3.x schema containing /health."""
    response = client.get("/openapi.json")
    assert response.status_code == 200
    data = response.json()

    assert "openapi" in data
    assert data["openapi"].startswith("3.")
    assert "paths" in data
    assert "/health" in data["paths"]
    assert "/" in data["paths"]


def test_docs_page_endpoint():
    """Verify that Swagger UI documentation (/docs) returns HTTP 200."""
    response = client.get("/docs")
    assert response.status_code == 200
