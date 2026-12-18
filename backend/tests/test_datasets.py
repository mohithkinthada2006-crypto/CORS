"""Automated Tests for Dataset-Readiness, Validation, Provenance, and Spatial Queries.

IMPORTANT FIXTURE NOTICE:
All datasets, coordinates, provider names, and attributes in this module are
strictly synthetic test fixtures created exclusively for deterministic automated
verification. They are NOT official organizer data or real-world field records.
"""

import base64
import json
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.ingestion import (
    ERR_DUPLICATE_RECORD,
    ERR_INVALID_COORDINATES,
    ERR_INVALID_CRS,
    ERR_INVALID_GEOMETRY,
    ERR_MISSING_REQUIRED_ATTRIBUTE,
    ERR_UNSUPPORTED_GEOMETRY_TYPE,
    resolve_dataset_format,
)
from app.models import (
    DatasetFormat,
    DatasetImportError,
    FeatureCategory,
    InfrastructureFeature,
    PositioningMethod,
    ReferenceDataset,
    ReferenceFeature,
    SubmissionStatus,
)


# ====================================================================
# Synthetic Test Fixtures (Never real or official organizer datasets)
# ====================================================================

SYNTHETIC_GEOJSON_VALID = {
    "type": "FeatureCollection",
    "features": [
        {
            "type": "Feature",
            "id": "SYNTH-001",
            "geometry": {"type": "Point", "coordinates": [77.2090, 28.6139]},
            "properties": {
                "name": "Synthetic Reference School A",
                "category": "school",
                "description": "Synthetic point fixture in Delhi area",
                "synthetic_code": "SCH-A",
            },
        },
        {
            "type": "Feature",
            "id": "SYNTH-002",
            "geometry": {
                "type": "LineString",
                "coordinates": [[77.2080, 28.6130], [77.2110, 28.6150]],
            },
            "properties": {
                "name": "Synthetic Reference Road Segment",
                "category": "road",
            },
        },
        {
            "type": "Feature",
            "id": "SYNTH-003",
            "geometry": {
                "type": "Polygon",
                "coordinates": [
                    [
                        [77.2050, 28.6100],
                        [77.2070, 28.6100],
                        [77.2070, 28.6120],
                        [77.2050, 28.6120],
                        [77.2050, 28.6100],
                    ]
                ],
            },
            "properties": {
                "name": "Synthetic Reference Park Boundary",
                "category": "park",
            },
        },
    ],
}

SYNTHETIC_CSV_CUSTOM_MAPPING = (
    "\ufeffext_id,title,infra_type,lat_deg,lon_deg,notes\n"
    "CSV-01,Synthetic Clinic Alpha,hospital,28.6145,77.2095,Synthetic mapped row 1\n"
    "CSV-02,Synthetic Borewell Beta,water_point,28.6180,77.2120,Synthetic mapped row 2\n"
)

SYNTHETIC_CSV_WKT_AND_ERRORS = (
    "id,name,category,wkt\n"
    "WKT-1,Synthetic Utility Station,utility,\"POINT (77.2100 28.6140)\"\n"
    "WKT-2,Synthetic Bad NaN Row,utility,\"POINT (NaN 28.6140)\"\n"
    "WKT-3,Synthetic Unclosed Poly,park,\"POLYGON ((77.20 28.61, 77.21 28.61, 77.21 28.62, 77.20 28.62))\"\n"
)

