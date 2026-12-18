"""SQLAlchemy Database Models for Infrastructure Submissions.

Implements spatial data modeling for crowdsourced infrastructure records
with positioning provenance and moderation status.

Coordinate Reference System (CRS):
    EPSG:4326 (WGS 84 standard geographic coordinate system).
    Coordinates are stored as:
    - `longitude`: X-coordinate, range [-180.0, 180.0]
    - `latitude`: Y-coordinate, range [-90.0, 90.0]
    - `geom`: PostGIS Geometry(POINT, 4326) formatted in WKT as 'POINT(lon lat)'
"""

from datetime import datetime, timezone
import enum
from typing import Optional

from geoalchemy2 import Geometry
from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    Enum as SAEnum,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    TypeDecorator,
    UniqueConstraint,
)
from sqlalchemy.orm import relationship, synonym

from app.database import Base


def _enum_values(enum_cls):
    """Persist enum string values (lowercase) rather than Python member names."""
    return [member.value for member in enum_cls]


class FeatureCategory(str, enum.Enum):
    """Supported infrastructure feature categories."""
    ROAD = "road"
    SCHOOL = "school"
    HOSPITAL = "hospital"
    PARK = "park"
    WATER_POINT = "water_point"
    UTILITY = "utility"


class PositioningMethod(str, enum.Enum):
    """Positioning acquisition methods."""
    BROWSER_GPS = "browser_gps"
    MANUAL_PLACEMENT = "manual_placement"
    EXTERNAL_GNSS = "external_gnss"
    CORS_RTK = "cors_rtk"
    # Backward compatibility alias for Phase 2 records and clients
    CORS_GNSS = "cors_gnss"


class VerificationStatus(str, enum.Enum):
    """Positioning verification and audit status."""
    UNVERIFIED = "unverified"
    TELEMETRY_VERIFIED = "telemetry_verified"
    BENCHMARK_VERIFIED = "benchmark_verified"
    REJECTED = "rejected"


class SubmissionStatus(str, enum.Enum):
    """Lifecycle status of an infrastructure submission."""
    PENDING_REVIEW = "pending_review"
    APPROVED = "approved"
    REJECTED = "rejected"
    CHANGES_REQUESTED = "changes_requested"


class SpatialPoint(TypeDecorator):
    """TypeDecorator providing PostGIS Geometry('POINT', 4326) on PostgreSQL,

    and falling back cleanly to Text (WKT format) on SQLite during lightweight unit testing.
    """
    impl = Text
    cache_ok = True

    def load_dialect_impl(self, dialect):
        if dialect.name == "postgresql":
            return dialect.type_descriptor(Geometry(geometry_type="POINT", srid=4326))
        return dialect.type_descriptor(Text())


