-- dtao-live, migration 19: where the way back to an older release (deploy/way_back.sql) puts the scores it cannot read. Empty as long as nobody goes back. The columns of the table score. It only adds.
CREATE TABLE score_aside (
    netuid      smallint NOT NULL,
    reg_block   integer NOT NULL,
    view        text NOT NULL,
    block       integer NOT NULL,
    rules       text NOT NULL,
    grade       smallint,
    why         text,
    price_rao   numeric(39,0),
    mcap_rao    numeric(39,0),
    detail      jsonb NOT NULL,
    PRIMARY KEY (netuid, reg_block, view, block, rules)
);
CREATE INDEX score_aside_block ON score_aside (block);
GRANT SELECT, INSERT ON score_aside TO dtao_writer;
GRANT DELETE ON score_aside TO dtao_writer;                      -- old ones go with those of the table score (points.prune_steps)
GRANT SELECT ON score_aside TO dtao_read;