SYNTHETIC_GEOJSON_MIXED_VALIDATION = {
    "type": "FeatureCollection",
    "features": [
        # 1. Valid record
        {
            "type": "Feature",
            "id": "VAL-001",
            "geometry": {"type": "Point", "coordinates": [77.2090, 28.6139]},
            "properties": {"name": "Synthetic Valid School", "category": "school"},
        },
        # 2. Missing required attribute: name
        {
            "type": "Feature",
            "id": "VAL-002",
            "geometry": {"type": "Point", "coordinates": [77.2100, 28.6140]},
            "properties": {"name": "   ", "category": "school"},
        },
        # 3. Missing required attribute: category (when dataset category is 'mixed')
        {
            "type": "Feature",
            "id": "VAL-003",
            "geometry": {"type": "Point", "coordinates": [77.2105, 28.6142]},
            "properties": {"name": "Synthetic Missing Category"},
        },
        # 4. Invalid coordinates: latitude > 90
        {
            "type": "Feature",
            "id": "VAL-004",
            "geometry": {"type": "Point", "coordinates": [77.2090, 95.5]},
            "properties": {"name": "Synthetic Out-of-Range Lat", "category": "school"},
        },
        # 5. Invalid coordinates: longitude < -180
        {
            "type": "Feature",
            "id": "VAL-005",
            "geometry": {"type": "Point", "coordinates": [-181.2, 28.6139]},
            "properties": {"name": "Synthetic Out-of-Range Lon", "category": "school"},
        },
        # 6. Invalid geometry: empty coordinates array
        {
            "type": "Feature",
            "id": "VAL-006",
            "geometry": {"type": "Point", "coordinates": []},
            "properties": {"name": "Synthetic Empty Point", "category": "utility"},
        },
        # 7. Invalid geometry: unclosed Polygon ring
        {
            "type": "Feature",
            "id": "VAL-007",
            "geometry": {
                "type": "Polygon",
                "coordinates": [[[77.2, 28.6], [77.21, 28.6], [77.21, 28.61], [77.2, 28.61]]],
            },
            "properties": {"name": "Synthetic Unclosed Polygon", "category": "park"},
        },
        # 8. Missing geometry (null)
        {
            "type": "Feature",
            "id": "VAL-008",
            "geometry": None,
            "properties": {"name": "Synthetic Null Geometry", "category": "hospital"},
        },
        # 9. Unsupported geometry type: GeometryCollection
        {
            "type": "Feature",
            "id": "VAL-009",
            "geometry": {"type": "GeometryCollection", "geometries": []},
            "properties": {"name": "Synthetic GeometryCollection", "category": "utility"},
        },
        # 10. Unsupported geometry type: custom unknown type
        {
            "type": "Feature",
            "id": "VAL-010",
            "geometry": {"type": "Triangle", "coordinates": [[77.2, 28.6], [77.3, 28.6], [77.2, 28.7]]},
            "properties": {"name": "Synthetic Unknown Geom", "category": "utility"},
        },
        # 11. Duplicate source_record_id (matches VAL-001)
        {
            "type": "Feature",
            "id": "VAL-001",
            "geometry": {"type": "Point", "coordinates": [77.2500, 28.6500]},
            "properties": {"name": "Synthetic Duplicate ID", "category": "school"},
        },
        # 12. Duplicate spatial/attribute fingerprint (different id, same name/category/coords)
        {
            "type": "Feature",
            "id": "VAL-012",
            "geometry": {"type": "Point", "coordinates": [77.2090, 28.6139]},
            "properties": {"name": "Synthetic Valid School", "category": "school"},
        },
    ],
}


# ====================================================================
# 1. Ingestion Architecture & Format Discovery Tests
# ====================================================================

def test_list_supported_dataset_formats(client: TestClient):
    """Verify GET /api/datasets/formats reports all 4 architecture adapters and CRS policy."""
    res = client.get("/api/datasets/formats")
    assert res.status_code == 200
    data = res.json()

    formats_by_name = {f["format"]: f for f in data["formats"]}
    assert set(formats_by_name.keys()) == {"geojson", "csv", "shapefile", "geopackage"}
    assert formats_by_name["geojson"]["ready"] is True
    assert formats_by_name["csv"]["ready"] is True
    assert "EPSG:4326" in data["supported_crs"]


