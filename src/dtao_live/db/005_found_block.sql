-- dtao-live, migration 5: links count at once, nobody is asked; the row says which search found it.
ALTER TABLE member ADD COLUMN found_block integer;               -- the block of the search that added the row; null: from the bootstrap
