-- Database role for the running application: it reads and writes data, it cannot change the schema.
-- Migrations keep running as the owner of the schema.
--
-- Run with psql (15 or newer) as the owner role that runs the migrations. The connection comes from
-- the usual PG* variables, the new role from:
--   APP_DB_PASSWORD   required
--   APP_DB_USER       name of the application role, withlist_app by default
--
--   psql -X -f scripts/sql/app-role.sql
--
-- It can run before the first "alembic upgrade head": the tables that the migrations create later
-- get the rights through default privileges. In that case run it once more after the first migration,
-- so that the role cannot write the table alembic_version.
-- It is safe to run again; the password is then set to the current value of APP_DB_PASSWORD.
-- Create the role only with this script: a role made in the Neon console joins neon_superuser.

\set ON_ERROR_STOP on
-- Error messages without the failing statement, which contains the password.
\set VERBOSITY terse

\set app_role withlist_app
\getenv app_role APP_DB_USER
\set app_password ''
\getenv app_password APP_DB_PASSWORD

SELECT :'app_password' = '' AS no_password, :'app_role' = current_user AS role_is_owner,
       to_regclass('public.alembic_version') IS NOT NULL AS migrated,
       current_database() AS database_name
\gset
\if :no_password
  DO $$ BEGIN RAISE EXCEPTION 'APP_DB_PASSWORD is not set'; END $$;
\endif
\if :role_is_owner
  DO $$ BEGIN RAISE EXCEPTION 'APP_DB_USER is the role running this script: the application needs its own role'; END $$;
\endif

BEGIN;

SELECT format('CREATE ROLE %I LOGIN PASSWORD %L', :'app_role', :'app_password')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'app_role')
\gexec
ALTER ROLE :"app_role" LOGIN PASSWORD :'app_password';

GRANT CONNECT ON DATABASE :"database_name" TO :"app_role";
GRANT USAGE ON SCHEMA public TO :"app_role";

-- Tables and sequences that exist now.
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO :"app_role";
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO :"app_role";

-- Tables and sequences that later migrations create: default privileges of the current role.
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO :"app_role";
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT USAGE, SELECT ON SEQUENCES TO :"app_role";

-- Only migrations may move the schema revision.
\if :migrated
  REVOKE INSERT, UPDATE, DELETE ON TABLE public.alembic_version FROM :"app_role";
\else
  \echo 'NOTICE: no table alembic_version yet. Run this script again after the first migration.'
\endif

COMMIT;

-- Expected: f, f, f, f, an empty list of memberships.
SELECT r.rolname,
       r.rolsuper AS superuser,
       r.rolcreaterole AS create_role,
       r.rolcreatedb AS create_db,
       has_schema_privilege(r.rolname, 'public', 'CREATE') AS can_create_in_public,
       ARRAY(SELECT pg_get_userbyid(m.roleid) FROM pg_auth_members AS m WHERE m.member = r.oid) AS member_of
FROM pg_roles AS r
WHERE r.rolname = :'app_role';
