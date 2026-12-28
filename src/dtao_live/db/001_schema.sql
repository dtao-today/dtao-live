-- dtao-live, migration 1: tables. Run by the migration role (db/migrate.py), PostgreSQL 14 or later.
-- Amounts are whole rao in numeric(39,0): on disk it is as small as bigint for these sizes (3 bytes + 2 per 4 digits, no padding).
-- Every table has a primary key, so a physical or logical standby can be added later without a migration.
-- NULL = not known / not applicable, never 0. Accounts are integer ids. The three event tables carry no foreign keys: 143M checks at
-- load would cost more than they protect; db/store.py is the only writer and takes ids from `account` / `event_name`.

CREATE TABLE account (
    id      integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    pubkey  bytea NOT NULL UNIQUE CHECK (octet_length(pubkey) = 32)
);

CREATE TABLE event_name (
    id      smallint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name    text NOT NULL UNIQUE
);

-- ---------------------------------------------------------------- blocks and events
-- one row per block read from a node: hash, parent and event count were checked
CREATE TABLE block (
    number       integer PRIMARY KEY,
    hash         bytea NOT NULL CHECK (octet_length(hash) = 32),
    parent       bytea NOT NULL CHECK (octet_length(parent) = 32),
    ts           timestamptz NOT NULL,
    spec         integer NOT NULL,
    event_count  integer NOT NULL CHECK (event_count > 0),      -- all events of the block; an empty list is a failed read
    stored       integer NOT NULL CHECK (stored >= 0),          -- events we keep
    digest       bytea NOT NULL,                                -- codec.digest of the kept events
    source       text NOT NULL
);

-- blocks that came from a folder that sqd.py wrote: no hash, event idx = position among the names of that folder.
-- layer 0 = the 26 names of the archive: these ranges make the history complete. layer 1 = further names for blocks of layer 0, idx from 1,000,000.
CREATE TABLE archive_range (
    layer      smallint NOT NULL CHECK (layer IN (0, 1)),
    lo         integer NOT NULL,
    hi         integer NOT NULL CHECK (hi >= lo),
    file       text NOT NULL,
    sha256     text NOT NULL,
    events     bigint NOT NULL,
    checks     jsonb NOT NULL,                                   -- counts, sums and row hash of the range right after the load
    loaded_at  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (layer, lo)
);

CREATE TABLE tao_transfer (                                      -- Balances.Transfer
    block   integer NOT NULL,
    idx     integer NOT NULL,
    xt      integer,                                             -- extrinsic; NULL = none (hooks)
    src     integer NOT NULL,
    dst     integer NOT NULL,
    amount  numeric(39,0) NOT NULL CHECK (amount >= 0),
    PRIMARY KEY (block, idx)
) PARTITION BY RANGE (block);

CREATE TABLE stake_leg (                                         -- StakeAdded / StakeRemoved
    block   integer NOT NULL,
    idx     integer NOT NULL,
    xt      integer,
    ck      integer NOT NULL,
    hk      integer NOT NULL,
    name    smallint NOT NULL,
    netuid  smallint NOT NULL,
    tao     numeric(39,0) NOT NULL CHECK (tao >= 0),
    alpha   numeric(39,0) NOT NULL CHECK (alpha >= 0),
    fee     numeric(39,0) CHECK (fee >= 0),                      -- NULL before spec 261
    PRIMARY KEY (block, idx)
) PARTITION BY RANGE (block);

CREATE TABLE chain_event (                                       -- everything else (column meaning per name: codec.LAYOUTS)
    block    integer NOT NULL,
    idx      integer NOT NULL,
    xt       integer,
    name     smallint NOT NULL,
    netuid   smallint,
    netuid2  smallint,
    ck       integer,
    ck2      integer,
    hk       integer,
    hk2      integer,
    amount   numeric(39,0) CHECK (amount >= 0),
    amount2  numeric(39,0) CHECK (amount2 >= 0),
    extra    jsonb,                                              -- rare fields; {"raw": ...} = unknown name or layout
    raw      text,                                               -- why it is kept raw; NULL = decoded
    PRIMARY KEY (block, idx)
) PARTITION BY RANGE (block);

