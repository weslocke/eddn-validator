-- Game releases and betas found in the reference apps' own traffic (releases.py, DESIGN §40), so
-- GEN-014B, GEN-029 and GEN-029B no longer wait for a hand-added line after each game update.
SET LOCAL lock_timeout = '10s';

-- Per complete hour: live-schema messages each reference app group sent per game version and
-- build, counting only events sent within the hour they happened. Small (a few rows an hour) and
-- kept for good: it is the record the releases are worked out from.
CREATE TABLE IF NOT EXISTS game_version_hours (
    hour       timestamptz NOT NULL,
    version    text        NOT NULL,
    build      text        NOT NULL,      -- gamebuild without the trailing space
    ref_group  text        NOT NULL,
    messages   integer     NOT NULL,
    PRIMARY KEY (hour, version, build, ref_group)
);

-- What releases.decide() found. kind 'live': the version went out at `since` with this build.
-- kind 'beta': a beta client build (since is NULL).
CREATE TABLE IF NOT EXISTS game_releases (
    kind        text        NOT NULL CHECK (kind IN ('live', 'beta')),
    version     text        NOT NULL,
    build       text        NOT NULL,
    since       timestamptz,
    detected_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (kind, version, build)
);

