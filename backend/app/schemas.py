"""Pydantic Request and Response Schemas.

Defines data contracts and validation models for Phase 1 (Health & Discovery)
and Phase 2 (Infrastructure Submissions, Public Features, GeoJSON Export, and Database Health).
"""

from datetime import datetime, timezone
from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.models import (
    DatasetFormat,
    DatasetImportStatus,
    FeatureCategory,
    PositioningMethod,
    SubmissionStatus,
    VerificationStatus,
)


# ====================================================================
# Phase 1: Health & Root Discovery Schemas
# ====================================================================

class HealthResponse(BaseModel):
    """Schema returned by the GET /health endpoint."""
    status: str = Field(default="healthy", description="Current health status of the API service")
    service: str = Field(..., description="Name of the service reporting status")
    version: str = Field(..., description="Semantic version of the application")
    environment: str = Field(..., description="Current runtime environment")
    timestamp: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        description="UTC timestamp when the health check was evaluated",
    )


class RootResponse(BaseModel):
    """Schema returned by the GET / root endpoint."""
    message: str = Field(..., description="Welcome greeting message")
    service: str = Field(..., description="Service title")
    version: str = Field(..., description="API version")
    docs_url: str = Field(..., description="URL path to interactive Swagger UI documentation")
    openapi_url: str = Field(..., description="URL path to OpenAPI schema JSON")
    health_url: str = Field(..., description="URL path to health check endpoint")


# ====================================================================
# Phase 2: Database Health Schema
# ====================================================================

class DatabaseHealthResponse(BaseModel):
    """Schema returned by the GET /api/health/database endpoint."""
    status: str = Field(..., description="'healthy' if connected, 'unavailable' otherwise")
    connected: bool = Field(..., description="True if database responds to ping")
    database_type: str = Field(..., description="Dialect name (e.g., postgresql, sqlite, unconfigured)")
    message: str = Field(..., description="Summary status message (never exposes secrets or hostnames)")
    timestamp: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        description="UTC timestamp of the connection check",
    )


# ====================================================================
# Phase 2 & Phase 3.1: Infrastructure Submission Schemas
# ====================================================================

class FeatureCreateRequest(BaseModel):
    """Request payload for submitting a new infrastructure location.

    Note: Review status is NEVER accepted from clients. The server unconditionally
    enforces that all new submissions enter 'pending_review'.
    """
    category: FeatureCategory = Field(
        ...,
        description="Category of infrastructure: road, school, hospital, park, water_point, utility",
    )
    name: str = Field(
        ...,
        min_length=1,
        max_length=200,
        description="Name or title of the infrastructure item",
    )
    description: Optional[str] = Field(
        None,
        max_length=2000,
        description="Optional detailed description or observations",
    )
    latitude: float = Field(
        ...,
        ge=-90.0,
        le=90.0,
        description="Latitude in decimal degrees (-90.0 to 90.0, WGS 84)",
    )
    longitude: float = Field(
        ...,
        ge=-180.0,
        le=180.0,
        description="Longitude in decimal degrees (-180.0 to 180.0, WGS 84)",
    )
    positioning_method: PositioningMethod = Field(
        ...,
        description="Method used: browser_gps, manual_placement, external_gnss, or cors_rtk",
    )
    device_accuracy: Optional[float] = Field(
        None,
        ge=0.0,
        description="Device-reported accuracy in meters (>= 0.0)",
    )
    device_reported_accuracy_m: Optional[float] = Field(
        None,
        ge=0.0,
        description="Alias for device_accuracy in meters (>= 0.0)",
    )
    collected_at: Optional[datetime] = Field(
        None,
        description="Optional UTC timestamp when coordinates were acquired on device",
    )
    raw_nmea_payload: Optional[str] = Field(
        None,
        max_length=2048,
        description="Optional raw NMEA 0183 sentence for hardware telemetry verification",
    )
    gnss_fix_quality: Optional[int] = Field(
        None,
        ge=0,
        le=8,
        description="Optional NMEA fix quality (0=Invalid, 1=Autonomous, 2=DGPS, 4=RTK Fixed, 5=RTK Float)",
    )
    satellite_count: Optional[int] = Field(
        None,
        ge=0,
        description="Optional active satellite count",
    )
    hdop: Optional[float] = Field(
        None,
        ge=0.0,
        description="Optional Horizontal Dilution of Precision",
    )
    pdop: Optional[float] = Field(
        None,
        ge=0.0,
        description="Optional Position Dilution of Precision",
    )
    receiver_model: Optional[str] = Field(
        None,
        max_length=100,
        description="Optional receiver hardware model (e.g. u-blox ZED-F9P)",
    )
    correction_source: Optional[str] = Field(
        None,
        max_length=100,
        description="Optional claimed correction source (e.g. Survey of India CORS)",
    )

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "example": {
                "category": "school",
                "name": "Community High School",
                "description": "Primary building entrance near main gate",
                "latitude": 28.6139,
                "longitude": 77.2090,
                "positioning_method": "browser_gps",
                "device_accuracy": 6.5,
                "collected_at": "2026-10-28T12:00:00Z",
            }
        },
    )


