"""Dataset Ingestion Architecture, Format Adapters, Validation, and Provenance Engine.

Supports pluggable geospatial dataset formats:
- GeoJSON (.geojson, .json): Ready (pure-Python RFC 7946 parser)
- CSV (.csv): Ready (pure-Python tabular parser supporting lat/lon and WKT columns)
- Shapefile (.shp, .zip): Registered adapter (requires optional pyogrio/fiona/pyshp driver)
- GeoPackage (.gpkg): Registered adapter (requires optional pyogrio/fiona driver)

All imported reference records are stored strictly in `reference_datasets` and
`reference_features` with `data_origin='reference_dataset'` and `cors_verified=False`.
They are never mixed into community-submitted `infrastructure_features`.
"""

from abc import ABC, abstractmethod
import csv
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import importlib.util
import io
import json
from typing import Any, Dict, List, Optional, Set, Tuple

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import (
    DatasetFormat,
    DatasetImportError,
    DatasetImportStatus,
    ReferenceDataset,
    ReferenceFeature,
)
from app.spatial import (
    InvalidCoordinatesError,
    InvalidCRSError,
    InvalidGeometryError,
    SpatialValidationError,
    UnsupportedGeometryTypeError,
    parse_wkt_geometry,
    validate_and_normalize_crs,
    validate_and_normalize_geometry,
)


# Machine-readable error codes for dataset import reporting
ERR_MISSING_REQUIRED_ATTRIBUTE = "MISSING_REQUIRED_ATTRIBUTE"
ERR_INVALID_COORDINATES = "INVALID_COORDINATES"
ERR_INVALID_GEOMETRY = "INVALID_GEOMETRY"
ERR_UNSUPPORTED_GEOMETRY_TYPE = "UNSUPPORTED_GEOMETRY_TYPE"
ERR_DUPLICATE_RECORD = "DUPLICATE_RECORD"
ERR_INVALID_CRS = "INVALID_CRS"
ERR_PARSE_ERROR = "PARSE_ERROR"
ERR_EMPTY_DATASET = "EMPTY_DATASET"

MAX_DATASET_PAYLOAD_BYTES = 10 * 1024 * 1024  # 10 MiB safety ceiling per import


class DatasetIngestionError(Exception):
    """Base exception for dataset-level ingestion failures."""

    def __init__(self, message: str, error_code: str = ERR_PARSE_ERROR):
        super().__init__(message)
        self.message = message
        self.error_code = error_code


class DatasetParseError(DatasetIngestionError):
    """Raised when a dataset file cannot be parsed into records."""

    def __init__(self, message: str):
        super().__init__(message, error_code=ERR_PARSE_ERROR)


class DatasetPayloadTooLargeError(DatasetIngestionError):
    """Raised when an uploaded dataset exceeds MAX_DATASET_PAYLOAD_BYTES."""

    def __init__(self, message: str):
        super().__init__(message, error_code="PAYLOAD_TOO_LARGE")


class DatasetDriverUnavailableError(DatasetIngestionError):
    """Raised when a registered format adapter requires an optional GIS driver not installed."""

    def __init__(self, message: str):
        super().__init__(message, error_code="DRIVER_UNAVAILABLE")


@dataclass
class ParsedCandidateRecord:
    """Intermediate record emitted by a format adapter prior to spatial/attribute validation."""

    row_number: int
    source_record_id: Optional[str] = None
    name: Optional[str] = None
    category: Optional[str] = None
    description: Optional[str] = None
    geometry: Optional[Dict[str, Any]] = None
    attributes: Dict[str, Any] = field(default_factory=dict)
    raw_snippet: Optional[str] = None
    adapter_error_code: Optional[str] = None
    adapter_error_message: Optional[str] = None


def _truncate_snippet(data: Any, max_len: int = 400) -> str:
    try:
        text = data if isinstance(data, str) else json.dumps(data, default=str)
    except Exception:
        text = str(data)
    if len(text) > max_len:
        return text[: max_len - 3] + "..."
    return text


