"""Unit & Contract Tests for Positioning Provenance and NMEA 0183 Parser (Phase 3.1).

All NMEA test strings in this module are clearly labelled synthetic fixtures
generated specifically for deterministic automated unit testing. They are NEVER
presented as live field measurements or real surveyor observations.
"""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.models import (
    FeatureCategory,
    InfrastructureFeature,
    PositioningMethod,
    SubmissionStatus,
    VerificationStatus,
)
from app.positioning import (
    NMEAChecksumError,
    NMEAFormatError,
    compute_nmea_checksum,
    convert_dm_to_dd,
    parse_gga,
    parse_nmea_payload,
    parse_nmea_sentence,
    parse_rmc,
    validate_nmea_checksum,
)

# ====================================================================
# Synthetic Test Fixtures (Strictly labeled as synthetic)
# ====================================================================

# Synthetic GGA sentence with Autonomous GNSS fix (New Delhi nominal coordinates)
SYNTHETIC_GGA_AUTONOMOUS_VALID = "$GNGGA,123519.00,2836.8340,N,07712.5400,E,1,08,0.9,215.0,M,,,,*29"

# Synthetic GGA sentence claiming RTK Fixed (Fix 4, 18 satellites)
SYNTHETIC_GGA_RTK_FIXED_VALID = "$GNGGA,123519.00,2836.8340,N,07712.5400,E,4,18,0.6,215.0,M,,,,*22"

# Synthetic GGA sentence with DGPS / SBAS fix (Fix 2, 10 satellites)
SYNTHETIC_GGA_DGPS_VALID = "$GNGGA,123519.00,2836.8340,N,07712.5400,E,2,10,0.8,215.0,M,,,,*22"

# Synthetic GGA sentence in Southern and Western hemispheres (Sydney reference)
SYNTHETIC_GGA_SOUTH_WEST_VALID = "$GPGGA,092204.00,3351.5400,S,15112.5400,W,1,06,1.5,12.0,M,,,,*0E"

# Synthetic GGA sentence with empty coordinates (Receiver searching, Fix 0)
SYNTHETIC_GGA_NO_FIX_EMPTY_COORDS = "$GNGGA,123519.00,,,,0,00,99.9,,,,,,*60"

# Synthetic RMC sentence for date/time verification
SYNTHETIC_RMC_VALID = "$GNRMC,123519.00,A,2836.8340,N,07712.5400,E,0.0,0.0,291026,,,A*41"

# Synthetic corrupted checksum (expected *29, given *FF)
SYNTHETIC_GGA_INVALID_CHECKSUM = "$GNGGA,123519.00,2836.8340,N,07712.5400,E,1,08,0.9,215.0,M,,,,*FF"

# Synthetic malformed: minutes >= 60.0 (65.0 minutes)
SYNTHETIC_GGA_INVALID_MINUTES = "$GNGGA,123519.00,2865.0000,N,07712.5400,E,1,08,0.9,215.0,M,,,,*20"

# Synthetic malformed: invalid hemisphere ('X' for latitude)
SYNTHETIC_GGA_INVALID_LAT_HEMISPHERE = "$GNGGA,123519.00,2836.8340,X,07712.5400,E,1,08,0.9,215.0,M,,,,*3F"

# Synthetic malformed: invalid hemisphere ('Z' for longitude)
SYNTHETIC_GGA_INVALID_LON_HEMISPHERE = "$GNGGA,123519.00,2836.8340,N,07712.5400,Z,1,08,0.9,215.0,M,,,,*36"

# Synthetic malformed: latitude degrees > 90 (95° N)
SYNTHETIC_GGA_OUT_OF_BOUNDS_LAT = "$GNGGA,123519.00,9500.0000,N,07712.5400,E,1,08,0.9,215.0,M,,,,*25"

# Synthetic unsupported sentence type (GSV satellites in view)
SYNTHETIC_UNSUPPORTED_GSV = "$GPGSV,2,1,08,01,40,083,46,02,17,308,41,12,07,344,39,14,66,039,49*7B"