-- 500,000 blocks (69 days) per partition, made ahead to block 20,000,000 (about 4 years), so the writer needs no DDL rights.
DO $$
DECLARE t text; lo integer;
BEGIN
    FOREACH t IN ARRAY ARRAY['tao_transfer', 'stake_leg', 'chain_event'] LOOP
        FOR lo IN SELECT generate_series(4500000, 19500000, 500000) LOOP
            EXECUTE format('CREATE TABLE %I PARTITION OF %I FOR VALUES FROM (%s) TO (%s)', t || '_' || lo / 100000, t, lo, lo + 500000);
        END LOOP;
    END LOOP;
END $$;

-- last block up to which every block is complete; moves in the same transaction as the events
CREATE TABLE sync_cursor (
    name   text PRIMARY KEY,
    block  integer NOT NULL,
    hash   bytea                                                 -- NULL only at the seam to the archive, which has no hashes
);

-- a replaced block range: what was there, what is there now, who agreed
CREATE TABLE repair (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    lo          integer NOT NULL,
    hi          integer NOT NULL CHECK (hi >= lo),
    netuid      smallint,                                        -- NULL = found by a general check
    source_a    text NOT NULL,
    source_b    text,
    old_digest  bytea,                                           -- NULL = the range was missing
    new_digest  bytea,                                           -- NULL = the sources did not agree: nothing was replaced
    old_events  integer,
    new_events  integer,
    reason      text NOT NULL,
    ts          timestamptz NOT NULL DEFAULT now()
);

-- ---------------------------------------------------------------- exact chain reads of the score blocks
CREATE TABLE score_read (                                        -- one row per score block
    block    integer PRIMARY KEY,
    hash     bytea NOT NULL CHECK (octet_length(hash) = 32),
    ts       timestamptz NOT NULL DEFAULT now(),
    source   text NOT NULL,
    calls    integer NOT NULL,
    keep     boolean NOT NULL DEFAULT false,                     -- first of a UTC day: kept for ever, the others 14 days
    missing  jsonb NOT NULL DEFAULT '{}'
);

CREATE TABLE subnet_read (
    netuid        smallint NOT NULL,
    reg_block     integer NOT NULL,
    block         integer NOT NULL,
    owner_ck      integer REFERENCES account,
    owner_hk      integer REFERENCES account,
    owner_hk_ck   integer REFERENCES account,                    -- the coldkey that owns the owner hotkey
    activation    integer,
    start_30      integer,
    start_180     integer,
    near          integer[],                                     -- holders >= 8% of circulating; NULL = not proven
    near_from     integer,                                       -- block at which the list was proven against the chain's own total
    near_proof    jsonb,
    locks_read    boolean NOT NULL,                              -- the locks on the owner hotkey were read (none is an answer)
    PRIMARY KEY (netuid, reg_block, block)
);
CREATE INDEX subnet_read_block ON subnet_read (block);

CREATE TABLE pool_point (
    netuid        smallint NOT NULL,
    reg_block     integer NOT NULL,
    block         integer NOT NULL,
    tao_in        numeric(39,0) NOT NULL CHECK (tao_in > 0),
    alpha_in      numeric(39,0) NOT NULL CHECK (alpha_in > 0),
    alpha_out     numeric(39,0) NOT NULL,
    alpha_burned  numeric(39,0) NOT NULL,
    protocol_alpha numeric(39,0) NOT NULL,                       -- bought by the chain: in alpha_out, not circulating
    price_rao     numeric(39,0) NOT NULL CHECK (price_rao > 0),
    is_start      boolean NOT NULL DEFAULT false,                -- pool at a window start
    PRIMARY KEY (netuid, reg_block, block)
);
CREATE INDEX pool_point_block ON pool_point (block);

CREATE TABLE wallet_point (
    netuid      smallint NOT NULL,
    reg_block   integer NOT NULL,
    block       integer NOT NULL,
    ck          integer NOT NULL REFERENCES account,
    alpha       numeric(39,0) NOT NULL CHECK (alpha >= 0),
    collateral  numeric(39,0) NOT NULL CHECK (collateral >= 0),
    PRIMARY KEY (netuid, reg_block, block, ck)
);
CREATE INDEX wallet_point_block ON wallet_point (block);

