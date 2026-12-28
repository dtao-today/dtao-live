-- dtao-live, migration 11: alpha that the open buy-longs of a subnet must sell to pay their TAO back: it does not circulate. It only adds.
-- Blocks from before this release have 0, as they were scored then
ALTER TABLE pool_point ADD COLUMN repay_alpha numeric(39,0) DEFAULT 0;                       -- NULL = not known at that block
