"""Dataset-readiness tables for reference datasets, features, and import errors.

Revision ID: 20261218_0002
Revises: 20261029_0001
Create Date: 2026-12-18 17:00:00

Notes:
- Keeps imported reference datasets strictly separated from community-submitted
  `infrastructure_features` observations.
- Creates `reference_datasets`, `reference_features`, and `dataset_import_errors`.
- Adds PostGIS GIST spatial indexes on PostgreSQL for `reference_features.geom`
  and `infrastructure_features.geom`.
"""
from typing import Sequence, Set, Union

from alembic import context, op
import sqlalchemy as sa
from geoalchemy2 import Geometry


# revision identifiers, used by Alembic.
revision: str = "20261218_0002"
down_revision: Union[str, None] = "20261029_0001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    dialect = bind.dialect.name
    is_offline = context.is_offline_mode()

    existing_tables: Set[str] = set()
    if not is_offline:
        existing_tables = set(sa.inspect(bind).get_table_names())

    # 1. Reference datasets metadata & import history table
    if is_offline or "reference_datasets" not in existing_tables:
        op.create_table(
            "reference_datasets",
            sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
            sa.Column("dataset_name", sa.String(length=200), nullable=False),
            sa.Column("source_provider", sa.String(length=200), nullable=False),
            sa.Column("license", sa.String(length=150), nullable=False),
            sa.Column("import_date", sa.DateTime(timezone=True), nullable=False),
            sa.Column("original_file_name", sa.String(length=255), nullable=False),
            sa.Column("source_format", sa.String(length=32), nullable=False),
            sa.Column("coordinate_reference_system", sa.String(length=64), nullable=False),
            sa.Column("feature_category", sa.String(length=100), nullable=True),
            sa.Column(
                "import_status",
                sa.String(length=32),
                server_default="pending",
                nullable=False,
            ),
            sa.Column("imported_count", sa.Integer(), server_default="0", nullable=False),
            sa.Column("rejected_count", sa.Integer(), server_default="0", nullable=False),
            sa.Column("total_records", sa.Integer(), server_default="0", nullable=False),
            sa.Column("file_checksum_sha256", sa.String(length=64), nullable=True),
            sa.Column("error_summary", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.CheckConstraint("imported_count >= 0", name="chk_ref_dataset_imported_count"),
            sa.CheckConstraint("rejected_count >= 0", name="chk_ref_dataset_rejected_count"),
            sa.CheckConstraint("total_records >= 0", name="chk_ref_dataset_total_records"),
            sa.CheckConstraint(
                "source_format IN ('geojson', 'csv', 'shapefile', 'geopackage')",
                name="dataset_format_enum",
            ),
            sa.CheckConstraint(
                "import_status IN ('pending', 'processing', 'completed', 'completed_with_errors', 'failed')",
                name="dataset_import_status_enum",
            ),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index("ix_reference_datasets_dataset_name", "reference_datasets", ["dataset_name"])
        op.create_index("ix_reference_datasets_source_provider", "reference_datasets", ["source_provider"])
        op.create_index("ix_reference_datasets_import_date", "reference_datasets", ["import_date"])
        op.create_index("ix_reference_datasets_feature_category", "reference_datasets", ["feature_category"])
        op.create_index("ix_reference_datasets_import_status", "reference_datasets", ["import_status"])
        op.create_index(
            "idx_ref_dataset_status_date",
            "reference_datasets",
            ["import_status", "import_date"],
        )

    # 2. Reference features spatial table (strictly separate from infrastructure_features)
    if is_offline or "reference_features" not in existing_tables:
        geom_type = (
            Geometry(geometry_type="GEOMETRY", srid=4326, spatial_index=False)
            if dialect == "postgresql"
            else sa.Text()
        )

        op.create_table(
            "reference_features",
            sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
            sa.Column("dataset_id", sa.Integer(), nullable=False),
            sa.Column("source_record_id", sa.String(length=128), nullable=True),
            sa.Column("record_fingerprint", sa.String(length=64), nullable=False),
            sa.Column("category", sa.String(length=100), nullable=False),
            sa.Column("name", sa.String(length=200), nullable=False),
            sa.Column("description", sa.Text(), nullable=True),
            sa.Column("geometry_type", sa.String(length=32), nullable=False),
            sa.Column("latitude", sa.Float(), nullable=False),
            sa.Column("longitude", sa.Float(), nullable=False),
            sa.Column("min_lat", sa.Float(), nullable=False),
            sa.Column("max_lat", sa.Float(), nullable=False),
            sa.Column("min_lon", sa.Float(), nullable=False),
            sa.Column("max_lon", sa.Float(), nullable=False),
            sa.Column("geom", geom_type, nullable=False),
            sa.Column("geometry_geojson", sa.Text(), nullable=False),
            sa.Column("attributes_json", sa.Text(), nullable=True),
            sa.Column(
                "data_origin",
                sa.String(length=32),
                server_default="reference_dataset",
                nullable=False,
            ),
            sa.Column(
                "cors_verified",
                sa.Boolean(),
                server_default=sa.text("false"),
                nullable=False,
            ),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.ForeignKeyConstraint(["dataset_id"], ["reference_datasets.id"], ondelete="CASCADE"),
            sa.CheckConstraint("latitude >= -90.0 AND latitude <= 90.0", name="chk_ref_feat_latitude"),
            sa.CheckConstraint("longitude >= -180.0 AND longitude <= 180.0", name="chk_ref_feat_longitude"),
            sa.CheckConstraint("min_lat >= -90.0 AND min_lat <= 90.0", name="chk_ref_feat_min_lat"),
            sa.CheckConstraint("max_lat >= -90.0 AND max_lat <= 90.0", name="chk_ref_feat_max_lat"),
            sa.CheckConstraint("min_lon >= -180.0 AND min_lon <= 180.0", name="chk_ref_feat_min_lon"),
            sa.CheckConstraint("max_lon >= -180.0 AND max_lon <= 180.0", name="chk_ref_feat_max_lon"),
            sa.CheckConstraint("NOT cors_verified", name="chk_ref_feat_never_cors_verified"),
            sa.UniqueConstraint("dataset_id", "record_fingerprint", name="uq_ref_feat_dataset_fingerprint"),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index("ix_reference_features_dataset_id", "reference_features", ["dataset_id"])
        op.create_index("ix_reference_features_source_record_id", "reference_features", ["source_record_id"])
        op.create_index("ix_reference_features_record_fingerprint", "reference_features", ["record_fingerprint"])
        op.create_index("ix_reference_features_category", "reference_features", ["category"])
        op.create_index("idx_ref_feat_dataset_category", "reference_features", ["dataset_id", "category"])
        op.create_index(
            "idx_ref_feat_bbox",
            "reference_features",
            ["min_lon", "max_lon", "min_lat", "max_lat"],
        )

    if dialect == "postgresql":
        op.execute(
            "CREATE INDEX IF NOT EXISTS idx_reference_features_geom "
            "ON reference_features USING GIST (geom)"
        )

    # 3. Dataset import errors table
    if is_offline or "dataset_import_errors" not in existing_tables:
        op.create_table(
            "dataset_import_errors",
            sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
            sa.Column("dataset_id", sa.Integer(), nullable=False),
            sa.Column("row_number", sa.Integer(), nullable=True),
            sa.Column("source_record_id", sa.String(length=128), nullable=True),
            sa.Column("error_code", sa.String(length=64), nullable=False),
            sa.Column("error_message", sa.Text(), nullable=False),
            sa.Column("raw_snippet", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.ForeignKeyConstraint(["dataset_id"], ["reference_datasets.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index("ix_dataset_import_errors_dataset_id", "dataset_import_errors", ["dataset_id"])
        op.create_index("ix_dataset_import_errors_error_code", "dataset_import_errors", ["error_code"])


def downgrade() -> None:
    bind = op.get_bind()
    dialect = bind.dialect.name

    if dialect == "postgresql":
        op.execute("DROP INDEX IF EXISTS idx_reference_features_geom")

    op.drop_index("ix_dataset_import_errors_error_code", table_name="dataset_import_errors")
    op.drop_index("ix_dataset_import_errors_dataset_id", table_name="dataset_import_errors")
    op.drop_table("dataset_import_errors")

    op.drop_index("idx_ref_feat_bbox", table_name="reference_features")
    op.drop_index("idx_ref_feat_dataset_category", table_name="reference_features")
    op.drop_index("ix_reference_features_category", table_name="reference_features")
    op.drop_index("ix_reference_features_record_fingerprint", table_name="reference_features")
    op.drop_index("ix_reference_features_source_record_id", table_name="reference_features")
    op.drop_index("ix_reference_features_dataset_id", table_name="reference_features")
    op.drop_table("reference_features")

    op.drop_index("idx_ref_dataset_status_date", table_name="reference_datasets")
    op.drop_index("ix_reference_datasets_import_status", table_name="reference_datasets")
    op.drop_index("ix_reference_datasets_feature_category", table_name="reference_datasets")
    op.drop_index("ix_reference_datasets_import_date", table_name="reference_datasets")
    op.drop_index("ix_reference_datasets_source_provider", table_name="reference_datasets")
    op.drop_index("ix_reference_datasets_dataset_name", table_name="reference_datasets")
    op.drop_table("reference_datasets")
