-- dtao-live, migration 20: every difference between two ways to work out the same value: the day as the hours made it against the daily check, and an epoch against the hour (value_diff.py). One row per
-- subnet, block and kind, with all numbers that differ. It only adds.
CREATE TABLE value_diff (
    netuid     smallint NOT NULL,
    reg_block  integer NOT NULL,
    block      integer NOT NULL,                                 -- the block both values are of
    kind       text NOT NULL CHECK (kind IN ('day', 'check', 'older', 'epoch')),          -- the numbers of the day | Owner cut lock and Core flow | older days made again in the same run | an epoch against the hour
    numbers    jsonb NOT NULL,                                   -- {name: [the quick value, the value used]}; null = not known there
    input      text NOT NULL,                                    -- which input differs (value_diff.py)
    detail     jsonb NOT NULL,                                   -- what exactly: wallets, chain values, days, rules
    cause      text,                                             -- why, written by a person where the input alone does not say it
    found      timestamptz NOT NULL DEFAULT now(),
    repaired   timestamptz,                                      -- from then on no value in use is made with the wrong number. NULL = one still is
    PRIMARY KEY (netuid, reg_block, block, kind)
);
CREATE INDEX value_diff_block ON value_diff (block);
GRANT SELECT, INSERT ON value_diff TO dtao_writer;
GRANT UPDATE ON value_diff TO dtao_writer;                       -- repaired, cause
GRANT DELETE ON value_diff TO dtao_writer;                       -- old ones go
GRANT SELECT ON value_diff TO dtao_read;
