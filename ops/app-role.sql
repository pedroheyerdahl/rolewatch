-- Give the API and worker a login that owns the schema but is not a superuser and has no BYPASSRLS.
-- As owner it still runs migrations and control transactions; workspace transactions switch to
-- rolewatch_workspace as before. The superuser stays for backups and operators.
--
-- Run once, as the database superuser, on the API's database, outside the crawl slots:
--   psql -X -v ON_ERROR_STOP=1 -v app_password="$APP_PASSWORD" -d "$ADMIN_DATABASE_URL" -f ops/app-role.sql
-- Safe to run again. Then point DATABASE_URL on the API and worker at rolewatch_app (OPERATIONS.md).

SELECT 'CREATE ROLE rolewatch_app LOGIN' WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'rolewatch_app')
\gexec
ALTER ROLE rolewatch_app LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOREPLICATION PASSWORD :'app_password';
GRANT rolewatch_workspace TO rolewatch_app WITH INHERIT FALSE, SET TRUE;

-- Changing an owner locks the table, and the worker holds long transactions. Each change commits on its own and
-- gives up rather than queue the live app behind a long query; rerun until the check at the end returns no rows.
-- The app keeps working meanwhile, as the superuser it still logs in as can use objects of any owner.
SET lock_timeout = '2s';
-- A busy table must not stop the others.
\set ON_ERROR_STOP off
-- The database owner owns the public schema (pg_database_owner) and may create schemas.
SELECT format('ALTER DATABASE %I OWNER TO rolewatch_app', current_database())
\gexec
ALTER SCHEMA rolewatch_control OWNER TO rolewatch_app;
ALTER SCHEMA rolewatch_index OWNER TO rolewatch_app;
-- Every table, view and standalone sequence; indexes and owned sequences follow their table.
-- pgvector's objects stay with the superuser that installed it.
SELECT format('ALTER %s %s OWNER TO rolewatch_app', CASE c.relkind WHEN 'S' THEN 'SEQUENCE' ELSE 'TABLE' END, c.oid::regclass)
FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname IN ('public', 'rolewatch_control', 'rolewatch_index')
  AND c.relkind IN ('r', 'p', 'v', 'm', 'f', 'S')
  AND c.relowner <> 'rolewatch_app'::regrole
  AND NOT EXISTS (SELECT FROM pg_depend d WHERE d.classid = 'pg_class'::regclass AND d.objid = c.oid
                  AND (d.deptype = 'e' OR (c.relkind = 'S' AND d.deptype IN ('a', 'i'))))
\gexec
SELECT format('ALTER ROUTINE %s OWNER TO rolewatch_app', p.oid::regprocedure)
FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
WHERE n.nspname IN ('public', 'rolewatch_control', 'rolewatch_index')
  AND p.proowner <> 'rolewatch_app'::regrole
  AND NOT EXISTS (SELECT FROM pg_depend d WHERE d.classid = 'pg_proc'::regclass AND d.objid = p.oid AND d.deptype = 'e')
\gexec

-- Expect no rows: everything the app made belongs to rolewatch_app.
SELECT n.nspname, c.relname, pg_get_userbyid(c.relowner) AS owner
FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname IN ('public', 'rolewatch_control', 'rolewatch_index')
  AND c.relkind IN ('r', 'p', 'v', 'm', 'f', 'S') AND c.relowner <> 'rolewatch_app'::regrole
  AND NOT EXISTS (SELECT FROM pg_depend d WHERE d.classid = 'pg_class'::regclass AND d.objid = c.oid AND d.deptype = 'e');
