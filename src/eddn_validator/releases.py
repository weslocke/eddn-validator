"""Game releases and betas, worked out from the reference apps' own messages (docs/DESIGN.md §40).

GEN-029 and GEN-029B need to know when each live game version went out, and GEN-014B and
GEN-029B which client builds were betas. Both were hand-kept lists in rules.py, a line added
after each update. This job keeps them instead:

- game_version_hours: per complete hour, how many live-schema messages each reference app group
  sent per gameversion and gamebuild. Only events sent within the hour they happened count, so
  a replayed old journal does not look like a running client.
- decide() reads those hours. A version newer than the current live one becomes live in the
  first hour it carries most of the reference traffic (with enough messages from at least two
  groups); it went out in the earliest hour of the day before in which it had a tenth of the
  traffic (and 20 messages). Every update is compulsory, so a release takes over within an hour or two. A beta
  never does: a build of a version newer than the live one, seen in at least BETA_HOURS hours
  while staying a small minority, is a beta, unless it later becomes the live build (Frontier
  reused 4.4.0.0's beta build id for the release).
- game_releases holds the result, and apply() merges it into rules.LIVE_RELEASES and
  rules.BETA_BUILDS (the hand-kept lists stay as the verified history) before rules are
  evaluated: worker jobs, scan-bad-data, rebuild-cards, scorecard, rules-report.
"""

from __future__ import annotations

import logging
import time
from collections import Counter, defaultdict
from collections.abc import Iterable
from datetime import date, datetime, timedelta, timezone

import psycopg

from . import rules
from .pairing import _get_state, _set_state

log = logging.getLogger(__name__)

STATE = "game_version_hours_until"   # job_state: epoch seconds of the first hour not yet counted
LOCK = 0x45444756                     # advisory lock: one aggregation at a time
FIRST_DAYS = 190                      # the first run counts this far back (all messages kept)
MAX_SECONDS = 600

LIVE_SHARE = 0.5        # the hour a version becomes live: at least half the reference traffic...
LIVE_MIN_MSGS = 200     # ...from at least this many messages...
LIVE_MIN_GROUPS = 2     # ...from at least this many reference app groups
SINCE_SHARE = 0.1       # it went out in the first hour of the day before with this share...
SINCE_MIN_MSGS = 20     # ...and this many messages (not one stray message in the downtime)
BETA_SHARE = 0.1        # a beta stays under this share of the reference traffic...
BETA_HOURS = 6          # ...in at least this many hours (a release takes over within one or two)...
BETA_MIN_MSGS = 20      # ...with at least this many messages in all
SETTLE = timedelta(minutes=10)   # an hour is counted this long after it ends

HOURS_SQL = r"""
SELECT date_trunc('hour', m.gw_ts), m.game_version, btrim(coalesce(m.game_build, '')),
       coalesce(a.ref_group, ''), count(*)
  FROM messages m JOIN apps a ON a.id = m.app_id
 WHERE m.gw_ts >= %s AND m.gw_ts < %s AND m.is_big3 AND NOT m.is_test
   AND m.game_version ~ '^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$'
   AND m.msg_ts BETWEEN m.gw_ts - interval '1 hour' AND m.gw_ts + interval '10 minutes'
 GROUP BY 1, 2, 3, 4
"""


def parse(version: str) -> tuple[int, ...] | None:
    m = rules.PLAIN_GV.match(version.strip())
    return tuple(int(x) for x in m.groups()) if m else None


def decide(rows: Iterable[tuple], seed_live: tuple) -> tuple[list[tuple], set[tuple]]:
    """rows: (hour, gameversion, gamebuild, ref_group, messages). seed_live: rules.LIVE_RELEASES as
    hand-kept, ((version tuple, since), ...). Returns the releases newer than the seed's last as
    [(version tuple, build, since)], and the beta builds as {(gameversion, gamebuild)}."""
    by_hour: dict[datetime, Counter] = defaultdict(Counter)
    groups: dict[tuple, set] = defaultdict(set)
    for hour, gv, build, group, n in rows:
        v = parse(gv)
        if v is None or v[0] < 4:          # Legacy (3.x) is another game
            continue
        by_hour[hour][(v, build)] += n
        groups[(hour, v, build)].add(group)
    latest = seed_live[-1][0]
    released: list[tuple] = []
    live_builds: set[tuple] = set()
    minority: Counter = Counter()
    sent: Counter = Counter()
    hours = sorted(by_hour)
    for i, hour in enumerate(hours):
        counts = by_hour[hour]
        total = sum(counts.values())
        for (v, build), n in counts.most_common():
            if (v > latest and n >= LIVE_MIN_MSGS and n >= LIVE_SHARE * total
                    and len(groups[(hour, v, build)]) >= LIVE_MIN_GROUPS):
                since = hour
                for earlier in reversed(hours[:i]):
                    if earlier < hour - timedelta(days=1):
                        break
                    c = by_hour[earlier]
                    if c[(v, build)] >= max(SINCE_SHARE * sum(c.values()), SINCE_MIN_MSGS):
                        since = earlier
                released.append((v, build, since))
                live_builds.add((v, build))
                latest = v
                break
        for (v, build), n in counts.items():
            if v > latest and n < BETA_SHARE * total:
                minority[(v, build)] += 1
                sent[(v, build)] += n
    betas = {(".".join(map(str, v)), build) for (v, build), h in minority.items()
             if h >= BETA_HOURS and sent[(v, build)] >= BETA_MIN_MSGS and (v, build) not in live_builds}
    return released, betas