def test_format_resolution_from_filename():
    """Verify format adapter resolution for GeoJSON, CSV, Shapefile, and GeoPackage."""
    assert resolve_dataset_format("synthetic_layer.geojson") == DatasetFormat.GEOJSON
    assert resolve_dataset_format("synthetic_layer.csv") == DatasetFormat.CSV
    assert resolve_dataset_format("synthetic_layer.shp") == DatasetFormat.SHAPEFILE
    assert resolve_dataset_format("synthetic_bundle.zip") == DatasetFormat.SHAPEFILE
    assert resolve_dataset_format("synthetic_layer.gpkg") == DatasetFormat.GEOPACKAGE


# ====================================================================
# 2. GeoJSON & CSV Ingestion + Metadata Management Tests
# ====================================================================

def test_import_synthetic_geojson_and_metadata(client: TestClient):
    """Verify GeoJSON import persists all required dataset metadata fields and features."""
    res = client.post(
        "/api/datasets/import",
        json={
            "dataset_name": "Synthetic Municipal Infrastructure Sample",
            "source_provider": "Synthetic Test Authority",
            "license": "CC-BY-4.0",
            "original_file_name": "synthetic_infra.geojson",
            "coordinate_reference_system": "OGC:CRS84",
            "feature_category": "mixed",
            "geojson_data": SYNTHETIC_GEOJSON_VALID,
        },
    )
    assert res.status_code == 201
    body = res.json()
    ds = body["dataset"]

    assert ds["dataset_name"] == "Synthetic Municipal Infrastructure Sample"
    assert ds["source_provider"] == "Synthetic Test Authority"
    assert ds["license"] == "CC-BY-4.0"
    assert ds["import_date"] is not None
    assert ds["original_file_name"] == "synthetic_infra.geojson"
    assert ds["source_format"] == "geojson"
    assert ds["coordinate_reference_system"] == "EPSG:4326"
    assert ds["feature_category"] == "mixed"
    assert ds["import_status"] == "completed"
    assert ds["imported_count"] == 3
    assert ds["rejected_count"] == 0
    assert ds["total_records"] == 3
    assert body["errors"] == []


def test_import_synthetic_csv_with_field_mapping_and_wkt(client: TestClient):
    """Verify CSV ingestion supports custom column mapping, UTF-8 BOM, and WKT geometries."""
    res_mapped = client.post(
        "/api/datasets/import",
        json={
            "dataset_name": "Synthetic CSV Mapped Facilities",
            "source_provider": "Synthetic Health Dept",
            "license": "ODbL-1.0",
            "original_file_name": "synthetic_mapped.csv",
            "coordinate_reference_system": "EPSG:4326",
            "content": SYNTHETIC_CSV_CUSTOM_MAPPING,
            "field_mapping": {
                "source_record_id": "ext_id",
                "name": "title",
                "category": "infra_type",
                "latitude": "lat_deg",
                "longitude": "lon_deg",
                "description": "notes",
            },
        },
    )
    assert res_mapped.status_code == 201
    ds1 = res_mapped.json()["dataset"]
    assert ds1["import_status"] == "completed"
    assert ds1["imported_count"] == 2
    assert ds1["rejected_count"] == 0

    res_wkt = client.post(
        "/api/datasets/import",
        json={
            "dataset_name": "Synthetic CSV WKT Fixtures",
            "source_provider": "Synthetic Utilities Dept",
            "license": "CC0-1.0",
            "original_file_name": "synthetic_wkt.csv",
            "coordinate_reference_system": "WGS84",
            "content": SYNTHETIC_CSV_WKT_AND_ERRORS,
        },
    )
    assert res_wkt.status_code == 201
    body_wkt = res_wkt.json()
    assert body_wkt["dataset"]["import_status"] == "completed_with_errors"
    assert body_wkt["dataset"]["imported_count"] == 1
    assert body_wkt["dataset"]["rejected_count"] == 2
    codes = {e["error_code"] for e in body_wkt["errors"]}
    assert codes == {ERR_INVALID_COORDINATES, ERR_INVALID_GEOMETRY}


