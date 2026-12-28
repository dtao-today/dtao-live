-- dtao-live, migration 14: contracts of the chain (contracts.py). It only adds
CREATE TABLE contract (                                          -- every account that was ever seen in Contracts.ContractInfoOf; one that is removed later was one: it stays
    ck         integer PRIMARY KEY REFERENCES account,
    seen_block integer NOT NULL                                  -- the block of the read that saw it first
);
CREATE TABLE contract_read (                                     -- was the account a contract at the block?
    ck    integer NOT NULL REFERENCES account,
    block integer NOT NULL,
    yes   boolean NOT NULL,
    PRIMARY KEY (ck, block)
);
CREATE TABLE contract_code (                                     -- who uploaded the code of an owner side's contract: shown, decides nothing
    ck       integer PRIMARY KEY REFERENCES account,
    uploader integer REFERENCES account                          -- NULL = the chain does not say
);
GRANT SELECT, INSERT ON contract, contract_read, contract_code TO dtao_writer;
GRANT SELECT ON contract, contract_read, contract_code TO dtao_read;
