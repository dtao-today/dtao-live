-- dtao-live, migration 9: what each trade and each day met in the pool, for Owner flow and Core flow (pool_path.py). It only adds, so it can run while the version before it still works.
CREATE TABLE flow_pool (                                         -- TAO in the pool just before a trade that counted in Owner flow; worked out once
    netuid      smallint NOT NULL,
    reg_block   integer NOT NULL,
    block       integer NOT NULL,
    idx         integer NOT NULL,                                -- index of the event in its block
    tao_before  numeric(39,0) NOT NULL CHECK (tao_before > 0),
    PRIMARY KEY (netuid, reg_block, block, idx)
);
CREATE TABLE flow_day (                                          -- days before the first installation, from the release: later ones follow from the hourly reads of pool_grid
    netuid      smallint NOT NULL,
    reg_block   integer NOT NULL,
    from_block  integer NOT NULL,
    to_block    integer NOT NULL CHECK (to_block > from_block),
    mean_tao    numeric(39,0) NOT NULL CHECK (mean_tao > 0),     -- 1 / the mean of 1/TAO over the day: what a steady flow met
    PRIMARY KEY (netuid, reg_block, from_block)
);
-- the score blocks of before this release: one of each hour that is still there
INSERT INTO pool_grid (netuid, reg_block, block, tao_in, alpha_in, alpha_out, alpha_burned, protocol_alpha, price_rao)
SELECT DISTINCT ON (netuid, reg_block, block / 300) netuid, reg_block, block, tao_in, alpha_in, alpha_out, alpha_burned, protocol_alpha, price_rao FROM pool_point
ORDER BY netuid, reg_block, block / 300, block;
GRANT SELECT, INSERT ON flow_pool, flow_day TO dtao_writer;
GRANT DELETE ON flow_pool, flow_day TO dtao_writer;              -- a repair replaces a block range; what is older than the longest window goes
GRANT SELECT ON flow_pool, flow_day TO dtao_read;