def _pick_attr(
    attrs: Dict[str, Any],
    lower_map: Dict[str, str],
    explicit_key: Optional[str],
    candidates: Tuple[str, ...],
) -> Tuple[Optional[Any], Optional[str]]:
    """Finds a field value using explicit mapping first, then case-insensitive fallback candidates."""
    if explicit_key:
        if explicit_key in attrs:
            return attrs[explicit_key], explicit_key
        mapped = lower_map.get(explicit_key.lower())
        if mapped is not None:
            return attrs[mapped], mapped
        return None, None

    for candidate in candidates:
        mapped = lower_map.get(candidate.lower())
        if mapped is not None:
            val = attrs[mapped]
            if val is not None and str(val).strip() != "":
                return val, mapped
    return None, None


class DatasetFormatAdapter(ABC):
    """Abstract adapter interface for geospatial dataset file formats."""

    format_type: DatasetFormat
    supported_extensions: Tuple[str, ...]
    description: str

    @abstractmethod
    def is_ready(self) -> bool:
        """Returns True if all runtime drivers required for this format are available."""

    @abstractmethod
    def readiness_note(self) -> str:
        """Human-readable status of this adapter's driver availability."""

    @abstractmethod
    def parse(
        self,
        raw_bytes: bytes,
        filename: str,
        field_mapping: Optional[Dict[str, str]] = None,
    ) -> List[ParsedCandidateRecord]:
        """Parses raw file bytes into a list of candidate records."""


class GeoJSONDatasetAdapter(DatasetFormatAdapter):
    """Pure-Python RFC 7946 GeoJSON dataset adapter."""

    format_type = DatasetFormat.GEOJSON
    supported_extensions = (".geojson", ".json")
    description = "RFC 7946 GeoJSON FeatureCollection or Feature"

    def is_ready(self) -> bool:
        return True

    def readiness_note(self) -> str:
        return "Ready (built-in pure-Python RFC 7946 GeoJSON parser)"

    def parse(
        self,
        raw_bytes: bytes,
        filename: str,
        field_mapping: Optional[Dict[str, str]] = None,
    ) -> List[ParsedCandidateRecord]:
        try:
            text = raw_bytes.decode("utf-8-sig")
            payload = json.loads(text)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise DatasetParseError(f"Invalid GeoJSON file '{filename}': {exc}") from exc

        if not isinstance(payload, dict):
            raise DatasetParseError("GeoJSON root must be a JSON object.")

        # Validate embedded CRS declaration if present (RFC 7946 legacy crs member)
        if "crs" in payload and payload["crs"] is not None:
            crs_obj = payload["crs"]
            if not isinstance(crs_obj, dict):
                raise InvalidCRSError("GeoJSON 'crs' member must be an object.")
            crs_name = (crs_obj.get("properties") or {}).get("name")
            validate_and_normalize_crs(crs_name)

        root_type = payload.get("type")
        if root_type == "FeatureCollection":
            raw_features = payload.get("features")
            if not isinstance(raw_features, list):
                raise DatasetParseError("GeoJSON FeatureCollection 'features' must be a list.")
        elif root_type == "Feature":
            raw_features = [payload]
        else:
            raise DatasetParseError(
                f"Unsupported GeoJSON root type '{root_type}'. Expected 'FeatureCollection' or 'Feature'."
            )

        mapping = field_mapping or {}
        records: List[ParsedCandidateRecord] = []

        for idx, feat in enumerate(raw_features, start=1):
            snippet = _truncate_snippet(feat)
            if not isinstance(feat, dict) or feat.get("type") != "Feature":
                records.append(
                    ParsedCandidateRecord(
                        row_number=idx,
                        raw_snippet=snippet,
                        adapter_error_code=ERR_INVALID_GEOMETRY,
                        adapter_error_message="GeoJSON item must be an object with type='Feature'.",
                    )
                )
                continue

            props = feat.get("properties")
            if props is None:
                props = {}
            elif not isinstance(props, dict):
                records.append(
                    ParsedCandidateRecord(
                        row_number=idx,
                        raw_snippet=snippet,
                        adapter_error_code=ERR_PARSE_ERROR,
                        adapter_error_message="GeoJSON Feature 'properties' must be an object or null.",
                    )
                )
                continue

            lower_map = {str(k).lower(): str(k) for k in props.keys()}

            raw_id = feat.get("id")
            if raw_id is None:
                raw_id, _ = _pick_attr(
                    props,
                    lower_map,
                    mapping.get("source_record_id"),
                    ("id", "source_id", "external_id", "objectid", "fid", "code"),
                )
            source_record_id = str(raw_id).strip() if raw_id is not None and str(raw_id).strip() else None

            raw_name, name_key = _pick_attr(
                props,
                lower_map,
                mapping.get("name"),
                ("name", "title", "facility_name", "station_name", "label"),
            )
            name_val = str(raw_name).strip() if raw_name is not None else None

            raw_cat, cat_key = _pick_attr(
                props,
                lower_map,
                mapping.get("category"),
                ("category", "feature_category", "type", "facility_type", "infra_type"),
            )
            cat_val = str(raw_cat).strip() if raw_cat is not None else None

            raw_desc, desc_key = _pick_attr(
                props,
                lower_map,
                mapping.get("description"),
                ("description", "desc", "remarks", "notes", "address"),
            )
            desc_val = str(raw_desc).strip() if raw_desc is not None and str(raw_desc).strip() else None

            excluded = {k for k in (name_key, cat_key, desc_key) if k is not None}
            extra_attrs = {k: v for k, v in props.items() if k not in excluded}

            records.append(
                ParsedCandidateRecord(
                    row_number=idx,
                    source_record_id=source_record_id,
                    name=name_val,
                    category=cat_val,
                    description=desc_val,
                    geometry=feat.get("geometry"),
                    attributes=extra_attrs,
                    raw_snippet=snippet,
                )
            )

        return records