# ====================================================================
# 3. Validation & Meaningful Error Reporting Tests
# ====================================================================

def test_validation_catches_all_record_error_categories(client: TestClient):
    """Verify missing attributes, bad coordinates, bad geometries, unsupported types, and duplicates."""
    res = client.post(
        "/api/datasets/import",
        json={
            "dataset_name": "Synthetic Mixed Validation Fixture",
            "source_provider": "Synthetic QA Provider",
            "license": "CC-BY-4.0",
            "original_file_name": "synthetic_validation.geojson",
            "coordinate_reference_system": "EPSG:4326",
            "feature_category": "mixed",
            "geojson_data": SYNTHETIC_GEOJSON_MIXED_VALIDATION,
        },
    )
    assert res.status_code == 201
    data = res.json()
    ds = data["dataset"]

    assert ds["import_status"] == "completed_with_errors"
    assert ds["total_records"] == 12
    assert ds["imported_count"] == 1
    assert ds["rejected_count"] == 11

    errors_by_row = {e["row_number"]: e for e in data["errors"]}
    assert errors_by_row[2]["error_code"] == ERR_MISSING_REQUIRED_ATTRIBUTE
    assert "name" in errors_by_row[2]["error_message"]
    assert errors_by_row[3]["error_code"] == ERR_MISSING_REQUIRED_ATTRIBUTE
    assert "category" in errors_by_row[3]["error_message"]
    assert errors_by_row[4]["error_code"] == ERR_INVALID_COORDINATES
    assert errors_by_row[5]["error_code"] == ERR_INVALID_COORDINATES
    assert errors_by_row[6]["error_code"] == ERR_INVALID_GEOMETRY
    assert errors_by_row[7]["error_code"] == ERR_INVALID_GEOMETRY
    assert errors_by_row[8]["error_code"] == ERR_MISSING_REQUIRED_ATTRIBUTE
    assert errors_by_row[9]["error_code"] == ERR_UNSUPPORTED_GEOMETRY_TYPE
    assert errors_by_row[10]["error_code"] == ERR_UNSUPPORTED_GEOMETRY_TYPE
    assert errors_by_row[11]["error_code"] == ERR_DUPLICATE_RECORD
    assert errors_by_row[12]["error_code"] == ERR_DUPLICATE_RECORD

    # Verify paginated error report endpoint
    err_res = client.get(f"/api/datasets/{ds['id']}/errors")
    assert err_res.status_code == 200
    err_data = err_res.json()
    assert err_data["total"] == 11
    assert len(err_data["items"]) == 11


def test_reimport_rejects_duplicate_records_across_uploads(client: TestClient):
    """Verify duplicate records are rejected when re-importing from the same source provider."""
    payload = {
        "dataset_name": "Synthetic Reimport Test",
        "source_provider": "Synthetic Dedupe Agency",
        "license": "CC-BY-4.0",
        "original_file_name": "synthetic_reimport.geojson",
        "coordinate_reference_system": "EPSG:4326",
        "geojson_data": SYNTHETIC_GEOJSON_VALID,
    }
    first = client.post("/api/datasets/import", json=payload)
    assert first.status_code == 201
    assert first.json()["dataset"]["imported_count"] == 3

    second = client.post("/api/datasets/import", json=payload)
    assert second.status_code == 201
    second_data = second.json()
    assert second_data["dataset"]["import_status"] == "failed"
    assert second_data["dataset"]["imported_count"] == 0
    assert second_data["dataset"]["rejected_count"] == 3
    assert all(e["error_code"] == ERR_DUPLICATE_RECORD for e in second_data["errors"])


