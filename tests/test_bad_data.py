import copy
from collections import Counter
from datetime import datetime, timedelta, timezone

from test_rules import CLEAN, envelope
from test_web import CARD, client

from eddn_validator import bad_data, web
from eddn_validator.config import Settings
from eddn_validator.rules import load_rules

RULES = bad_data.rules_for(Settings.from_env())
T0 = datetime(2026, 11, 9, 23, 59, tzinfo=timezone.utc)


def row(n, env, at=T0):
    return (n, at, 467, "2.1.3.0", "navroute/1", env)


def bad_flags():
    return envelope("navroute/1", {**CLEAN["navroute/1"], "horizons": False, "odyssey": False})


def test_tally_counts_per_day_and_keeps_the_first_example():
    rows = [row(1, bad_flags()), row(2, envelope("navroute/1")), row(3, bad_flags(), T0 + timedelta(seconds=30)),
            row(4, bad_flags(), T0 + timedelta(minutes=5)), row(5, "not an envelope")]
    out = bad_data.tally(RULES, rows)
    counts = Counter({k[2:]: v[0] for k, v in out.items()})
    assert counts == {("GEN-028", "navroute/1", T0.date()): 2,
                      ("GEN-028", "navroute/1", T0.date() + timedelta(days=1)): 1}
    entry = out[(467, "2.1.3.0", "GEN-028", "navroute/1", T0.date())]
    assert entry[1:3] == [T0, T0 + timedelta(seconds=30)] and '"horizons": false' in entry[4]


def test_only_labelled_rules_are_bad_data():
    ids = {r.id for r in RULES}
    assert {"GEN-024", "GEN-028", "GEN-029", "GEN-030"} <= ids and "GEN-040" not in ids
    assert len(load_rules(Settings.from_env().load_yaml("rules.yaml"))) > len(RULES)


class FakeConn:
    def execute(self, *a):
        return [("GEN-024", 160, T0, T0, ["journal/1:Scan"], ["1"], "old", "{}"),
                ("GEN-028", 5, T0, T0, ["navroute/1"], ["1", "2"], "x", "{}"),
                ("GEN-999", 9, T0, T0, ["navroute/1"], ["1"], "rule since removed", "{}")]


def test_card_list_puts_errors_first_and_adds_pairing():
    pairs = {"journal/1:Scan": {"kinds": {"body": {"mismatched_messages": 3}, "market": {"mismatched_messages": 9}}},
             "journal/1:Docked": {"kinds": {"station": {"mismatched_messages": 0}}}}
    out = bad_data.for_card(FakeConn(), 467, ["1", "2"], {r.id: r for r in RULES}, pairs)
    assert [(b["id"], b["messages"]) for b in out] == [("GEN-028", 5), ("pairing", 3), ("GEN-024", 160)]


def page(monkeypatch, found):
    monkeypatch.setattr(web, "load_card", lambda *a: {**copy.deepcopy(CARD), "bad_data": found})
    monkeypatch.setattr(web, "load_versions", lambda *a: [])
    web.cache._data.clear(); web.card_cache._data.clear()
    r = client.get("/card/5?v=1.0")
    assert r.status_code == 200
    return r.text


def test_card_flags_bad_data_beside_the_grade(monkeypatch):
    found = bad_data.for_card(FakeConn(), 467, ["1"], {r.id: r for r in RULES}, {})
    found[0]["detail"] = "<b>sender text</b>"
    text = page(monkeypatch, found)
    assert "Bad data found: 1 kind<" in text and 'id="bad-data"' in text      # the note isn't counted
    assert "<b>sender text</b>" not in text
    notes = page(monkeypatch, [b for b in found if b["severity"] == "info"])
    assert "Bad data found" not in notes and "Worth knowing" in notes
    assert 'id="bad-data"' not in page(monkeypatch, [])


def test_technical_page_marks_the_bad_data_rules():
    from eddn_validator.about import technical_context
    rows = {r["id"]: r for _, rules in technical_context(Settings.from_env())["groups"] for r in rules}
    assert {i for i, r in rows.items() if r["bad_data"]} == {r.id for r in RULES}