class FeatureSubmissionResponse(BaseModel):
    """Response returned after a feature is submitted, confirming pending review status."""
    id: int
    category: FeatureCategory
    name: str
    description: Optional[str]
    latitude: float
    longitude: float
    positioning_method: PositioningMethod
    device_accuracy: Optional[float]
    device_reported_accuracy_m: Optional[float] = None
    collected_at: Optional[datetime]
    raw_nmea_payload: Optional[str] = None
    gnss_fix_quality: Optional[int] = None
    satellite_count: Optional[int] = None
    hdop: Optional[float] = None
    pdop: Optional[float] = None
    receiver_model: Optional[str] = None
    correction_source: Optional[str] = None
    verification_status: VerificationStatus = VerificationStatus.UNVERIFIED
    independent_error_m: Optional[float] = None
    status: SubmissionStatus = SubmissionStatus.PENDING_REVIEW
    created_at: datetime
    updated_at: datetime
    cors_verified: bool = Field(
        default=False,
        description="CORS verification indicator. Browser GPS and manual placement are uncorrected. "
                    "External GNSS records are unverified until verified against CORS base stations.",
    )
    message: str = Field(
        default="Submission received successfully and queued as Pending Review for moderator verification.",
        description="Status message for submitter",
    )

    model_config = ConfigDict(from_attributes=True)


class PublicFeatureResponse(BaseModel):
    """Publicly visible infrastructure feature response (approved features only)."""
    id: int
    category: FeatureCategory
    name: str
    description: Optional[str]
    latitude: float
    longitude: float
    positioning_method: PositioningMethod
    device_accuracy: Optional[float]
    device_reported_accuracy_m: Optional[float] = None
    gnss_fix_quality: Optional[int] = None
    satellite_count: Optional[int] = None
    hdop: Optional[float] = None
    pdop: Optional[float] = None
    verification_status: VerificationStatus = VerificationStatus.UNVERIFIED
    cors_verified: bool = False
    collected_at: Optional[datetime]
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class PublicFeatureListResponse(BaseModel):
    """Paginated list of approved public infrastructure features."""
    items: List[PublicFeatureResponse]
    total: int
    limit: int
    offset: int


# ====================================================================
# Phase 2: GeoJSON Export Schemas (RFC 7946 Standard)
# ====================================================================

