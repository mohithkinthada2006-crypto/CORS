"""API Route Handlers.

Provides:
- Health and operational status endpoints (/health, /api/health/database).
- Public infrastructure features endpoints (GET /api/features, GET /api/features/{id}).
- Infrastructure submission endpoint (POST /api/features).
- Standard GeoJSON export endpoint (GET /api/export/geojson).
"""

from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import desc, func, select
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.database import check_database_connection, get_db
from app.dataset_routes import datasets_router
from app.models import FeatureCategory, InfrastructureFeature, SubmissionStatus, VerificationStatus
from app.positioning import parse_nmea_payload
from app.schemas import (
    DatabaseHealthResponse,
    FeatureCreateRequest,
    FeatureSubmissionResponse,
    GeoJSONFeature,
    GeoJSONFeatureCollection,
    GeoJSONFeatureProperties,
    GeoJSONPointGeometry,
    HealthResponse,
    NearbyPublicFeatureListResponse,
    NearbyPublicFeatureResponse,
    NMEAParseRequest,
    NMEAParseResponse,
    PublicFeatureListResponse,
    PublicFeatureResponse,
)
from app.spatial import apply_bbox_filter, parse_bbox, query_nearby_features

# --------------------------------------------------------------------
# Health & Status Router
# --------------------------------------------------------------------
health_router = APIRouter(tags=["Health & Status"])


@health_router.get(
    "/health",
    response_model=HealthResponse,
    status_code=status.HTTP_200_OK,
    summary="Service Health Check",
    description="Returns operational health of the FastAPI backend application.",
)
def get_service_health(settings: Settings = Depends(get_settings)) -> HealthResponse:
    """Returns basic service health status without touching the database."""
    return HealthResponse(
        status="healthy",
        service=settings.PROJECT_NAME,
        version=settings.VERSION,
        environment=settings.ENVIRONMENT,
    )


# --------------------------------------------------------------------
# Features and Geospatial Router (Prefix: /api)
# --------------------------------------------------------------------
api_router = APIRouter(prefix="/api")


@api_router.get(
    "/health/database",
    response_model=DatabaseHealthResponse,
    status_code=status.HTTP_200_OK,
    tags=["Health & Status"],
    summary="Database Connectivity Health",
    description=(
        "Safely verifies database connectivity by issuing a test ping. "
        "Never exposes database passwords, usernames, or sensitive hostnames."
    ),
)
def get_database_health() -> DatabaseHealthResponse:
    """Checks database availability and returns status."""
    is_connected, msg, db_type = check_database_connection()
    return DatabaseHealthResponse(
        status="healthy" if is_connected else "unavailable",
        connected=is_connected,
        database_type=db_type,
        message=msg,
    )


@api_router.post(
    "/positioning/parse-nmea",
    response_model=NMEAParseResponse,
    status_code=status.HTTP_200_OK,
    tags=["Positioning & Telemetry"],
    summary="Parse and Validate NMEA 0183 Telemetry",
    description=(
        "Parses a raw NMEA 0183 sentence (e.g. $GNGGA, $GPGGA, $GNRMC), validates its 8-bit XOR checksum, "
        "and extracts geographic coordinates, fix quality, satellite count, and dilution of precision metrics. "
        "Rejects invalid checksums and malformed sentences with HTTP 422. "
        "Does not persist any database feature record. "
        "Note: Telemetry parsing alone never establishes CORS verification."
    ),
)
def parse_nmea_telemetry(payload: NMEAParseRequest) -> NMEAParseResponse:
    """Parses and validates NMEA 0183 telemetry without saving to database."""
    result = parse_nmea_payload(payload.raw_nmea)

    if not result.is_valid:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=result.error_message or "Invalid or malformed NMEA sentence.",
        )

    return NMEAParseResponse(
        is_valid=result.is_valid,
        talker_id=result.talker_id,
        sentence_type=result.sentence_type,
        latitude=result.latitude,
        longitude=result.longitude,
        altitude_m=result.altitude_m,
        gnss_fix_quality=result.gnss_fix_quality,
        fix_quality_description=result.fix_quality_description,
        satellite_count=result.satellite_count,
        hdop=result.hdop,
        utc_time=result.utc_time,
        geoidal_separation_m=result.geoidal_separation_m,
        age_of_diff_corr_s=result.age_of_diff_corr_s,
        diff_station_id=result.diff_station_id,
        cors_verified=False,
        raw_sentence=result.raw_sentence,
    )


