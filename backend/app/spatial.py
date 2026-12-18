"""Spatial Validation, CRS Normalization, Geometry Helpers, and Dialect-Aware Spatial Queries.

Supports:
- WGS 84 (EPSG:4326 / OGC:CRS84) validation and strict rejection of invalid or
  unreprojected coordinate reference systems.
- RFC 7946 GeoJSON geometry validation and WKT parsing/serialization for
  Point, LineString, Polygon, MultiPoint, MultiLineString, and MultiPolygon.
- Bounding-box parsing and dialect-aware filtering (PostGIS ST_Intersects on
  PostgreSQL; numeric envelope overlap on SQLite).
- Nearby infrastructure search (PostGIS ST_DWithin + ST_Distance on geography
  in PostgreSQL; Haversine + segment distance fallback on SQLite).
"""

from dataclasses import dataclass
import json
import math
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple, Type, TypeVar

from geoalchemy2 import Geography
from sqlalchemy import and_, cast, func, select
from sqlalchemy.orm import Session, joinedload

from app.models import InfrastructureFeature, ReferenceFeature, SubmissionStatus

ModelT = TypeVar("ModelT")

EARTH_RADIUS_M = 6_371_000.0

SUPPORTED_GEOMETRY_TYPES: Tuple[str, ...] = (
    "Point",
    "LineString",
    "Polygon",
    "MultiPoint",
    "MultiLineString",
    "MultiPolygon",
)

_CANONICAL_GEOM_TYPES: Dict[str, str] = {g.lower(): g for g in SUPPORTED_GEOMETRY_TYPES}

_WGS84_ALIASES = {
    "EPSG:4326",
    "4326",
    "WGS84",
    "WGS 84",
    "WGS-84",
    "CRS84",
    "OGC:CRS84",
    "URN:OGC:DEF:CRS:OGC:1.3:CRS84",
    "URN:OGC:DEF:CRS:EPSG::4326",
    "HTTP://WWW.OPENGIS.NET/DEF/CRS/OGC/1.3/CRS84",
    "HTTP://WWW.OPENGIS.NET/DEF/CRS/EPSG/0/4326",
}

_VALID_NON_WGS84_EPSG_RE = re.compile(
    r"^(?:EPSG:|URN:OGC:DEF:CRS:EPSG::|HTTP://WWW\.OPENGIS\.NET/DEF/CRS/EPSG/0/)([1-9]\d{2,5})$"
)


class SpatialValidationError(ValueError):
    """Base error for spatial, geometry, coordinate, or CRS validation failures."""

    error_code: str = "INVALID_GEOMETRY"


class InvalidCRSError(SpatialValidationError):
    """Raised when a coordinate reference system identifier is malformed or invalid."""

    error_code: str = "INVALID_CRS"


class UnsupportedCRSError(InvalidCRSError):
    """Raised when a valid non-WGS84 CRS cannot be ingested without reprojection."""

    error_code: str = "INVALID_CRS"


class UnsupportedGeometryTypeError(SpatialValidationError):
    """Raised when a geometry type is outside the supported OGC simple feature set."""

    error_code: str = "UNSUPPORTED_GEOMETRY_TYPE"


class InvalidCoordinatesError(SpatialValidationError):
    """Raised when coordinate numbers are non-numeric, non-finite, or out of WGS 84 bounds."""

    error_code: str = "INVALID_COORDINATES"


class InvalidGeometryError(SpatialValidationError):
    """Raised when a geometry payload has invalid structure or topology."""

    error_code: str = "INVALID_GEOMETRY"


@dataclass(frozen=True)
class NormalizedGeometry:
    """Validated and normalized geometry ready for dual PostGIS/SQLite persistence."""

    geometry_type: str
    geojson: Dict[str, Any]
    geojson_text: str
    ewkt: str
    latitude: float
    longitude: float
    min_lat: float
    max_lat: float
    min_lon: float
    max_lon: float


