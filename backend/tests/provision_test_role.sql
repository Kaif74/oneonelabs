-- Local disposable verification database only. Credentials are intentionally test-only.
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'oneone_app') THEN
        CREATE ROLE oneone_app LOGIN PASSWORD 'local-app-verification-only'
            NOSUPERUSER NOCREATEDB NOCREATEROLE;
    END IF;
    EXECUTE 'GRANT CONNECT ON DATABASE ' || quote_ident(current_database()) || ' TO oneone_app';
END $$;
GRANT USAGE ON SCHEMA public TO oneone_app;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO oneone_app;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO oneone_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO oneone_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT USAGE, SELECT ON SEQUENCES TO oneone_app;
