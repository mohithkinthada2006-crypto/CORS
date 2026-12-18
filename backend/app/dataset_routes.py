"""API Route Handlers for Reference Dataset Ingestion, Metadata, Errors, and Spatial Queries.

Provides:
- Format readiness discovery (GET /api/datasets/formats)
- Reference dataset ingestion (POST /api/datasets/import, and POST /api/datasets/upload when python-multipart is installed)
- Dataset import history & error reporting (GET /api/datasets, GET /api/datasets/{id}, GET /api/datasets/{id}/errors, DELETE /api/datasets/{id})
- Reference dataset spatial queries (GET /api/datasets/features, GET /api/datasets/features/nearby, GET /api/datasets/export/geojson)

All reference dataset endpoints remain strictly separated from community-submitted
infrastructure features and enforce `data_origin='reference_dataset'` and `cors_verified=False`.
"""

import base64
import binascii
import importlib.util
import json
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import desc, func, select
from sqlalchemy.orm import Session, joinedload

from app.database import get_db
from app.ingestion import (
    ADAPTER_REGISTRY,
    MAX_DATASET_PAYLOAD_BYTES,
    DatasetDriverUnavailableError,
    DatasetParseError,
    DatasetPayloadTooLargeError,
    ingest_reference_dataset,
)
from app.models import (
    DatasetFormat,
    DatasetImportError,
    DatasetImportStatus,
    ReferenceDataset,
    ReferenceFeature,
)
from app.schemas import (
    DatasetFormatInfo,
    DatasetFormatsResponse,
    DatasetImportErrorListResponse,
    DatasetImportErrorResponse,
    DatasetImportRequest,
    DatasetImportResultResponse,
    DatasetListResponse,
    DatasetMetadataResponse,
    NearbyReferenceFeatureListResponse,
    NearbyReferenceFeatureResponse,
    ReferenceFeatureListResponse,
    ReferenceFeatureResponse,
    ReferenceGeoJSONFeature,
    ReferenceGeoJSONFeatureCollection,
    ReferenceGeoJSONFeatureProperties,
)
from app.spatial import (
    InvalidCRSError,
    apply_bbox_filter,
    parse_bbox,
    query_nearby_features,
)

datasets_router = APIRouter(prefix="/datasets", tags=["Reference Datasets"])


def _parse_optional_bbox(bbox: Optional[str]):
    if bbox is None:
        return None
    try:
        return parse_bbox(bbox)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc


def _to_reference_feature_dict(feature: ReferenceFeature) -> Dict[str, Any]:
    dataset = feature.dataset
    attrs: Dict[str, Any] = {}
    if feature.attributes_json:
        try:
            attrs = json.loads(feature.attributes_json)
        except json.JSONDecodeError:
            attrs = {}
    return {
        "id": feature.id,
        "dataset_id": feature.dataset_id,
        "dataset_name": dataset.dataset_name,
        "source_provider": dataset.source_provider,
        "license": dataset.license,
        "source_record_id": feature.source_record_id,
        "category": feature.category,
        "name": feature.name,
        "description": feature.description,
        "geometry_type": feature.geometry_type,
        "latitude": feature.latitude,
        "longitude": feature.longitude,
        "geometry": json.loads(feature.geometry_geojson),
        "attributes": attrs,
        "data_origin": "reference_dataset",
        "cors_verified": False,
        "created_at": feature.created_at,
    }