def _is_finite_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def validate_and_normalize_crs(crs_value: Optional[str]) -> str:
    """Validates a coordinate reference system string and normalizes WGS 84 to 'EPSG:4326'.

    Non-WGS84 systems (e.g., EPSG:3857 or UTM zones) are explicitly rejected until an
    authorized reprojection driver (such as pyproj) is configured.
    """
    if crs_value is None or not isinstance(crs_value, str) or not crs_value.strip():
        raise InvalidCRSError("Coordinate reference system cannot be empty.")

    normalized = " ".join(crs_value.strip().upper().split())
    if normalized in _WGS84_ALIASES:
        return "EPSG:4326"

    epsg_match = _VALID_NON_WGS84_EPSG_RE.match(normalized)
    if epsg_match:
        epsg_code = int(epsg_match.group(1))
        if epsg_code == 4326:
            return "EPSG:4326"
        raise UnsupportedCRSError(
            f"Unsupported coordinate reference system '{crs_value.strip()}'. "
            "Storage requires WGS 84 (EPSG:4326 / CRS84); automatic reprojection is not enabled."
        )

    raise InvalidCRSError(
        f"Invalid coordinate reference system '{crs_value.strip()}'. "
        "Expected WGS 84 ('EPSG:4326' or 'CRS84')."
    )


def validate_lon_lat(lon: Any, lat: Any) -> Tuple[float, float]:
    """Validates a single WGS 84 (longitude, latitude) pair."""
    if not _is_finite_number(lon) or not _is_finite_number(lat):
        raise InvalidCoordinatesError(
            f"Coordinates must be finite numeric values; received lon={lon!r}, lat={lat!r}."
        )
    lon_f = float(lon)
    lat_f = float(lat)
    if not (-180.0 <= lon_f <= 180.0):
        raise InvalidCoordinatesError(
            f"Longitude {lon_f} is outside valid WGS 84 bounds [-180.0, 180.0]."
        )
    if not (-90.0 <= lat_f <= 90.0):
        raise InvalidCoordinatesError(
            f"Latitude {lat_f} is outside valid WGS 84 bounds [-90.0, 90.0]."
        )
    return lon_f, lat_f


def _validate_position(pos: Any) -> List[float]:
    if not isinstance(pos, (list, tuple)) or len(pos) < 2 or len(pos) > 3:
        raise InvalidGeometryError(
            f"Position must be [longitude, latitude] (or [lon, lat, elev]); received {pos!r}."
        )
    if len(pos) == 3 and not _is_finite_number(pos[2]):
        raise InvalidCoordinatesError(f"Elevation coordinate must be a finite number; received {pos[2]!r}.")
    lon_f, lat_f = validate_lon_lat(pos[0], pos[1])
    if len(pos) == 3:
        return [lon_f, lat_f, float(pos[2])]
    return [lon_f, lat_f]


def _validate_linestring_coords(coords: Any) -> List[List[float]]:
    if not isinstance(coords, (list, tuple)) or len(coords) < 2:
        raise InvalidGeometryError("LineString must contain at least 2 coordinate positions.")
    return [_validate_position(p) for p in coords]


def _validate_polygon_coords(coords: Any) -> List[List[List[float]]]:
    if not isinstance(coords, (list, tuple)) or len(coords) < 1:
        raise InvalidGeometryError("Polygon must contain at least one linear ring.")
    rings: List[List[List[float]]] = []
    for ring_idx, ring in enumerate(coords):
        if not isinstance(ring, (list, tuple)) or len(ring) < 4:
            raise InvalidGeometryError(
                f"Polygon ring {ring_idx} must contain at least 4 positions."
            )
        norm_ring = [_validate_position(p) for p in ring]
        if norm_ring[0][:2] != norm_ring[-1][:2]:
            raise InvalidGeometryError(
                f"Polygon ring {ring_idx} is not closed (first and last positions must match)."
            )
        rings.append(norm_ring)
    return rings


def _iter_positions(geom_type: str, coords: Any) -> List[List[float]]:
    if geom_type == "Point":
        return [coords]
    if geom_type in ("LineString", "MultiPoint"):
        return list(coords)
    if geom_type in ("Polygon", "MultiLineString"):
        return [pt for part in coords for pt in part]
    if geom_type == "MultiPolygon":
        return [pt for poly in coords for ring in poly for pt in ring]
    return []


