-- dtao-live, migration 8: one exact pool of every subnet for every hour, kept for 200 days (pool_grid.py). The pools at the window starts come from here, not from an archive. It only adds.
CREATE TABLE pool_grid (
    netuid          smallint NOT NULL,
    reg_block       integer NOT NULL,
    block           integer NOT NULL,                            -- a score block of ours, or a read the release brought along
    tao_in          numeric(39,0) NOT NULL,
    alpha_in        numeric(39,0) NOT NULL,
    alpha_out       numeric(39,0) NOT NULL,
    alpha_burned    numeric(39,0) NOT NULL,
    protocol_alpha  numeric(39,0) NOT NULL,
    price_rao       numeric(39,0) NOT NULL,
    PRIMARY KEY (netuid, reg_block, block)
);
-- the price of every subnet and hour for the charts, worked out from pool_grid and the trades (price_chart.py). Can be made again from them at any time
CREATE TABLE price_hour (
    netuid          smallint NOT NULL,
    reg_block       integer NOT NULL,
    block           integer NOT NULL,                            -- the last block of the hour, a multiple of 300
    price           bigint NOT NULL,                             -- rao per alpha after it
    high            bigint NOT NULL,                             -- the highest price after any block of the hour, and the first block with it
    high_at         integer NOT NULL,
    low             bigint NOT NULL,
    low_at          integer NOT NULL,
    PRIMARY KEY (netuid, reg_block, block)
);
GRANT SELECT, INSERT ON price_hour TO dtao_writer;
GRANT DELETE ON price_hour TO dtao_writer;
GRANT SELECT ON price_hour TO dtao_read;
-- alpha the open longs took out of the pool: it does not circulate. Blocks from before this release have 0, as they were scored then
ALTER TABLE pool_point ADD COLUMN lent_alpha numeric(39,0) DEFAULT 0;                        -- NULL = not known at that block
-- what the open longs of a wallet took out of the pool: Rug risk closes them first
ALTER TABLE wallet_point ADD COLUMN borrowed_tao numeric(39,0) NOT NULL DEFAULT 0;
ALTER TABLE wallet_point ADD COLUMN lent_alpha numeric(39,0) NOT NULL DEFAULT 0;
GRANT SELECT, INSERT ON pool_grid TO dtao_writer;
GRANT DELETE ON pool_grid TO dtao_writer;
GRANT SELECT ON pool_grid TO dtao_read;
