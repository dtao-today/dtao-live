-- dtao-live, migration 2: rights. The three roles are made by deploy/roles.sql (cluster level).
-- dtao_migrate owns everything; dtao_writer changes rows only (no DDL); dtao_read reads only.
REVOKE ALL ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO dtao_writer, dtao_read;

GRANT SELECT ON ALL TABLES IN SCHEMA public TO dtao_writer, dtao_read;
GRANT INSERT ON ALL TABLES IN SCHEMA public TO dtao_writer;
GRANT USAGE ON ALL SEQUENCES IN SCHEMA public TO dtao_writer;
REVOKE INSERT, UPDATE, DELETE ON schema_migration FROM dtao_writer;

-- state that moves
GRANT UPDATE ON sync_cursor, score_read, member, day_part, subnet_status, hold, alert, pool_point, kept_check, cut_read, holder_sum, holder_to TO dtao_writer;
-- a repair replaces a block range (logged in `repair`); points and scores of old cycles are pruned
GRANT DELETE ON block, archive_range, tao_transfer, stake_leg, chain_event, score_read, subnet_read, pool_point, wallet_point, lock_point,
                score, day_part, holder_estimate, holder_sum, holder_to, alert, cut_read TO dtao_writer;
GRANT UPDATE ON archive_range TO dtao_writer;

-- later migrations: the same defaults
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO dtao_writer, dtao_read;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT INSERT ON TABLES TO dtao_writer;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT USAGE ON SEQUENCES TO dtao_writer;
