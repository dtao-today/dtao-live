-- dtao-live, migration 23: how old the prices and the scores online were, one row an hour (lag.py), for the graph on the private status page. It only adds; an older release does not look at it.
CREATE TABLE IF NOT EXISTS lag_hour (
    kind       text NOT NULL CHECK (kind IN ('prices', 'scores')),
    hour       timestamptz NOT NULL,                             -- where it begins, UTC
    median_s   integer CHECK (median_s >= 0),                    -- seconds since the time of the block of the file that was online; NULL = not known, never 0
    max_s      integer CHECK (max_s >= median_s),
    uploads    integer NOT NULL CHECK (uploads >= 0),            -- how often the file went up in this hour
    CHECK ((median_s IS NULL) = (max_s IS NULL)),
    PRIMARY KEY (kind, hour)
);
GRANT SELECT, INSERT ON lag_hour TO dtao_writer;
GRANT DELETE ON lag_hour TO dtao_writer;                         -- hours older than 90 days go
GRANT SELECT ON lag_hour TO dtao_read;
