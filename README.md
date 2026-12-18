# CORS Community Mapping Tool

**National AI Hackathon on CORS**  
A community infrastructure mapping application that allows students, residents, and local authorities to find, submit, verify, and update local infrastructure (schools, hospitals, roads, parks, utilities) with positioning provenance and CORS/GNSS precision readiness.

---

## 1. Project Architecture & File Responsibilities

```text
CORS/
├── .gitignore                    # Root repository gitignore
├── README.md                     # Comprehensive project documentation
└── backend/
    ├── .env.example              # Environment variables template with PostGIS config
    ├── .gitignore                # Backend-specific ignore rules
    ├── pytest.ini                # Pytest configuration and pythonpath definition
    ├── requirements.txt          # Python dependencies (FastAPI, SQLAlchemy, GeoAlchemy2, psycopg)
    ├── app/
    │   ├── __init__.py           # Package identity and version (0.2.0)
    │   ├── main.py               # FastAPI application entrypoint, CORS, route mounting
    │   ├── config.py             # Pydantic BaseSettings environment configuration
    │   ├── database.py           # SQLAlchemy engine, sessionmaker, get_db dependency, health check
    │   ├── models.py             # InfrastructureFeature SQLAlchemy spatial model (WGS 84 / EPSG:4326)
    │   ├── schemas.py            # Pydantic request, response, GeoJSON, and health models
    │   ├── routes.py             # Route handlers: /health, /api/features, /api/export/geojson
    │   ├── init_db.py            # Development database table & PostGIS initialization script
    │   ├── positioning.py        # Phase 3 placeholder: CORS / GNSS validation engine
    │   └── review.py             # Phase 4 placeholder: Moderation workflow engine
    └── tests/
        ├── __init__.py           # Test package indicator
        ├── conftest.py           # Test fixtures, SQLite isolation, dependency overrides
        ├── test_health.py        # Phase 1 health and OpenAPI discovery test suite
        └── test_features.py      # Phase 2 infrastructure CRUD, GeoJSON, and validation test suite
```

---

## 2. API Endpoints Table

| Method | Endpoint | Description | Public Access | Status Codes |
| :--- | :--- | :--- | :---: | :--- |
| `GET` | `/health` | Core service operational health check | Yes | `200` |
| `GET` | `/` | API discovery and welcome metadata | Yes | `200` |
| `GET` | `/docs` | Interactive Swagger UI documentation | Yes | `200` |
| `GET` | `/openapi.json` | OpenAPI 3.x specification schema | Yes | `200` |
| `GET` | `/api/health/database` | Database connectivity report (no credentials leaked) | Yes | `200` |
| `POST` | `/api/positioning/parse-nmea` | Parse and validate NMEA 0183 sentence telemetry | Yes | `200`, `422` |
| `POST` | `/api/features` | Submit new infrastructure location (queues in `pending_review`) | Yes | `201`, `422`, `503` |
| `GET` | `/api/features` | List approved public features (supports pagination & category filter) | Yes | `200`, `503` |
| `GET` | `/api/features/{id}` | Retrieve a single approved public feature by ID | Yes | `200`, `404`, `503` |
| `GET` | `/api/export/geojson` | Export approved features as standard RFC 7946 GeoJSON | Yes | `200`, `503` |

---

## 3. PostgreSQL & PostGIS Setup

The production database is **PostgreSQL** with the **PostGIS** spatial extension.

### Step 1: Install PostgreSQL and PostGIS
On Windows, install PostgreSQL via the official installer and include **PostGIS** from the Application Stack Builder.

### Step 2: Create Database and Enable PostGIS Extension
Open `psql` or pgAdmin:
```sql
CREATE DATABASE cors_mapping_db;
\c cors_mapping_db;
CREATE EXTENSION IF NOT EXISTS postgis;
```

### Step 3: Configure `.env`
In `backend/.env`, set your connection URL (using `psycopg` 3):
```dotenv
DATABASE_URL="postgresql+psycopg://cors_user:your_password@localhost:5432/cors_mapping_db"
```

### Step 4: Initialize Database Tables
Run the database initialization script:
```powershell
python -m app.init_db
```

---

## 4. Quickstart Guide (Windows 11 / PowerShell)