def _execute_ingestion(
    db: Session,
    *,
    dataset_name: str,
    source_provider: str,
    license_name: str,
    original_file_name: str,
    coordinate_reference_system: str,
    raw_bytes: bytes,
    feature_category: Optional[str],
    source_format: Optional[DatasetFormat],
    field_mapping: Optional[Dict[str, str]],
    deduplicate: bool,
) -> DatasetImportResultResponse:
    try:
        dataset = ingest_reference_dataset(
            db,
            dataset_name=dataset_name,
            source_provider=source_provider,
            license_name=license_name,
            original_file_name=original_file_name,
            coordinate_reference_system=coordinate_reference_system,
            raw_bytes=raw_bytes,
            feature_category=feature_category,
            source_format=source_format,
            field_mapping=field_mapping,
            deduplicate=deduplicate,
        )
    except InvalidCRSError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc
    except DatasetPayloadTooLargeError as exc:
        raise HTTPException(
            status_code=413,
            detail=str(exc),
        ) from exc
    except DatasetDriverUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_501_NOT_IMPLEMENTED,
            detail=str(exc),
        ) from exc
    except DatasetParseError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc

    errors = [DatasetImportErrorResponse.model_validate(err) for err in dataset.errors]
    return DatasetImportResultResponse(
        dataset=DatasetMetadataResponse.model_validate(dataset),
        errors=errors,
    )


@datasets_router.get(
    "/formats",
    response_model=DatasetFormatsResponse,
    status_code=status.HTTP_200_OK,
    summary="List Supported Reference Dataset Ingestion Formats",
)
def list_supported_dataset_formats() -> DatasetFormatsResponse:
    """Reports registered ingestion format adapters and current runtime readiness."""
    formats = [
        DatasetFormatInfo(
            format=adapter.format_type,
            extensions=list(adapter.supported_extensions),
            ready=adapter.is_ready(),
            description=adapter.description,
            readiness_note=adapter.readiness_note(),
        )
        for adapter in ADAPTER_REGISTRY.values()
    ]
    return DatasetFormatsResponse(formats=formats)


@datasets_router.post(
    "/import",
    response_model=DatasetImportResultResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Ingest and Validate an External Reference Dataset",
    description=(
        "Validates, ingests, and records metadata and per-record diagnostics for an external "
        "reference dataset (GeoJSON, CSV, or registered Shapefile/GeoPackage adapters). "
        "Imported features remain strictly separate from community-submitted GNSS observations."
    ),
)
def import_reference_dataset(
    payload: DatasetImportRequest,
    db: Session = Depends(get_db),
) -> DatasetImportResultResponse:
    """Ingests an external reference dataset from inline text, GeoJSON object, or base64 bytes."""
    if payload.geojson_data is not None:
        raw_bytes = json.dumps(payload.geojson_data).encode("utf-8")
    elif payload.content is not None:
        raw_bytes = payload.content.encode("utf-8")
    else:
        try:
            raw_bytes = base64.b64decode(payload.content_base64 or "", validate=True)
        except (binascii.Error, ValueError) as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"Invalid base64 payload in 'content_base64': {exc}",
            ) from exc

    return _execute_ingestion(
        db,
        dataset_name=payload.dataset_name,
        source_provider=payload.source_provider,
        license_name=payload.license,
        original_file_name=payload.original_file_name,
        coordinate_reference_system=payload.coordinate_reference_system,
        raw_bytes=raw_bytes,
        feature_category=payload.feature_category,
        source_format=payload.source_format,
        field_mapping=payload.field_mapping,
        deduplicate=payload.deduplicate,
    )