# Synthetic GGA sentence with Munich coordinates (for testing conflicting coordinate checks)
SYNTHETIC_GGA_MUNICH_VALID = "$GNGGA,123519.00,4807.0382,N,01131.0000,E,1,08,0.9,545.4,M,46.9,M,,*75"


# ====================================================================
# 1. Direct Pure-Python Parser Unit Tests
# ====================================================================

def test_nmea_checksum_computation_and_validation():
    """Verify that XOR checksum is computed accurately according to NMEA 0183 standard."""
    body = "GNGGA,123519.00,2836.8340,N,07712.5400,E,1,08,0.9,215.0,M,,,,"
    checksum = compute_nmea_checksum(body)
    assert checksum == "29"

    is_valid, b, exp, act = validate_nmea_checksum(SYNTHETIC_GGA_AUTONOMOUS_VALID)
    assert is_valid is True
    assert exp == "29"
    assert act == "29"

    # Mismatched checksum
    is_valid, b, exp, act = validate_nmea_checksum(SYNTHETIC_GGA_INVALID_CHECKSUM)
    assert is_valid is False
    assert exp == "29"
    assert act == "FF"


def test_nmea_checksum_rejection_malformed_syntax():
    """Verify rejection of sentences missing '$', '*', or with non-hex checksums."""
    with pytest.raises(NMEAFormatError, match="must begin with"):
        validate_nmea_checksum("GNGGA,123519.00*29")

    with pytest.raises(NMEAFormatError, match="lacks checksum delimiter"):
        validate_nmea_checksum("$GNGGA,123519.00")

    with pytest.raises(NMEAFormatError, match="Invalid checksum length"):
        validate_nmea_checksum("$GNGGA,123519.00*2")

    with pytest.raises(NMEAFormatError, match="Non-hexadecimal"):
        validate_nmea_checksum("$GNGGA,123519.00*ZZ")


def test_nmea_degree_minute_to_decimal_degrees():
    """Verify accurate conversion from ddmm.mmmm / dddmm.mmmm to decimal degrees."""
    # 28° 36.8340' N = 28 + (36.834 / 60) = 28.6139°
    lat = convert_dm_to_dd("2836.8340", "N", is_longitude=False)
    assert lat == pytest.approx(28.6139, abs=1e-5)

    # 77° 12.5400' E = 77 + (12.54 / 60) = 77.2090°
    lon = convert_dm_to_dd("07712.5400", "E", is_longitude=True)
    assert lon == pytest.approx(77.2090, abs=1e-5)

    # Southern hemisphere should be negative
    lat_s = convert_dm_to_dd("3351.5400", "S", is_longitude=False)
    assert lat_s == pytest.approx(-33.8590, abs=1e-5)

    # Western hemisphere should be negative
    lon_w = convert_dm_to_dd("15112.5400", "W", is_longitude=True)
    assert lon_w == pytest.approx(-151.2090, abs=1e-5)


def test_nmea_degree_minute_rejections():
    """Verify rejection of invalid minutes, out of range degrees, or invalid hemisphere."""
    # Minutes >= 60
    with pytest.raises(NMEAFormatError, match="Invalid minutes"):
        convert_dm_to_dd("2860.0000", "N", is_longitude=False)

    # Invalid latitude hemisphere
    with pytest.raises(NMEAFormatError, match="Invalid latitude hemisphere"):
        convert_dm_to_dd("2836.8340", "E", is_longitude=False)

    # Invalid longitude hemisphere
    with pytest.raises(NMEAFormatError, match="Invalid longitude hemisphere"):
        convert_dm_to_dd("07712.5400", "N", is_longitude=True)

    # Out of range latitude (> 90)
    with pytest.raises(NMEAFormatError, match="out of range"):
        convert_dm_to_dd("9100.0000", "N", is_longitude=False)


