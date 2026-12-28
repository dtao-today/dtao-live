-- dtao-live, migration 3: secondary indexes of the event tables. A separate step because the one-time load of the archive runs before it
-- (bootstrap.py: migrate --to 2, load, migrate): building them once at the end is several times faster than keeping them up row by row.
-- One integer per index: b-tree deduplication keeps them small; the block range is cut by the partitions.
CREATE INDEX tao_transfer_src ON tao_transfer (src);
CREATE INDEX tao_transfer_dst ON tao_transfer (dst);
CREATE INDEX stake_leg_ck ON stake_leg (ck);
CREATE INDEX stake_leg_netuid ON stake_leg (netuid);
CREATE INDEX chain_event_ck ON chain_event (ck) WHERE ck IS NOT NULL;
CREATE INDEX chain_event_ck2 ON chain_event (ck2) WHERE ck2 IS NOT NULL;
CREATE INDEX chain_event_netuid ON chain_event (netuid) WHERE netuid IS NOT NULL;
CREATE INDEX chain_event_netuid2 ON chain_event (netuid2) WHERE netuid2 IS NOT NULL;
CREATE INDEX chain_event_name ON chain_event (name, block);                 -- swaps of the whole history, the lock events of a day
CREATE INDEX chain_event_raw ON chain_event (name) WHERE raw IS NOT NULL;
