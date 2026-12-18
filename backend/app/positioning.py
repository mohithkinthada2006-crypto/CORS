"""CORS / GNSS Positioning Provenance and Pure-Python NMEA 0183 Parser.

Provides:
- Strict 8-bit XOR checksum validation for NMEA 0183 sentences.
- High-fidelity parsing of GGA (Global Positioning System Fix Data) sentences.
- Optional parsing of RMC (Recommended Minimum Specific GNSS Data) sentences for time/date extraction.
- Accurate conversion from NMEA degree-minute (ddmm.mmmm / dddmm.mmmm) coordinates to WGS 84 decimal degrees.
- Coordinate range and hemisphere validation (-90 to +90 lat, -180 to +180 lon).
- Hardware telemetry extraction: fix quality indicator, satellite count, HDOP, altitude, geoidal separation.
- Robust error handling without unhandled exceptions for malformed or untrusted user input.
- Pure Python implementation completely decoupled from FastAPI and SQLAlchemy for direct unit-testing.

Honest Provenance Rule:
    A high satellite count, low HDOP, or an NMEA fix quality of 4 (RTK Fixed)
    does NOT automatically make a coordinate "CORS-verified" on the server.
    CORS verification requires independent validation against an authoritative
    reference station network. The `cors_verified` flag unconditionally defaults to False.
"""

from dataclasses import dataclass
import re
from typing import List, Optional, Tuple


class NMEAError(ValueError):
    """Base exception for NMEA 0183 parsing errors."""
    pass


class NMEAChecksumError(NMEAError):
    """Raised when an NMEA sentence fails 8-bit XOR checksum verification."""
    pass


class NMEAFormatError(NMEAError):
    """Raised when an NMEA sentence has malformed syntax, fields, or invalid coordinates."""
    pass


# Standard NMEA 0183 GGA GPS Quality Indicators (Field 6)
GGA_FIX_QUALITY_DESCRIPTIONS = {
    0: "Invalid / No fix",
    1: "Autonomous GNSS fix",
    2: "DGPS / SBAS fix",
    3: "PPS fix",
    4: "RTK Fixed",
    5: "RTK Float",
    6: "Estimated / Dead reckoning",
    7: "Manual input mode",
    8: "Simulation mode",
}


@dataclass
class NMEAParseResult:
    """Structured result returned by NMEA parsing functions."""
    is_valid: bool
    talker_id: Optional[str] = None
    sentence_type: Optional[str] = None
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    altitude_m: Optional[float] = None
    gnss_fix_quality: Optional[int] = None
    fix_quality_description: Optional[str] = None
    satellite_count: Optional[int] = None
    hdop: Optional[float] = None
    utc_time: Optional[str] = None
    geoidal_separation_m: Optional[float] = None
    age_of_diff_corr_s: Optional[float] = None
    diff_station_id: Optional[str] = None
    raw_sentence: str = ""
    error_message: Optional[str] = None
    cors_verified: bool = False  # Cardinal Rule: Telemetry parsing alone NEVER establishes CORS verification


def compute_nmea_checksum(sentence_body: str) -> str:
    """Calculates the standard 8-bit XOR checksum for an NMEA sentence body.

    Args:
        sentence_body: String characters between '$' (exclusive) and '*' (exclusive).

    Returns:
        Two-character uppercase hexadecimal checksum string (e.g., '47', '2A').
    """
    xor_sum = 0
    for char in sentence_body:
        xor_sum ^= ord(char)
    return f"{xor_sum:02X}"


def validate_nmea_checksum(sentence: str) -> Tuple[bool, str, str, str]:
    """Validates the 8-bit XOR checksum of an NMEA 0183 sentence.

    Args:
        sentence: Raw NMEA sentence with leading '$' and trailing '*hh'.

    Returns:
        Tuple of (is_valid: bool, sentence_body: str, expected_checksum: str, actual_checksum: str).

    Raises:
        NMEAFormatError: If the sentence does not begin with '$' or lacks a checksum delimiter '*'.
    """
    clean = sentence.strip()
    if not clean:
        raise NMEAFormatError("Empty NMEA sentence.")

    if not clean.startswith("$"):
        raise NMEAFormatError("NMEA sentence must begin with '$'.")

    if "*" not in clean:
        raise NMEAFormatError("NMEA sentence lacks checksum delimiter '*'.")

    # Split into body (between '$' and '*') and checksum (after '*')
    dollar_idx = clean.find("$")
    star_idx = clean.rfind("*")

    if dollar_idx > star_idx:
        raise NMEAFormatError("Malformed sentence: '$' found after '*'.")

    body = clean[dollar_idx + 1:star_idx]
    actual_checksum = clean[star_idx + 1:].strip()

    if len(actual_checksum) != 2:
        raise NMEAFormatError(
            f"Invalid checksum length: expected 2 hex characters, got '{actual_checksum}'."
        )

    try:
        int(actual_checksum, 16)
    except ValueError:
        raise NMEAFormatError(
            f"Non-hexadecimal characters in checksum: '{actual_checksum}'."
        )

    expected_checksum = compute_nmea_checksum(body)
    is_valid = actual_checksum.upper() == expected_checksum.upper()
    return is_valid, body, expected_checksum, actual_checksum.upper()