def test_parse_gga_valid_autonomous():
    """Verify parsing of valid autonomous GGA sentence."""
    res = parse_gga(SYNTHETIC_GGA_AUTONOMOUS_VALID)
    assert res.is_valid is True
    assert res.sentence_type == "GGA"
    assert res.talker_id == "GN"
    assert res.latitude == pytest.approx(28.6139, abs=1e-5)
    assert res.longitude == pytest.approx(77.2090, abs=1e-5)
    assert res.altitude_m == 215.0
    assert res.gnss_fix_quality == 1
    assert "Autonomous" in res.fix_quality_description
    assert res.satellite_count == 8
    assert res.hdop == 0.9
    assert res.utc_time == "12:35:19.00"
    assert res.cors_verified is False  # Must never be CORS-verified


def test_parse_gga_valid_rtk_fixed_never_cors_verified():
    """Verify that an RTK Fixed GGA sentence extracts Fix 4 but unconditionally leaves cors_verified as False."""
    res = parse_gga(SYNTHETIC_GGA_RTK_FIXED_VALID)
    assert res.is_valid is True
    assert res.gnss_fix_quality == 4
    assert "RTK Fixed" in res.fix_quality_description
    assert res.satellite_count == 18
    assert res.hdop == 0.6
    # CARDINAL HONESTY RULE:
    assert res.cors_verified is False


def test_parse_gga_empty_coordinates_no_fix():
    """Verify that valid GGA sentence with empty coordinates returns None for coordinates without raising error."""
    res = parse_gga(SYNTHETIC_GGA_NO_FIX_EMPTY_COORDS)
    assert res.is_valid is True
    assert res.latitude is None
    assert res.longitude is None
    assert res.gnss_fix_quality == 0
    assert "Invalid / No fix" in res.fix_quality_description


def test_parse_gga_malformed_fields():
    """Verify that malformed or out-of-range coordinates in GGA return an invalid result."""
    res_min = parse_gga(SYNTHETIC_GGA_INVALID_MINUTES)
    assert res_min.is_valid is False
    assert "Invalid minutes" in res_min.error_message

    res_hemi = parse_gga(SYNTHETIC_GGA_INVALID_LAT_HEMISPHERE)
    assert res_hemi.is_valid is False
    assert "Invalid latitude hemisphere" in res_hemi.error_message

    res_out = parse_gga(SYNTHETIC_GGA_OUT_OF_BOUNDS_LAT)
    assert res_out.is_valid is False
    assert "out of range" in res_out.error_message


def test_parse_rmc_valid():
    """Verify parsing of valid RMC sentence."""
    res = parse_rmc(SYNTHETIC_RMC_VALID)
    assert res.is_valid is True
    assert res.sentence_type == "RMC"
    assert res.latitude == pytest.approx(28.6139, abs=1e-5)
    assert res.longitude == pytest.approx(77.2090, abs=1e-5)


def test_parse_unsupported_sentence_type():
    """Verify that a sentence with valid checksum but unsupported formatter (e.g. GSV) returns clear error."""
    res = parse_nmea_sentence(SYNTHETIC_UNSUPPORTED_GSV)
    assert res.is_valid is False
    assert "Unsupported NMEA sentence type 'GSV'" in res.error_message


def test_parse_multiline_payload():
    """Verify that parse_nmea_payload extracts the primary GGA sentence from a multi-line stream."""
    stream_payload = f"""
    {SYNTHETIC_UNSUPPORTED_GSV}
    {SYNTHETIC_GGA_AUTONOMOUS_VALID}
    {SYNTHETIC_RMC_VALID}
    """
    res = parse_nmea_payload(stream_payload)
    assert res.is_valid is True
    assert res.sentence_type == "GGA"
    assert res.latitude == pytest.approx(28.6139, abs=1e-5)
    assert res.satellite_count == 8


# ====================================================================
# 2. FastAPI Endpoint Tests: POST /api/positioning/parse-nmea
# ====================================================================