```powershell
# 1. Navigate to the backend directory
cd c:\Users\mohitkumar\Documents\CORS\backend

# 2. Create the Python virtual environment
python -m venv .venv

# 3. Activate the virtual environment
.\.venv\Scripts\Activate.ps1
# (If execution policy prevents script activation, run:
#  Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass)

# 4. Install dependencies
python -m pip install --upgrade pip
python -m pip install -r requirements.txt

# 5. Create local .env configuration
Copy-Item .env.example .env

# 6. Run the complete automated test suite (45 tests)
pytest

# 7. Start the FastAPI development server
uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

---

## 5. Example Requests and Responses

### A. Submit Infrastructure Location (`POST /api/features`)
**Request Body**:
```json
{
  "category": "school",
  "name": "Community Model High School",
  "description": "Primary gate on northern boundary",
  "latitude": 28.6139,
  "longitude": 77.2090,
  "positioning_method": "browser_gps",
  "device_accuracy": 6.5,
  "collected_at": "2026-10-28T12:00:00Z"
}
```

**Response (`201 Created`)**:
```json
{
  "id": 1,
  "category": "school",
  "name": "Community Model High School",
  "description": "Primary gate on northern boundary",
  "latitude": 28.6139,
  "longitude": 77.2090,
  "positioning_method": "browser_gps",
  "device_accuracy": 6.5,
  "collected_at": "2026-10-28T12:00:00Z",
  "status": "pending_review",
  "created_at": "2026-10-28T12:00:02.124589Z",
  "updated_at": "2026-10-28T12:00:02.124589Z",
  "cors_verified": false,
  "message": "Submission received successfully and queued as Pending Review for moderator verification."
}
```

---

### B. List Approved Public Features (`GET /api/features`)
**Query Parameters**: `?category=school&limit=50&offset=0`  
**Response (`200 OK`)**:
```json
{
  "items": [
    {
      "id": 1,
      "category": "school",
      "name": "Community Model High School",
      "description": "Primary gate on northern boundary",
      "latitude": 28.6139,
      "longitude": 77.2090,
      "positioning_method": "browser_gps",
      "device_accuracy": 6.5,
      "collected_at": "2026-10-28T12:00:00Z",
      "created_at": "2026-10-28T12:00:02.124589Z"
    }
  ],
  "total": 1,
  "limit": 50,
  "offset": 0
}
```

---

### C. GeoJSON Export (`GET /api/export/geojson`)
**Response (`200 OK`)**:
```json
{
  "type": "FeatureCollection",
  "crs": {
    "type": "name",
    "properties": {
      "name": "urn:ogc:def:crs:OGC:1.3:CRS84"
    }
  },
  "features": [
    {
      "type": "Feature",
      "id": 1,
      "geometry": {
        "type": "Point",
        "coordinates": [77.2090, 28.6139]
      },
      "properties": {
        "id": 1,
        "category": "school",
        "name": "Community Model High School",
        "description": "Primary gate on northern boundary",
        "positioning_method": "browser_gps",
        "device_accuracy": 6.5,
        "collected_at": "2026-10-28T12:00:00Z",
        "created_at": "2026-10-28T12:00:02.124589Z"
      }
    }
  ]
}
```
*Note: Coordinates in GeoJSON RFC 7946 are strictly formatted as `[longitude, latitude]`.*

---

### D. Database Health Check (`GET /api/health/database`)
**Response (`200 OK`)**:
```json
{
  "status": "healthy",
  "connected": true,
  "database_type": "postgresql",
  "message": "Database connection healthy",
  "timestamp": "2026-10-28T12:30:00.000000Z"
}
```

---

### E. Parse NMEA 0183 Telemetry (`POST /api/positioning/parse-nmea`)
**Request Body**:
```json
{
  "raw_nmea": "$GNGGA,123519.00,2836.8340,N,07712.5400,E,1,08,0.9,215.0,M,,,,*29"
}
```

**Response (`200 OK`)**:
```json
{
  "is_valid": true,
  "talker_id": "GN",
  "sentence_type": "GGA",
  "latitude": 28.6139,
  "longitude": 77.209,
  "altitude_m": 215.0,
  "gnss_fix_quality": 1,
  "fix_quality_description": "Autonomous GNSS fix",
  "satellite_count": 8,
  "hdop": 0.9,
  "utc_time": "12:35:19.00",
  "geoidal_separation_m": null,
  "age_of_diff_corr_s": null,
  "diff_station_id": null,
  "cors_verified": false,
  "raw_sentence": "$GNGGA,123519.00,2836.8340,N,07712.5400,E,1,08,0.9,215.0,M,,,,*29"
}
```
*Note: Telemetry parsing alone never establishes CORS verification. `cors_verified` remains strictly `false`.*

---

## 6. Phase 3.1 & 3.1.1: Positioning Provenance, Integrity & NMEA 0183 Parser

### Supported NMEA Sentence Types
- **`GGA` (Global Positioning System Fix Data - Primary):** Extracts coordinates, hemisphere directions, altitude, fix quality indicator (0–8), active satellite count, HDOP, and geoidal separation.
- **`RMC` (Recommended Minimum Specific GNSS Data - Secondary):** Supported for UTC time, navigation status, and coordinates.

### Pure-Python NMEA Parser (`app/positioning.py`)
- **8-Bit XOR Checksum Verification:** Calculates and validates the 2-character hex checksum between `$` and `*`. Corrupted sentences are rejected with `HTTP 422`.
- **Coordinate Conversion:** Translates NMEA degree-minute format (`ddmm.mmmm` / `dddmm.mmmm`) to WGS 84 decimal degrees with strict minute range validation (`[0.0, 60.0)`).
- **Multi-Line Stream Integrity:** In multi-line payloads (up to 2048 characters), the parser validates the syntax and checksum of every line. Corrupt lines immediately produce a parse failure (`HTTP 422`), ensuring callers cannot mistake partial parsing for complete stream validation.
- **Honest Provenance & Verification:**
  - `cors_verified` unconditionally defaults to `False`.
  - Fix quality 4 (RTK Fixed) or 5 (RTK Float) reports the hardware status faithfully, but **never** marks the record as `cors_verified` without authoritative reference station verification.
  - Submissions via `POST /api/features` with valid raw NMEA telemetry automatically populate `verification_status: "telemetry_verified"`.

### Feature Coordinate Integrity Policy (`POST /api/features`)
- **Matching Telemetry Enforcement:** When `raw_nmea_payload` is supplied, the server validates that submitted coordinates match the parsed NMEA fix within `0.0001°` (~11m at equator).
- **Conflict Rejection:** Conflicting coordinates (e.g. spoofed coordinates or mismatched client payloads) are strictly rejected with `HTTP 422 Unprocessable Content`.
- **Authoritative Location Derivation:** The feature's stored coordinates and PostGIS point geometry are derived directly from the verified NMEA telemetry.
- **Preservation of Manual & Browser GPS:** When `raw_nmea_payload` is omitted, manual placement and browser GPS coordinates are stored directly as submitted, with `verification_status: "unverified"`.

### Trusted Verification Field Protection
- Client request schemas (`FeatureCreateRequest`) enforce `extra="forbid"` and strictly exclude `cors_verified`, `verification_status`, and `independent_error_m`. Any client attempt to inject these fields is rejected with `HTTP 422`.

---

## 7. Schema Migrations (Alembic)

The project includes a complete, linear Alembic migration chain in `backend/alembic/` (supporting fresh databases directly without requiring `init_db` first):
- **Configuration:** `backend/alembic.ini` and `backend/alembic/env.py` (configured with `Base.metadata` and `DATABASE_URL`).
- **Migration Chain:**
  1. `20261028_0000_phase2_baseline_infrastructure.py` (`down_revision = None`): Enables PostGIS on PostgreSQL and creates the Phase 2 `infrastructure_features` baseline table, check constraints, and GIST spatial index.
  2. `20261029_0001_phase31_positioning_provenance.py` (`down_revision = "20261028_0000"`): Adds Phase 3.1 GNSS provenance columns, numeric range check constraints, and `verification_status` indexes.
  3. `20261218_0002_dataset_readiness.py` (`down_revision = "20261029_0001"`): Creates `reference_datasets`, `reference_features`, and `dataset_import_errors` with PostGIS GIST spatial indexing.
  4. `20261218_0003_phase32_enum_and_schema_reconciliation.py` (`down_revision = "20261218_0002"`): Reconciles enum values/constraints and missing indexes on pre-existing databases without data loss.
- **Applying Migrations:**
  ```powershell
  alembic upgrade head
  ```

---

## 8. Testing Architecture & Spatial Verification Disclosure

### In-Memory Unit Test Fixtures vs. Live PostGIS Testing
When running `pytest`, the test suite executes **55 hermetic unit tests** against an in-memory SQLite database using FastAPI dependency overrides (`app.dependency_overrides[get_db]`).

**What the automated test suite validates (55 tests)**:
- NMEA 8-bit XOR checksum calculation, valid verification, and corrupt checksum rejection.
- Degree-minute to decimal degree conversion for Northern, Southern, Eastern, and Western hemispheres.
- Coordinate range validation (rejecting minutes $\ge 60$, latitudes outside $[-90, 90]$, longitudes outside $[-180, 180]$).
- Rejection of unsupported NMEA sentences (e.g. GSV, GSA) and malformed syntax.
- Multi-line payload stream extraction and 2048-character length limit enforcement.
- Stream integrity validation (rejecting multi-line payloads containing any corrupt sentence).
- Feature coordinate integrity (rejecting coordinates conflicting with NMEA telemetry; deriving coordinates from valid NMEA).
- Security against injection of trusted verification fields (`cors_verified`, `verification_status`, `independent_error_m`).
- Preservation of manual placement and browser GPS coordinates when NMEA is absent.
- `POST /api/positioning/parse-nmea` endpoint contract testing.
- Feature submission with `raw_nmea_payload`, verifying telemetry extraction and `cors_verified == False`.
- Request schema validation, client status override rejection, and default `pending_review` lifecycle.
- Public listing and detail exclusion of unapproved records.
- GeoJSON export coordinate ordering (`[longitude, latitude]`) and provenance properties.
- Database health reporting and graceful `503 Service Unavailable` handling.

**Spatial limitations of SQLite testing (What requires PostgreSQL + PostGIS)**:
- Real spherical geodetic calculations (e.g. `ST_Distance(geography, geography)`).
- Spatial indexing with R-Tree/GIST (`USING GIST (geom)`).
- Complex spatial queries (bounding box intercepts, k-nearest neighbors).
- Testing real PostgreSQL enum type mutations against an active database.

---

## 9. Known Scope Boundaries (What is Deferred to Later Phases)

To maintain architectural integrity, the following components are deliberately deferred to later phases:
- **Phase 3.2 (CORS Reference Station Registry):** Survey of India / state CORS station coordinates, network baseline distance calculation, and geometry validation.
- **Phase 3.3 (NTRIP Client & Differential Corrections):** Direct RTCM stream ingestion, NTRIP caster authentication, and differential correction age verification.
- **Phase 4 (Community Moderation Workflow):** Role-based moderation queues, approval/rejection transition engine, and auditor audit logs.
- **No Fabricated CORS Results:** Browser GPS and uncorrected external GNSS are never marked as CORS-corrected. Submissions using `cors_rtk` or `external_gnss` remain `cors_verified: false` until Phase 3.2 reference station baseline verification.

---

## 10. Dataset-Readiness Architecture (Pre-Official Dataset)

The backend is prepared to ingest, validate, store, query, and audit external reference datasets once the organizers provide the official dataset, without fabricating official data or mixing reference records into community-submitted GNSS observations:

- **Ingestion Adapters (`app/ingestion.py`):**
  - `GeoJSON` (`.geojson`, `.json`): Ready (pure-Python RFC 7946 parser).
  - `CSV` (`.csv`): Ready (supports `latitude`/`longitude` and `wkt` columns, UTF-8 BOM, and custom `field_mapping`).
  - `Shapefile` (`.shp`, `.zip`) and `GeoPackage` (`.gpkg`): Registered adapters that require optional GIS drivers (`pyogrio` / `fiona`) and confirmed organizer schema mapping.
- **Separate Reference Storage & Provenance (`app/models.py`, migration `20261218_0002`):**
  - `reference_datasets`, `reference_features`, and `dataset_import_errors` are strictly separated from `infrastructure_features`.
  - Imported reference features always carry `data_origin = "reference_dataset"` and `cors_verified = false`.
- **Dataset & Spatial Endpoints (`app/dataset_routes.py`, `app/routes.py`):**
  - `GET /api/datasets/formats`, `POST /api/datasets/import`, `GET /api/datasets`, `GET /api/datasets/{id}`, `GET /api/datasets/{id}/errors`, `DELETE /api/datasets/{id}`
  - `GET /api/datasets/features`, `GET /api/datasets/features/nearby`, `GET /api/datasets/export/geojson`
  - `GET /api/features` and `GET /api/export/geojson` also accept optional `bbox=min_lon,min_lat,max_lon,max_lat`, and `GET /api/features/nearby` searches approved community submissions.