def test_distinct_datasets_same_provider_do_not_collide_on_source_record_id(client: TestClient):
    """Verify sequential IDs (e.g. '1') in distinct datasets from the same provider do not collide."""
    schools_gj = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "id": "1",
                "geometry": {"type": "Point", "coordinates": [77.2090, 28.6139]},
                "properties": {"name": "Synthetic School 1", "category": "school"},
            }
        ],
    }
    hospitals_gj = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "id": "1",
                "geometry": {"type": "Point", "coordinates": [77.2200, 28.6250]},
                "properties": {"name": "Synthetic Hospital 1", "category": "hospital"},
            }
        ],
    }

    r1 = client.post(
        "/api/datasets/import",
        json={
            "dataset_name": "Synthetic Schools Layer",
            "source_provider": "Synthetic Shared Agency",
            "license": "CC-BY-4.0",
            "original_file_name": "schools.geojson",
            "coordinate_reference_system": "EPSG:4326",
            "geojson_data": schools_gj,
        },
    )
    assert r1.status_code == 201
    assert r1.json()["dataset"]["imported_count"] == 1

    r2 = client.post(
        "/api/datasets/import",
        json={
            "dataset_name": "Synthetic Hospitals Layer",
            "source_provider": "Synthetic Shared Agency",
            "license": "CC-BY-4.0",
            "original_file_name": "hospitals.geojson",
            "coordinate_reference_system": "EPSG:4326",
            "geojson_data": hospitals_gj,
        },
    )
    assert r2.status_code == 201
    assert r2.json()["dataset"]["imported_count"] == 1
    assert r2.json()["dataset"]["rejected_count"] == 0


@pytest.mark.parametrize("bad_crs", ["INVALID_CRS", "EPSG:3857", "EPSG:32643", "FOO:999"])
def test_invalid_or_unsupported_request_crs_rejected(client: TestClient, bad_crs: str):
    """Verify invalid or unreprojected CRS declarations are rejected with HTTP 422."""
    res = client.post(
        "/api/datasets/import",
        json={
            "dataset_name": "Synthetic Bad CRS Dataset",
            "source_provider": "Synthetic Test Agency",
            "license": "CC-BY-4.0",
            "original_file_name": "bad_crs.geojson",
            "coordinate_reference_system": bad_crs,
            "geojson_data": SYNTHETIC_GEOJSON_VALID,
        },
    )
    assert res.status_code == 422
    assert "coordinate reference system" in res.json()["detail"].lower()


def test_embedded_geojson_non_wgs84_crs_recorded_as_failed_import(client: TestClient):
    """Verify embedded non-WGS84 GeoJSON CRS is rejected and recorded in import error history."""
    bad_geojson = {
        "type": "FeatureCollection",
        "crs": {"type": "name", "properties": {"name": "EPSG:3857"}},
        "features": SYNTHETIC_GEOJSON_VALID["features"],
    }
    res = client.post(
        "/api/datasets/import",
        json={
            "dataset_name": "Synthetic Embedded CRS Mismatch",
            "source_provider": "Synthetic Test Agency",
            "license": "CC-BY-4.0",
            "original_file_name": "embedded_3857.geojson",
            "coordinate_reference_system": "EPSG:4326",
            "geojson_data": bad_geojson,
        },
    )
    assert res.status_code == 201
    data = res.json()
    assert data["dataset"]["import_status"] == "failed"
    assert data["dataset"]["imported_count"] == 0
    assert data["errors"][0]["error_code"] == ERR_INVALID_CRS