CREATE TABLE lock_point (                                        -- locks of the wallets read and every lock on the owner hotkey
    netuid     smallint NOT NULL,
    reg_block  integer NOT NULL,
    block      integer NOT NULL,
    ck         integer NOT NULL REFERENCES account,
    hk         integer NOT NULL REFERENCES account,
    locked     numeric(39,0) NOT NULL CHECK (locked >= 0),
    releasing  numeric(39,0) NOT NULL CHECK (releasing BETWEEN 0 AND locked),
    pledged    numeric(39,0) NOT NULL DEFAULT 0 CHECK (pledged BETWEEN 0 AND locked),      -- the part that backs a buy-long
    PRIMARY KEY (netuid, reg_block, block, ck, hk)
);
CREATE INDEX lock_point_block ON lock_point (block);

-- ---------------------------------------------------------------- wallet classes (cannot be rebuilt from the chain alone: backed up)
CREATE TABLE member (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    netuid      smallint NOT NULL,
    reg_block   integer NOT NULL,
    ck          integer NOT NULL REFERENCES account,
    cls         text NOT NULL CHECK (cls IN ('owner_key', 'controlled', 'paid', 'passed_on', 'router', 'pending')),
    from_block  integer NOT NULL,
    to_block    integer CHECK (to_block >= from_block),
    sign        text NOT NULL DEFAULT '',
    evidence    integer[] NOT NULL DEFAULT '{}',                 -- block, idx, block, idx, ...
    source      text NOT NULL,
    added_at    timestamptz NOT NULL DEFAULT now(),
    void_at     timestamptz,                                     -- replaced by a rebuild; the row stays readable
    void_why    text
);
CREATE INDEX member_subnet ON member (netuid, reg_block) WHERE void_at IS NULL;

CREATE FUNCTION member_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'member rows are never deleted';
    END IF;
    IF (OLD.netuid, OLD.reg_block, OLD.ck, OLD.cls, OLD.from_block, OLD.sign, OLD.evidence, OLD.source, OLD.added_at)
       IS DISTINCT FROM (NEW.netuid, NEW.reg_block, NEW.ck, NEW.cls, NEW.from_block, NEW.sign, NEW.evidence, NEW.source, NEW.added_at)
       OR (OLD.to_block IS NOT NULL AND NEW.to_block IS DISTINCT FROM OLD.to_block)
       OR (OLD.void_at IS NOT NULL AND NEW.void_at IS DISTINCT FROM OLD.void_at) THEN
        RAISE EXCEPTION 'member % is final: close it or mark it void, then add a new row', OLD.id;
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER member_final BEFORE UPDATE OR DELETE ON member FOR EACH ROW EXECUTE FUNCTION member_guard();

CREATE TABLE miner_read (                                        -- was the wallet a registered miner of the subnet at the block? (rule 10.9)
    netuid  smallint NOT NULL,
    ck      integer NOT NULL REFERENCES account,
    block   integer NOT NULL,
    miner   boolean NOT NULL,
    PRIMARY KEY (netuid, ck, block)
);

CREATE TABLE account_read (                                      -- was the account in use where our TAO history begins (block 4,880,000)? first-TAO sign
    ck      integer PRIMARY KEY REFERENCES account,
    used    boolean NOT NULL
);

CREATE TABLE holder_sum (                                        -- alpha in - out of every wallet from the events up to holder_to.block
    netuid     smallint NOT NULL,
    reg_block  integer NOT NULL,
    ck         integer NOT NULL,
    alpha      numeric(39,0) NOT NULL,
    PRIMARY KEY (netuid, reg_block, ck)
);
CREATE TABLE holder_to (                                         -- so far the events of a subnet are in holder_sum
    netuid     smallint NOT NULL,
    reg_block  integer NOT NULL,
    block      integer NOT NULL,
    PRIMARY KEY (netuid, reg_block)
);