def _format_coord_pair_wkt(pos: Sequence[float]) -> str:
    return f"{pos[0]} {pos[1]}"


def _to_ewkt(geom_type: str, coords: Any) -> str:
    if geom_type == "Point":
        return f"SRID=4326;POINT({_format_coord_pair_wkt(coords)})"
    if geom_type == "LineString":
        pts = ", ".join(_format_coord_pair_wkt(p) for p in coords)
        return f"SRID=4326;LINESTRING({pts})"
    if geom_type == "Polygon":
        rings_wkt = []
        for ring in coords:
            pts = ", ".join(_format_coord_pair_wkt(p) for p in ring)
            rings_wkt.append(f"({pts})")
        return f"SRID=4326;POLYGON({', '.join(rings_wkt)})"
    if geom_type == "MultiPoint":
        pts = ", ".join(f"({_format_coord_pair_wkt(p)})" for p in coords)
        return f"SRID=4326;MULTIPOINT({pts})"
    if geom_type == "MultiLineString":
        lines_wkt = []
        for line in coords:
            pts = ", ".join(_format_coord_pair_wkt(p) for p in line)
            lines_wkt.append(f"({pts})")
        return f"SRID=4326;MULTILINESTRING({', '.join(lines_wkt)})"
    if geom_type == "MultiPolygon":
        polys_wkt = []
        for poly in coords:
            rings_wkt = []
            for ring in poly:
                pts = ", ".join(_format_coord_pair_wkt(p) for p in ring)
                rings_wkt.append(f"({pts})")
            polys_wkt.append(f"({', '.join(rings_wkt)})")
        return f"SRID=4326;MULTIPOLYGON({', '.join(polys_wkt)})"
    raise UnsupportedGeometryTypeError(f"Unsupported geometry type '{geom_type}'.")


def validate_and_normalize_geometry(geometry: Any) -> NormalizedGeometry:
    """Validates a GeoJSON-like geometry dictionary and computes envelope, centroid, and EWKT."""
    if not isinstance(geometry, dict):
        raise InvalidGeometryError("Geometry must be a JSON object with 'type' and 'coordinates'.")

    raw_type = geometry.get("type")
    if not isinstance(raw_type, str) or not raw_type.strip():
        raise InvalidGeometryError("Geometry is missing a valid 'type' field.")

    canonical_type = _CANONICAL_GEOM_TYPES.get(raw_type.strip().lower())
    if canonical_type is None:
        raise UnsupportedGeometryTypeError(
            f"Unsupported geometry type '{raw_type}'. Supported types: {', '.join(SUPPORTED_GEOMETRY_TYPES)}."
        )

    if "coordinates" not in geometry:
        raise InvalidGeometryError(f"Geometry of type '{canonical_type}' is missing 'coordinates'.")

    raw_coords = geometry["coordinates"]

    if canonical_type == "Point":
        norm_coords: Any = _validate_position(raw_coords)
    elif canonical_type == "LineString":
        norm_coords = _validate_linestring_coords(raw_coords)
    elif canonical_type == "Polygon":
        norm_coords = _validate_polygon_coords(raw_coords)
    elif canonical_type == "MultiPoint":
        if not isinstance(raw_coords, (list, tuple)) or len(raw_coords) < 1:
            raise InvalidGeometryError("MultiPoint must contain at least one position.")
        norm_coords = [_validate_position(p) for p in raw_coords]
    elif canonical_type == "MultiLineString":
        if not isinstance(raw_coords, (list, tuple)) or len(raw_coords) < 1:
            raise InvalidGeometryError("MultiLineString must contain at least one LineString.")
        norm_coords = [_validate_linestring_coords(line) for line in raw_coords]
    elif canonical_type == "MultiPolygon":
        if not isinstance(raw_coords, (list, tuple)) or len(raw_coords) < 1:
            raise InvalidGeometryError("MultiPolygon must contain at least one Polygon.")
        norm_coords = [_validate_polygon_coords(poly) for poly in raw_coords]
    else:
        raise UnsupportedGeometryTypeError(f"Unsupported geometry type '{canonical_type}'.")

    positions = _iter_positions(canonical_type, norm_coords)
    lons = [p[0] for p in positions]
    lats = [p[1] for p in positions]

    min_lon, max_lon = min(lons), max(lons)
    min_lat, max_lat = min(lats), max(lats)

    if canonical_type == "Point":
        centroid_lon, centroid_lat = norm_coords[0], norm_coords[1]
    elif canonical_type == "Polygon":
        outer = norm_coords[0][:-1]
        centroid_lon = sum(p[0] for p in outer) / len(outer)
        centroid_lat = sum(p[1] for p in outer) / len(outer)
    else:
        centroid_lon = sum(lons) / len(lons)
        centroid_lat = sum(lats) / len(lats)

    geojson_obj = {"type": canonical_type, "coordinates": norm_coords}
    return NormalizedGeometry(
        geometry_type=canonical_type,
        geojson=geojson_obj,
        geojson_text=json.dumps(geojson_obj, separators=(",", ":")),
        ewkt=_to_ewkt(canonical_type, norm_coords),
        latitude=centroid_lat,
        longitude=centroid_lon,
        min_lat=min_lat,
        max_lat=max_lat,
        min_lon=min_lon,
        max_lon=max_lon,
    )


