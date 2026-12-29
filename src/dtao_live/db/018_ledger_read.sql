-- dtao-live, migration 18: what the trail of the owner's alpha (ledger.py, RULES 7.4) needs from the chain at old blocks and our own events do not say: the hotkeys of a wallet, what it held on a subnet,
-- the pool. The release brings the answers of the past (owner_trail.py); here are the later ones (ledger_reads.py). An answer never changes, the block is final. It only adds.
CREATE TABLE ledger_read (
    kind       text NOT NULL CHECK (kind IN ('own', 'stake', 'pool')),
    netuid     smallint NOT NULL,                                -- 0 for 'own': the hotkeys of a wallet are the same for every subnet
    ck         integer NOT NULL,                                 -- 0 for 'pool'
    block      integer NOT NULL,                                 -- the state after this block
    value      jsonb,                                            -- own: ["hotkey", ..]; stake: rao; pool: [TAO, alpha] in rao. NULL = no node has answered yet
    asked      bigint NOT NULL,                                  -- the first time it was asked for, unix seconds
    told       boolean NOT NULL DEFAULT false,                   -- a day without an answer: the owner has been told of it
    PRIMARY KEY (kind, netuid, ck, block)
);
GRANT SELECT, INSERT ON ledger_read TO dtao_writer;
GRANT UPDATE ON ledger_read TO dtao_writer;                      -- the answer of a read that had none
GRANT SELECT ON ledger_read TO dtao_read;
