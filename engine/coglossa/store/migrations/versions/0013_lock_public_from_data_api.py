"""close the tables to a Supabase Data API: row security on, no grants to its roles (CGL-139)

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-01 12:00:00.000000

"""

from collections.abc import Sequence

from alembic import op

revision: str = "0013"
down_revision: str | Sequence[str] | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Supabase serves the public schema over its Data API (PostgREST) as the roles anon and
# authenticated, and grants them every table, sequence and function there by default. Coglossa
# never uses that API: the engine and the API connect as the role that owns the tables, which
# row security does not restrict. So on a database with those roles, turn row security on for
# every table in public with no policies, take every grant away from both roles (and EXECUTE
# from PUBLIC, which they inherit), and make objects this role creates later start closed.
#
# A database without those roles (plain Postgres, the air-gapped install) has no Data API, so
# nothing changes there: row security with no policies would lock out a deployment whose
# application role is not the tables' owner. Every statement is idempotent, because the hosted
# preview had these changes applied by hand before this revision existed.
_LOCK = """
DO $lock$
DECLARE
    t record;
BEGIN
    IF (SELECT count(*) FROM pg_roles WHERE rolname IN ('anon', 'authenticated')) < 2 THEN
        RETURN;
    END IF;
    FOR t IN
        SELECT c.oid::regclass AS name
        FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p')
    LOOP
        EXECUTE format('ALTER TABLE %s ENABLE ROW LEVEL SECURITY', t.name);
    END LOOP;
    REVOKE ALL ON ALL TABLES IN SCHEMA public FROM anon, authenticated;
    REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM anon, authenticated;
    REVOKE ALL ON ALL FUNCTIONS IN SCHEMA public FROM anon, authenticated, PUBLIC;
    ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON TABLES FROM anon, authenticated;
    ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON SEQUENCES FROM anon, authenticated;
    ALTER DEFAULT PRIVILEGES IN SCHEMA public
        REVOKE ALL ON FUNCTIONS FROM anon, authenticated, PUBLIC;
    ALTER DEFAULT PRIVILEGES REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;
END
$lock$;
"""


def upgrade() -> None:
    op.execute(_LOCK)


def downgrade() -> None:
    # Deliberately nothing: undoing this would hand every row back to anyone holding the
    # project's publishable key, and revision 0012's code does not need the Data API open.
    pass