def test_api_parse_nmea_success(client: TestClient):
    """Verify POST /api/positioning/parse-nmea with valid GGA sentence."""
    payload = {"raw_nmea": SYNTHETIC_GGA_AUTONOMOUS_VALID}
    response = client.post("/api/positioning/parse-nmea", json=payload)
    assert response.status_code == 200

    data = response.json()
    assert data["is_valid"] is True
    assert data["sentence_type"] == "GGA"
    assert data["latitude"] == pytest.approx(28.6139, abs=1e-5)
    assert data["longitude"] == pytest.approx(77.2090, abs=1e-5)
    assert data["gnss_fix_quality"] == 1
    assert data["satellite_count"] == 8
    assert data["hdop"] == 0.9
    assert data["cors_verified"] is False


def test_api_parse_nmea_rtk_fixed_leaves_cors_unverified(client: TestClient):
    """Verify that an RTK Fixed sentence returned from API reports Fix 4 but cors_verified=False."""
    payload = {"raw_nmea": SYNTHETIC_GGA_RTK_FIXED_VALID}
    response = client.post("/api/positioning/parse-nmea", json=payload)
    assert response.status_code == 200

    data = response.json()
    assert data["gnss_fix_quality"] == 4
    assert data["fix_quality_description"] == "RTK Fixed"
    assert data["satellite_count"] == 18
    assert data["cors_verified"] is False


def test_api_parse_nmea_invalid_checksum_rejected(client: TestClient):
    """Verify that an invalid NMEA checksum returns HTTP 422."""
    payload = {"raw_nmea": SYNTHETIC_GGA_INVALID_CHECKSUM}
    response = client.post("/api/positioning/parse-nmea", json=payload)
    assert response.status_code == 422
    assert "checksum" in response.json()["detail"].lower()


def test_api_parse_nmea_unsupported_sentence_rejected(client: TestClient):
    """Verify that unsupported sentence types return HTTP 422."""
    payload = {"raw_nmea": SYNTHETIC_UNSUPPORTED_GSV}
    response = client.post("/api/positioning/parse-nmea", json=payload)
    assert response.status_code == 422
    assert "unsupported" in response.json()["detail"].lower()


def test_api_parse_nmea_empty_payload_rejected(client: TestClient):
    """Verify that empty or whitespace-only payload returns HTTP 422."""
    response = client.post("/api/positioning/parse-nmea", json={"raw_nmea": "   "})
    assert response.status_code == 422


def test_api_parse_nmea_oversized_payload_rejected(client: TestClient):
    """Verify that payloads exceeding 2048 characters return HTTP 422."""
    huge_payload = "$GNGGA," + ("A" * 2050) + "*00"
    response = client.post("/api/positioning/parse-nmea", json={"raw_nmea": huge_payload})
    assert response.status_code == 422


# ====================================================================
# 3. Provenance Integration in Feature Submission & Public Endpoints
# ====================================================================

def test_create_feature_with_external_gnss_and_nmea(client: TestClient, db_session: Session):
    """Verify submitting a feature with external_gnss and raw_nmea_payload populates telemetry."""
    payload = {
        "category": "road",
        "name": "Highway Milestone 42",
        "latitude": 28.6139,
        "longitude": 77.2090,
        "positioning_method": "external_gnss",
        "device_accuracy": 1.2,
        "raw_nmea_payload": SYNTHETIC_GGA_AUTONOMOUS_VALID,
        "receiver_model": "u-blox ZED-F9P",
    }
    response = client.post("/api/features", json=payload)
    assert response.status_code == 201

    data = response.json()
    assert data["positioning_method"] == "external_gnss"
    assert data["gnss_fix_quality"] == 1
    assert data["satellite_count"] == 8
    assert data["hdop"] == 0.9
    assert data["verification_status"] == "telemetry_verified"
    assert data["cors_verified"] is False
    assert data["receiver_model"] == "u-blox ZED-F9P"

    # Verify database persistence
    db_record = db_session.get(InfrastructureFeature, data["id"])
    assert db_record.verification_status == VerificationStatus.TELEMETRY_VERIFIED
    assert db_record.cors_verified is False
    assert db_record.receiver_model == "u-blox ZED-F9P"


