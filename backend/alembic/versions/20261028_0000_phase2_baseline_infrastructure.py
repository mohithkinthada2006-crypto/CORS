"""Phase 2 baseline infrastructure_features table and PostGIS setup.

Revision ID: 20261028_0000
Revises: None
Create Date: 2026-10-28 12:00:00

Notes:
- Establishes the root Phase 2 schema so a fresh PostgreSQL + PostGIS database
  can be built cleanly via `alembic upgrade head` without running `init_db` first.
- Safe for existing databases initialized via `Base.metadata.create_all()`:
  in online mode, checks whether `infrastructure_features` already exists before
  creating it, preserving all existing records.
"""
from typing import Sequence, Union

from alembic import context, op
import sqlalchemy as sa
from geoalchemy2 import Geometry


# revision identifiers, used by Alembic.
revision: str = "20261028_0000"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    dialect = bind.dialect.name
    is_offline = context.is_offline_mode()

    if dialect == "postgresql":
        op.execute("CREATE EXTENSION IF NOT EXISTS postgis")

    table_exists = False
    if not is_offline:
        table_exists = sa.inspect(bind).has_table("infrastructure_features")

    if not table_exists:
        geom_type = (
            Geometry(geometry_type="POINT", srid=4326, spatial_index=False)
            if dialect == "postgresql"
            else sa.Text()
        )

        op.create_table(
            "infrastructure_features",
            sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
            sa.Column("category", sa.String(length=32), nullable=False),
            sa.Column("name", sa.String(length=200), nullable=False),
            sa.Column("description", sa.Text(), nullable=True),
            sa.Column("latitude", sa.Float(), nullable=False),
            sa.Column("longitude", sa.Float(), nullable=False),
            sa.Column("geom", geom_type, nullable=True),
            sa.Column("positioning_method", sa.String(length=32), nullable=False),
            sa.Column("device_accuracy", sa.Float(), nullable=True),
            sa.Column("collected_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column(
                "status",
                sa.String(length=32),
                server_default="pending_review",
                nullable=False,
            ),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.CheckConstraint("latitude >= -90.0 AND latitude <= 90.0", name="chk_valid_latitude"),
            sa.CheckConstraint("longitude >= -180.0 AND longitude <= 180.0", name="chk_valid_longitude"),
            sa.CheckConstraint(
                "device_accuracy IS NULL OR device_accuracy >= 0.0",
                name="chk_valid_device_accuracy",
            ),
            sa.CheckConstraint(
                "category IN ('road', 'school', 'hospital', 'park', 'water_point', 'utility')",
                name="feature_category_enum",
            ),
            sa.CheckConstraint(
                "positioning_method IN ('browser_gps', 'manual_placement', 'cors_gnss')",
                name="positioning_method_enum",
            ),
            sa.CheckConstraint(
                "status IN ('pending_review', 'approved', 'rejected', 'changes_requested')",
                name="submission_status_enum",
            ),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index(
            "ix_infrastructure_features_category",
            "infrastructure_features",
            ["category"],
        )
        op.create_index(
            "ix_infrastructure_features_status",
            "infrastructure_features",
            ["status"],
        )
        op.create_index(
            "idx_status_category",
            "infrastructure_features",
            ["status", "category"],
        )

    if dialect == "postgresql":
        op.execute(
            "CREATE INDEX IF NOT EXISTS idx_infrastructure_features_geom "
            "ON infrastructure_features USING GIST (geom)"
        )


def downgrade() -> None:
    bind = op.get_bind()
    dialect = bind.dialect.name
    is_offline = context.is_offline_mode()

    if not is_offline and not sa.inspect(bind).has_table("infrastructure_features"):
        return

    if dialect == "postgresql":
        op.execute("DROP INDEX IF EXISTS idx_infrastructure_features_geom")

    op.drop_index("idx_status_category", table_name="infrastructure_features")
    op.drop_index("ix_infrastructure_features_status", table_name="infrastructure_features")
    op.drop_index("ix_infrastructure_features_category", table_name="infrastructure_features")
    op.drop_table("infrastructure_features")
