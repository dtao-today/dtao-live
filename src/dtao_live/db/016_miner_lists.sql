-- dtao-live, migration 16: the lists of miners the control signs need go on by themselves (miner_lists.py). Facts of the chain, whoever the wallets are. It only adds.
CREATE TABLE registration (                                      -- behind the list of the release: wallets that registered on a subnet soon after their first TAO
    netuid     smallint NOT NULL,
    reg_block  integer NOT NULL,
    ck         integer NOT NULL REFERENCES account,
    block      integer NOT NULL,                                 -- of its first registration there after its first TAO
    PRIMARY KEY (netuid, reg_block, ck)
);
CREATE TABLE miner_day (                                         -- who mined what on each of the last 180 days
    from_block integer PRIMARY KEY,
    body       bytea NOT NULL                                    -- zlib of {netuid: [reg_block, {coldkey: miner alpha in rao, "?": of miners without a known owner}]} as JSON
);
GRANT SELECT, INSERT ON registration, miner_day TO dtao_writer;
GRANT DELETE ON registration, miner_day TO dtao_writer;          -- a repaired block range is looked at again; days behind the window go
GRANT SELECT ON registration, miner_day TO dtao_read;