def test_create_feature_cors_rtk_method_does_not_verify_cors(client: TestClient, db_session: Session):
    """Verify that selecting cors_rtk and submitting RTK Fixed NMEA does NOT set cors_verified to true."""
    payload = {
        "category": "utility",
        "name": "High Voltage Pylon",
        "latitude": 28.6139,
        "longitude": 77.2090,
        "positioning_method": "cors_rtk",
        "device_accuracy": 0.05,
        "raw_nmea_payload": SYNTHETIC_GGA_RTK_FIXED_VALID,
        "correction_source": "Survey of India CORS Network",
    }
    response = client.post("/api/features", json=payload)
    assert response.status_code == 201

    data = response.json()
    assert data["positioning_method"] == "cors_rtk"
    assert data["gnss_fix_quality"] == 4
    assert data["satellite_count"] == 18
    assert data["cors_verified"] is False  # Must remain False until independent verification engine
    assert data["verification_status"] == "telemetry_verified"


def test_create_feature_rejects_corrupted_raw_nmea(client: TestClient):
    """Verify that submitting a feature with a corrupted raw_nmea_payload is rejected with HTTP 422."""
    payload = {
        "category": "park",
        "name": "Central Park Gate",
        "latitude": 28.6139,
        "longitude": 77.2090,
        "positioning_method": "external_gnss",
        "raw_nmea_payload": SYNTHETIC_GGA_INVALID_CHECKSUM,
    }
    response = client.post("/api/features", json=payload)
    assert response.status_code == 422
    assert "checksum" in response.json()["detail"].lower()


def test_geojson_export_includes_provenance_and_longitude_first(client: TestClient, db_session: Session):
    """Verify that GeoJSON export preserves [lon, lat] ordering and includes Phase 3.1 provenance metadata."""
    feature = InfrastructureFeature(
        category=FeatureCategory.UTILITY,
        name="Verified Transformer Box",
        latitude=28.6139,
        longitude=77.2090,
        positioning_method=PositioningMethod.EXTERNAL_GNSS,
        device_accuracy=0.8,
        gnss_fix_quality=2,
        satellite_count=12,
        hdop=0.7,
        verification_status=VerificationStatus.TELEMETRY_VERIFIED,
        cors_verified=False,
        status=SubmissionStatus.APPROVED,
    )
    db_session.add(feature)
    db_session.commit()

    response = client.get("/api/export/geojson")
    assert response.status_code == 200
    data = response.json()

    assert len(data["features"]) == 1
    feat = data["features"][0]

    # RFC 7946 coordinate ordering: [longitude, latitude]
    coords = feat["geometry"]["coordinates"]
    assert coords[0] == pytest.approx(77.2090, abs=1e-5)
    assert coords[1] == pytest.approx(28.6139, abs=1e-5)

    props = feat["properties"]
    assert props["positioning_method"] == "external_gnss"
    assert props["gnss_fix_quality"] == 2
    assert props["satellite_count"] == 12
    assert props["hdop"] == 0.7
    assert props["verification_status"] == "telemetry_verified"
    assert props["cors_verified"] is False


# ====================================================================
# 3. Phase 3.1.1 Audit Tests: Coordinate Integrity & Security
# ====================================================================

def test_create_feature_matching_coordinates_success(client: TestClient):
    """Audit 1: Verify matching coordinates derive feature location from parsed telemetry."""
    payload = {
        "category": "hospital",
        "name": "District Health Center",
        "latitude": 28.6139,
        "longitude": 77.2090,
        "positioning_method": "external_gnss",
        "raw_nmea_payload": SYNTHETIC_GGA_AUTONOMOUS_VALID,
    }
    response = client.post("/api/features", json=payload)
    assert response.status_code == 201
    data = response.json()

    assert data["latitude"] == pytest.approx(28.6139, abs=1e-4)
    assert data["longitude"] == pytest.approx(77.2090, abs=1e-4)
    assert data["verification_status"] == "telemetry_verified"
    assert data["cors_verified"] is False
    assert data["gnss_fix_quality"] == 1
    assert data["satellite_count"] == 8
    assert data["hdop"] == 0.9