if (
    importlib.util.find_spec("python_multipart") is not None
    or importlib.util.find_spec("multipart") is not None
):
    from fastapi import File, Form, UploadFile

    @datasets_router.post(
        "/upload",
        response_model=DatasetImportResultResponse,
        status_code=status.HTTP_201_CREATED,
        summary="Upload and Ingest a Reference Dataset File (Multipart)",
    )
    def upload_reference_dataset(
        file: UploadFile = File(...),
        dataset_name: str = Form(..., min_length=1, max_length=200),
        source_provider: str = Form(..., min_length=1, max_length=200),
        license: str = Form(..., min_length=1, max_length=150),
        coordinate_reference_system: str = Form("EPSG:4326"),
        feature_category: Optional[str] = Form(None),
        source_format: Optional[DatasetFormat] = Form(None),
        field_mapping_json: Optional[str] = Form(None),
        deduplicate: bool = Form(True),
        db: Session = Depends(get_db),
    ) -> DatasetImportResultResponse:
        """Multipart file upload endpoint for reference dataset ingestion."""
        if not all(v.strip() for v in (dataset_name, source_provider, license, coordinate_reference_system)):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="dataset_name, source_provider, license, and coordinate_reference_system cannot be blank.",
            )

        parsed_mapping: Optional[Dict[str, str]] = None
        if field_mapping_json:
            try:
                parsed_mapping = json.loads(field_mapping_json)
                if not isinstance(parsed_mapping, dict):
                    raise ValueError("field_mapping_json must be a JSON object.")
            except (json.JSONDecodeError, ValueError) as exc:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail=f"Invalid field_mapping_json: {exc}",
                ) from exc

        raw_bytes = file.file.read(MAX_DATASET_PAYLOAD_BYTES + 1)
        if len(raw_bytes) > MAX_DATASET_PAYLOAD_BYTES:
            raise HTTPException(
                status_code=413,
                detail=(
                    f"Uploaded dataset file exceeds maximum allowed size of "
                    f"{MAX_DATASET_PAYLOAD_BYTES} bytes."
                ),
            )
        filename = file.filename or "uploaded_dataset"
        return _execute_ingestion(
            db,
            dataset_name=dataset_name,
            source_provider=source_provider,
            license_name=license,
            original_file_name=filename,
            coordinate_reference_system=coordinate_reference_system,
            raw_bytes=raw_bytes,
            feature_category=feature_category,
            source_format=source_format,
            field_mapping=parsed_mapping,
            deduplicate=deduplicate,
        )


