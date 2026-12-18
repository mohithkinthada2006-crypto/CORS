"""Automated Alembic Migration Chain and Schema Compatibility Tests.

Verifies on an isolated temporary SQLite database (no PostgreSQL required):
- Linear migration chain integrity (single root `20261028_0000`, single head `20261218_0003`).
- Fresh database upgrade from base -> head (`alembic upgrade head`).
- Downgrade -> re-upgrade reversibility (`20261218_0003 -> 20261218_0002 -> 20261218_0003`, and `base -> head`).
- Non-destructive upgrade of a pre-existing database containing legacy uppercase enum strings.
- Parity of table/column names between Alembic `head` and `Base.metadata`.

Note: PostgreSQL-specific DDL (PostGIS extension, Geometry types, GIST indexes, ALTER COLUMN)
cannot be exercised on SQLite and requires live PostgreSQL + PostGIS verification.
"""

from pathlib import Path
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
import pytest
import sqlalchemy as sa

from app.database import Base
import app.models  # noqa: F401 - register all ORM models on Base.metadata


BACKEND_DIR = Path(__file__).resolve().parents[1]


def _make_alembic_config(db_url: str) -> Config:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    return cfg


def test_alembic_revision_chain_is_linear():
    """Verify the Alembic migration graph has a single baseline root and single head."""
    cfg = _make_alembic_config("sqlite:///:memory:")
    script = ScriptDirectory.from_config(cfg)

    heads = script.get_heads()
    bases = script.get_bases()
    assert bases == ["20261028_0000"]
    assert heads == ["20261218_0003"]

    revs = [rev.revision for rev in script.walk_revisions("base", "head")]
    assert revs == [
        "20261218_0003",
        "20261218_0002",
        "20261029_0001",
        "20261028_0000",
    ]


def test_fresh_database_upgrade_downgrade_and_metadata_parity(tmp_path, monkeypatch):
    """Verify fresh database upgrades to head cleanly, downgrades safely, and matches Base.metadata."""
    db_file = tmp_path / "fresh_migrations.db"
    db_url = f"sqlite:///{db_file}"
    monkeypatch.setenv("DATABASE_URL", db_url)

    from app.config import get_settings
    get_settings.cache_clear()

    try:
        cfg = _make_alembic_config(db_url)
        command.upgrade(cfg, "head")

        engine = sa.create_engine(db_url)
        inspector = sa.inspect(engine)
        migrated_tables = set(inspector.get_table_names()) - {"alembic_version"}
        expected_tables = set(Base.metadata.tables.keys())
        assert migrated_tables == expected_tables

        for table_name, table in Base.metadata.tables.items():
            migrated_cols = {c["name"] for c in inspector.get_columns(table_name)}
            expected_cols = {c.name for c in table.columns}
            assert migrated_cols == expected_cols

        # Downgrade one revision and re-upgrade
        command.downgrade(cfg, "-1")
        command.upgrade(cfg, "head")

        # Downgrade to base and re-upgrade to head
        command.downgrade(cfg, "base")
        assert set(sa.inspect(engine).get_table_names()) - {"alembic_version"} == set()
        command.upgrade(cfg, "head")
        assert set(sa.inspect(engine).get_table_names()) - {"alembic_version"} == expected_tables
        engine.dispose()
    finally:
        get_settings.cache_clear()


def test_existing_database_with_legacy_uppercase_enums_upgrades_without_data_loss(tmp_path, monkeypatch):
    """Verify pre-existing Phase 2/3.1 tables with uppercase enum strings upgrade cleanly."""
    db_file = tmp_path / "legacy_upgrade.db"
    db_url = f"sqlite:///{db_file}"
    monkeypatch.setenv("DATABASE_URL", db_url)

    from app.config import get_settings
    get_settings.cache_clear()

    try:
        engine = sa.create_engine(db_url)
        with engine.begin() as conn:
            conn.execute(
                sa.text(
                    """
                    CREATE TABLE infrastructure_features (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        category VARCHAR(32) NOT NULL CHECK (category IN ('ROAD','SCHOOL','HOSPITAL','PARK','WATER_POINT','UTILITY')),
                        name VARCHAR(200) NOT NULL,
                        description TEXT,
                        latitude FLOAT NOT NULL,
                        longitude FLOAT NOT NULL,
                        geom TEXT,
                        positioning_method VARCHAR(32) NOT NULL CHECK (positioning_method IN ('BROWSER_GPS','MANUAL_PLACEMENT','CORS_GNSS')),
                        device_accuracy FLOAT,
                        collected_at DATETIME,
                        status VARCHAR(32) NOT NULL CHECK (status IN ('PENDING_REVIEW','APPROVED','REJECTED','CHANGES_REQUESTED')),
                        created_at DATETIME NOT NULL,
                        updated_at DATETIME NOT NULL
                    )
                    """
                )
            )
            conn.execute(
                sa.text(
                    """
                    INSERT INTO infrastructure_features
                    (category, name, latitude, longitude, positioning_method, status, created_at, updated_at)
                    VALUES
                    ('SCHOOL', 'Legacy Phase 2 School', 28.6139, 77.2090, 'BROWSER_GPS', 'APPROVED', '2026-10-28 12:00:00', '2026-10-28 12:00:00')
                    """
                )
            )

        cfg = _make_alembic_config(db_url)
        command.upgrade(cfg, "head")

        with engine.connect() as conn:
            row = conn.execute(
                sa.text(
                    "SELECT category, name, positioning_method, verification_status, status "
                    "FROM infrastructure_features"
                )
            ).mappings().one()
            assert row["name"] == "Legacy Phase 2 School"
            assert row["category"] == "school"
            assert row["positioning_method"] == "browser_gps"
            assert row["verification_status"] == "unverified"
            assert row["status"] == "approved"

        # Verify canonical lowercase CHECK constraints accept new Phase 3.1 values
        with engine.begin() as conn:
            conn.execute(
                sa.text(
                    """
                    INSERT INTO infrastructure_features
                    (category, name, latitude, longitude, positioning_method, verification_status, status, created_at, updated_at)
                    VALUES
                    ('hospital', 'Post-Upgrade Clinic', 28.6200, 77.2100, 'external_gnss', 'telemetry_verified', 'pending_review', '2026-10-29 12:00:00', '2026-10-29 12:00:00')
                    """
                )
            )

        # Verify legacy uppercase enum values are now rejected by the reconciled CHECK constraints
        with pytest.raises(sa.exc.IntegrityError):
            with engine.begin() as conn:
                conn.execute(
                    sa.text(
                        """
                        INSERT INTO infrastructure_features
                        (category, name, latitude, longitude, positioning_method, verification_status, status, created_at, updated_at)
                        VALUES
                        ('SCHOOL', 'Invalid Uppercase School', 28.6200, 77.2100, 'BROWSER_GPS', 'UNVERIFIED', 'APPROVED', '2026-10-29 12:00:00', '2026-10-29 12:00:00')
                        """
                    )
                )
        engine.dispose()
    finally:
        get_settings.cache_clear()