class GeoJSONPointGeometry(BaseModel):
    """GeoJSON Point Geometry.

    CRITICAL: GeoJSON standard specifies coordinates in [longitude, latitude] order.
    """
    type: Literal["Point"] = "Point"
    coordinates: List[float] = Field(
        ...,
        min_length=2,
        max_length=2,
        description="Coordinates in [longitude, latitude] order (RFC 7946)",
    )

    @field_validator("coordinates")
    @classmethod
    def validate_coordinates(cls, v: List[float]) -> List[float]:
        lon, lat = v[0], v[1]
        if not (-180.0 <= lon <= 180.0):
            raise ValueError(f"Longitude must be between -180.0 and 180.0; received {lon}")
        if not (-90.0 <= lat <= 90.0):
            raise ValueError(f"Latitude must be between -90.0 and 90.0; received {lat}")
        return v


class GeoJSONFeatureProperties(BaseModel):
    """Properties payload for an approved public feature in GeoJSON."""
    id: int
    category: str
    name: str
    description: Optional[str] = None
    positioning_method: str
    device_accuracy: Optional[float] = None
    device_reported_accuracy_m: Optional[float] = None
    gnss_fix_quality: Optional[int] = None
    satellite_count: Optional[int] = None
    hdop: Optional[float] = None
    pdop: Optional[float] = None
    verification_status: str = "unverified"
    cors_verified: bool = False
    collected_at: Optional[datetime] = None
    created_at: datetime


class GeoJSONFeature(BaseModel):
    """Single GeoJSON Feature."""
    type: Literal["Feature"] = "Feature"
    id: int
    geometry: GeoJSONPointGeometry
    properties: GeoJSONFeatureProperties


class GeoJSONFeatureCollection(BaseModel):
    """GeoJSON FeatureCollection representing approved public infrastructure."""
    type: Literal["FeatureCollection"] = "FeatureCollection"
    crs: Dict[str, Any] = Field(
        default_factory=lambda: {
            "type": "name",
            "properties": {"name": "urn:ogc:def:crs:OGC:1.3:CRS84"},
        },
        description="WGS 84 coordinate reference system declaration",
    )
    features: List[GeoJSONFeature]


# ====================================================================
# Phase 3.1: NMEA 0183 Telemetry Schemas
# ====================================================================

class NMEAParseRequest(BaseModel):
    """Request payload for parsing and validating raw NMEA 0183 sentences."""
    raw_nmea: str = Field(
        ...,
        min_length=1,
        max_length=2048,
        description="Raw NMEA 0183 sentence (e.g. $GNGGA, $GPGGA, $GNRMC) with leading $ and *hh checksum",
    )

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "example": {
                "raw_nmea": "$GNGGA,123519.00,2836.8340,N,07712.5400,E,1,08,0.9,215.0,M,,,,*29"
            }
        },
    )


class NMEAParseResponse(BaseModel):
    """Response returned after parsing an NMEA 0183 sentence."""
    is_valid: bool = Field(..., description="True if sentence passed checksum and syntax validation")
    talker_id: Optional[str] = Field(None, description="Talker ID (e.g. GN, GP, GL, GA)")
    sentence_type: Optional[str] = Field(None, description="Sentence formatter (e.g. GGA, RMC)")
    latitude: Optional[float] = Field(None, description="Latitude in decimal degrees (WGS 84, -90.0 to 90.0)")
    longitude: Optional[float] = Field(None, description="Longitude in decimal degrees (WGS 84, -180.0 to 180.0)")
    altitude_m: Optional[float] = Field(None, description="Antenna altitude above mean sea level in meters")
    gnss_fix_quality: Optional[int] = Field(None, description="GGA fix quality indicator (0=Invalid, 1=Autonomous, 2=DGPS, 4=RTK Fixed, 5=RTK Float)")
    fix_quality_description: Optional[str] = Field(None, description="Human-readable fix quality description")
    satellite_count: Optional[int] = Field(None, description="Number of satellites in active solution")
    hdop: Optional[float] = Field(None, description="Horizontal Dilution of Precision")
    utc_time: Optional[str] = Field(None, description="UTC time of position fix (hh:mm:ss)")
    geoidal_separation_m: Optional[float] = Field(None, description="Geoidal separation in meters")
    age_of_diff_corr_s: Optional[float] = Field(None, description="Age of differential corrections in seconds")
    diff_station_id: Optional[str] = Field(None, description="Differential reference station ID")
    cors_verified: bool = Field(default=False, description="Always False. Telemetry parsing alone does not establish CORS verification.")
    raw_sentence: str = Field(..., description="Sanitized raw NMEA sentence")