def test_shapefile_and_geopackage_adapters_fail_gracefully_without_driver(client: TestClient):
    """Verify Shapefile and GeoPackage adapters handle missing drivers or bad headers cleanly."""
    # Invalid GeoPackage binary header -> 422
    bad_gpkg = base64.b64encode(b"NOT_A_GEOPACKAGE_HEADER").decode("ascii")
    res_bad_gpkg = client.post(
        "/api/datasets/import",
        json={
            "dataset_name": "Synthetic Corrupt GPKG",
            "source_provider": "Synthetic GIS Agency",
            "license": "CC-BY-4.0",
            "original_file_name": "corrupt.gpkg",
            "coordinate_reference_system": "EPSG:4326",
            "content_base64": bad_gpkg,
        },
    )
    assert res_bad_gpkg.status_code == 422

    # Valid SQLite/GPKG header without optional pyogrio/fiona driver -> 501
    valid_sqlite_header = base64.b64encode(b"SQLite format 3\x00" + b"\x00" * 32).decode("ascii")
    res_gpkg = client.post(
        "/api/datasets/import",
        json={
            "dataset_name": "Synthetic GPKG Placeholder",
            "source_provider": "Synthetic GIS Agency",
            "license": "CC-BY-4.0",
            "original_file_name": "synthetic_layer.gpkg",
            "coordinate_reference_system": "EPSG:4326",
            "content_base64": valid_sqlite_header,
        },
    )
    assert res_gpkg.status_code == 501
    assert "geopackage" in res_gpkg.json()["detail"].lower()


# ====================================================================
# 4. Import History & Lifecycle Management Tests
# ====================================================================

def test_dataset_history_and_delete_cascade(client: TestClient, db_session: Session):
    """Verify GET /api/datasets, GET /api/datasets/{id}, and DELETE /api/datasets/{id} leave no orphans."""
    res = client.post(
        "/api/datasets/import",
        json={
            "dataset_name": "Synthetic History Dataset",
            "source_provider": "Synthetic Provider X",
            "license": "CC0-1.0",
            "original_file_name": "history.geojson",
            "coordinate_reference_system": "EPSG:4326",
            "feature_category": "mixed",
            "geojson_data": SYNTHETIC_GEOJSON_MIXED_VALIDATION,
        },
    )
    assert res.status_code == 201
    ds_id = res.json()["dataset"]["id"]
    assert db_session.query(ReferenceFeature).filter_by(dataset_id=ds_id).count() == 1
    assert db_session.query(DatasetImportError).filter_by(dataset_id=ds_id).count() == 11

    list_res = client.get("/api/datasets?source_provider=Synthetic Provider X")
    assert list_res.status_code == 200
    assert list_res.json()["total"] == 1

    detail_res = client.get(f"/api/datasets/{ds_id}")
    assert detail_res.status_code == 200
    assert detail_res.json()["dataset_name"] == "Synthetic History Dataset"

    del_res = client.delete(f"/api/datasets/{ds_id}")
    assert del_res.status_code == 200
    assert del_res.json()["deleted"] is True

    assert client.get(f"/api/datasets/{ds_id}").status_code == 404
    assert client.get(f"/api/datasets/features?dataset_id={ds_id}").json()["total"] == 0
    assert client.get("/api/datasets/features").json()["total"] == 0
    assert db_session.query(ReferenceDataset).filter_by(id=ds_id).count() == 0
    assert db_session.query(ReferenceFeature).filter_by(dataset_id=ds_id).count() == 0
    assert db_session.query(DatasetImportError).filter_by(dataset_id=ds_id).count() == 0


def test_sqlite_foreign_key_on_delete_cascade_enforced(client: TestClient, db_session: Session):
    """Verify database-level ON DELETE CASCADE removes child features even on raw SQL DELETE."""
    from sqlalchemy import text

    res = client.post(
        "/api/datasets/import",
        json={
            "dataset_name": "Synthetic SQL FK Cascade Dataset",
            "source_provider": "Synthetic FK Provider",
            "license": "CC-BY-4.0",
            "original_file_name": "fk_cascade.geojson",
            "coordinate_reference_system": "EPSG:4326",
            "geojson_data": SYNTHETIC_GEOJSON_VALID,
        },
    )
    assert res.status_code == 201
    ds_id = res.json()["dataset"]["id"]
    assert db_session.query(ReferenceFeature).filter_by(dataset_id=ds_id).count() == 3

    db_session.execute(text("DELETE FROM reference_datasets WHERE id = :ds_id"), {"ds_id": ds_id})
    db_session.commit()

    assert db_session.query(ReferenceFeature).filter_by(dataset_id=ds_id).count() == 0
    assert client.get("/api/datasets/features").json()["total"] == 0


