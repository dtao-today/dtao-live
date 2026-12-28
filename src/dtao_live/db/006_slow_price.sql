-- dtao-live, migration 6: the slow price of every subnet once a day (slow_price.py). It only adds.
CREATE TABLE slow_price (                                        -- SubnetMovingPrice at the blocks that are multiples of 7,200, after those of the release
    block   integer PRIMARY KEY,
    prices  jsonb NOT NULL                                       -- {netuid: raw value / 2^32}; a subnet without a price then is left out
);
GRANT SELECT, INSERT ON slow_price TO dtao_writer;
GRANT SELECT ON slow_price TO dtao_read;