@api_router.post(
    "/features",
    response_model=FeatureSubmissionResponse,
    status_code=status.HTTP_201_CREATED,
    tags=["Infrastructure Submissions"],
    summary="Submit New Infrastructure Location",
    description=(
        "Submits a new infrastructure item (school, road point, hospital, park, water point, utility). "
        "The submission unconditionally enters 'pending_review' status on the server. "
        "Positioning metadata, device accuracy, and collection timestamp are captured. "
        "Note: Browser GPS is unaugmented and not CORS-corrected."
    ),
)
def create_feature_submission(
    payload: FeatureCreateRequest,
    db: Session = Depends(get_db),
) -> FeatureSubmissionResponse:
    """Creates a new infrastructure submission in pending_review status."""
    point_wkt = InfrastructureFeature.point_wkt(payload.longitude, payload.latitude)

    # Resolve device accuracy (supporting device_reported_accuracy_m alias)
    accuracy = payload.device_accuracy
    if accuracy is None and payload.device_reported_accuracy_m is not None:
        accuracy = payload.device_reported_accuracy_m

    feature_latitude = payload.latitude
    feature_longitude = payload.longitude

    # Process raw NMEA telemetry if supplied
    gnss_fix_quality = payload.gnss_fix_quality
    satellite_count = payload.satellite_count
    hdop = payload.hdop
    verification_status = VerificationStatus.UNVERIFIED

    if payload.raw_nmea_payload:
        nmea_res = parse_nmea_payload(payload.raw_nmea_payload)
        if not nmea_res.is_valid:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"Invalid raw_nmea_payload: {nmea_res.error_message}",
            )

        if nmea_res.latitude is None or nmea_res.longitude is None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Invalid raw_nmea_payload: sentence contains no valid coordinate fix.",
            )

        # Coordinate integrity check: prevent feature from storing a location inconsistent with parsed telemetry.
        # Tolerance of 0.0001 deg (~11m at equator) accommodates float rounding from degree-minute conversions.
        lat_diff = abs(payload.latitude - nmea_res.latitude)
        lon_diff = abs(payload.longitude - nmea_res.longitude)
        if lat_diff > 0.0001 or lon_diff > 0.0001:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=(
                    f"Coordinate conflict: submitted coordinates ({payload.latitude}, {payload.longitude}) "
                    f"do not match parsed NMEA telemetry ({nmea_res.latitude:.6f}, {nmea_res.longitude:.6f})."
                ),
            )

        # Synchronize authoritative coordinates directly from parsed telemetry
        feature_latitude = nmea_res.latitude
        feature_longitude = nmea_res.longitude
        verification_status = VerificationStatus.TELEMETRY_VERIFIED

        # Extract telemetry fields directly from server-verified NMEA
        gnss_fix_quality = nmea_res.gnss_fix_quality
        satellite_count = nmea_res.satellite_count
        hdop = nmea_res.hdop

    point_wkt = InfrastructureFeature.point_wkt(feature_longitude, feature_latitude)

    new_feature = InfrastructureFeature(
        category=payload.category,
        name=payload.name.strip(),
        description=payload.description.strip() if payload.description else None,
        latitude=feature_latitude,
        longitude=feature_longitude,
        geom=point_wkt,
        positioning_method=payload.positioning_method,
        device_accuracy=accuracy,
        collected_at=payload.collected_at,
        raw_nmea_payload=payload.raw_nmea_payload,
        gnss_fix_quality=gnss_fix_quality,
        satellite_count=satellite_count,
        hdop=hdop,
        pdop=payload.pdop,
        receiver_model=payload.receiver_model,
        correction_source=payload.correction_source,
        verification_status=verification_status,
        independent_error_m=None,  # Never accepted from untrusted clients on creation
        cors_verified=False,  # Unconditional server enforcement
        status=SubmissionStatus.PENDING_REVIEW,
    )

    db.add(new_feature)
    db.commit()
    db.refresh(new_feature)

    return FeatureSubmissionResponse(
        id=new_feature.id,
        category=new_feature.category,
        name=new_feature.name,
        description=new_feature.description,
        latitude=new_feature.latitude,
        longitude=new_feature.longitude,
        positioning_method=new_feature.positioning_method,
        device_accuracy=new_feature.device_accuracy,
        device_reported_accuracy_m=new_feature.device_accuracy,
        collected_at=new_feature.collected_at,
        raw_nmea_payload=new_feature.raw_nmea_payload,
        gnss_fix_quality=new_feature.gnss_fix_quality,
        satellite_count=new_feature.satellite_count,
        hdop=new_feature.hdop,
        pdop=new_feature.pdop,
        receiver_model=new_feature.receiver_model,
        correction_source=new_feature.correction_source,
        verification_status=new_feature.verification_status,
        independent_error_m=new_feature.independent_error_m,
        status=new_feature.status,
        created_at=new_feature.created_at,
        updated_at=new_feature.updated_at,
        cors_verified=False,
    )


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