class InfrastructureFeature(Base):
    """SQLAlchemy model representing an infrastructure feature submission."""

    __tablename__ = "infrastructure_features"

    id = Column(Integer, primary_key=True, index=True, autoincrement=True)

    category = Column(
        SAEnum(
            FeatureCategory,
            name="feature_category_enum",
            native_enum=False,
            length=32,
            values_callable=_enum_values,
        ),
        nullable=False,
        index=True,
        doc="Category of infrastructure (school, hospital, utility, etc.)",
    )

    name = Column(
        String(200),
        nullable=False,
        doc="Human-readable title or name of the infrastructure feature",
    )

    description = Column(
        Text,
        nullable=True,
        doc="Optional additional context or observations about the infrastructure",
    )

    # Explicit numerical coordinates for cross-database compatibility and fast queries
    latitude = Column(
        Float,
        nullable=False,
        doc="WGS 84 latitude in decimal degrees (-90.0 to 90.0)",
    )

    longitude = Column(
        Float,
        nullable=False,
        doc="WGS 84 longitude in decimal degrees (-180.0 to 180.0)",
    )

    # PostGIS Spatial Geometry Point (EPSG:4326 WGS 84)
    geom = Column(
        SpatialPoint,
        nullable=True,
        doc="PostGIS Geometry Point (srid=4326, WKT: POINT(longitude latitude))",
    )

    # Positioning provenance and quality
    positioning_method = Column(
        SAEnum(
            PositioningMethod,
            name="positioning_method_enum",
            native_enum=False,
            length=32,
            values_callable=_enum_values,
        ),
        nullable=False,
        doc="Method used to collect position: browser_gps, manual_placement, external_gnss, cors_rtk (or legacy cors_gnss)",
    )

    device_accuracy = Column(
        Float,
        nullable=True,
        doc="Device-reported estimated accuracy in meters (nullable, e.g., 5.0m from browser GPS)",
    )
    device_reported_accuracy_m = synonym("device_accuracy")

    collected_at = Column(
        DateTime(timezone=True),
        nullable=True,
        doc="UTC timestamp when the coordinate observation occurred on the client device",
    )

    # Hardware Telemetry and Audit Metadata
    raw_nmea_payload = Column(
        String(2048),
        nullable=True,
        doc="Raw NMEA 0183 sentence (e.g. $GNGGA) supplied by GNSS receiver",
    )

    gnss_fix_quality = Column(
        Integer,
        nullable=True,
        doc="NMEA GGA GPS quality indicator: 0=Invalid, 1=Autonomous, 2=DGPS, 4=RTK Fixed, 5=RTK Float",
    )

    satellite_count = Column(
        Integer,
        nullable=True,
        doc="Number of satellites in active positioning solution",
    )

    hdop = Column(
        Float,
        nullable=True,
        doc="Horizontal Dilution of Precision (geometric satellite configuration metric)",
    )

    pdop = Column(
        Float,
        nullable=True,
        doc="Position Dilution of Precision (3D satellite geometry metric, when available)",
    )

    receiver_model = Column(
        String(100),
        nullable=True,
        doc="Receiver hardware identifier if supplied (e.g. u-blox ZED-F9P)",
    )

    correction_source = Column(
        String(100),
        nullable=True,
        doc="Claimed correction service or augmentation provider (e.g. Survey of India CORS, GAGAN SBAS)",
    )

    verification_status = Column(
        SAEnum(
            VerificationStatus,
            name="verification_status_enum",
            native_enum=False,
            length=32,
            values_callable=_enum_values,
        ),
        nullable=False,
        default=VerificationStatus.UNVERIFIED,
        index=True,
        doc="Verification status: unverified (default), telemetry_verified, benchmark_verified, rejected",
    )

    independent_error_m = Column(
        Float,
        nullable=True,
        doc="Independently measured error in meters against an authoritative ground-truth reference benchmark",
    )

    cors_verified = Column(
        Boolean,
        nullable=False,
        default=False,
        doc="Strict CORS verification flag. Defaults to False. Never enabled by user claim alone.",
    )

    # Moderation & Lifecycle Status
    status = Column(
        SAEnum(
            SubmissionStatus,
            name="submission_status_enum",
            native_enum=False,
            length=32,
            values_callable=_enum_values,
        ),
        nullable=False,
        default=SubmissionStatus.PENDING_REVIEW,
        index=True,
        doc="Review status: pending_review (default), approved, rejected, changes_requested",
    )

    created_at = Column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        doc="UTC timestamp when submission was stored on the server",
    )

    updated_at = Column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
        doc="UTC timestamp when submission was last modified",
    )

    __table_args__ = (
        CheckConstraint("latitude >= -90.0 AND latitude <= 90.0", name="chk_valid_latitude"),
        CheckConstraint("longitude >= -180.0 AND longitude <= 180.0", name="chk_valid_longitude"),
        CheckConstraint("device_accuracy IS NULL OR device_accuracy >= 0.0", name="chk_valid_device_accuracy"),
        CheckConstraint("gnss_fix_quality IS NULL OR (gnss_fix_quality >= 0 AND gnss_fix_quality <= 8)", name="chk_valid_fix_quality"),
        CheckConstraint("satellite_count IS NULL OR satellite_count >= 0", name="chk_valid_satellite_count"),
        CheckConstraint("hdop IS NULL OR hdop >= 0.0", name="chk_valid_hdop"),
        CheckConstraint("pdop IS NULL OR pdop >= 0.0", name="chk_valid_pdop"),
        CheckConstraint("independent_error_m IS NULL OR independent_error_m >= 0.0", name="chk_valid_independent_error"),
        Index("idx_status_category", "status", "category"),
        Index("idx_verification_status", "verification_status"),
    )

    @classmethod
    def point_wkt(cls, longitude: float, latitude: float) -> str:
        """Returns standard WKT point string with longitude (X) first, then latitude (Y)."""
        return f"SRID=4326;POINT({longitude} {latitude})"


# ====================================================================
# Dataset-Readiness Models (Strictly Separate from Community Submissions)
# ====================================================================


class DatasetFormat(str, enum.Enum):
    """Supported and planned geospatial dataset ingestion formats."""
    GEOJSON = "geojson"
    CSV = "csv"
    SHAPEFILE = "shapefile"
    GEOPACKAGE = "geopackage"


class DatasetImportStatus(str, enum.Enum):
    """Lifecycle status of an external dataset import job."""
    PENDING = "pending"
    PROCESSING = "processing"
    COMPLETED = "completed"
    COMPLETED_WITH_ERRORS = "completed_with_errors"
    FAILED = "failed"


