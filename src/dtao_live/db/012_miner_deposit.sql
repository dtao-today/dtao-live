-- dtao-live, migration 12: alpha that a miner put down to register. It is inside the stake and cannot be sold. It only adds, and 0.2.8 leaves the column out when it writes
ALTER TABLE wallet_point ADD COLUMN miner_deposit numeric(39,0);        -- rao. NULL = not read: every block from before this release, or a failed read