def _to_public_feature_dict(r: InfrastructureFeature) -> dict:
    return {
        "id": r.id,
        "category": r.category,
        "name": r.name,
        "description": r.description,
        "latitude": r.latitude,
        "longitude": r.longitude,
        "positioning_method": r.positioning_method,
        "device_accuracy": r.device_accuracy,
        "device_reported_accuracy_m": r.device_accuracy,
        "gnss_fix_quality": r.gnss_fix_quality,
        "satellite_count": r.satellite_count,
        "hdop": r.hdop,
        "pdop": r.pdop,
        "verification_status": r.verification_status,
        "cors_verified": r.cors_verified,
        "collected_at": r.collected_at,
        "created_at": r.created_at,
    }


@api_router.get(
    "/features",
    response_model=PublicFeatureListResponse,
    status_code=status.HTTP_200_OK,
    tags=["Public Features"],
    summary="List Approved Public Features",
    description=(
        "Retrieves a paginated list of approved infrastructure features for public map display. "
        "Pending and rejected submissions are strictly excluded."
    ),
)
def list_public_features(
    category: Optional[FeatureCategory] = Query(None, description="Optional category filter"),
    bbox: Optional[str] = Query(
        None,
        description="Optional bounding box filter in EPSG:4326: min_lon,min_lat,max_lon,max_lat",
    ),
    limit: int = Query(50, ge=1, le=200, description="Maximum number of features to return"),
    offset: int = Query(0, ge=0, description="Offset for pagination"),
    db: Session = Depends(get_db),
) -> PublicFeatureListResponse:
    """Lists approved features with pagination, category, and optional bounding-box filtering."""
    parsed_bbox = _parse_optional_bbox(bbox)
    base_query = select(InfrastructureFeature).where(
        InfrastructureFeature.status == SubmissionStatus.APPROVED
    )

    if category is not None:
        base_query = base_query.where(InfrastructureFeature.category == category)

    if parsed_bbox is not None:
        dialect_name = db.get_bind().dialect.name
        base_query = apply_bbox_filter(base_query, InfrastructureFeature, parsed_bbox, dialect_name)

    # Count total matching approved items
    count_query = select(func.count()).select_from(base_query.subquery())
    total = db.scalar(count_query) or 0

    # Retrieve page
    stmt = base_query.order_by(desc(InfrastructureFeature.created_at)).limit(limit).offset(offset)
    records = db.scalars(stmt).all()

    items = [PublicFeatureResponse(**_to_public_feature_dict(r)) for r in records]

    return PublicFeatureListResponse(
        items=items,
        total=total,
        limit=limit,
        offset=offset,
    )


@api_router.get(
    "/features/nearby",
    response_model=NearbyPublicFeatureListResponse,
    status_code=status.HTTP_200_OK,
    tags=["Public Features"],
    summary="Search Nearby Approved Community Features",
    description=(
        "Finds approved community-submitted infrastructure within `radius_m` meters "
        "of a WGS 84 coordinate, ordered by ascending distance."
    ),
)
def search_nearby_public_features(
    lat: float = Query(..., ge=-90.0, le=90.0, description="Query latitude in decimal degrees"),
    lon: float = Query(..., ge=-180.0, le=180.0, description="Query longitude in decimal degrees"),
    radius_m: float = Query(1000.0, gt=0.0, le=50000.0, description="Search radius in meters"),
    category: Optional[FeatureCategory] = Query(None, description="Optional category filter"),
    limit: int = Query(20, ge=1, le=200),
    db: Session = Depends(get_db),
) -> NearbyPublicFeatureListResponse:
    """Searches nearby approved community features within radius_m."""
    pairs = query_nearby_features(
        db,
        InfrastructureFeature,
        lat=lat,
        lon=lon,
        radius_m=radius_m,
        limit=limit,
        category=category,
        approved_only=True,
    )
    items = [
        NearbyPublicFeatureResponse(**_to_public_feature_dict(feat), distance_m=dist)
        for feat, dist in pairs
    ]
    return NearbyPublicFeatureListResponse(
        query_latitude=lat,
        query_longitude=lon,
        radius_m=radius_m,
        items=items,
        total=len(items),
    )