# ====================================================================
# 5. Spatial Query Capabilities & GeoJSON Output Tests
# ====================================================================

def test_reference_spatial_bbox_nearby_category_and_geojson(client: TestClient):
    """Verify bbox filtering, nearby search, category filtering, and GeoJSON export on reference datasets."""
    spatial_geojson = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "id": "SP-DEL-1",
                "geometry": {"type": "Point", "coordinates": [77.2090, 28.6139]},
                "properties": {"name": "Synthetic Delhi School", "category": "school"},
            },
            {
                "type": "Feature",
                "id": "SP-DEL-2",
                "geometry": {"type": "Point", "coordinates": [77.2130, 28.6160]},
                "properties": {"name": "Synthetic Delhi Hospital", "category": "hospital"},
            },
            {
                "type": "Feature",
                "id": "SP-MUM-1",
                "geometry": {"type": "Point", "coordinates": [72.8777, 19.0760]},
                "properties": {"name": "Synthetic Mumbai School", "category": "school"},
            },
        ],
    }

    imp = client.post(
        "/api/datasets/import",
        json={
            "dataset_name": "Synthetic Spatial Query Fixtures",
            "source_provider": "Synthetic Spatial Provider",
            "license": "CC-BY-4.0",
            "original_file_name": "spatial.geojson",
            "coordinate_reference_system": "EPSG:4326",
            "geojson_data": spatial_geojson,
        },
    )
    assert imp.status_code == 201

    # 1. Bounding box around Delhi only
    bbox_res = client.get("/api/datasets/features?bbox=77.15,28.55,77.25,28.65")
    assert bbox_res.status_code == 200
    bbox_data = bbox_res.json()
    assert bbox_data["total"] == 2
    assert {item["name"] for item in bbox_data["items"]} == {
        "Synthetic Delhi School",
        "Synthetic Delhi Hospital",
    }

    # 2. Category + bbox combined filter
    cat_res = client.get("/api/datasets/features?bbox=77.15,28.55,77.25,28.65&category=school")
    assert cat_res.status_code == 200
    assert cat_res.json()["total"] == 1
    assert cat_res.json()["items"][0]["name"] == "Synthetic Delhi School"

    # 3. Invalid bbox rejected with 422
    assert client.get("/api/datasets/features?bbox=78.0,28.0,77.0,29.0").status_code == 422
    assert client.get("/api/datasets/features?bbox=not,a,valid,bbox").status_code == 422

    # 4. Nearby search sorted by ascending distance
    nearby_res = client.get("/api/datasets/features/nearby?lat=28.6139&lon=77.2090&radius_m=2000")
    assert nearby_res.status_code == 200
    nearby = nearby_res.json()
    assert nearby["total"] == 2
    assert nearby["items"][0]["name"] == "Synthetic Delhi School"
    assert nearby["items"][0]["distance_m"] == pytest.approx(0.0, abs=1.0)
    assert nearby["items"][1]["name"] == "Synthetic Delhi Hospital"
    assert nearby["items"][1]["distance_m"] > nearby["items"][0]["distance_m"]

    # 5. GeoJSON export with bbox and provenance checks
    gj_res = client.get("/api/datasets/export/geojson?bbox=77.15,28.55,77.25,28.65")
    assert gj_res.status_code == 200
    gj = gj_res.json()
    assert gj["type"] == "FeatureCollection"
    assert len(gj["features"]) == 2
    for feat in gj["features"]:
        assert feat["properties"]["data_origin"] == "reference_dataset"
        assert feat["properties"]["cors_verified"] is False