def test_create_feature_conflicting_coordinates_rejected(client: TestClient):
    """Audit 1: Verify that client coordinates conflicting with parsed NMEA telemetry are rejected."""
    payload = {
        "category": "hospital",
        "name": "Spoofed Location Clinic",
        "latitude": 12.9716,  # Bangalore coordinates (~12.97° N, 77.59° E)
        "longitude": 77.5946,
        "positioning_method": "external_gnss",
        "raw_nmea_payload": SYNTHETIC_GGA_MUNICH_VALID,  # Munich telemetry (~48.11° N, 11.51° E)
    }
    response = client.post("/api/features", json=payload)
    assert response.status_code == 422
    data = response.json()
    assert "coordinate conflict" in data["detail"].lower()


def test_create_feature_empty_fix_nmea_rejected(client: TestClient):
    """Audit 1: Verify that NMEA with no coordinate fix (empty coords, fix 0) is rejected for feature creation."""
    payload = {
        "category": "road",
        "name": "Highway Milestone 42",
        "latitude": 28.6139,
        "longitude": 77.2090,
        "positioning_method": "external_gnss",
        "raw_nmea_payload": SYNTHETIC_GGA_NO_FIX_EMPTY_COORDS,
    }
    response = client.post("/api/features", json=payload)
    assert response.status_code == 422
    data = response.json()
    assert "no valid coordinate fix" in data["detail"].lower()


def test_create_feature_manual_placement_preserves_coordinates(client: TestClient):
    """Audit 1: Verify manual placement preserves submitted coordinates when NMEA is absent."""
    payload = {
        "category": "school",
        "name": "Manual Placement School",
        "latitude": 28.5355,
        "longitude": 77.3910,
        "positioning_method": "manual_placement",
    }
    response = client.post("/api/features", json=payload)
    assert response.status_code == 201
    data = response.json()
    assert data["latitude"] == 28.5355
    assert data["longitude"] == 77.3910
    assert data["verification_status"] == "unverified"
    assert data["cors_verified"] is False
    assert data["raw_nmea_payload"] is None


def test_create_feature_browser_gps_preserves_coordinates(client: TestClient):
    """Audit 1: Verify browser GPS preserves submitted coordinates when NMEA is absent."""
    payload = {
        "category": "water_point",
        "name": "Community Borewell",
        "latitude": 28.5355,
        "longitude": 77.3910,
        "positioning_method": "browser_gps",
        "device_accuracy": 12.5,
    }
    response = client.post("/api/features", json=payload)
    assert response.status_code == 201
    data = response.json()
    assert data["latitude"] == 28.5355
    assert data["longitude"] == 77.3910
    assert data["verification_status"] == "unverified"
    assert data["cors_verified"] is False
    assert data["device_accuracy"] == 12.5


def test_create_feature_rejects_cors_verified_injection(client: TestClient):
    """Audit 2: Ensure client cannot inject cors_verified in feature creation."""
    payload = {
        "category": "school",
        "name": "Injected CORS Verification School",
        "latitude": 28.6139,
        "longitude": 77.2090,
        "positioning_method": "browser_gps",
        "cors_verified": True,
    }
    response = client.post("/api/features", json=payload)
    assert response.status_code == 422
    assert "extra_forbidden" in str(response.json())


def test_create_feature_rejects_verification_status_injection(client: TestClient):
    """Audit 2: Ensure client cannot inject verification_status in feature creation."""
    payload = {
        "category": "school",
        "name": "Injected Status School",
        "latitude": 28.6139,
        "longitude": 77.2090,
        "positioning_method": "browser_gps",
        "verification_status": "benchmark_verified",
    }
    response = client.post("/api/features", json=payload)
    assert response.status_code == 422
    assert "extra_forbidden" in str(response.json())


