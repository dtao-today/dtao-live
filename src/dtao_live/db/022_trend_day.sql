-- dtao-live, migration 22: one value per subnet and day for the card "Alignment trends" (trends.py). It only adds; an older release does not look at it.
CREATE TABLE IF NOT EXISTS trend_day (
    netuid     smallint NOT NULL,
    reg_block  integer NOT NULL,
    day        date NOT NULL,                                    -- UTC; the value the day ended with
    body       jsonb NOT NULL,                                   -- trends.Day.body: the values of both Tracing states, why there is no score, the causes
    ours       boolean NOT NULL,                                 -- from a score of the service; false = from the file of the release
    block      integer,                                          -- the score block it is from, NULL = from the file
    PRIMARY KEY (netuid, reg_block, day)
);
CREATE INDEX IF NOT EXISTS trend_day_day ON trend_day (day);
GRANT SELECT, INSERT ON trend_day TO dtao_writer;
GRANT UPDATE ON trend_day TO dtao_writer;                        -- a value of the service takes the place of one of the file
GRANT SELECT ON trend_day TO dtao_read;