@api_router.get(
    "/features/{feature_id}",
    response_model=PublicFeatureResponse,
    status_code=status.HTTP_200_OK,
    tags=["Public Features"],
    summary="Get Approved Public Feature by ID",
    description=(
        "Retrieves a single approved feature by its ID. "
        "Returns 404 if the record does not exist or if it has not been approved."
    ),
)
def get_public_feature(
    feature_id: int,
    db: Session = Depends(get_db),
) -> PublicFeatureResponse:
    """Retrieves an approved feature by ID. Hides unapproved or non-existent features."""
    stmt = select(InfrastructureFeature).where(
        InfrastructureFeature.id == feature_id,
        InfrastructureFeature.status == SubmissionStatus.APPROVED,
    )
    feature = db.scalar(stmt)

    if feature is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Approved feature with ID {feature_id} not found",
        )

    return PublicFeatureResponse(**_to_public_feature_dict(feature))


@api_router.get(
    "/export/geojson",
    response_model=GeoJSONFeatureCollection,
    status_code=status.HTTP_200_OK,
    tags=["Geospatial Export"],
    summary="Export Approved Features as GeoJSON",
    description=(
        "Exports all approved infrastructure features in standard RFC 7946 GeoJSON format. "
        "Coordinates are formatted strictly as [longitude, latitude] in EPSG:4326. "
        "Pending and rejected records are excluded."
    ),
)
def export_geojson(
    category: Optional[FeatureCategory] = Query(None, description="Optional category filter"),
    bbox: Optional[str] = Query(
        None,
        description="Optional bounding box filter in EPSG:4326: min_lon,min_lat,max_lon,max_lat",
    ),
    db: Session = Depends(get_db),
) -> GeoJSONFeatureCollection:
    """Exports approved features as a standard GeoJSON FeatureCollection."""
    parsed_bbox = _parse_optional_bbox(bbox)
    query = select(InfrastructureFeature).where(
        InfrastructureFeature.status == SubmissionStatus.APPROVED
    )

    if category is not None:
        query = query.where(InfrastructureFeature.category == category)

    if parsed_bbox is not None:
        dialect_name = db.get_bind().dialect.name
        query = apply_bbox_filter(query, InfrastructureFeature, parsed_bbox, dialect_name)

    query = query.order_by(InfrastructureFeature.id)
    records = db.scalars(query).all()

    features: list[GeoJSONFeature] = []
    for r in records:
        features.append(
            GeoJSONFeature(
                id=r.id,
                geometry=GeoJSONPointGeometry(
                    type="Point",
                    # RFC 7946 GeoJSON coordinate order: [longitude, latitude]
                    coordinates=[r.longitude, r.latitude],
                ),
                properties=GeoJSONFeatureProperties(
                    id=r.id,
                    category=r.category.value,
                    name=r.name,
                    description=r.description,
                    positioning_method=r.positioning_method.value,
                    device_accuracy=r.device_accuracy,
                    device_reported_accuracy_m=r.device_accuracy,
                    gnss_fix_quality=r.gnss_fix_quality,
                    satellite_count=r.satellite_count,
                    hdop=r.hdop,
                    pdop=r.pdop,
                    verification_status=r.verification_status.value,
                    cors_verified=r.cors_verified,
                    collected_at=r.collected_at,
                    created_at=r.created_at,
                ),
            )
        )

    return GeoJSONFeatureCollection(
        type="FeatureCollection",
        crs={
            "type": "name",
            "properties": {"name": "urn:ogc:def:crs:OGC:1.3:CRS84"},
        },
        features=features,
    )


api_router.include_router(datasets_router)
