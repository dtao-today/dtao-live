-- dtao-live, migration 4: Owner cut lock and Core flow every hour (cut_hourly.py). It only adds, so it can run while the version before it still works.
CREATE TABLE hour_read (                                         -- chain values of the open day, read as the blocks pass; not the ones of the daily check (cut_read)
    block  integer PRIMARY KEY,
    body   bytea NOT NULL                                        -- zlib of {label: hex or null}
);
GRANT SELECT, INSERT ON hour_read TO dtao_writer;
GRANT SELECT ON hour_read TO dtao_read;
GRANT UPDATE ON hour_read TO dtao_writer;
-- the values of the hours stay a few days, those of the day points for ever
GRANT DELETE ON hour_read, kept_check TO dtao_writer;
-- up to a million uploads a month: the count of the month needs an index, and rows older than two months go (the last one of each file stays)
CREATE INDEX publish_log_ts ON publish_log (mode, ts);
GRANT DELETE ON publish_log TO dtao_writer;