def _split_top_level_wkt(inner: str) -> List[str]:
    """Splits a WKT coordinate group string on top-level commas (outside parentheses)."""
    parts: List[str] = []
    depth = 0
    start = 0
    for idx, ch in enumerate(inner):
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth < 0:
                raise InvalidGeometryError("Malformed WKT: unbalanced closing parenthesis.")
        elif ch == "," and depth == 0:
            parts.append(inner[start:idx].strip())
            start = idx + 1
    if depth != 0:
        raise InvalidGeometryError("Malformed WKT: unclosed parenthesis.")
    tail = inner[start:].strip()
    if tail:
        parts.append(tail)
    return parts


def _parse_wkt_point_text(token: str) -> List[float]:
    clean = token.strip()
    if clean.startswith("(") and clean.endswith(")"):
        clean = clean[1:-1].strip()
    nums = clean.split()
    if len(nums) not in (2, 3):
        raise InvalidGeometryError(f"Invalid WKT coordinate tuple '{token}'.")
    try:
        parsed = [float(x) for x in nums]
    except ValueError as exc:
        raise InvalidCoordinatesError(f"Non-numeric WKT coordinate '{token}': {exc}") from exc
    return _validate_position(parsed)


def _parse_wkt_coord_seq(seq_text: str) -> List[List[float]]:
    clean = seq_text.strip()
    if not (clean.startswith("(") and clean.endswith(")")):
        raise InvalidGeometryError("Malformed WKT coordinate sequence; expected parentheses.")
    inner = clean[1:-1].strip()
    if not inner:
        raise InvalidGeometryError("Empty WKT coordinate sequence.")
    return [_parse_wkt_point_text(item) for item in _split_top_level_wkt(inner)]


