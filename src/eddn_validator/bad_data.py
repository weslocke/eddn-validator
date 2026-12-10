"""Bad data found: every message from the other apps, checked against the rules whose failures
put wrong data into a listener's database (docs/DESIGN.md §39).

The scorecard's rules layer reads the newest few thousand messages per event type and weighs
failures by how common they are, so 169 bad messages among 109,000 neither showed nor moved the
grade, while a listener still had to undo every one of them. This job reads each message once, in
id order, and keeps daily counts per app version, rule and event type in bad_data. The scorer
lists them on the card beside the grade; they are not scored a second time.

The rules are those with a `bad_data` label in config/rules.yaml. After changing them, or a check
behind them, run `scan-bad-data --restart` to count all history again.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Iterable
from datetime import date, datetime, timezone

import psycopg

from .config import Settings
from .pairing import CHUNK, PAIR_DELAY, _get_state, _set_state
from .retention import import_running
from .rules import Rule, evaluate, load_rules

log = logging.getLogger(__name__)

STATE = "bad_data_last_id"
LOCK = 0x45444244   # advisory lock id: one scan at a time (worker or scan-bad-data)
MAX_SECONDS = 120
EXAMPLE_CHARS = 2500


def rules_for(settings: Settings) -> list[Rule]:
    return [r for r in load_rules(settings.load_yaml("rules.yaml")) if r.bad_data]


def tally(rules: list[Rule], rows: Iterable[tuple]) -> dict[tuple, list]:
    """(app_id, version, rule, event_type, day) -> [messages, first, last, detail, example] over
    rows of (id, gw_ts, app_id, software_version, event_type, payload)."""
    out: dict[tuple, list] = {}
    for _, gw_ts, app_id, version, event_type, envelope in rows:
        if not isinstance(envelope, dict):
            continue
        for rule_id, finding in {f.rule: f for f in evaluate(rules, envelope)}.items():
            key = (app_id, version, rule_id, event_type, gw_ts.date())
            entry = out.get(key)
            if entry is None:
                text = json.dumps(envelope, sort_keys=True)
                if len(text) > EXAMPLE_CHARS:
                    text = text[:EXAMPLE_CHARS] + " …"
                out[key] = [1, gw_ts, gw_ts, finding.detail, text]
            else:
                entry[0] += 1
                entry[1], entry[2] = min(entry[1], gw_ts), max(entry[2], gw_ts)
    return out


def _store(conn: psycopg.Connection, found: dict[tuple, list]) -> None:
    if not found:
        return
    with conn.cursor() as cur:
        cur.executemany(
            """
            INSERT INTO bad_data (app_id, software_version, rule, event_type, day,
                                  messages, first_seen, last_seen, detail, example)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (app_id, software_version, rule, event_type, day) DO UPDATE SET
                messages = bad_data.messages + EXCLUDED.messages,
                first_seen = LEAST(bad_data.first_seen, EXCLUDED.first_seen),
                last_seen = GREATEST(bad_data.last_seen, EXCLUDED.last_seen)
            """, [(*key, *entry) for key, entry in found.items()])


def scan(conn: psycopg.Connection, rules: list[Rule], deadline: float) -> int:
    """Check messages after the watermark. Counts and watermark commit together, so a message
    is counted exactly once."""
    done = 0
    while time.monotonic() < deadline:
        last = _get_state(conn, STATE)
        rows = conn.execute(
            """
            SELECT id, gw_ts, app_id, software_version, event_type, payload
              FROM messages
             WHERE id > %s AND NOT is_big3 AND NOT is_test AND received_at < now() - %s
             ORDER BY id LIMIT %s
            """, (last, PAIR_DELAY, CHUNK)).fetchall()
        if not rows:
            break
        found = tally(rules, rows)
        with conn.transaction():
            _store(conn, found)
            _set_state(conn, STATE, rows[-1][0])
        done += len(rows)
        if done % (100 * CHUNK) == 0:
            log.info("bad data: %d messages checked so far", done)
    return done


def run(conn: psycopg.Connection, settings: Settings, max_seconds: float = MAX_SECONDS,
        wait: bool = False, restart: bool = False) -> None:
    """One run. The worker skips if another scan holds the lock; scan-bad-data waits."""
    if wait:
        conn.execute("SELECT pg_advisory_lock(%s)", (LOCK,))
    elif not conn.execute("SELECT pg_try_advisory_lock(%s)", (LOCK,)).fetchone()[0]:
        log.info("bad data: another scan is active; skipped")
        return
    try:
        if import_running(conn):
            # Import transactions stay open for minutes, so their rows can appear behind the watermark.
            log.info("bad data: paused while an archive import runs")
            return
        if restart:
            with conn.transaction():
                conn.execute("DELETE FROM bad_data")
                _set_state(conn, STATE, 0)
        started = time.monotonic()
        n = scan(conn, rules_for(settings), started + max_seconds)
        log.info("bad data: %d messages checked in %.0fs", n, time.monotonic() - started)
    finally:
        conn.execute("SELECT pg_advisory_unlock(%s)", (LOCK,))


def recount(conn: psycopg.Connection, settings: Settings, rule_ids: set[str], since: date) -> int:
    """Count these rules again from the start of `since` up to the scan's watermark, in one
    transaction. releases.py calls it when it finds a game release or a beta: the messages checked
    before it knew were checked against the old lists (DESIGN §40)."""
    rules = [r for r in rules_for(settings) if r.id in rule_ids]
    if not rules:
        return 0
    conn.execute("SELECT pg_advisory_lock(%s)", (LOCK,))
    try:
        last = _get_state(conn, STATE)
        start = datetime(since.year, since.month, since.day, tzinfo=timezone.utc)   # gateway days are UTC
        first = conn.execute("SELECT min(id) FROM messages WHERE gw_ts >= %s", (start,)).fetchone()[0]
        done, pos = 0, (first or last + 1) - 1
        with conn.transaction():
            conn.execute("DELETE FROM bad_data WHERE rule = ANY(%s) AND day >= %s",
                         ([r.id for r in rules], since))
            while True:
                rows = conn.execute(
                    """
                    SELECT id, gw_ts, app_id, software_version, event_type, payload
                      FROM messages
                     WHERE id > %s AND id <= %s AND NOT is_big3 AND NOT is_test
                     ORDER BY id LIMIT %s
                    """, (pos, last, CHUNK)).fetchall()
                if not rows:
                    break
                _store(conn, tally(rules, [r for r in rows if r[1].date() >= since]))
                done += len(rows)
                pos = rows[-1][0]
        log.info("bad data: %s counted again from %s (%d messages)", ", ".join(r.id for r in rules),
                 since, done)
        return done
    finally:
        conn.execute("SELECT pg_advisory_unlock(%s)", (LOCK,))


PAIR_LABELS = {"system": "System name or position disagrees with the reference apps",
               "navroute": "Route systems disagree with the reference apps",
               "body": "Body details disagree with the reference apps",
               "station": "Station details disagree with the reference apps"}


def for_card(conn: psycopg.Connection, app_id: int, versions: list[str], rules_by_id: dict[str, Rule],
             pairs: dict) -> list[dict]:
    """What the card lists: one entry per label, errors first. Pairing already covers every
    message, so its disagreements (pairs: event type -> kinds) are listed with the rules'."""
    out: list[dict] = []
    for rule_id, n, first, last, types, sent_by, detail, example in conn.execute(
            """
            SELECT rule, sum(messages)::int, min(first_seen), max(last_seen),
                   array_agg(DISTINCT event_type), array_agg(DISTINCT software_version),
                   (array_agg(detail ORDER BY last_seen DESC))[1],
                   (array_agg(example ORDER BY last_seen DESC))[1]
              FROM bad_data WHERE app_id = %s AND software_version = ANY(%s) GROUP BY rule
            """, (app_id, versions)):
        rule = rules_by_id.get(rule_id)
        if rule and rule.bad_data:
            out.append({"id": rule_id, "label": rule.bad_data, "severity": rule.severity, "messages": n,
                        "first": first.isoformat(), "last": last.isoformat(), "event_types": types,
                        "versions": len(sent_by), "detail": detail, "example": example})
    for kind, label in PAIR_LABELS.items():
        hits = {et: p["kinds"][kind]["mismatched_messages"] for et, p in pairs.items()
                if p["kinds"].get(kind, {}).get("mismatched_messages")}
        if hits:
            out.append({"id": "pairing", "label": label, "severity": "warning",
                        "messages": sum(hits.values()), "event_types": sorted(hits)})
    return sorted(out, key=lambda b: (("error", "warning", "info").index(b["severity"]), -b["messages"]))
