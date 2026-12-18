"""Phase 3.1 positioning provenance fields and enum expansion.

Revision ID: 20261029_0001
Revises: 20261028_0000
Create Date: 2026-10-29 23:00:00

Notes:
- Follows the Phase 2 baseline migration (`20261028_0000`).
- Safely handles legacy native PostgreSQL enum `positioningmethod` only when
  present in `pg_type`; standard deployments use `native_enum=False`
  (`VARCHAR` + `CHECK` constraints) matching `app/models.py`.
- Safely strips both named and unnamed legacy CHECK constraints on
  `positioning_method` before normalizing legacy uppercase values to lowercase,
  using SQLite batch table recreation when needed.
"""
import re
from typing import Sequence, Set, Tuple, Union

from alembic import context, op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "20261029_0001"
down_revision: Union[str, None] = "20261028_0000"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _drop_check(table_name: str, constraint_name: str, dialect: str) -> None:
    if dialect == "sqlite":
        with op.batch_alter_table(table_name) as batch_op:
            batch_op.drop_constraint(constraint_name, type_="check")
    else:
        op.drop_constraint(constraint_name, table_name, type_="check")


def _create_check(table_name: str, constraint_name: str, expr: str, dialect: str) -> None:
    if dialect == "sqlite":
        with op.batch_alter_table(table_name) as batch_op:
            batch_op.create_check_constraint(constraint_name, expr)
    else:
        op.create_check_constraint(constraint_name, table_name, expr)


def _drop_matching_checks_online(
    bind,
    inspector: sa.Inspector,
    table_name: str,
    constraint_names: Set[str],
    target_cols: Tuple[str, ...],
    dialect: str,
) -> None:
    """Drops named or unnamed CHECK constraints matching target_cols on SQLite or PostgreSQL."""
    if dialect == "sqlite":
        reflected = sa.Table(table_name, sa.MetaData(), autoload_with=bind)
        to_remove = [
            c
            for c in list(reflected.constraints)
            if isinstance(c, sa.CheckConstraint)
            and (
                (c.name and c.name in constraint_names)
                or any(re.search(rf"\b{col}\b", str(c.sqltext).lower()) for col in target_cols)
            )
        ]
        if to_remove:
            for c in to_remove:
                reflected.constraints.discard(c)
            with op.batch_alter_table(table_name, copy_from=reflected, recreate="always"):
                pass
        return

    for chk in inspector.get_check_constraints(table_name):
        chk_name = chk.get("name")
        sqltext = (chk.get("sqltext") or "").lower()
        if chk_name and (
            chk_name in constraint_names
            or any(re.search(rf"\b{col}\b", sqltext) for col in target_cols)
        ):
            op.drop_constraint(chk_name, table_name, type_="check")