@datasets_router.get(
    "",
    response_model=DatasetListResponse,
    status_code=status.HTTP_200_OK,
    summary="List Dataset Import History and Metadata",
)
def list_reference_datasets(
    import_status: Optional[DatasetImportStatus] = Query(None, description="Filter by import status"),
    source_provider: Optional[str] = Query(None, description="Filter by source provider"),
    feature_category: Optional[str] = Query(None, description="Filter by dataset feature category"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
) -> DatasetListResponse:
    """Lists imported reference dataset metadata and audit counts."""
    base_query = select(ReferenceDataset)
    if import_status is not None:
        base_query = base_query.where(ReferenceDataset.import_status == import_status)
    if source_provider is not None and source_provider.strip():
        base_query = base_query.where(ReferenceDataset.source_provider == source_provider.strip())
    if feature_category is not None and feature_category.strip():
        base_query = base_query.where(ReferenceDataset.feature_category == feature_category.strip().lower())

    total = db.scalar(select(func.count()).select_from(base_query.subquery())) or 0
    rows = db.scalars(
        base_query.order_by(desc(ReferenceDataset.import_date), desc(ReferenceDataset.id))
        .limit(limit)
        .offset(offset)
    ).all()

    return DatasetListResponse(
        items=[DatasetMetadataResponse.model_validate(row) for row in rows],
        total=total,
        limit=limit,
        offset=offset,
    )


@datasets_router.get(
    "/features",
    response_model=ReferenceFeatureListResponse,
    status_code=status.HTTP_200_OK,
    summary="Query Imported Reference Dataset Features",
    description=(
        "Queries imported reference infrastructure features with optional dataset, "
        "category, source provider, and bounding-box (min_lon,min_lat,max_lon,max_lat) filters."
    ),
)
def list_reference_features(
    dataset_id: Optional[int] = Query(None, description="Filter by parent reference dataset ID"),
    category: Optional[str] = Query(None, description="Filter by infrastructure category"),
    source_provider: Optional[str] = Query(None, description="Filter by dataset source provider"),
    bbox: Optional[str] = Query(
        None,
        description="Bounding box in EPSG:4326: min_lon,min_lat,max_lon,max_lat",
    ),
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
) -> ReferenceFeatureListResponse:
    """Queries imported reference features with spatial and category filtering."""
    parsed_bbox = _parse_optional_bbox(bbox)
    dialect_name = db.get_bind().dialect.name

    base_query = select(ReferenceFeature)
    if dataset_id is not None:
        base_query = base_query.where(ReferenceFeature.dataset_id == dataset_id)
    if category is not None and category.strip():
        base_query = base_query.where(ReferenceFeature.category == category.strip().lower())
    if source_provider is not None and source_provider.strip():
        base_query = base_query.join(
            ReferenceDataset, ReferenceFeature.dataset_id == ReferenceDataset.id
        ).where(ReferenceDataset.source_provider == source_provider.strip())
    if parsed_bbox is not None:
        base_query = apply_bbox_filter(base_query, ReferenceFeature, parsed_bbox, dialect_name)

    count_stmt = select(func.count()).select_from(base_query.subquery())
    total = db.scalar(count_stmt) or 0

    records = db.scalars(
        base_query.options(joinedload(ReferenceFeature.dataset))
        .order_by(ReferenceFeature.id.asc())
        .limit(limit)
        .offset(offset)
    ).all()

    items = [ReferenceFeatureResponse(**_to_reference_feature_dict(r)) for r in records]
    return ReferenceFeatureListResponse(
        items=items,
        total=total,
        limit=limit,
        offset=offset,
    )


@datasets_router.get(
    "/features/nearby",
    response_model=NearbyReferenceFeatureListResponse,
    status_code=status.HTTP_200_OK,
    summary="Search Nearby Reference Dataset Features",
    description=(
        "Finds imported reference infrastructure within `radius_m` meters of a WGS 84 "
        "coordinate, ordered by ascending distance."
    ),
)
def search_nearby_reference_features(
    lat: float = Query(..., ge=-90.0, le=90.0, description="Query latitude in decimal degrees"),
    lon: float = Query(..., ge=-180.0, le=180.0, description="Query longitude in decimal degrees"),
    radius_m: float = Query(1000.0, gt=0.0, le=50000.0, description="Search radius in meters"),
    category: Optional[str] = Query(None, description="Optional category filter"),
    dataset_id: Optional[int] = Query(None, description="Optional parent dataset filter"),
    limit: int = Query(20, ge=1, le=200),
    db: Session = Depends(get_db),
) -> NearbyReferenceFeatureListResponse:
    """Searches nearby reference infrastructure features within radius_m."""
    clean_category = category.strip().lower() if category and category.strip() else None
    pairs = query_nearby_features(
        db,
        ReferenceFeature,
        lat=lat,
        lon=lon,
        radius_m=radius_m,
        limit=limit,
        category=clean_category,
        dataset_id=dataset_id,
    )
    items = [
        NearbyReferenceFeatureResponse(**_to_reference_feature_dict(feat), distance_m=dist)
        for feat, dist in pairs
    ]
    return NearbyReferenceFeatureListResponse(
        query_latitude=lat,
        query_longitude=lon,
        radius_m=radius_m,
        items=items,
        total=len(items),
    )


@datasets_router.get(
    "/export/geojson",
    response_model=ReferenceGeoJSONFeatureCollection,
    status_code=status.HTTP_200_OK,
    summary="Export Imported Reference Features as RFC 7946 GeoJSON",
    description=(
        "Exports imported reference dataset features as GeoJSON with explicit "
        "`data_origin='reference_dataset'` and `cors_verified=false` provenance."
    ),
)
def export_reference_geojson(
    dataset_id: Optional[int] = Query(None, description="Optional dataset ID filter"),
    category: Optional[str] = Query(None, description="Optional category filter"),
    source_provider: Optional[str] = Query(None, description="Optional source provider filter"),
    bbox: Optional[str] = Query(
        None,
        description="Bounding box in EPSG:4326: min_lon,min_lat,max_lon,max_lat",
    ),
    db: Session = Depends(get_db),
) -> ReferenceGeoJSONFeatureCollection:
    """Exports matching reference features as an RFC 7946 FeatureCollection."""
    parsed_bbox = _parse_optional_bbox(bbox)
    dialect_name = db.get_bind().dialect.name

    stmt = select(ReferenceFeature).options(joinedload(ReferenceFeature.dataset))
    if dataset_id is not None:
        stmt = stmt.where(ReferenceFeature.dataset_id == dataset_id)
    if category is not None and category.strip():
        stmt = stmt.where(ReferenceFeature.category == category.strip().lower())
    if source_provider is not None and source_provider.strip():
        stmt = stmt.join(ReferenceDataset, ReferenceFeature.dataset_id == ReferenceDataset.id).where(
            ReferenceDataset.source_provider == source_provider.strip()
        )
    if parsed_bbox is not None:
        stmt = apply_bbox_filter(stmt, ReferenceFeature, parsed_bbox, dialect_name)

    records = db.scalars(stmt.order_by(ReferenceFeature.id.asc())).all()
    geojson_features: List[ReferenceGeoJSONFeature] = []
    for rec in records:
        data = _to_reference_feature_dict(rec)
        geojson_features.append(
            ReferenceGeoJSONFeature(
                id=rec.id,
                geometry=data["geometry"],
                properties=ReferenceGeoJSONFeatureProperties(
                    id=rec.id,
                    dataset_id=data["dataset_id"],
                    dataset_name=data["dataset_name"],
                    source_provider=data["source_provider"],
                    license=data["license"],
                    source_record_id=data["source_record_id"],
                    category=data["category"],
                    name=data["name"],
                    description=data["description"],
                    attributes=data["attributes"],
                    data_origin="reference_dataset",
                    cors_verified=False,
                    created_at=rec.created_at,
                ),
            )
        )

    return ReferenceGeoJSONFeatureCollection(features=geojson_features)


@datasets_router.get(
    "/{dataset_id}",
    response_model=DatasetMetadataResponse,
    status_code=status.HTTP_200_OK,
    summary="Get Reference Dataset Metadata by ID",
)
def get_reference_dataset(
    dataset_id: int,
    db: Session = Depends(get_db),
) -> DatasetMetadataResponse:
    """Retrieves metadata and import counts for a single reference dataset."""
    dataset = db.get(ReferenceDataset, dataset_id)
    if dataset is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Reference dataset with ID {dataset_id} not found.",
        )
    return DatasetMetadataResponse.model_validate(dataset)