# ====================================================================
# Dataset-Readiness & Spatial Query Schemas
# ====================================================================


class DatasetFormatInfo(BaseModel):
    """Describes a dataset format adapter registered in the ingestion pipeline."""
    format: DatasetFormat
    extensions: List[str]
    ready: bool
    description: str
    readiness_note: str


class DatasetFormatsResponse(BaseModel):
    """Supported ingestion formats and accepted coordinate reference systems."""
    formats: List[DatasetFormatInfo]
    supported_crs: List[str] = Field(
        default_factory=lambda: ["EPSG:4326", "OGC:CRS84"],
        description="Coordinate reference systems accepted without external reprojection drivers",
    )


class DatasetImportRequest(BaseModel):
    """Request payload for ingesting an external reference dataset."""
    dataset_name: str = Field(..., min_length=1, max_length=200)
    source_provider: str = Field(..., min_length=1, max_length=200)
    license: str = Field(..., min_length=1, max_length=150)
    original_file_name: str = Field(..., min_length=1, max_length=255)
    coordinate_reference_system: str = Field(
        default="EPSG:4326",
        min_length=1,
        max_length=64,
        description="Source dataset coordinate reference system (must resolve to WGS 84 / EPSG:4326)",
    )
    feature_category: Optional[str] = Field(
        default=None,
        max_length=100,
        description="Optional default category for records lacking an explicit category attribute (or 'mixed')",
    )
    source_format: Optional[DatasetFormat] = Field(
        default=None,
        description="Optional explicit format override (geojson, csv, shapefile, geopackage)",
    )
    content: Optional[str] = Field(
        default=None,
        description="Raw UTF-8 file text (GeoJSON or CSV)",
    )
    content_base64: Optional[str] = Field(
        default=None,
        description="Base64-encoded file bytes (for binary containers or UTF-8 files)",
    )
    geojson_data: Optional[Dict[str, Any]] = Field(
        default=None,
        description="Inline parsed GeoJSON FeatureCollection or Feature object",
    )
    field_mapping: Optional[Dict[str, str]] = Field(
        default=None,
        description="Optional mapping from canonical fields (name, category, description, latitude, longitude, wkt, source_record_id) to source column/property names",
    )
    deduplicate: bool = Field(
        default=True,
        description="Reject duplicate records within the batch or already imported from the same source_provider",
    )

    model_config = ConfigDict(extra="forbid")

    @field_validator("dataset_name", "source_provider", "license", "original_file_name", "coordinate_reference_system")
    @classmethod
    def check_non_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Field cannot be blank or whitespace-only.")
        return value.strip()

    @model_validator(mode="after")
    def validate_single_payload_source(self) -> "DatasetImportRequest":
        supplied = [
            self.content is not None,
            self.content_base64 is not None,
            self.geojson_data is not None,
        ]
        if sum(supplied) != 1:
            raise ValueError(
                "Provide exactly one payload source: 'content', 'content_base64', or 'geojson_data'."
            )
        return self


class DatasetImportErrorResponse(BaseModel):
    """Structured error entry from dataset ingestion."""
    id: int
    dataset_id: int
    row_number: Optional[int] = None
    source_record_id: Optional[str] = None
    error_code: str
    error_message: str
    raw_snippet: Optional[str] = None
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class DatasetImportErrorListResponse(BaseModel):
    """Paginated list of errors recorded for a dataset import."""
    dataset_id: int
    items: List[DatasetImportErrorResponse]
    total: int
    limit: int
    offset: int