def convert_dm_to_dd(coord_str: str, hemisphere: str, is_longitude: bool = False) -> float:
    """Converts NMEA degree-minute format to standard WGS 84 decimal degrees.

    Latitude format:  ddmm.mmmm...  (2 degree digits, remainder minutes)
    Longitude format: dddmm.mmmm... (3 degree digits, remainder minutes)

    Args:
        coord_str: Raw coordinate string (e.g., '2836.8340' or '07712.5400').
        hemisphere: Direction indicator ('N', 'S', 'E', or 'W').
        is_longitude: True if parsing longitude (3 degree digits), False for latitude (2 digits).

    Returns:
        Decimal degrees as float.

    Raises:
        NMEAFormatError: If minutes >= 60, degrees out of bounds, or hemisphere is invalid.
    """
    clean_coord = coord_str.strip()
    clean_hemi = hemisphere.strip().upper()

    if not clean_coord:
        raise NMEAFormatError("Empty coordinate field.")

    degree_digits = 3 if is_longitude else 2
    if len(clean_coord) < degree_digits:
        raise NMEAFormatError(
            f"Coordinate string '{clean_coord}' too short for degree-minute parsing."
        )

    # Validate numeric characters (allowing one decimal point)
    try:
        degrees = float(clean_coord[:degree_digits])
        minutes = float(clean_coord[degree_digits:])
    except ValueError as exc:
        raise NMEAFormatError(f"Non-numeric coordinate value '{clean_coord}': {exc}") from exc

    if minutes < 0.0 or minutes >= 60.0:
        raise NMEAFormatError(
            f"Invalid minutes '{minutes}' in '{clean_coord}': minutes must be in range [0.0, 60.0)."
        )

    decimal_degrees = degrees + (minutes / 60.0)

    # Validate hemisphere and apply sign
    if is_longitude:
        if clean_hemi not in ("E", "W"):
            raise NMEAFormatError(
                f"Invalid longitude hemisphere '{clean_hemi}'. Must be 'E' or 'W'."
            )
        if clean_hemi == "W":
            decimal_degrees = -decimal_degrees
        if not (-180.0 <= decimal_degrees <= 180.0):
            raise NMEAFormatError(
                f"Parsed longitude {decimal_degrees}° out of range [-180.0, 180.0]."
            )
    else:
        if clean_hemi not in ("N", "S"):
            raise NMEAFormatError(
                f"Invalid latitude hemisphere '{clean_hemi}'. Must be 'N' or 'S'."
            )
        if clean_hemi == "S":
            decimal_degrees = -decimal_degrees
        if not (-90.0 <= decimal_degrees <= 90.0):
            raise NMEAFormatError(
                f"Parsed latitude {decimal_degrees}° out of range [-90.0, 90.0]."
            )

    return decimal_degrees


def format_nmea_utc_time(raw_time: str) -> Optional[str]:
    """Formats raw NMEA time string (hhmmss or hhmmss.ss) into standard 'hh:mm:ss'."""
    clean = raw_time.strip()
    if not clean or len(clean) < 6:
        return None
    try:
        hours = clean[0:2]
        minutes = clean[2:4]
        seconds = clean[4:]
        h_int = int(hours)
        m_int = int(minutes)
        s_float = float(seconds)
        if not (0 <= h_int <= 23 and 0 <= m_int <= 59 and 0 <= s_float < 60.0):
            return None
        return f"{hours}:{minutes}:{seconds}"
    except (ValueError, IndexError):
        return None