class CSVDatasetAdapter(DatasetFormatAdapter):
    """Pure-Python CSV dataset adapter supporting lat/lon and WKT geometry columns."""

    format_type = DatasetFormat.CSV
    supported_extensions = (".csv",)
    description = "Delimited CSV with latitude/longitude or WKT geometry columns"

    def is_ready(self) -> bool:
        return True

    def readiness_note(self) -> str:
        return "Ready (built-in pure-Python CSV parser supporting lat/lon and WKT)"

    def parse(
        self,
        raw_bytes: bytes,
        filename: str,
        field_mapping: Optional[Dict[str, str]] = None,
    ) -> List[ParsedCandidateRecord]:
        try:
            text = raw_bytes.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise DatasetParseError(f"CSV file '{filename}' is not valid UTF-8: {exc}") from exc

        if not text.strip():
            raise DatasetParseError(f"CSV file '{filename}' is empty.")

        reader = csv.DictReader(io.StringIO(text))
        if not reader.fieldnames:
            raise DatasetParseError(f"CSV file '{filename}' is missing a header row.")

        mapping = field_mapping or {}
        records: List[ParsedCandidateRecord] = []

        for idx, row in enumerate(reader, start=1):
            snippet = _truncate_snippet(row)
            # Handle malformed rows with extra unmapped columns (restkey=None in DictReader)
            clean_row = {k: v for k, v in row.items() if k is not None}
            lower_map = {str(k).strip().lower(): str(k) for k in clean_row.keys()}

            raw_id, id_key = _pick_attr(
                clean_row,
                lower_map,
                mapping.get("source_record_id"),
                ("id", "source_id", "external_id", "objectid", "fid", "code"),
            )
            source_record_id = str(raw_id).strip() if raw_id is not None and str(raw_id).strip() else None

            raw_name, name_key = _pick_attr(
                clean_row,
                lower_map,
                mapping.get("name"),
                ("name", "title", "facility_name", "station_name", "label"),
            )
            name_val = str(raw_name).strip() if raw_name is not None else None

            raw_cat, cat_key = _pick_attr(
                clean_row,
                lower_map,
                mapping.get("category"),
                ("category", "feature_category", "type", "facility_type", "infra_type"),
            )
            cat_val = str(raw_cat).strip() if raw_cat is not None else None

            raw_desc, desc_key = _pick_attr(
                clean_row,
                lower_map,
                mapping.get("description"),
                ("description", "desc", "remarks", "notes", "address"),
            )
            desc_val = str(raw_desc).strip() if raw_desc is not None and str(raw_desc).strip() else None

            # Geometry resolution: WKT column first, otherwise latitude + longitude columns
            raw_wkt, wkt_key = _pick_attr(
                clean_row,
                lower_map,
                mapping.get("wkt"),
                ("wkt", "geom", "geometry", "the_geom"),
            )
            raw_lat, lat_key = _pick_attr(
                clean_row,
                lower_map,
                mapping.get("latitude"),
                ("latitude", "lat", "y"),
            )
            raw_lon, lon_key = _pick_attr(
                clean_row,
                lower_map,
                mapping.get("longitude"),
                ("longitude", "lon", "lng", "long", "x"),
            )

            geometry_dict: Optional[Dict[str, Any]] = None
            adapter_err_code: Optional[str] = None
            adapter_err_msg: Optional[str] = None

            if raw_wkt is not None and str(raw_wkt).strip() != "":
                try:
                    geometry_dict = parse_wkt_geometry(str(raw_wkt))
                except SpatialValidationError as exc:
                    adapter_err_code = exc.error_code
                    adapter_err_msg = str(exc)
            elif (raw_lat is not None and str(raw_lat).strip() != "") or (
                raw_lon is not None and str(raw_lon).strip() != ""
            ):
                if raw_lat is None or str(raw_lat).strip() == "" or raw_lon is None or str(raw_lon).strip() == "":
                    adapter_err_code = ERR_MISSING_REQUIRED_ATTRIBUTE
                    adapter_err_msg = "Both latitude and longitude values are required."
                else:
                    try:
                        lat_val = float(str(raw_lat).strip())
                        lon_val = float(str(raw_lon).strip())
                        geometry_dict = {"type": "Point", "coordinates": [lon_val, lat_val]}
                    except ValueError:
                        adapter_err_code = ERR_INVALID_COORDINATES
                        adapter_err_msg = (
                            f"Non-numeric coordinates in CSV row: latitude={raw_lat!r}, longitude={raw_lon!r}."
                        )

            excluded = {
                k
                for k in (id_key, name_key, cat_key, desc_key, wkt_key, lat_key, lon_key)
                if k is not None
            }
            extra_attrs = {
                k: v for k, v in clean_row.items() if k not in excluded and v is not None and str(v).strip() != ""
            }

            records.append(
                ParsedCandidateRecord(
                    row_number=idx,
                    source_record_id=source_record_id,
                    name=name_val,
                    category=cat_val,
                    description=desc_val,
                    geometry=geometry_dict,
                    attributes=extra_attrs,
                    raw_snippet=snippet,
                    adapter_error_code=adapter_err_code,
                    adapter_error_message=adapter_err_msg,
                )
            )

        return records


