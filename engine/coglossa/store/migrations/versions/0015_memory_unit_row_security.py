"""turn row security on for the translation memory, as 0013 did for the older tables (CGL-194)

Revision ID: 0015
Revises: 0014
Create Date: 2026-12-11 12:00:00.000000

"""

from collections.abc import Sequence

from alembic import op

revision: str = "0015"
down_revision: str | Sequence[str] | None = "0014"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# 0014 made memory_unit after 0013 turned row security on for every table in public, so on a
# database with Supabase's Data API roles it had no grants for them but no row security either.
# Turn it on with no policies, like the other tables: the engine and the API connect as the
# tables' owner, which row security does not restrict.
#
# The same guard as 0013: a database without those roles (plain Postgres, the air-gapped
# install) has no Data API, and row security with no policies would lock out a deployment
# whose application role is not the table's owner, so nothing changes there. Both directions
# are idempotent.
_GUARDED = """
DO $memory$
BEGIN
    IF (SELECT count(*) FROM pg_roles WHERE rolname IN ('anon', 'authenticated')) < 2 THEN
        RETURN;
    END IF;
    ALTER TABLE public.memory_unit {} ROW LEVEL SECURITY;
END
$memory$;
"""


def upgrade() -> None:
    op.execute(_GUARDED.format("ENABLE"))


def downgrade() -> None:
    op.execute(_GUARDED.format("DISABLE"))