class SpatialGeometry(TypeDecorator):
    """TypeDecorator providing PostGIS Geometry('GEOMETRY', 4326) on PostgreSQL,

    and falling back cleanly to Text (EWKT format) on SQLite during unit testing.
    """
    impl = Text
    cache_ok = True

    def load_dialect_impl(self, dialect):
        if dialect.name == "postgresql":
            return dialect.type_descriptor(Geometry(geometry_type="GEOMETRY", srid=4326))
        return dialect.type_descriptor(Text())


class ReferenceDataset(Base):
    """Metadata and import audit log for an ingested external reference dataset.

    Reference datasets are strictly separated from community-submitted
    `InfrastructureFeature` observations and never represent CORS-verified
    GNSS field measurements.
    """

    __tablename__ = "reference_datasets"

    id = Column(Integer, primary_key=True, index=True, autoincrement=True)

    dataset_name = Column(
        String(200),
        nullable=False,
        index=True,
        doc="Human-readable name of the imported reference dataset",
    )
    source_provider = Column(
        String(200),
        nullable=False,
        index=True,
        doc="Authoritative agency or data provider supplying the dataset",
    )
    license = Column(
        String(150),
        nullable=False,
        doc="Data license identifier or usage terms (e.g., CC-BY-4.0, ODbL-1.0)",
    )
    import_date = Column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        index=True,
        doc="UTC timestamp when the dataset import was executed",
    )
    original_file_name = Column(
        String(255),
        nullable=False,
        doc="Original file name supplied during ingestion",
    )
    source_format = Column(
        SAEnum(
            DatasetFormat,
            name="dataset_format_enum",
            native_enum=False,
            length=32,
            values_callable=lambda enum_cls: [e.value for e in enum_cls],
        ),
        nullable=False,
        doc="Source file format (geojson, csv, shapefile, geopackage)",
    )
    coordinate_reference_system = Column(
        String(64),
        nullable=False,
        default="EPSG:4326",
        doc="Normalized coordinate reference system identifier (stored as EPSG:4326)",
    )
    feature_category = Column(
        String(100),
        nullable=True,
        index=True,
        doc="Default or overarching feature category for the dataset (e.g., school, mixed)",
    )
    import_status = Column(
        SAEnum(
            DatasetImportStatus,
            name="dataset_import_status_enum",
            native_enum=False,
            length=32,
            values_callable=lambda enum_cls: [e.value for e in enum_cls],
        ),
        nullable=False,
        default=DatasetImportStatus.PENDING,
        index=True,
        doc="Current import outcome: pending, processing, completed, completed_with_errors, failed",
    )
    imported_count = Column(
        Integer,
        nullable=False,
        default=0,
        doc="Number of records successfully validated and stored",
    )
    rejected_count = Column(
        Integer,
        nullable=False,
        default=0,
        doc="Number of records rejected due to validation or duplicate checks",
    )
    total_records = Column(
        Integer,
        nullable=False,
        default=0,
        doc="Total number of candidate records parsed from the source file",
    )
    file_checksum_sha256 = Column(
        String(64),
        nullable=True,
        doc="SHA-256 hex digest of the ingested source payload for provenance",
    )
    error_summary = Column(
        Text,
        nullable=True,
        doc="Summary diagnostic message if the import failed or partially succeeded",
    )
    created_at = Column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
    updated_at = Column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )

    features = relationship(
        "ReferenceFeature",
        back_populates="dataset",
        cascade="all, delete-orphan",
    )
    errors = relationship(
        "DatasetImportError",
        back_populates="dataset",
        cascade="all, delete-orphan",
    )

    __table_args__ = (
        CheckConstraint("imported_count >= 0", name="chk_ref_dataset_imported_count"),
        CheckConstraint("rejected_count >= 0", name="chk_ref_dataset_rejected_count"),
        CheckConstraint("total_records >= 0", name="chk_ref_dataset_total_records"),
        Index("idx_ref_dataset_status_date", "import_status", "import_date"),
    )