def upgrade() -> None:
    bind = op.get_bind()
    dialect = bind.dialect.name
    is_offline = context.is_offline_mode()

    existing_cols: Set[str] = set()
    existing_checks: Set[str] = set()
    existing_indexes: Set[str] = set()

    if not is_offline:
        inspector = sa.inspect(bind)
        existing_cols = {c["name"] for c in inspector.get_columns("infrastructure_features")}
        existing_checks = {
            c["name"] for c in inspector.get_check_constraints("infrastructure_features") if c.get("name")
        }
        existing_indexes = {
            i["name"] for i in inspector.get_indexes("infrastructure_features") if i.get("name")
        }

        if dialect == "postgresql":
            has_legacy_pg_enum = bind.scalar(
                sa.text("SELECT 1 FROM pg_type WHERE typname = 'positioningmethod'")
            )
            if has_legacy_pg_enum:
                op.execute("ALTER TYPE positioningmethod ADD VALUE IF NOT EXISTS 'external_gnss'")
                op.execute("ALTER TYPE positioningmethod ADD VALUE IF NOT EXISTS 'cors_rtk'")

        # Drop any legacy named or unnamed CHECK constraints on positioning_method
        # BEFORE normalizing legacy uppercase values to lowercase.
        _drop_matching_checks_online(
            bind,
            inspector,
            "infrastructure_features",
            {"positioning_method_enum"},
            ("positioning_method",),
            dialect,
        )
        op.execute(
            "UPDATE infrastructure_features SET positioning_method = LOWER(positioning_method) "
            "WHERE positioning_method != LOWER(positioning_method)"
        )
    else:
        _drop_check("infrastructure_features", "positioning_method_enum", dialect)

    _create_check(
        "infrastructure_features",
        "positioning_method_enum",
        "positioning_method IN ('browser_gps', 'manual_placement', 'external_gnss', 'cors_rtk', 'cors_gnss')",
        dialect,
    )

    # 2. Add provenance and telemetry columns to infrastructure_features
    if "raw_nmea_payload" not in existing_cols:
        op.add_column(
            "infrastructure_features",
            sa.Column("raw_nmea_payload", sa.String(length=2048), nullable=True),
        )
    if "gnss_fix_quality" not in existing_cols:
        op.add_column(
            "infrastructure_features",
            sa.Column("gnss_fix_quality", sa.Integer(), nullable=True),
        )
    if "satellite_count" not in existing_cols:
        op.add_column(
            "infrastructure_features",
            sa.Column("satellite_count", sa.Integer(), nullable=True),
        )
    if "hdop" not in existing_cols:
        op.add_column(
            "infrastructure_features",
            sa.Column("hdop", sa.Float(), nullable=True),
        )
    if "pdop" not in existing_cols:
        op.add_column(
            "infrastructure_features",
            sa.Column("pdop", sa.Float(), nullable=True),
        )
    if "receiver_model" not in existing_cols:
        op.add_column(
            "infrastructure_features",
            sa.Column("receiver_model", sa.String(length=100), nullable=True),
        )
    if "correction_source" not in existing_cols:
        op.add_column(
            "infrastructure_features",
            sa.Column("correction_source", sa.String(length=100), nullable=True),
        )
    if "verification_status" not in existing_cols:
        op.add_column(
            "infrastructure_features",
            sa.Column(
                "verification_status",
                sa.String(length=32),
                server_default="unverified",
                nullable=False,
            ),
        )
    if "independent_error_m" not in existing_cols:
        op.add_column(
            "infrastructure_features",
            sa.Column("independent_error_m", sa.Float(), nullable=True),
        )
    if "cors_verified" not in existing_cols:
        op.add_column(
            "infrastructure_features",
            sa.Column(
                "cors_verified",
                sa.Boolean(),
                server_default=sa.text("false"),
                nullable=False,
            ),
        )

    # 3. Add check constraints for telemetry sanity and verification status
    telemetry_checks = [
        ("chk_valid_fix_quality", "gnss_fix_quality IS NULL OR (gnss_fix_quality >= 0 AND gnss_fix_quality <= 8)"),
        ("chk_valid_satellite_count", "satellite_count IS NULL OR satellite_count >= 0"),
        ("chk_valid_hdop", "hdop IS NULL OR hdop >= 0.0"),
        ("chk_valid_pdop", "pdop IS NULL OR pdop >= 0.0"),
        ("chk_valid_independent_error", "independent_error_m IS NULL OR independent_error_m >= 0.0"),
    ]
    for chk_name, expr in telemetry_checks:
        if chk_name not in existing_checks:
            _create_check("infrastructure_features", chk_name, expr, dialect)

    if not is_offline:
        inspector = sa.inspect(bind)
        _drop_matching_checks_online(
            bind,
            inspector,
            "infrastructure_features",
            {"verification_status_enum"},
            ("verification_status",),
            dialect,
        )
        op.execute(
            "UPDATE infrastructure_features SET verification_status = LOWER(verification_status) "
            "WHERE verification_status != LOWER(verification_status)"
        )
    _create_check(
        "infrastructure_features",
        "verification_status_enum",
        "verification_status IN ('unverified', 'telemetry_verified', 'benchmark_verified', 'rejected')",
        dialect,
    )

    # 4. Verification status indexes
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


def downgrade() -> None:
    bind = op.get_bind()
    dialect = bind.dialect.name
    is_offline = context.is_offline_mode()

    existing_cols: Set[str] = set()
    existing_checks: Set[str] = set()
    existing_indexes: Set[str] = set()

    if not is_offline:
        inspector = sa.inspect(bind)
        existing_cols = {c["name"] for c in inspector.get_columns("infrastructure_features")}
        existing_checks = {
            c["name"] for c in inspector.get_check_constraints("infrastructure_features") if c.get("name")
        }
        existing_indexes = {
            i["name"] for i in inspector.get_indexes("infrastructure_features") if i.get("name")
        }

    for idx_name in ("idx_verification_status", "ix_infrastructure_features_verification_status"):
        if is_offline or idx_name in existing_indexes:
            op.drop_index(idx_name, table_name="infrastructure_features")

    for chk_name in (
        "verification_status_enum",
        "chk_valid_independent_error",
        "chk_valid_pdop",
        "chk_valid_hdop",
        "chk_valid_satellite_count",
        "chk_valid_fix_quality",
    ):
        if is_offline or chk_name in existing_checks:
            _drop_check("infrastructure_features", chk_name, dialect)

    cols_to_drop = [
        col_name
        for col_name in (
            "cors_verified",
            "independent_error_m",
            "verification_status",
            "correction_source",
            "receiver_model",
            "pdop",
            "hdop",
            "satellite_count",
            "gnss_fix_quality",
            "raw_nmea_payload",
        )
        if is_offline or col_name in existing_cols
    ]

    if dialect == "sqlite":
        with op.batch_alter_table("infrastructure_features") as batch_op:
            for col_name in cols_to_drop:
                batch_op.drop_column(col_name)
            if is_offline or "positioning_method_enum" in existing_checks:
                batch_op.drop_constraint("positioning_method_enum", type_="check")
            batch_op.create_check_constraint(
                "positioning_method_enum",
                "positioning_method IN ('browser_gps', 'manual_placement', 'cors_gnss')",
            )
    else:
        for col_name in cols_to_drop:
            op.drop_column("infrastructure_features", col_name)
        if is_offline or "positioning_method_enum" in existing_checks:
            op.drop_constraint("positioning_method_enum", "infrastructure_features", type_="check")
        op.create_check_constraint(
            "positioning_method_enum",
            "infrastructure_features",
            "positioning_method IN ('browser_gps', 'manual_placement', 'cors_gnss')",
        )
