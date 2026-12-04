-- Bad data found in other apps' messages (bad_data.py): every message is checked, not a sample,
-- and the findings kept as daily counts with one example, so a rare fault still shows on the card.
SET LOCAL lock_timeout = '10s';
CREATE TABLE IF NOT EXISTS bad_data (
    app_id           integer     NOT NULL,
    software_version text        NOT NULL,
    rule             text        NOT NULL,
    event_type       text        NOT NULL,
    day              date        NOT NULL,      -- gateway date, UTC
    messages         integer     NOT NULL,
    first_seen       timestamptz NOT NULL,
    last_seen        timestamptz NOT NULL,
    detail           text        NOT NULL,      -- what was wrong, first case that day
    example          text        NOT NULL,      -- that message
    PRIMARY KEY (app_id, software_version, rule, event_type, day)
);
