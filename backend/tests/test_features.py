"""Automated Tests for Phase 2 Infrastructure and Spatial API.

Tests:
- Valid submission creation (POST /api/features)
- Enforcing pending_review status on creation (rejecting client status override)
- Validation errors for invalid latitude, longitude, category, accuracy, and positioning method
- Public feature listing (GET /api/features) excluding pending and rejected submissions
- Public feature retrieval (GET /api/features/{id}) hiding unapproved records
- GeoJSON export (GET /api/export/geojson) coordinate order [longitude, latitude]
- Database health check reporting (GET /api/health/database)
- Graceful handling when database service is unavailable (503)
- Database session cleanup
"""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.database import get_db
from app.main import app
from app.models import FeatureCategory, InfrastructureFeature, PositioningMethod, SubmissionStatus


# ====================================================================
# 1. Submission Creation Tests
# ====================================================================

def test_create_feature_success(client: TestClient, db_session: Session):
    """Verify that a valid submission is created and enters pending_review status."""
    payload = {
        "category": "school",
        "name": "Central Community High School",
        "description": "Main gate entrance",
        "latitude": 28.6139,
        "longitude": 77.2090,
        "positioning_method": "browser_gps",
        "device_accuracy": 6.5,
        "collected_at": "2026-10-28T12:00:00Z",
    }
    response = client.post("/api/features", json=payload)
    assert response.status_code == 201

    data = response.json()
    assert data["id"] > 0
    assert data["category"] == "school"
    assert data["name"] == "Central Community High School"
    assert data["description"] == "Main gate entrance"
    assert data["latitude"] == 28.6139
    assert data["longitude"] == 77.2090
    assert data["positioning_method"] == "browser_gps"
    assert data["device_accuracy"] == 6.5
    assert data["status"] == "pending_review"
    assert data["cors_verified"] is False
    assert "pending review" in data["message"].lower()

    # Verify persisted record in database
    db_record = db_session.get(InfrastructureFeature, data["id"])
    assert db_record is not None
    assert db_record.status == SubmissionStatus.PENDING_REVIEW


def test_create_feature_rejects_client_status_override(client: TestClient):
    """Verify that clients cannot supply an arbitrary status (extra fields forbidden)."""
    payload = {
        "category": "hospital",
        "name": "District Hospital",
        "latitude": 28.5,
        "longitude": 77.2,
        "positioning_method": "cors_gnss",
        "status": "approved",  # Attacking or bypassing moderation
    }
    response = client.post("/api/features", json=payload)
    assert response.status_code == 422
    errors = response.json()["detail"]
    assert any("extra" in e["msg"].lower() or "status" in str(e["loc"]) for e in errors)


# ====================================================================
# 2. Validation Constraints Tests
# ====================================================================

@pytest.mark.parametrize("invalid_lat", [90.001, -90.001, 150.0, -100.0])
def test_create_feature_invalid_latitude(client: TestClient, invalid_lat: float):
    """Verify rejection of latitudes outside [-90.0, 90.0]."""
    payload = {
        "category": "park",
        "name": "City Park",
        "latitude": invalid_lat,
        "longitude": 77.2090,
        "positioning_method": "manual_placement",
    }
    response = client.post("/api/features", json=payload)
    assert response.status_code == 422


@pytest.mark.parametrize("invalid_lon", [180.001, -180.001, 200.0, -200.0])
def test_create_feature_invalid_longitude(client: TestClient, invalid_lon: float):
    """Verify rejection of longitudes outside [-180.0, 180.0]."""
    payload = {
        "category": "park",
        "name": "City Park",
        "latitude": 28.6139,
        "longitude": invalid_lon,
        "positioning_method": "manual_placement",
    }
    response = client.post("/api/features", json=payload)
    assert response.status_code == 422


