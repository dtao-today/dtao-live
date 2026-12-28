-- dtao-live, migration 15: what happened to locked alpha without a lock event (lock_moves.py). Facts of the chain, whoever the wallets are. It only adds.
CREATE TABLE lock_move (
    block    integer NOT NULL,
    idx      integer NOT NULL,                                   -- of the transfer's or the swap's event; from 2,000,000,000 on: a finding of the day point
    netuid   smallint NOT NULL,
    kind     smallint NOT NULL CHECK (kind BETWEEN 0 AND 3),     -- 0 stake transfer, 1 coldkey swap, 2 the lock was smaller than its acts say, 3 it was larger
    src      integer NOT NULL REFERENCES account,
    dst      integer REFERENCES account,
    alpha    numeric(39,0) NOT NULL CHECK (alpha >= 0),          -- rao that left the lock of src. 0 = read, and no locked alpha went along. A transfer without a row was not read
    mode     boolean,                                            -- is the lock of dst permanent after it; NULL when nothing went along
    miner    boolean,                                            -- was dst a registered miner of the subnet at the block; NULL as above
    PRIMARY KEY (block, idx, netuid)
);
CREATE INDEX lock_move_netuid ON lock_move (netuid) WHERE alpha > 0;
GRANT SELECT, INSERT ON lock_move TO dtao_writer;
GRANT DELETE ON lock_move TO dtao_writer;                        -- a repaired block range is read again
GRANT SELECT ON lock_move TO dtao_read;