def parse_wkt_geometry(wkt_text: str) -> Dict[str, Any]:
    """Parses a standard OGC WKT (or EWKT with SRID=4326) string into a GeoJSON geometry dict."""
    if not isinstance(wkt_text, str) or not wkt_text.strip():
        raise InvalidGeometryError("Empty WKT geometry string.")

    text = wkt_text.strip()
    if text.upper().startswith("SRID="):
        if ";" not in text:
            raise InvalidGeometryError("Malformed EWKT string missing ';' after SRID.")
        srid_part, text = text.split(";", 1)
        srid_val = srid_part.split("=", 1)[1].strip()
        validate_and_normalize_crs(f"EPSG:{srid_val}")
        text = text.strip()

    paren_idx = text.find("(")
    if paren_idx == -1 or not text.endswith(")"):
        raise InvalidGeometryError(f"Malformed WKT geometry '{wkt_text}'.")

    raw_type = text[:paren_idx].strip()
    if raw_type.upper().endswith(" EMPTY") or "EMPTY" in text[paren_idx:].upper():
        raise InvalidGeometryError("Empty WKT geometries are not supported.")

    canonical_type = _CANONICAL_GEOM_TYPES.get(raw_type.lower())
    if canonical_type is None:
        raise UnsupportedGeometryTypeError(
            f"Unsupported WKT geometry type '{raw_type}'. "
            f"Supported types: {', '.join(SUPPORTED_GEOMETRY_TYPES)}."
        )

    body = text[paren_idx:].strip()

    if canonical_type == "Point":
        coords: Any = _parse_wkt_point_text(body)
    elif canonical_type == "LineString":
        coords = _parse_wkt_coord_seq(body)
    elif canonical_type == "Polygon":
        if not (body.startswith("(") and body.endswith(")")):
            raise InvalidGeometryError("Malformed WKT Polygon.")
        inner = body[1:-1].strip()
        coords = [_parse_wkt_coord_seq(ring) for ring in _split_top_level_wkt(inner)]
    elif canonical_type == "MultiPoint":
        if not (body.startswith("(") and body.endswith(")")):
            raise InvalidGeometryError("Malformed WKT MultiPoint.")
        inner = body[1:-1].strip()
        coords = [_parse_wkt_point_text(pt) for pt in _split_top_level_wkt(inner)]
    elif canonical_type == "MultiLineString":
        if not (body.startswith("(") and body.endswith(")")):
            raise InvalidGeometryError("Malformed WKT MultiLineString.")
        inner = body[1:-1].strip()
        coords = [_parse_wkt_coord_seq(line) for line in _split_top_level_wkt(inner)]
    elif canonical_type == "MultiPolygon":
        if not (body.startswith("(") and body.endswith(")")):
            raise InvalidGeometryError("Malformed WKT MultiPolygon.")
        inner = body[1:-1].strip()
        polys = []
        for poly_str in _split_top_level_wkt(inner):
            p_clean = poly_str.strip()
            if not (p_clean.startswith("(") and p_clean.endswith(")")):
                raise InvalidGeometryError("Malformed WKT MultiPolygon member.")
            polys.append([_parse_wkt_coord_seq(r) for r in _split_top_level_wkt(p_clean[1:-1].strip())])
        coords = polys
    else:
        raise UnsupportedGeometryTypeError(f"Unsupported WKT geometry type '{raw_type}'.")

    return {"type": canonical_type, "coordinates": coords}


def parse_bbox(bbox_str: str) -> Tuple[float, float, float, float]:
    """Parses and validates a 'min_lon,min_lat,max_lon,max_lat' bounding-box query string."""
    parts = [p.strip() for p in bbox_str.split(",")]
    if len(parts) != 4:
        raise ValueError(
            "Invalid bbox format. Expected 4 comma-separated numbers: min_lon,min_lat,max_lon,max_lat."
        )
    try:
        min_lon, min_lat, max_lon, max_lat = (float(p) for p in parts)
    except ValueError as exc:
        raise ValueError(f"Bounding-box coordinates must be numeric: {exc}") from exc

    if not all(math.isfinite(v) for v in (min_lon, min_lat, max_lon, max_lat)):
        raise ValueError("Bounding-box coordinates must be finite numbers.")

    if not (-180.0 <= min_lon <= 180.0 and -180.0 <= max_lon <= 180.0):
        raise ValueError("Bounding-box longitudes must be within [-180.0, 180.0].")
    if not (-90.0 <= min_lat <= 90.0 and -90.0 <= max_lat <= 90.0):
        raise ValueError("Bounding-box latitudes must be within [-90.0, 90.0].")
    if min_lon > max_lon:
        raise ValueError(f"Invalid bbox: min_lon ({min_lon}) cannot exceed max_lon ({max_lon}).")
    if min_lat > max_lat:
        raise ValueError(f"Invalid bbox: min_lat ({min_lat}) cannot exceed max_lat ({max_lat}).")

    return min_lon, min_lat, max_lon, max_lat