def test_community_features_bbox_and_nearby_exclude_unapproved(client: TestClient, db_session: Session):
    """Verify bbox and nearby queries on /api/features preserve moderation isolation."""
    approved_near = InfrastructureFeature(
        category=FeatureCategory.HOSPITAL,
        name="Synthetic Approved Clinic Near",
        latitude=28.6140,
        longitude=77.2092,
        positioning_method=PositioningMethod.BROWSER_GPS,
        status=SubmissionStatus.APPROVED,
    )
    pending_closer = InfrastructureFeature(
        category=FeatureCategory.HOSPITAL,
        name="Synthetic Pending Clinic Closer",
        latitude=28.6139,
        longitude=77.2090,
        positioning_method=PositioningMethod.BROWSER_GPS,
        status=SubmissionStatus.PENDING_REVIEW,
    )
    approved_far = InfrastructureFeature(
        category=FeatureCategory.HOSPITAL,
        name="Synthetic Approved Clinic Far",
        latitude=19.0760,
        longitude=72.8777,
        positioning_method=PositioningMethod.MANUAL_PLACEMENT,
        status=SubmissionStatus.APPROVED,
    )
    db_session.add_all([approved_near, pending_closer, approved_far])
    db_session.commit()

    bbox_res = client.get("/api/features?bbox=77.15,28.55,77.25,28.65")
    assert bbox_res.status_code == 200
    assert bbox_res.json()["total"] == 1
    assert bbox_res.json()["items"][0]["name"] == "Synthetic Approved Clinic Near"

    nearby_res = client.get("/api/features/nearby?lat=28.6139&lon=77.2090&radius_m=500")
    assert nearby_res.status_code == 200
    nearby_data = nearby_res.json()
    assert nearby_data["total"] == 1
    assert nearby_data["items"][0]["name"] == "Synthetic Approved Clinic Near"


# ====================================================================
# 6. Strict Separation & Honest Provenance Tests
# ====================================================================

def test_reference_datasets_never_mix_with_community_gnss_observations(
    client: TestClient,
    db_session: Session,
):
    """Verify strict separation between reference datasets and community GNSS submissions."""
    community = InfrastructureFeature(
        category=FeatureCategory.HOSPITAL,
        name="Synthetic Community Approved Hospital",
        latitude=28.6139,
        longitude=77.2090,
        positioning_method=PositioningMethod.EXTERNAL_GNSS,
        status=SubmissionStatus.APPROVED,
        cors_verified=False,
    )
    db_session.add(community)
    db_session.commit()

    ref_payload = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "id": "REF-ONLY-1",
                "geometry": {"type": "Point", "coordinates": [77.2100, 28.6150]},
                "properties": {
                    "name": "Synthetic Official Reference School",
                    "category": "school",
                    "cors_verified": True,  # Adversarial input attempting to spoof CORS verification
                },
            }
        ],
    }
    imp = client.post(
        "/api/datasets/import",
        json={
            "dataset_name": "Synthetic Provenance Isolation Test",
            "source_provider": "Synthetic Reference Provider",
            "license": "CC-BY-4.0",
            "original_file_name": "provenance.geojson",
            "coordinate_reference_system": "EPSG:4326",
            "geojson_data": ref_payload,
        },
    )
    assert imp.status_code == 201

    # Community endpoints must never contain reference dataset features
    comm_list = client.get("/api/features").json()
    assert comm_list["total"] == 1
    assert comm_list["items"][0]["name"] == "Synthetic Community Approved Hospital"

    comm_gj = client.get("/api/export/geojson").json()
    assert len(comm_gj["features"]) == 1
    assert comm_gj["features"][0]["properties"]["name"] == "Synthetic Community Approved Hospital"

    # Reference endpoints must never contain community features, and must enforce cors_verified=False
    ref_list = client.get("/api/datasets/features").json()
    assert ref_list["total"] == 1
    ref_item = ref_list["items"][0]
    assert ref_item["name"] == "Synthetic Official Reference School"
    assert ref_item["data_origin"] == "reference_dataset"
    assert ref_item["cors_verified"] is False
    assert ref_item["source_provider"] == "Synthetic Reference Provider"