def test_create_feature_invalid_category(client: TestClient):
    """Verify rejection of unknown infrastructure categories."""
    payload = {
        "category": "spaceport",  # Invalid category
        "name": "Space Station",
        "latitude": 28.0,
        "longitude": 77.0,
        "positioning_method": "manual_placement",
    }
    response = client.post("/api/features", json=payload)
    assert response.status_code == 422


def test_create_feature_invalid_positioning_method(client: TestClient):
    """Verify rejection of unsupported positioning methods."""
    payload = {
        "category": "utility",
        "name": "Electric Substation",
        "latitude": 28.0,
        "longitude": 77.0,
        "positioning_method": "telepathy",  # Invalid method
    }
    response = client.post("/api/features", json=payload)
    assert response.status_code == 422


def test_create_feature_negative_accuracy_rejected(client: TestClient):
    """Verify rejection of negative device accuracy."""
    payload = {
        "category": "utility",
        "name": "Water Pump",
        "latitude": 28.0,
        "longitude": 77.0,
        "positioning_method": "browser_gps",
        "device_accuracy": -2.5,
    }
    response = client.post("/api/features", json=payload)
    assert response.status_code == 422


# ====================================================================
# 3. Public Listing & Retrieval Tests (Moderation Separation)
# ====================================================================

def test_public_listing_excludes_pending_and_rejected(client: TestClient, db_session: Session):
    """Verify that GET /api/features returns only approved records."""
    f1 = InfrastructureFeature(
        category=FeatureCategory.SCHOOL,
        name="Approved Primary School",
        latitude=28.6139,
        longitude=77.2090,
        positioning_method=PositioningMethod.BROWSER_GPS,
        status=SubmissionStatus.APPROVED,
    )
    f2 = InfrastructureFeature(
        category=FeatureCategory.HOSPITAL,
        name="Pending General Hospital",
        latitude=28.6140,
        longitude=77.2091,
        positioning_method=PositioningMethod.MANUAL_PLACEMENT,
        status=SubmissionStatus.PENDING_REVIEW,
    )
    f3 = InfrastructureFeature(
        category=FeatureCategory.PARK,
        name="Rejected Fake Park",
        latitude=28.6141,
        longitude=77.2092,
        positioning_method=PositioningMethod.BROWSER_GPS,
        status=SubmissionStatus.REJECTED,
    )
    db_session.add_all([f1, f2, f3])
    db_session.commit()

    response = client.get("/api/features")
    assert response.status_code == 200
    data = response.json()

    assert data["total"] == 1
    assert len(data["items"]) == 1
    assert data["items"][0]["name"] == "Approved Primary School"


def test_public_retrieval_by_id_approved_vs_unapproved(client: TestClient, db_session: Session):
    """Verify that GET /api/features/{id} returns 200 for approved, and 404 for pending/rejected."""
    f_approved = InfrastructureFeature(
        category=FeatureCategory.WATER_POINT,
        name="Public Water Standpost",
        latitude=28.6150,
        longitude=77.2100,
        positioning_method=PositioningMethod.CORS_GNSS,
        status=SubmissionStatus.APPROVED,
    )
    f_pending = InfrastructureFeature(
        category=FeatureCategory.WATER_POINT,
        name="Unverified Tap",
        latitude=28.6151,
        longitude=77.2101,
        positioning_method=PositioningMethod.BROWSER_GPS,
        status=SubmissionStatus.PENDING_REVIEW,
    )
    db_session.add_all([f_approved, f_pending])
    db_session.commit()

    # Approved feature is accessible
    res_approved = client.get(f"/api/features/{f_approved.id}")
    assert res_approved.status_code == 200
    assert res_approved.json()["name"] == "Public Water Standpost"

    # Pending feature returns 404 to public clients
    res_pending = client.get(f"/api/features/{f_pending.id}")
    assert res_pending.status_code == 404

    # Non-existent feature returns 404
    res_missing = client.get("/api/features/999999")
    assert res_missing.status_code == 404


# ====================================================================
# 4. GeoJSON Export Tests (RFC 7946 Compliance)
# ====================================================================

