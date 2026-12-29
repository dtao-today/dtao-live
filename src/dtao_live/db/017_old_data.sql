-- dtao-live, migration 17: the way back of a repair of old data (old_data.py): what it added and what stood there before, one row per subnet and step. It only adds.
CREATE TABLE old_data (
    step       text NOT NULL,                                    -- 'pools' | 'take' | 'done' (netuid 0: the whole repair has ended)
    netuid     smallint NOT NULL,
    reg_block  integer NOT NULL,
    was        jsonb NOT NULL,                                   -- what brings the rows of before back
    sums       jsonb NOT NULL,                                   -- counts and sums before and after
    ts         timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (step, netuid, reg_block)
);
GRANT SELECT, INSERT ON old_data TO dtao_writer;
GRANT DELETE ON old_data TO dtao_writer;
GRANT SELECT ON old_data TO dtao_read;