@datasets_router.get(
    "/{dataset_id}/errors",
    response_model=DatasetImportErrorListResponse,
    status_code=status.HTTP_200_OK,
    summary="Get Validation and Import Errors for a Dataset",
)
def list_reference_dataset_errors(
    dataset_id: int,
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
) -> DatasetImportErrorListResponse:
    """Returns paginated structured error diagnostics for a reference dataset import."""
    dataset = db.get(ReferenceDataset, dataset_id)
    if dataset is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Reference dataset with ID {dataset_id} not found.",
        )

    base_query = select(DatasetImportError).where(DatasetImportError.dataset_id == dataset_id)
    total = db.scalar(select(func.count()).select_from(base_query.subquery())) or 0
    rows = db.scalars(
        base_query.order_by(DatasetImportError.id.asc()).limit(limit).offset(offset)
    ).all()

    return DatasetImportErrorListResponse(
        dataset_id=dataset_id,
        items=[DatasetImportErrorResponse.model_validate(row) for row in rows],
        total=total,
        limit=limit,
        offset=offset,
    )


@datasets_router.delete(
    "/{dataset_id}",
    status_code=status.HTTP_200_OK,
    summary="Delete a Reference Dataset Import and Its Features",
)
def delete_reference_dataset(
    dataset_id: int,
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Deletes a reference dataset import record along with cascade-linked features and errors."""
    dataset = db.get(ReferenceDataset, dataset_id)
    if dataset is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Reference dataset with ID {dataset_id} not found.",
        )

    db.delete(dataset)
    db.commit()
    return {"deleted": True, "dataset_id": dataset_id}