def parse_gga(sentence: str) -> NMEAParseResult:
    """Parses a Global Positioning System Fix Data (GGA) sentence.

    Expected structure:
    $GNGGA,hhmmss.ss,ddmm.mmmm,N,dddmm.mmmm,E,q,ss,h.h,a.a,M,g.g,M,d.d,xxxx*hh

    Fields:
      0: Sentence Identifier ($GPGGA, $GNGGA, etc.)
      1: UTC Time of position fix
      2: Latitude
      3: Latitude Hemisphere (N/S)
      4: Longitude
      5: Longitude Hemisphere (E/W)
      6: GPS Quality Indicator (0=Invalid, 1=Auto, 2=DGPS, 4=RTK Fixed, 5=RTK Float, etc.)
      7: Number of satellites in use (00-32+)
      8: Horizontal Dilution of Precision (HDOP)
      9: Antenna altitude above mean sea level
     10: Units of altitude ('M' for meters)
     11: Geoidal separation
     12: Units of geoidal separation ('M' for meters)
     13: Age of differential corrections (seconds, nullable)
     14: Differential reference station ID (nullable)
    """
    clean = sentence.strip()

    try:
        is_valid, body, expected_cs, actual_cs = validate_nmea_checksum(clean)
    except NMEAFormatError as exc:
        return NMEAParseResult(
            is_valid=False,
            raw_sentence=clean,
            error_message=str(exc),
            cors_verified=False,
        )

    if not is_valid:
        return NMEAParseResult(
            is_valid=False,
            raw_sentence=clean,
            error_message=f"Invalid NMEA checksum: expected '{expected_cs}', received '{actual_cs}'.",
            cors_verified=False,
        )

    fields = body.split(",")
    if len(fields) < 14:
        return NMEAParseResult(
            is_valid=False,
            raw_sentence=clean,
            error_message=f"Malformed GGA sentence: expected at least 14 comma-separated fields, got {len(fields)}.",
            cors_verified=False,
        )

    tag = fields[0].upper()
    talker_id = tag[:2] if len(tag) >= 5 else None
    sentence_type = tag[2:] if len(tag) >= 5 else tag

    if sentence_type != "GGA":
        return NMEAParseResult(
            is_valid=False,
            raw_sentence=clean,
            error_message=f"Sentence formatter '{sentence_type}' is not GGA.",
            cors_verified=False,
        )

    # 1. UTC Time
    utc_time = format_nmea_utc_time(fields[1])

    # 2. Fix Quality Indicator
    gnss_fix_quality: Optional[int] = None
    fix_quality_desc: Optional[str] = None
    raw_quality = fields[6].strip()
    if raw_quality:
        try:
            gnss_fix_quality = int(raw_quality)
            fix_quality_desc = GGA_FIX_QUALITY_DESCRIPTIONS.get(
                gnss_fix_quality, f"User-defined fix mode ({gnss_fix_quality})"
            )
        except ValueError:
            return NMEAParseResult(
                is_valid=False,
                raw_sentence=clean,
                error_message=f"Malformed fix quality indicator '{raw_quality}'.",
                cors_verified=False,
            )

    # 3. Coordinates
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    raw_lat = fields[2].strip()
    hemi_lat = fields[3].strip()
    raw_lon = fields[4].strip()
    hemi_lon = fields[5].strip()

    # If coordinates are present, parse them
    if raw_lat or raw_lon:
        if not (raw_lat and hemi_lat and raw_lon and hemi_lon):
            return NMEAParseResult(
                is_valid=False,
                raw_sentence=clean,
                error_message="Incomplete coordinates: latitude, longitude, and both hemisphere indicators are required.",
                cors_verified=False,
            )
        try:
            latitude = convert_dm_to_dd(raw_lat, hemi_lat, is_longitude=False)
            longitude = convert_dm_to_dd(raw_lon, hemi_lon, is_longitude=True)
        except NMEAFormatError as exc:
            return NMEAParseResult(
                is_valid=False,
                raw_sentence=clean,
                error_message=f"Coordinate conversion error: {exc}",
                cors_verified=False,
            )
    else:
        # Valid sentence with empty coordinates (e.g., receiver searching for satellites with fix quality 0)
        latitude = None
        longitude = None

    # 4. Satellite count
    satellite_count: Optional[int] = None
    raw_sats = fields[7].strip()
    if raw_sats:
        try:
            val = int(raw_sats)
            if val >= 0:
                satellite_count = val
        except ValueError:
            pass

    # 5. HDOP
    hdop: Optional[float] = None
    raw_hdop = fields[8].strip()
    if raw_hdop:
        try:
            val = float(raw_hdop)
            if val >= 0.0:
                hdop = val
        except ValueError:
            pass

    # 6. Altitude
    altitude_m: Optional[float] = None
    raw_alt = fields[9].strip()
    if raw_alt:
        try:
            altitude_m = float(raw_alt)
        except ValueError:
            pass

    # 7. Geoidal separation
    geoidal_separation_m: Optional[float] = None
    if len(fields) > 11:
        raw_geoid = fields[11].strip()
        if raw_geoid:
            try:
                geoidal_separation_m = float(raw_geoid)
            except ValueError:
                pass

    # 8. Age of differential corrections
    age_of_diff_corr_s: Optional[float] = None
    if len(fields) > 13:
        raw_age = fields[13].strip()
        if raw_age:
            try:
                age_of_diff_corr_s = float(raw_age)
            except ValueError:
                pass

    # 9. Differential station ID
    diff_station_id: Optional[str] = None
    if len(fields) > 14:
        raw_station = fields[14].strip()
        if raw_station:
            diff_station_id = raw_station

    return NMEAParseResult(
        is_valid=True,
        talker_id=talker_id,
        sentence_type="GGA",
        latitude=latitude,
        longitude=longitude,
        altitude_m=altitude_m,
        gnss_fix_quality=gnss_fix_quality,
        fix_quality_description=fix_quality_desc,
        satellite_count=satellite_count,
        hdop=hdop,
        utc_time=utc_time,
        geoidal_separation_m=geoidal_separation_m,
        age_of_diff_corr_s=age_of_diff_corr_s,
        diff_station_id=diff_station_id,
        raw_sentence=clean,
        error_message=None,
        cors_verified=False,
    )


