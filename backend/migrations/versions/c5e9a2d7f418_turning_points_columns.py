"""screening results: turning_points

Die Wende-Punkte jedes Kandidaten mit Version, Merkmalen und der Meldeschwelle
des Laufs (ADR 0081).

NULL bei allem, was vorher gespeichert wurde: Damals wurde jeder Kandidat
gemeldet, und genau so liest die Wiederholsperre eine Zeile ohne Punkte.

Revision ID: c5e9a2d7f418
Revises: e8b3c5d71a06
Create Date: 2027-01-01 23:58:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "c5e9a2d7f418"
down_revision: str | None = "e8b3c5d71a06"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("screening_results", sa.Column("turning_points", sa.Integer(), nullable=True))
    op.add_column(
        "screening_results", sa.Column("turning_points_threshold", sa.Integer(), nullable=True)
    )
    op.add_column(
        "screening_results", sa.Column("turning_points_version", sa.String(), nullable=True)
    )
    op.add_column("screening_results", sa.Column("turning_points_features", JSONB, nullable=True))


def downgrade() -> None:
    op.drop_column("screening_results", "turning_points_features")
    op.drop_column("screening_results", "turning_points_version")
    op.drop_column("screening_results", "turning_points_threshold")
    op.drop_column("screening_results", "turning_points")
