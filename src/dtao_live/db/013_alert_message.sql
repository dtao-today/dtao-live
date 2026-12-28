-- dtao-live, migration 13: the messages in the owner's chat, one row per incident, so that a message can be changed to "solved" after a restart. It only adds; 0.2.9 does not look at it
CREATE TABLE alert_message (
    name text PRIMARY KEY,                                       -- incident:GROUP, or summary = the day of the last one
    doc  text NOT NULL                                           -- alert_texts.Incident as JSON
);
GRANT SELECT, INSERT ON alert_message TO dtao_writer;
GRANT UPDATE ON alert_message TO dtao_writer;                    -- the message is changed while it is open
GRANT DELETE ON alert_message TO dtao_writer;                    -- two days after it was solved
GRANT SELECT ON alert_message TO dtao_read;