def parse_rmc(sentence: str) -> NMEAParseResult:
    """Parses a Recommended Minimum Specific GNSS Data (RMC) sentence.

    Supported primarily for observation date verification.
    Expected structure:
    $GNRMC,hhmmss.ss,A,ddmm.mmmm,N,dddmm.mmmm,E,spd,cog,ddmmyy,mv,mvE,mode*hh
    """
    clean = sentence.strip()

    try:
        is_valid, body, expected_cs, actual_cs = validate_nmea_checksum(clean)
    except NMEAFormatError as exc:
        return NMEAParseResult(
            is_valid=False,
            raw_sentence=clean,
            error_message=str(exc),
            cors_verified=False,
        )

    if not is_valid:
        return NMEAParseResult(
            is_valid=False,
            raw_sentence=clean,
            error_message=f"Invalid NMEA checksum: expected '{expected_cs}', received '{actual_cs}'.",
            cors_verified=False,
        )

    fields = body.split(",")
    if len(fields) < 10:
        return NMEAParseResult(
            is_valid=False,
            raw_sentence=clean,
            error_message=f"Malformed RMC sentence: expected at least 10 comma-separated fields, got {len(fields)}.",
            cors_verified=False,
        )

    tag = fields[0].upper()
    talker_id = tag[:2] if len(tag) >= 5 else None
    sentence_type = tag[2:] if len(tag) >= 5 else tag

    if sentence_type != "RMC":
        return NMEAParseResult(
            is_valid=False,
            raw_sentence=clean,
            error_message=f"Sentence formatter '{sentence_type}' is not RMC.",
            cors_verified=False,
        )

    utc_time = format_nmea_utc_time(fields[1])
    status_flag = fields[2].strip().upper()
    is_active = status_flag == "A"

    latitude: Optional[float] = None
    longitude: Optional[float] = None
    raw_lat = fields[3].strip()
    hemi_lat = fields[4].strip()
    raw_lon = fields[5].strip()
    hemi_lon = fields[6].strip()

    if raw_lat and raw_lon and hemi_lat and hemi_lon:
        try:
            latitude = convert_dm_to_dd(raw_lat, hemi_lat, is_longitude=False)
            longitude = convert_dm_to_dd(raw_lon, hemi_lon, is_longitude=True)
        except NMEAFormatError as exc:
            return NMEAParseResult(
                is_valid=False,
                raw_sentence=clean,
                error_message=f"Coordinate conversion error: {exc}",
                cors_verified=False,
            )

    return NMEAParseResult(
        is_valid=True,
        talker_id=talker_id,
        sentence_type="RMC",
        latitude=latitude,
        longitude=longitude,
        utc_time=utc_time,
        raw_sentence=clean,
        error_message=None if is_active else "RMC status flag indicates receiver warning/void fix ('V').",
        cors_verified=False,
    )