class ShapefileDatasetAdapter(DatasetFormatAdapter):
    """Registered adapter for ESRI Shapefile (.shp / zipped .shp bundle)."""

    format_type = DatasetFormat.SHAPEFILE
    supported_extensions = (".shp", ".zip")
    description = "ESRI Shapefile (.shp or .zip bundle containing .shp/.dbf/.shx/.prj)"

    def is_ready(self) -> bool:
        return any(
            importlib.util.find_spec(pkg) is not None for pkg in ("pyogrio", "fiona", "shapefile")
        )

    def readiness_note(self) -> str:
        if self.is_ready():
            return "Ready (optional Shapefile driver detected)"
        return "Registered adapter (install optional 'pyogrio' or 'fiona' driver to enable binary Shapefile parsing)"

    def parse(
        self,
        raw_bytes: bytes,
        filename: str,
        field_mapping: Optional[Dict[str, str]] = None,
    ) -> List[ParsedCandidateRecord]:
        if not raw_bytes:
            raise DatasetParseError(f"Shapefile payload '{filename}' is empty.")

        if not self.is_ready():
            raise DatasetDriverUnavailableError(
                "Shapefile ingestion adapter is registered, but no optional Shapefile driver "
                "(pyogrio, fiona, or pyshp) is installed. Install 'pyogrio' or convert the dataset to GeoJSON/CSV."
            )

        raise DatasetDriverUnavailableError(
            "Shapefile parsing requires confirmed organizer schema mapping and optional GIS driver integration."
        )


