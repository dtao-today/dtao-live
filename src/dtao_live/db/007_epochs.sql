-- dtao-live, migration 7: reward values per epoch (cut_epochs.py), beside the hourly and the daily run, which never read these tables. It only adds.
CREATE TABLE epoch_part (                                        -- the open day of a subnet up to a score block after its epoch
    netuid      smallint NOT NULL,
    reg_block   integer NOT NULL,
    block       integer NOT NULL,                                -- the score block it ends at
    from_block  integer NOT NULL,
    parts       jsonb NOT NULL,
    PRIMARY KEY (netuid, reg_block, block)
);
CREATE TABLE epoch_check (                                       -- both checks made with it
    netuid      smallint NOT NULL,
    reg_block   integer NOT NULL,
    view        text NOT NULL CHECK (view IN ('L30', 'L180', 'K30', 'K180')),
    name        text NOT NULL CHECK (name IN ('cut', 'core_flow')),
    block       integer NOT NULL,
    value       jsonb NOT NULL,                                  -- model.CheckValue
    covers      jsonb,                                           -- as in kept_check
    PRIMARY KEY (netuid, reg_block, view, name, block)
);
CREATE TABLE epoch_diff (                                        -- subnets whose hourly run said something else: they show the hourly value until both agree again
    netuid      smallint NOT NULL,
    reg_block   integer NOT NULL,
    block       integer NOT NULL,                                -- the hour block of the last comparison that differed
    what        text NOT NULL,
    PRIMARY KEY (netuid, reg_block)
);
GRANT SELECT, INSERT ON epoch_part, epoch_check, epoch_diff TO dtao_writer;
GRANT UPDATE ON epoch_part, epoch_check, epoch_diff TO dtao_writer;
GRANT DELETE ON epoch_part, epoch_check, epoch_diff TO dtao_writer;
GRANT SELECT ON epoch_part, epoch_check, epoch_diff TO dtao_read;
