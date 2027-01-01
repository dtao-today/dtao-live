-- dtao-live, migration 21: a score is 0 to 10 since rules 8.0 (0 to 5 before). The rows that are there fit both, so they are not looked at again (NOT VALID): it takes a moment, also beside the running service.
-- An older release goes on with it: it writes 0 to 5.
SET LOCAL lock_timeout = '20s';                                  -- a long reader is in the way: stop, nothing is changed, and the update can be started again
ALTER TABLE score DROP CONSTRAINT score_grade_check, ADD CONSTRAINT score_grade_check CHECK (grade BETWEEN 0 AND 10) NOT VALID;
