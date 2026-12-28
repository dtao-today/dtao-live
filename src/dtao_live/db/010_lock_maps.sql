-- dtao-live, migration 10: every lock of the chain at each day point (lock_maps.py). A window that begins there needs the locks of its first block, 30 and 180 days later. It only adds.
CREATE TABLE lock_map (
    block       integer PRIMARY KEY,
    body        bytea NOT NULL                                   -- zlib of cut_reads.read_lock_map as JSON
);
GRANT SELECT, INSERT ON lock_map TO dtao_writer;
GRANT UPDATE ON lock_map TO dtao_writer;                         -- the daily check has the last word
GRANT DELETE ON lock_map TO dtao_writer;                         -- what is older than the longest window goes
GRANT SELECT ON lock_map TO dtao_read;