def parse_nmea_sentence(sentence: str) -> NMEAParseResult:
    """Parses a single NMEA sentence (dispatching to GGA or RMC).

    Args:
        sentence: Raw NMEA sentence with leading '$' and trailing '*hh'.

    Returns:
        NMEAParseResult containing parsed telemetry or detailed validation error.
    """
    clean = sentence.strip()
    if not clean:
        return NMEAParseResult(
            is_valid=False,
            raw_sentence=clean,
            error_message="Empty NMEA sentence.",
            cors_verified=False,
        )

    # Identify sentence formatter
    dollar_idx = clean.find("$")
    if dollar_idx == -1:
        return NMEAParseResult(
            is_valid=False,
            raw_sentence=clean,
            error_message="NMEA sentence must begin with '$'.",
            cors_verified=False,
        )

    comma_idx = clean.find(",", dollar_idx)
    if comma_idx == -1:
        return NMEAParseResult(
            is_valid=False,
            raw_sentence=clean,
            error_message="Malformed NMEA sentence: missing comma delimiter after sentence identifier.",
            cors_verified=False,
        )

    tag = clean[dollar_idx + 1:comma_idx].upper()
    formatter = tag[2:] if len(tag) >= 5 else tag

    if formatter == "GGA":
        return parse_gga(clean)
    elif formatter == "RMC":
        return parse_rmc(clean)
    else:
        # Check checksum even on unsupported sentence so we don't return unsupported for corrupted data
        try:
            is_valid, _, expected, actual = validate_nmea_checksum(clean)
            if not is_valid:
                return NMEAParseResult(
                    is_valid=False,
                    raw_sentence=clean,
                    error_message=f"Invalid NMEA checksum: expected '{expected}', received '{actual}'.",
                    cors_verified=False,
                )
        except NMEAFormatError as exc:
            return NMEAParseResult(
                is_valid=False,
                raw_sentence=clean,
                error_message=str(exc),
                cors_verified=False,
            )

        return NMEAParseResult(
            is_valid=False,
            raw_sentence=clean,
            error_message=f"Unsupported NMEA sentence type '{formatter}'. Supported positioning types are GGA and RMC.",
            cors_verified=False,
        )


def parse_nmea_payload(payload: str) -> NMEAParseResult:
    """Parses an NMEA payload containing one or multiple sentences.

    Contract:
    - Maximum payload size is 2048 characters.
    - If multiple sentences are provided (e.g. multi-line stream capture),
      the parser prioritizes and extracts the primary GGA sentence.
    - If no GGA sentence is present, it falls back to the first valid positioning sentence (RMC).
    - If any targeted sentence fails checksum verification, it returns an invalid result.

    Args:
        payload: String containing one or multiple NMEA sentences.

    Returns:
        NMEAParseResult.
    """
    clean_payload = payload.strip()
    if not clean_payload:
        return NMEAParseResult(
            is_valid=False,
            raw_sentence="",
            error_message="Empty NMEA payload.",
            cors_verified=False,
        )

    if len(clean_payload) > 2048:
        return NMEAParseResult(
            is_valid=False,
            raw_sentence=clean_payload[:100] + "...",
            error_message=f"NMEA payload exceeds maximum length of 2048 characters ({len(clean_payload)} bytes).",
            cors_verified=False,
        )

    lines = [line.strip() for line in clean_payload.splitlines() if line.strip()]
    if not lines:
        return NMEAParseResult(
            is_valid=False,
            raw_sentence="",
            error_message="Empty NMEA payload after line trimming.",
            cors_verified=False,
        )

    # Validate integrity of every non-empty sentence in the payload.
    # Callers must not mistake partial parsing of a corrupted stream for complete validation.
    for idx, line in enumerate(lines, start=1):
        try:
            is_valid_cs, _, expected, actual = validate_nmea_checksum(line)
            if not is_valid_cs:
                return NMEAParseResult(
                    is_valid=False,
                    raw_sentence=line,
                    error_message=f"Corrupted sentence at line {idx}: Invalid NMEA checksum (expected '{expected}', received '{actual}').",
                    cors_verified=False,
                )
        except NMEAFormatError as exc:
            return NMEAParseResult(
                is_valid=False,
                raw_sentence=line,
                error_message=f"Malformed sentence at line {idx}: {exc}",
                cors_verified=False,
            )

    # 1. Search for primary GGA sentence
    for line in lines:
        if line.startswith("$") and (",GGA" in line.split(",")[0].upper() or (len(line) > 5 and line[3:6].upper() == "GGA")):
            return parse_gga(line)

    # 2. Search for secondary RMC sentence
    for line in lines:
        if line.startswith("$") and (",RMC" in line.split(",")[0].upper() or (len(line) > 5 and line[3:6].upper() == "RMC")):
            return parse_rmc(line)

    # 3. If neither GGA nor RMC is present, report unsupported type for the first sentence
    return parse_nmea_sentence(lines[0])
