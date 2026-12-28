-- The three roles. Safe to run again. No role has a password: the database is reached through its socket file only.
DO $$
DECLARE r text;
BEGIN
    FOREACH r IN ARRAY ARRAY['dtao_migrate', 'dtao_writer', 'dtao_read'] LOOP
        IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
            EXECUTE format('CREATE ROLE %I LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE', r);
        END IF;
    END LOOP;
END $$;
-- so that the database tests can run as the role of the service; the owner of the tables has all these rights anyway
GRANT dtao_writer, dtao_read TO dtao_migrate;
-- a transaction that is left open keeps Postgres from cleaning up all tables; the longest of ours, the page builder's, takes about a minute
ALTER ROLE dtao_writer SET idle_in_transaction_session_timeout = '15min';
ALTER ROLE dtao_read SET idle_in_transaction_session_timeout = '15min';