class DatasetMetadataResponse(BaseModel):
    """Full metadata and import outcome for a reference dataset."""
    id: int
    dataset_name: str
    source_provider: str
    license: str
    import_date: datetime
    original_file_name: str
    source_format: DatasetFormat
    coordinate_reference_system: str
    feature_category: Optional[str] = None
    import_status: DatasetImportStatus
    imported_count: int
    rejected_count: int
    total_records: int
    file_checksum_sha256: Optional[str] = None
    error_summary: Optional[str] = None
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class DatasetImportResultResponse(BaseModel):
    """Response returned immediately after a dataset import run."""
    dataset: DatasetMetadataResponse
    errors: List[DatasetImportErrorResponse] = Field(default_factory=list)


class DatasetListResponse(BaseModel):
    """Paginated dataset import history response."""
    items: List[DatasetMetadataResponse]
    total: int
    limit: int
    offset: int


class ReferenceFeatureResponse(BaseModel):
    """Single imported reference dataset feature with explicit source provenance."""
    id: int
    dataset_id: int
    dataset_name: str
    source_provider: str
    license: str
    source_record_id: Optional[str] = None
    category: str
    name: str
    description: Optional[str] = None
    geometry_type: str
    latitude: float
    longitude: float
    geometry: Dict[str, Any]
    attributes: Dict[str, Any] = Field(default_factory=dict)
    data_origin: Literal["reference_dataset"] = "reference_dataset"
    cors_verified: Literal[False] = Field(
        default=False,
        description="Always False. External reference datasets are never CORS-verified GNSS observations.",
    )
    created_at: datetime


class ReferenceFeatureListResponse(BaseModel):
    """Paginated list of reference dataset features."""
    items: List[ReferenceFeatureResponse]
    total: int
    limit: int
    offset: int


class NearbyReferenceFeatureResponse(ReferenceFeatureResponse):
    """Reference dataset feature with computed distance in meters."""
    distance_m: float = Field(..., ge=0.0, description="Geodetic distance from query coordinate in meters")


class NearbyReferenceFeatureListResponse(BaseModel):
    """Nearby search results across imported reference features."""
    query_latitude: float
    query_longitude: float
    radius_m: float
    items: List[NearbyReferenceFeatureResponse]
    total: int


class NearbyPublicFeatureResponse(PublicFeatureResponse):
    """Approved community feature with computed distance in meters."""
    distance_m: float = Field(..., ge=0.0, description="Geodetic distance from query coordinate in meters")


class NearbyPublicFeatureListResponse(BaseModel):
    """Nearby search results across approved community-submitted features."""
    query_latitude: float
    query_longitude: float
    radius_m: float
    items: List[NearbyPublicFeatureResponse]
    total: int


class ReferenceGeoJSONFeatureProperties(BaseModel):
    """GeoJSON properties for a reference dataset feature preserving external provenance."""
    id: int
    dataset_id: int
    dataset_name: str
    source_provider: str
    license: str
    source_record_id: Optional[str] = None
    category: str
    name: str
    description: Optional[str] = None
    attributes: Dict[str, Any] = Field(default_factory=dict)
    data_origin: Literal["reference_dataset"] = "reference_dataset"
    cors_verified: Literal[False] = False
    created_at: datetime


class ReferenceGeoJSONFeature(BaseModel):
    """Single GeoJSON Feature representing an imported reference record."""
    type: Literal["Feature"] = "Feature"
    id: int
    geometry: Dict[str, Any]
    properties: ReferenceGeoJSONFeatureProperties


class ReferenceGeoJSONFeatureCollection(BaseModel):
    """RFC 7946 GeoJSON FeatureCollection for reference dataset features."""
    type: Literal["FeatureCollection"] = "FeatureCollection"
    crs: Dict[str, Any] = Field(
        default_factory=lambda: {
            "type": "name",
            "properties": {"name": "urn:ogc:def:crs:OGC:1.3:CRS84"},
        }
    )
    features: List[ReferenceGeoJSONFeature]