class GeoPackageDatasetAdapter(DatasetFormatAdapter):
    """Registered adapter for OGC GeoPackage (.gpkg)."""

    format_type = DatasetFormat.GEOPACKAGE
    supported_extensions = (".gpkg",)
    description = "OGC GeoPackage SQLite vector container (.gpkg)"

    def is_ready(self) -> bool:
        return any(importlib.util.find_spec(pkg) is not None for pkg in ("pyogrio", "fiona"))

    def readiness_note(self) -> str:
        if self.is_ready():
            return "Ready (optional GeoPackage driver detected)"
        return "Registered adapter (install optional 'pyogrio' or 'fiona' driver to enable GeoPackage parsing)"

    def parse(
        self,
        raw_bytes: bytes,
        filename: str,
        field_mapping: Optional[Dict[str, str]] = None,
    ) -> List[ParsedCandidateRecord]:
        if len(raw_bytes) < 16 or not raw_bytes.startswith(b"SQLite format 3\x00"):
            raise DatasetParseError(
                f"Invalid GeoPackage file '{filename}': missing SQLite format 3 header."
            )

        if not self.is_ready():
            raise DatasetDriverUnavailableError(
                "GeoPackage ingestion adapter is registered, but no optional GeoPackage driver "
                "(pyogrio or fiona) is installed. Install 'pyogrio' or export the layer to GeoJSON/CSV."
            )

        raise DatasetDriverUnavailableError(
            "GeoPackage parsing requires confirmed organizer schema mapping and optional GIS driver integration."
        )


ADAPTER_REGISTRY: Dict[DatasetFormat, DatasetFormatAdapter] = {
    DatasetFormat.GEOJSON: GeoJSONDatasetAdapter(),
    DatasetFormat.CSV: CSVDatasetAdapter(),
    DatasetFormat.SHAPEFILE: ShapefileDatasetAdapter(),
    DatasetFormat.GEOPACKAGE: GeoPackageDatasetAdapter(),
}


def resolve_dataset_format(
    filename: str,
    explicit_format: Optional[DatasetFormat] = None,
) -> DatasetFormat:
    """Resolves dataset format from explicit declaration or file extension."""
    if explicit_format is not None:
        return explicit_format

    lower_name = filename.strip().lower()
    for fmt, adapter in ADAPTER_REGISTRY.items():
        if any(lower_name.endswith(ext) for ext in adapter.supported_extensions):
            return fmt

    raise DatasetParseError(
        f"Cannot infer dataset format from filename '{filename}'. "
        "Supported extensions: .geojson, .json, .csv, .shp, .zip, .gpkg."
    )