def haversine_distance_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Computes great-circle distance in meters between two WGS 84 coordinates."""
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)

    a = math.sin(dphi / 2.0) ** 2 + math.cos(phi1) * math.cos(phi2) * (math.sin(dlambda / 2.0) ** 2)
    c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))
    return EARTH_RADIUS_M * c


def _point_to_segment_distance_m(
    lat: float,
    lon: float,
    p1: Sequence[float],
    p2: Sequence[float],
) -> float:
    """Approximate minimum geodesic distance in meters from (lat, lon) to segment p1->p2."""
    lon1, lat1 = p1[0], p1[1]
    lon2, lat2 = p2[0], p2[1]
    if lon1 == lon2 and lat1 == lat2:
        return haversine_distance_m(lat, lon, lat1, lon1)

    # Equirectangular projection centered at query latitude for small segment interpolation
    cos_lat = max(math.cos(math.radians(lat)), 1e-6)
    ax, ay = (lon1 - lon) * cos_lat, (lat1 - lat)
    bx, by = (lon2 - lon) * cos_lat, (lat2 - lat)
    dx, dy = bx - ax, by - ay
    denom = dx * dx + dy * dy
    t = 0.0 if denom == 0.0 else max(0.0, min(1.0, -(ax * dx + ay * dy) / denom))
    proj_lon = lon1 + t * (lon2 - lon1)
    proj_lat = lat1 + t * (lat2 - lat1)
    return haversine_distance_m(lat, lon, proj_lat, proj_lon)


def _point_in_ring(lon: float, lat: float, ring: Sequence[Sequence[float]]) -> bool:
    inside = False
    for i in range(len(ring) - 1):
        x1, y1 = ring[i][0], ring[i][1]
        x2, y2 = ring[i + 1][0], ring[i + 1][1]
        if (y1 > lat) != (y2 > lat):
            x_intersect = (x2 - x1) * (lat - y1) / (y2 - y1) + x1
            if lon < x_intersect:
                inside = not inside
    return inside


def point_to_geojson_distance_m(lat: float, lon: float, geojson_obj: Dict[str, Any]) -> float:
    """Computes distance in meters from (lat, lon) to a GeoJSON geometry for SQLite fallback."""
    gtype = geojson_obj["type"]
    coords = geojson_obj["coordinates"]

    if gtype == "Point":
        return haversine_distance_m(lat, lon, coords[1], coords[0])
    if gtype == "MultiPoint":
        return min(haversine_distance_m(lat, lon, pt[1], pt[0]) for pt in coords)
    if gtype == "LineString":
        return min(
            _point_to_segment_distance_m(lat, lon, coords[i], coords[i + 1])
            for i in range(len(coords) - 1)
        )
    if gtype == "MultiLineString":
        return min(
            _point_to_segment_distance_m(lat, lon, line[i], line[i + 1])
            for line in coords
            for i in range(len(line) - 1)
        )
    if gtype == "Polygon":
        if _point_in_ring(lon, lat, coords[0]):
            in_hole = any(_point_in_ring(lon, lat, hole) for hole in coords[1:])
            if not in_hole:
                return 0.0
        return min(
            _point_to_segment_distance_m(lat, lon, ring[i], ring[i + 1])
            for ring in coords
            for i in range(len(ring) - 1)
        )
    if gtype == "MultiPolygon":
        dists: List[float] = []
        for poly in coords:
            if _point_in_ring(lon, lat, poly[0]) and not any(_point_in_ring(lon, lat, h) for h in poly[1:]):
                return 0.0
            for ring in poly:
                for i in range(len(ring) - 1):
                    dists.append(_point_to_segment_distance_m(lat, lon, ring[i], ring[i + 1]))
        return min(dists)
    return float("inf")


def apply_bbox_filter(query: Any, model: Type[ModelT], bbox: Tuple[float, float, float, float], dialect_name: str) -> Any:
    """Applies a bounding-box filter using PostGIS ST_Intersects on PostgreSQL or numeric envelope on SQLite."""
    min_lon, min_lat, max_lon, max_lat = bbox
    if dialect_name == "postgresql":
        envelope = func.ST_MakeEnvelope(min_lon, min_lat, max_lon, max_lat, 4326)
        return query.where(func.ST_Intersects(model.geom, envelope))

    if hasattr(model, "min_lon"):
        return query.where(
            and_(
                model.max_lon >= min_lon,
                model.min_lon <= max_lon,
                model.max_lat >= min_lat,
                model.min_lat <= max_lat,
            )
        )

    return query.where(
        and_(
            model.longitude >= min_lon,
            model.longitude <= max_lon,
            model.latitude >= min_lat,
            model.latitude <= max_lat,
        )
    )


def query_nearby_features(
    db: Session,
    model: Type[ModelT],
    lat: float,
    lon: float,
    radius_m: float,
    limit: int,
    category: Optional[str] = None,
    dataset_id: Optional[int] = None,
    approved_only: bool = False,
) -> List[Tuple[ModelT, float]]:
    """Queries nearby spatial features within `radius_m` meters sorted by ascending distance."""
    dialect_name = db.get_bind().dialect.name

    if dialect_name == "postgresql":
        ref_geog = cast(func.ST_SetSRID(func.ST_MakePoint(lon, lat), 4326), Geography)
        geom_geog = cast(model.geom, Geography)
        distance_col = func.ST_Distance(geom_geog, ref_geog).label("distance_m")
        stmt = select(model, distance_col).where(func.ST_DWithin(geom_geog, ref_geog, radius_m))
        if hasattr(model, "dataset"):
            stmt = stmt.options(joinedload(model.dataset))
        if approved_only and hasattr(model, "status"):
            stmt = stmt.where(model.status == SubmissionStatus.APPROVED)
        if category is not None:
            stmt = stmt.where(model.category == category)
        if dataset_id is not None and hasattr(model, "dataset_id"):
            stmt = stmt.where(model.dataset_id == dataset_id)
        stmt = stmt.order_by(distance_col.asc()).limit(limit)
        rows = db.execute(stmt).all()
        return [(row[0], float(row[1])) for row in rows]

    # SQLite fallback: conservative degree bounding-box prefilter + exact distance ranking
    stmt = select(model)
    if hasattr(model, "dataset"):
        stmt = stmt.options(joinedload(model.dataset))
    if approved_only and hasattr(model, "status"):
        stmt = stmt.where(model.status == SubmissionStatus.APPROVED)
    if category is not None:
        stmt = stmt.where(model.category == category)
    if dataset_id is not None and hasattr(model, "dataset_id"):
        stmt = stmt.where(model.dataset_id == dataset_id)

    lat_delta = (radius_m / 111_320.0) + 0.01
    min_lat = max(-90.0, lat - lat_delta)
    max_lat = min(90.0, lat + lat_delta)
    cos_lat = max(math.cos(math.radians(lat)), 0.01)
    lon_delta = (radius_m / (111_320.0 * cos_lat)) + 0.01

    if hasattr(model, "min_lat"):
        stmt = stmt.where(and_(model.max_lat >= min_lat, model.min_lat <= max_lat))
        if abs(lon) + lon_delta <= 180.0:
            stmt = stmt.where(and_(model.max_lon >= lon - lon_delta, model.min_lon <= lon + lon_delta))
    else:
        stmt = stmt.where(and_(model.latitude >= min_lat, model.latitude <= max_lat))
        if abs(lon) + lon_delta <= 180.0:
            stmt = stmt.where(and_(model.longitude >= lon - lon_delta, model.longitude <= lon + lon_delta))

    candidates = db.scalars(stmt).all()
    results: List[Tuple[ModelT, float]] = []
    for item in candidates:
        if hasattr(item, "geometry_geojson") and item.geometry_geojson:
            dist = point_to_geojson_distance_m(lat, lon, json.loads(item.geometry_geojson))
        else:
            dist = haversine_distance_m(lat, lon, item.latitude, item.longitude)
        if dist <= radius_m:
            results.append((item, round(dist, 3)))

    results.sort(key=lambda pair: pair[1])
    return results[:limit]