def test_geojson_export_coordinate_order_and_filtering(client: TestClient, db_session: Session):
    """Verify that GeoJSON export strictly outputs [longitude, latitude] coordinates for approved features."""
    lon = 77.209025
    lat = 28.613939

    approved = InfrastructureFeature(
        category=FeatureCategory.ROAD,
        name="Main Bazaar Road Junction",
        description="Key intersection point",
        latitude=lat,
        longitude=lon,
        positioning_method=PositioningMethod.CORS_GNSS,
        device_accuracy=0.15,
        status=SubmissionStatus.APPROVED,
    )
    pending = InfrastructureFeature(
        category=FeatureCategory.ROAD,
        name="Pending Road Construction",
        latitude=28.0,
        longitude=77.0,
        positioning_method=PositioningMethod.BROWSER_GPS,
        status=SubmissionStatus.PENDING_REVIEW,
    )
    db_session.add_all([approved, pending])
    db_session.commit()

    response = client.get("/api/export/geojson")
    assert response.status_code == 200
    data = response.json()

    assert data["type"] == "FeatureCollection"
    assert "crs" in data
    assert len(data["features"]) == 1

    feature = data["features"][0]
    assert feature["type"] == "Feature"
    assert feature["id"] == approved.id
    assert feature["geometry"]["type"] == "Point"

    # RFC 7946: Coordinates MUST be [longitude, latitude]
    coords = feature["geometry"]["coordinates"]
    assert coords[0] == pytest.approx(lon, abs=1e-5)
    assert coords[1] == pytest.approx(lat, abs=1e-5)

    # Properties
    props = feature["properties"]
    assert props["name"] == "Main Bazaar Road Junction"
    assert props["category"] == "road"
    assert props["positioning_method"] == "cors_gnss"
    assert props["device_accuracy"] == 0.15


# ====================================================================
# 5. Database Health and Unavailable Degradation Tests
# ====================================================================

def test_database_health_endpoint(client: TestClient):
    """Verify GET /api/health/database reports connectivity safely."""
    response = client.get("/api/health/database")
    assert response.status_code == 200
    data = response.json()
    assert "status" in data
    assert "connected" in data
    assert "database_type" in data
    assert "message" in data
    assert "password" not in response.text.lower()


def test_database_unavailable_graceful_degradation():
    """Verify that when the database is unavailable, endpoints return HTTP 503."""
    from fastapi import HTTPException, status

    def broken_db_dependency():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database service is currently unavailable.",
        )

    app.dependency_overrides[get_db] = broken_db_dependency
    with TestClient(app) as broken_client:
        # GET /health must still succeed (does not depend on DB)
        h_res = broken_client.get("/health")
        assert h_res.status_code == 200

        # Feature operations fail gracefully with 503
        f_res = broken_client.get("/api/features")
        assert f_res.status_code == 503
        assert "unavailable" in f_res.json()["detail"].lower()

        p_res = broken_client.post(
            "/api/features",
            json={
                "category": "school",
                "name": "Test School",
                "latitude": 28.0,
                "longitude": 77.0,
                "positioning_method": "browser_gps",
            },
        )
        assert p_res.status_code == 503

    app.dependency_overrides.clear()


def test_database_session_cleanup(monkeypatch):
    """Verify that get_db generator properly yields and closes the session upon generator completion."""
    from unittest.mock import MagicMock
    import app.database as db_mod

    mock_session = MagicMock()
    mock_sessionmaker = MagicMock(return_value=mock_session)

    monkeypatch.setattr(db_mod, "get_sessionmaker", lambda: mock_sessionmaker)

    db_gen = db_mod.get_db()
    session = next(db_gen)
    assert session is mock_session
    mock_session.close.assert_not_called()

    # Consuming to completion triggers the finally block
    try:
        next(db_gen)
    except StopIteration:
        pass

    mock_session.close.assert_called_once()