def _compute_record_fingerprint(name: str, category: str, ewkt: str) -> str:
    payload = f"{name.strip().lower()}|{category.strip().lower()}|{ewkt}".encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def ingest_reference_dataset(
    db: Session,
    *,
    dataset_name: str,
    source_provider: str,
    license_name: str,
    original_file_name: str,
    coordinate_reference_system: str,
    raw_bytes: bytes,
    feature_category: Optional[str] = None,
    source_format: Optional[DatasetFormat] = None,
    field_mapping: Optional[Dict[str, str]] = None,
    deduplicate: bool = True,
) -> ReferenceDataset:
    """Validates, ingests, and persists an external reference dataset with full audit history.

    Raises:
        InvalidCRSError: If the request-level coordinate_reference_system is invalid or non-WGS84.
        DatasetDriverUnavailableError: If the format requires an optional GIS driver not installed.
        DatasetParseError: If the file extension/format cannot be determined.
    """
    if len(raw_bytes) > MAX_DATASET_PAYLOAD_BYTES:
        raise DatasetPayloadTooLargeError(
            f"Dataset payload size ({len(raw_bytes)} bytes) exceeds maximum allowed limit "
            f"of {MAX_DATASET_PAYLOAD_BYTES} bytes."
        )

    normalized_crs = validate_and_normalize_crs(coordinate_reference_system)
    resolved_format = resolve_dataset_format(original_file_name, source_format)
    adapter = ADAPTER_REGISTRY[resolved_format]

    if not adapter.is_ready():
        # Run header validation when applicable, then raise clear driver-unavailable notice
        adapter.parse(raw_bytes, original_file_name, field_mapping=field_mapping)

    clean_dataset_name = dataset_name.strip()
    clean_provider = source_provider.strip()
    clean_license = license_name.strip()
    clean_filename = original_file_name.strip()
    clean_default_cat = (
        feature_category.strip().lower()
        if feature_category and feature_category.strip()
        else None
    )

    file_sha256 = hashlib.sha256(raw_bytes).hexdigest()
    now_utc = datetime.now(timezone.utc)

    dataset = ReferenceDataset(
        dataset_name=clean_dataset_name,
        source_provider=clean_provider,
        license=clean_license,
        import_date=now_utc,
        original_file_name=clean_filename,
        source_format=resolved_format,
        coordinate_reference_system=normalized_crs,
        feature_category=clean_default_cat,
        import_status=DatasetImportStatus.PROCESSING,
        imported_count=0,
        rejected_count=0,
        total_records=0,
        file_checksum_sha256=file_sha256,
    )
    db.add(dataset)
    db.flush()

    # Parse source file; record file-level parse or embedded CRS failures in import history
    try:
        candidates = adapter.parse(raw_bytes, clean_filename, field_mapping=field_mapping)
    except (DatasetIngestionError, SpatialValidationError) as exc:
        err_code = getattr(exc, "error_code", ERR_PARSE_ERROR)
        err_msg = str(exc)
        dataset.import_status = DatasetImportStatus.FAILED
        dataset.rejected_count = 0
        dataset.error_summary = err_msg
        db.add(
            DatasetImportError(
                dataset_id=dataset.id,
                row_number=None,
                source_record_id=None,
                error_code=err_code,
                error_message=err_msg,
                raw_snippet=None,
            )
        )
        db.commit()
        db.refresh(dataset)
        return dataset

    if not candidates:
        msg = f"Dataset '{clean_filename}' contains 0 feature records."
        dataset.import_status = DatasetImportStatus.FAILED
        dataset.error_summary = msg
        db.add(
            DatasetImportError(
                dataset_id=dataset.id,
                row_number=None,
                source_record_id=None,
                error_code=ERR_EMPTY_DATASET,
                error_message=msg,
                raw_snippet=None,
            )
        )
        db.commit()
        db.refresh(dataset)
        return dataset

    # Preload existing fingerprints (per provider) and source_record_ids (per provider + dataset_name)
    # so sequential IDs (e.g. OBJECTID=1) across distinct datasets from one provider do not collide.
    existing_fingerprints: Set[str] = set()
    existing_source_ids: Set[str] = set()
    if deduplicate:
        existing_rows = db.execute(
            select(
                ReferenceFeature.record_fingerprint,
                ReferenceFeature.source_record_id,
                ReferenceDataset.dataset_name,
            )
            .join(ReferenceDataset, ReferenceFeature.dataset_id == ReferenceDataset.id)
            .where(ReferenceDataset.source_provider == clean_provider)
        ).all()
        for fp, sid, existing_ds_name in existing_rows:
            existing_fingerprints.add(fp)
            if sid and existing_ds_name == clean_dataset_name:
                existing_source_ids.add(sid)

    seen_fingerprints: Set[str] = set()
    seen_source_ids: Set[str] = set()
    imported_features: List[ReferenceFeature] = []
    import_errors: List[DatasetImportError] = []

    for rec in candidates:
        # 1. Adapter-level failure (e.g. non-numeric CSV coordinate or malformed GeoJSON item)
        if rec.adapter_error_code is not None:
            import_errors.append(
                DatasetImportError(
                    dataset_id=dataset.id,
                    row_number=rec.row_number,
                    source_record_id=rec.source_record_id,
                    error_code=rec.adapter_error_code,
                    error_message=rec.adapter_error_message or "Record parse failure.",
                    raw_snippet=rec.raw_snippet,
                )
            )
            continue

        # 2. Missing required attributes
        missing_fields: List[str] = []
        if not rec.name or not rec.name.strip():
            missing_fields.append("name")

        resolved_category = rec.category.strip().lower() if rec.category and rec.category.strip() else None
        if resolved_category is None and clean_default_cat and clean_default_cat != "mixed":
            resolved_category = clean_default_cat
        if not resolved_category:
            missing_fields.append("category")

        if rec.geometry is None:
            missing_fields.append("geometry")

        if missing_fields:
            import_errors.append(
                DatasetImportError(
                    dataset_id=dataset.id,
                    row_number=rec.row_number,
                    source_record_id=rec.source_record_id,
                    error_code=ERR_MISSING_REQUIRED_ATTRIBUTE,
                    error_message=f"Missing required attribute(s): {', '.join(missing_fields)}.",
                    raw_snippet=rec.raw_snippet,
                )
            )
            continue

        clean_name = rec.name.strip()
        if len(clean_name) > 200:
            import_errors.append(
                DatasetImportError(
                    dataset_id=dataset.id,
                    row_number=rec.row_number,
                    source_record_id=rec.source_record_id,
                    error_code=ERR_PARSE_ERROR,
                    error_message="Attribute 'name' exceeds maximum length of 200 characters.",
                    raw_snippet=rec.raw_snippet,
                )
            )
            continue

        if len(resolved_category) > 100:
            import_errors.append(
                DatasetImportError(
                    dataset_id=dataset.id,
                    row_number=rec.row_number,
                    source_record_id=rec.source_record_id,
                    error_code=ERR_PARSE_ERROR,
                    error_message="Attribute 'category' exceeds maximum length of 100 characters.",
                    raw_snippet=rec.raw_snippet,
                )
            )
            continue

        # 3. Validate geometry, geometry type, and WGS 84 coordinates
        try:
            norm_geom = validate_and_normalize_geometry(rec.geometry)
        except SpatialValidationError as exc:
            import_errors.append(
                DatasetImportError(
                    dataset_id=dataset.id,
                    row_number=rec.row_number,
                    source_record_id=rec.source_record_id,
                    error_code=exc.error_code,
                    error_message=str(exc),
                    raw_snippet=rec.raw_snippet,
                )
            )
            continue

        # 4. Duplicate record detection (in-batch and across same source_provider when deduplicate=True)
        fingerprint = _compute_record_fingerprint(clean_name, resolved_category, norm_geom.ewkt)
        clean_src_id = rec.source_record_id[:128] if rec.source_record_id else None

        is_duplicate = False
        dup_reason = ""
        if clean_src_id and (clean_src_id in seen_source_ids or (deduplicate and clean_src_id in existing_source_ids)):
            is_duplicate = True
            dup_reason = f"Duplicate source_record_id '{clean_src_id}'."
        elif fingerprint in seen_fingerprints or (deduplicate and fingerprint in existing_fingerprints):
            is_duplicate = True
            dup_reason = (
                f"Duplicate spatial/attribute record for '{clean_name}' ({resolved_category}) "
                f"at ({norm_geom.latitude:.6f}, {norm_geom.longitude:.6f})."
            )

        if is_duplicate:
            import_errors.append(
                DatasetImportError(
                    dataset_id=dataset.id,
                    row_number=rec.row_number,
                    source_record_id=clean_src_id,
                    error_code=ERR_DUPLICATE_RECORD,
                    error_message=dup_reason,
                    raw_snippet=rec.raw_snippet,
                )
            )
            continue

        seen_fingerprints.add(fingerprint)
        if clean_src_id:
            seen_source_ids.add(clean_src_id)

        attrs_text = json.dumps(rec.attributes, default=str) if rec.attributes else None
        imported_features.append(
            ReferenceFeature(
                dataset_id=dataset.id,
                source_record_id=clean_src_id,
                record_fingerprint=fingerprint,
                category=resolved_category,
                name=clean_name,
                description=rec.description,
                geometry_type=norm_geom.geometry_type,
                latitude=norm_geom.latitude,
                longitude=norm_geom.longitude,
                min_lat=norm_geom.min_lat,
                max_lat=norm_geom.max_lat,
                min_lon=norm_geom.min_lon,
                max_lon=norm_geom.max_lon,
                geom=norm_geom.ewkt,
                geometry_geojson=norm_geom.geojson_text,
                attributes_json=attrs_text,
                data_origin="reference_dataset",
                cors_verified=False,
            )
        )

    dataset.total_records = len(candidates)
    dataset.imported_count = len(imported_features)
    dataset.rejected_count = len(import_errors)

    if dataset.imported_count > 0 and dataset.rejected_count == 0:
        dataset.import_status = DatasetImportStatus.COMPLETED
        dataset.error_summary = None
    elif dataset.imported_count > 0 and dataset.rejected_count > 0:
        dataset.import_status = DatasetImportStatus.COMPLETED_WITH_ERRORS
        dataset.error_summary = (
            f"Imported {dataset.imported_count} of {dataset.total_records} records; "
            f"{dataset.rejected_count} rejected."
        )
    else:
        dataset.import_status = DatasetImportStatus.FAILED
        dataset.error_summary = (
            f"All {dataset.rejected_count} candidate records failed validation."
        )

    if imported_features:
        db.add_all(imported_features)
    if import_errors:
        db.add_all(import_errors)

    db.commit()
    db.refresh(dataset)
    return dataset