def aggregate(conn: psycopg.Connection, max_seconds: float = MAX_SECONDS) -> bool:
    """Count the complete hours not yet counted, a day at a time. Returns True when caught up."""
    deadline = time.monotonic() + max_seconds
    now_hour = (datetime.now(timezone.utc) - SETTLE).replace(minute=0, second=0, microsecond=0)
    start = _get_state(conn, STATE)
    start_at = (datetime.fromtimestamp(start, timezone.utc) if start
                else (now_hour - timedelta(days=FIRST_DAYS)).replace(hour=0))
    while start_at < now_hour:
        end_at = min(start_at + timedelta(days=1), now_hour)
        with conn.transaction():
            conn.execute("SET LOCAL max_parallel_workers_per_gather = 0")
            rows = conn.execute(HOURS_SQL, (start_at, end_at)).fetchall()
            with conn.cursor() as cur:
                cur.executemany(
                    "INSERT INTO game_version_hours (hour, version, build, ref_group, messages)"
                    " VALUES (%s, %s, %s, %s, %s) ON CONFLICT (hour, version, build, ref_group)"
                    " DO UPDATE SET messages = EXCLUDED.messages", rows)
            _set_state(conn, STATE, int(end_at.timestamp()))
        start_at = end_at
        if time.monotonic() > deadline:
            break
    return start_at >= now_hour


def run(conn: psycopg.Connection, settings, max_seconds: float = MAX_SECONDS, wait: bool = False) -> None:
    """The worker job: count new hours, decide, store what is new, and count the rules that
    depend on it again from the day it starts (bad_data.recount)."""
    got = conn.execute("SELECT pg_advisory_lock(%s)" if wait else "SELECT pg_try_advisory_lock(%s)",
                       (LOCK,)).fetchone()[0]
    if not wait and not got:
        log.info("game versions: another count is running; skipped")
        return
    try:
        caught_up = aggregate(conn, max_seconds)
    finally:
        conn.execute("SELECT pg_advisory_unlock(%s)", (LOCK,))
    if not caught_up:
        log.info("game versions: still counting past hours; decisions wait until caught up")
        return
    rows = conn.execute("SELECT hour, version, build, ref_group, messages FROM game_version_hours").fetchall()
    released, betas = decide(rows, rules.SEED_LIVE_RELEASES)
    first_seen: dict[tuple, datetime] = {}
    for hour, version, build, _, _ in rows:
        if hour < first_seen.get((version, build), hour + timedelta(1)):
            first_seen[(version, build)] = hour
    again: dict[str, date] = {}           # rule -> the first day to count again

    def from_day(rule_ids, when):
        for rule_id in rule_ids:
            again[rule_id] = min(again.get(rule_id, when.date()), when.date())

    with conn.transaction():
        for v, build, since in released:
            version = ".".join(map(str, v))
            if conn.execute(
                    "INSERT INTO game_releases (kind, version, build, since) VALUES ('live', %s, %s, %s)"
                    " ON CONFLICT (kind, version, build) DO NOTHING RETURNING 1", (version, build, since)).fetchone():
                log.warning("game versions: %s (%s) went live at %s UTC", version, build, f"{since:%Y-%m-%d %H:00}")
                from_day(("GEN-029", "GEN-029B"), since)
        for version, build in sorted(betas - rules.SEED_BETA_BUILDS):
            if conn.execute(
                    "INSERT INTO game_releases (kind, version, build, since) VALUES ('beta', %s, %s, NULL)"
                    " ON CONFLICT (kind, version, build) DO NOTHING RETURNING 1", (version, build)).fetchone():
                log.warning("game versions: beta build %s %s seen on live schemas", version, build)
                from_day(("GEN-014B", "GEN-029B"), first_seen[(version, build)])
        # A build taken for a beta that later became the live build (a reused beta id) is not one.
        for version, build in conn.execute(
                "DELETE FROM game_releases b USING game_releases l WHERE b.kind = 'beta' AND l.kind = 'live'"
                " AND b.version = l.version AND b.build = l.build RETURNING b.version, b.build").fetchall():
            log.warning("game versions: %s %s went live, so it is no beta", version, build)
            from_day(("GEN-014B", "GEN-029B"), first_seen[(version, build)])
    apply(conn)
    if again:
        from . import bad_data
        for day in sorted(set(again.values())):
            bad_data.recount(conn, settings, {r for r, d in again.items() if d == day}, day)


def apply(conn: psycopg.Connection) -> None:
    """Merge the stored releases and betas into the rules' lists. Without the tables (tests, an
    older database) the hand-kept lists stay as they are."""
    try:
        rows = conn.execute("SELECT kind, version, build, since FROM game_releases").fetchall()
    except psycopg.errors.UndefinedTable:
        conn.rollback()
        return
    live = [(parse(version), since) for kind, version, _, since in rows if kind == "live" and parse(version)]
    betas = {(version, build) for kind, version, build, _ in rows if kind == "beta"}
    rules.set_game_releases(live, betas)
