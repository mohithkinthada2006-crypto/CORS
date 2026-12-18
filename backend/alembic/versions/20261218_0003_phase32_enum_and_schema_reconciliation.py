"""Phase 3.2 enum storage, constraint, and spatial index reconciliation.

Revision ID: 20261218_0003
Revises: 20261218_0002
Create Date: 2026-12-18 17:30:00

Notes:
- Reconciles pre-existing databases (created via `init_db` / `Base.metadata.create_all()`
  before `values_callable` was added to `app/models.py` enums, or upgraded via the
  pre-repair `20261029_0001` migration) without losing any existing user records.
- Drops both named and unnamed legacy enum CHECK constraints (using SQLite batch table
  recreation when needed) BEFORE normalizing uppercase enum strings to lowercase,
  then recreates canonical lowercase CHECK constraints.
- Ensures missing indexes (`idx_verification_status`, GIST spatial indexes) exist.
"""
import re
from typing import Dict, Sequence, Union

from alembic import context, op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "20261218_0003"
down_revision: Union[str, None] = "20261218_0002"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_INFRA_ENUM_CONSTRAINTS: Dict[str, str] = {
    "feature_category_enum": "category IN ('road', 'school', 'hospital', 'park', 'water_point', 'utility')",
    "positioning_method_enum": (
        "positioning_method IN ('browser_gps', 'manual_placement', 'external_gnss', 'cors_rtk', 'cors_gnss')"
    ),
    "verification_status_enum": (
        "verification_status IN ('unverified', 'telemetry_verified', 'benchmark_verified', 'rejected')"
    ),
    "submission_status_enum": "status IN ('pending_review', 'approved', 'rejected', 'changes_requested')",
}

_DATASET_ENUM_CONSTRAINTS: Dict[str, str] = {
    "dataset_format_enum": "source_format IN ('geojson', 'csv', 'shapefile', 'geopackage')",
    "dataset_import_status_enum": (
        "import_status IN ('pending', 'processing', 'completed', 'completed_with_errors', 'failed')"
    ),
}


def _reconcile_table_enums(
    bind,
    inspector: sa.Inspector,
    table_name: str,
    enum_constraints: Dict[str, str],
    columns_to_normalize: Sequence[str],
    dialect: str,
) -> None:
    if not inspector.has_table(table_name):
        return

    if dialect == "sqlite":
        # Strip both named and unnamed legacy enum CHECK constraints via batch recreation
        reflected = sa.Table(table_name, sa.MetaData(), autoload_with=bind)
        to_remove = [
            c
            for c in list(reflected.constraints)
            if isinstance(c, sa.CheckConstraint)
            and (
                (c.name and c.name in enum_constraints)
                or any(re.search(rf"\b{col}\b", str(c.sqltext).lower()) for col in columns_to_normalize)
            )
        ]
        if to_remove:
            for c in to_remove:
                reflected.constraints.discard(c)
            with op.batch_alter_table(table_name, copy_from=reflected, recreate="always"):
                pass
    else:
        for chk in inspector.get_check_constraints(table_name):
            chk_name = chk.get("name")
            sqltext = (chk.get("sqltext") or "").lower()
            is_enum_check = (chk_name and chk_name in enum_constraints) or any(
                re.search(rf"\b{col}\b", sqltext) for col in columns_to_normalize
            )
            if chk_name and is_enum_check:
                op.drop_constraint(chk_name, table_name, type_="check")

    # Normalize any legacy uppercase enum values without touching other user data
    for col in columns_to_normalize:
        op.execute(f"UPDATE {table_name} SET {col} = LOWER({col}) WHERE {col} != LOWER({col})")

    # Recreate canonical lowercase enum check constraints
    if dialect == "sqlite":
        with op.batch_alter_table(table_name) as batch_op:
            for chk_name, expr in enum_constraints.items():
                batch_op.create_check_constraint(chk_name, expr)
    else:
        for chk_name, expr in enum_constraints.items():
            op.create_check_constraint(chk_name, table_name, expr)


def upgrade() -> None:
    bind = op.get_bind()
    dialect = bind.dialect.name
    is_offline = context.is_offline_mode()

    if is_offline:
        if dialect == "postgresql":
            op.execute(
                "CREATE INDEX IF NOT EXISTS idx_verification_status "
                "ON infrastructure_features (verification_status)"
            )
            op.execute(
                "CREATE INDEX IF NOT EXISTS ix_infrastructure_features_verification_status "
                "ON infrastructure_features (verification_status)"
            )
            op.execute(
                "CREATE INDEX IF NOT EXISTS idx_infrastructure_features_geom "
                "ON infrastructure_features USING GIST (geom)"
            )
            op.execute(
                "CREATE INDEX IF NOT EXISTS idx_reference_features_geom "
                "ON reference_features USING GIST (geom)"
            )
        return

    inspector = sa.inspect(bind)

    # 1. Reconcile enum values and check constraints on infrastructure_features & reference_datasets
    _reconcile_table_enums(
        bind,
        inspector,
        "infrastructure_features",
        _INFRA_ENUM_CONSTRAINTS,
        ("category", "positioning_method", "verification_status", "status"),
        dialect,
    )
    _reconcile_table_enums(
        bind,
        inspector,
        "reference_datasets",
        _DATASET_ENUM_CONSTRAINTS,
        ("source_format", "import_status"),
        dialect,
    )

    # 2. Ensure verification_status indexes exist on infrastructure_features
    if inspector.has_table("infrastructure_features"):
        existing_indexes = {
            i["name"] for i in inspector.get_indexes("infrastructure_features") if i.get("name")
        }
        if "ix_infrastructure_features_verification_status" not in existing_indexes:
            op.create_index(
                "ix_infrastructure_features_verification_status",
                "infrastructure_features",
                ["verification_status"],
            )
        if "idx_verification_status" not in existing_indexes:
            op.create_index(
                "idx_verification_status",
                "infrastructure_features",
                ["verification_status"],
            )

        if dialect == "postgresql":
            # Align raw_nmea_payload TEXT -> VARCHAR(2048) if safe (no values exceed 2048 chars)
            cols_by_name = {c["name"]: c for c in inspector.get_columns("infrastructure_features")}
            raw_nmea_col = cols_by_name.get("raw_nmea_payload")
            if raw_nmea_col is not None and isinstance(raw_nmea_col["type"], sa.Text):
                max_len = bind.scalar(
                    sa.text("SELECT COALESCE(MAX(LENGTH(raw_nmea_payload)), 0) FROM infrastructure_features")
                )
                if max_len is not None and int(max_len) <= 2048:
                    op.alter_column(
                        "infrastructure_features",
                        "raw_nmea_payload",
                        existing_type=sa.Text(),
                        type_=sa.String(length=2048),
                        existing_nullable=True,
                    )

            op.execute(
                "CREATE INDEX IF NOT EXISTS idx_infrastructure_features_geom "
                "ON infrastructure_features USING GIST (geom)"
            )

    if dialect == "postgresql" and inspector.has_table("reference_features"):
        op.execute(
            "CREATE INDEX IF NOT EXISTS idx_reference_features_geom "
            "ON reference_features USING GIST (geom)"
        )


def downgrade() -> None:
    # Non-destructive reconciliation migration: downgrading leaves normalized
    # lowercase enum values and existing data intact.
    pass