def test_create_feature_rejects_independent_error_injection(client: TestClient):
    """Audit 2: Ensure untrusted client cannot inject independent_error_m."""
    payload = {
        "category": "school",
        "name": "Injected Accuracy Claim School",
        "latitude": 28.6139,
        "longitude": 77.2090,
        "positioning_method": "browser_gps",
        "independent_error_m": 0.02,
    }
    response = client.post("/api/features", json=payload)
    assert response.status_code == 422
    assert "extra_forbidden" in str(response.json())


def test_parse_multiline_payload_with_corrupt_line_rejected():
    """Audit 3: Verify that a multi-line payload containing any corrupted line is rejected."""
    corrupt_stream = f"""
    {SYNTHETIC_GGA_AUTONOMOUS_VALID}
    {SYNTHETIC_GGA_INVALID_CHECKSUM}
    """
    res = parse_nmea_payload(corrupt_stream)
    assert res.is_valid is False
    assert "Corrupted sentence" in res.error_message
    assert "checksum" in res.error_message.lower()


def test_api_parse_nmea_multiline_corrupt_line_rejected(client: TestClient):
    """Audit 3: Verify POST /api/positioning/parse-nmea rejects multi-line stream with corrupt line."""
    corrupt_stream = f"{SYNTHETIC_GGA_AUTONOMOUS_VALID}\nGARBAGE_NOISE_LINE*00"
    payload = {"raw_nmea": corrupt_stream}
    response = client.post("/api/positioning/parse-nmea", json=payload)
    assert response.status_code == 422
    data = response.json()
    assert "malformed" in data["detail"].lower() or "corrupted" in data["detail"].lower()


def test_create_feature_legacy_cors_gnss_method_leaves_cors_unverified(client: TestClient, db_session: Session):
    """Phase 3.1.2 Audit: Verify that legacy cors_gnss method leaves cors_verified as False and status as unverified."""
    payload = {
        "category": "road",
        "name": "Phase 2 Legacy CORS Record",
        "latitude": 28.6139,
        "longitude": 77.2090,
        "positioning_method": "cors_gnss",
        "device_accuracy": 0.5,
    }
    response = client.post("/api/features", json=payload)
    assert response.status_code == 201

    data = response.json()
    assert data["positioning_method"] == "cors_gnss"
    assert data["cors_verified"] is False
    assert data["verification_status"] == "unverified"
    assert data["status"] == "pending_review"

    db_record = db_session.get(InfrastructureFeature, data["id"])
    assert db_record is not None
    assert db_record.cors_verified is False
    assert db_record.verification_status == VerificationStatus.UNVERIFIED


def test_create_feature_unverified_cors_claims_remain_unverified(client: TestClient, db_session: Session):
    """Phase 3.1.2 Audit: Verify that unverified positioning claims in JSON fields without raw NMEA remain explicitly unverified."""
    payload = {
        "category": "utility",
        "name": "Claimed RTK Feature Without Telemetry",
        "latitude": 28.6139,
        "longitude": 77.2090,
        "positioning_method": "cors_rtk",
        "device_accuracy": 0.02,
        "gnss_fix_quality": 4,  # Claimed RTK Fixed without supplying raw NMEA
        "satellite_count": 22,
        "hdop": 0.5,
        "receiver_model": "Trimble Alloy RTK",
        "correction_source": "Survey of India CORS Network",
    }
    response = client.post("/api/features", json=payload)
    assert response.status_code == 201

    data = response.json()
    assert data["positioning_method"] == "cors_rtk"
    assert data["cors_verified"] is False
    assert data["verification_status"] == "unverified"
    assert data["gnss_fix_quality"] == 4
    assert data["receiver_model"] == "Trimble Alloy RTK"
    assert data["correction_source"] == "Survey of India CORS Network"

    # Verify database persistence maintains unverified status
    db_record = db_session.get(InfrastructureFeature, data["id"])
    assert db_record is not None
    assert db_record.cors_verified is False
    assert db_record.verification_status == VerificationStatus.UNVERIFIED