class ReferenceFeature(Base):
    """Spatial feature imported from an external reference dataset.

    Explicitly preserves source provenance (`data_origin = 'reference_dataset'`)
    and enforces `cors_verified = False` so imported reference records are never
    misrepresented as CORS-verified GNSS field observations.
    """

    __tablename__ = "reference_features"

    id = Column(Integer, primary_key=True, index=True, autoincrement=True)

    dataset_id = Column(
        Integer,
        ForeignKey("reference_datasets.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
        doc="Parent reference_datasets.id provenance link",
    )
    source_record_id = Column(
        String(128),
        nullable=True,
        index=True,
        doc="Original record/feature identifier from the external source file, if present",
    )
    record_fingerprint = Column(
        String(64),
        nullable=False,
        index=True,
        doc="Deterministic SHA-256 deduplication fingerprint",
    )
    category = Column(
        String(100),
        nullable=False,
        index=True,
        doc="Normalized infrastructure category label",
    )
    name = Column(
        String(200),
        nullable=False,
        doc="Feature name or title from the reference dataset",
    )
    description = Column(
        Text,
        nullable=True,
        doc="Optional description extracted from source attributes",
    )
    geometry_type = Column(
        String(32),
        nullable=False,
        doc="OGC simple feature geometry type (Point, LineString, Polygon, Multi*)",
    )
    latitude = Column(
        Float,
        nullable=False,
        doc="Representative WGS 84 latitude (point or geometry centroid) in decimal degrees",
    )
    longitude = Column(
        Float,
        nullable=False,
        doc="Representative WGS 84 longitude (point or geometry centroid) in decimal degrees",
    )
    min_lat = Column(Float, nullable=False, doc="Bounding box minimum latitude (EPSG:4326)")
    max_lat = Column(Float, nullable=False, doc="Bounding box maximum latitude (EPSG:4326)")
    min_lon = Column(Float, nullable=False, doc="Bounding box minimum longitude (EPSG:4326)")
    max_lon = Column(Float, nullable=False, doc="Bounding box maximum longitude (EPSG:4326)")

    geom = Column(
        SpatialGeometry,
        nullable=False,
        doc="PostGIS Geometry(GEOMETRY, 4326) on PostgreSQL or EWKT on SQLite",
    )
    geometry_geojson = Column(
        Text,
        nullable=False,
        doc="Validated RFC 7946 GeoJSON geometry JSON string",
    )
    attributes_json = Column(
        Text,
        nullable=True,
        doc="JSON-serialized additional source attributes preserved without schema assumptions",
    )
    data_origin = Column(
        String(32),
        nullable=False,
        default="reference_dataset",
        doc="Explicit provenance marker distinguishing external reference data from community GNSS observations",
    )
    cors_verified = Column(
        Boolean,
        nullable=False,
        default=False,
        doc="Always False for external reference datasets; never represented as CORS-verified GNSS observation",
    )
    created_at = Column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )

    dataset = relationship("ReferenceDataset", back_populates="features")

    __table_args__ = (
        CheckConstraint("latitude >= -90.0 AND latitude <= 90.0", name="chk_ref_feat_latitude"),
        CheckConstraint("longitude >= -180.0 AND longitude <= 180.0", name="chk_ref_feat_longitude"),
        CheckConstraint("min_lat >= -90.0 AND min_lat <= 90.0", name="chk_ref_feat_min_lat"),
        CheckConstraint("max_lat >= -90.0 AND max_lat <= 90.0", name="chk_ref_feat_max_lat"),
        CheckConstraint("min_lon >= -180.0 AND min_lon <= 180.0", name="chk_ref_feat_min_lon"),
        CheckConstraint("max_lon >= -180.0 AND max_lon <= 180.0", name="chk_ref_feat_max_lon"),
        CheckConstraint("NOT cors_verified", name="chk_ref_feat_never_cors_verified"),
        UniqueConstraint("dataset_id", "record_fingerprint", name="uq_ref_feat_dataset_fingerprint"),
        Index("idx_ref_feat_dataset_category", "dataset_id", "category"),
        Index("idx_ref_feat_bbox", "min_lon", "max_lon", "min_lat", "max_lat"),
    )


class DatasetImportError(Base):
    """Structured per-record or file-level validation error captured during dataset import."""

    __tablename__ = "dataset_import_errors"

    id = Column(Integer, primary_key=True, index=True, autoincrement=True)
    dataset_id = Column(
        Integer,
        ForeignKey("reference_datasets.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    row_number = Column(
        Integer,
        nullable=True,
        doc="1-based feature/row number in the source dataset, if applicable",
    )
    source_record_id = Column(
        String(128),
        nullable=True,
        doc="Source record identifier when available",
    )
    error_code = Column(
        String(64),
        nullable=False,
        index=True,
        doc="Machine-readable validation error code",
    )
    error_message = Column(
        Text,
        nullable=False,
        doc="Human-readable explanation of why the record or file was rejected",
    )
    raw_snippet = Column(
        Text,
        nullable=True,
        doc="Truncated raw record representation for troubleshooting",
    )
    created_at = Column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )

    dataset = relationship("ReferenceDataset", back_populates="errors")