CREATE TABLE holder_estimate (                                   -- reading list for the 10% proof: alpha in - out from events. Never shown.
    netuid     smallint NOT NULL,
    reg_block  integer NOT NULL,
    ck         integer NOT NULL,
    alpha      numeric(39,0) NOT NULL,
    PRIMARY KEY (netuid, reg_block, ck)
);

-- the last accepted Owner cut lock / Core flow of a view, used until the day parts are live (service.py: only while no counted wallet locked)
CREATE TABLE kept_check (
    netuid     smallint NOT NULL,
    reg_block  integer NOT NULL,
    view       text NOT NULL CHECK (view IN ('L30', 'L180', 'K30', 'K180')),
    name       text NOT NULL CHECK (name IN ('cut', 'core_flow')),
    block      integer NOT NULL,                                 -- the block the value belongs to
    value      jsonb NOT NULL,                                   -- model.CheckValue
    covers     jsonb,                                            -- the wallet list it was made with (cut_live.covers_of)
    source     text NOT NULL,
    PRIMARY KEY (netuid, reg_block, view, name, block)
);

CREATE TABLE cut_read (                                          -- chain values of the day being worked on (cut_reads.py); dropped when the day is done
    block  integer PRIMARY KEY,
    body   bytea NOT NULL                                        -- zlib of {label: hex or null}
);

CREATE TABLE day_part (
    netuid      smallint NOT NULL,
    reg_block   integer NOT NULL,
    from_block  integer NOT NULL,
    to_block    integer NOT NULL,
    parts       jsonb NOT NULL,
    PRIMARY KEY (netuid, reg_block, from_block)
);

-- ---------------------------------------------------------------- scores and their state
CREATE TABLE score (
    netuid      smallint NOT NULL,
    reg_block   integer NOT NULL,
    view        text NOT NULL CHECK (view IN ('L30', 'L180', 'K30', 'K180')),
    block       integer NOT NULL,
    rules       text NOT NULL,
    grade       smallint CHECK (grade BETWEEN 0 AND 5),
    why         text,                                            -- set when there is no grade
    price_rao   numeric(39,0),
    mcap_rao    numeric(39,0),
    detail      jsonb NOT NULL,                                  -- the checks with values, parts and wallet rows
    PRIMARY KEY (netuid, reg_block, view, block, rules)
);
CREATE INDEX score_block ON score (block);

CREATE TABLE subnet_status (
    netuid      smallint NOT NULL,
    reg_block   integer NOT NULL,
    status      text NOT NULL CHECK (status IN ('ok', 'quarantined', 'repairing', 'failed')),
    trigger     text NOT NULL DEFAULT '',                        -- reconcile / events / layout / totals / scorer / operator
    reason      text NOT NULL DEFAULT '',
    attempts    smallint NOT NULL DEFAULT 0,
    lo          integer,                                         -- suspicious block range
    hi          integer,
    next_try    timestamptz,
    updated_at  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (netuid, reg_block)
);
CREATE TABLE status_log (
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    netuid     smallint NOT NULL,
    reg_block  integer NOT NULL,
    status     text NOT NULL,
    note       text NOT NULL,
    ts         timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE hold (                                              -- stops every score (chain upgrade, failed audit, operator)
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    kind         text NOT NULL,
    reason       text NOT NULL,
    block        integer NOT NULL,
    opened_at    timestamptz NOT NULL DEFAULT now(),
    released_at  timestamptz,
    released_by  text
);
CREATE UNIQUE INDEX hold_open ON hold (kind) WHERE released_at IS NULL;

CREATE TABLE audit_run (
    id      bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    block   integer NOT NULL,
    ok      boolean NOT NULL,
    detail  jsonb NOT NULL,
    ts      timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE publish_log (
    id      bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    path    text NOT NULL,
    sha256  text NOT NULL,
    bytes   integer NOT NULL,
    block   integer NOT NULL,
    mode    text NOT NULL,
    ts      timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX publish_log_path ON publish_log (path, id DESC);

CREATE TABLE alert (                                             -- one row per open alert; gone_at = good again since then
    key        text PRIMARY KEY,
    text       text NOT NULL,
    opened_at  timestamptz NOT NULL DEFAULT now(),
    sent_at    timestamptz,
    gone_at    timestamptz
);
