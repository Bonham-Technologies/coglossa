"""a file's new versions, and the passages kept from the earlier one (CGL-244)

Revision ID: 0016
Revises: 0015
Create Date: 2026-12-22 09:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0016"
down_revision: str | Sequence[str] | None = "0015"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("document", sa.Column("replaces_id", sa.UUID(), nullable=True))
    op.add_column("document", sa.Column("version", sa.Integer(), nullable=True))
    op.create_foreign_key(
        "fk_document_replaces_id",
        "document",
        "document",
        ["replaces_id"],
        ["id"],
        ondelete="SET NULL",
    )
    # a file has one next version at most
    op.create_index(
        "uq_document_replaces_id",
        "document",
        ["replaces_id"],
        unique=True,
        postgresql_where=sa.text("replaces_id IS NOT NULL"),
    )
    op.add_column("span", sa.Column("carried_version", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column("span", "carried_version")
    op.drop_index("uq_document_replaces_id", table_name="document")
    op.drop_constraint("fk_document_replaces_id", "document", type_="foreignkey")
    op.drop_column("document", "version")
    op.drop_column("document", "replaces_id")
