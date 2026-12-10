"""releases.decide(): game releases and betas from the reference apps' hourly traffic."""
from datetime import datetime, timedelta, timezone

import pytest

from eddn_validator import releases, rules

T0 = datetime(2026, 12, 1, tzinfo=timezone.utc)
SEED = (((4, 4, 2, 1), datetime(2026, 10, 23, 13, tzinfo=timezone.utc)),)
OLD = ("4.4.2.1", "r334925/r0")


def hours(start, n, version, build, per_group=1000, groups=("EDMC", "EDDiscovery")):
    return [(T0 + timedelta(hours=h), version, build, g, per_group)
            for h in range(start, start + n) for g in groups]


def test_release_found_with_the_hour_it_went_out():
    rows = (hours(0, 10, *OLD) + hours(10, 1, *OLD, per_group=900)
            + hours(10, 1, "4.5.0.0", "r337337/r0", per_group=200)     # 18%: went out this hour
            + hours(11, 5, "4.5.0.0", "r337337/r0"))
    released, betas = releases.decide(rows, SEED)
    assert released == [((4, 5, 0, 0), "r337337/r0", T0 + timedelta(hours=10))]
    assert betas == set()


def test_beta_then_release_with_another_build():
    rows = (hours(0, 30, *OLD)
            + hours(0, 30, "4.5.0.0", "r337208/r0", per_group=5)       # beta: well under 10%
            + hours(30, 5, "4.5.0.0", "r337337/r0"))
    released, betas = releases.decide(rows, SEED)
    assert [r[:2] for r in released] == [((4, 5, 0, 0), "r337337/r0")]
    assert betas == {("4.5.0.0", "r337208/r0")}


def test_a_running_beta_is_known_before_its_release():
    rows = hours(0, 30, *OLD) + hours(0, 8, "4.5.0.0", "r337208/r0", per_group=5)
    released, betas = releases.decide(rows, SEED)
    assert released == [] and betas == {("4.5.0.0", "r337208/r0")}


def test_beta_build_reused_for_the_release_is_not_a_beta():
    rows = (hours(0, 30, *OLD) + hours(0, 30, "4.4.3.0", "r340000/r0", per_group=5)
            + hours(30, 5, "4.4.3.0", "r340000/r0"))
    released, betas = releases.decide(rows, SEED)
    assert [r[:2] for r in released] == [((4, 4, 3, 0), "r340000/r0")]
    assert betas == set()


def test_a_slow_first_hour_is_not_a_beta():
    rows = (hours(0, 10, *OLD) + hours(10, 1, *OLD)
            + hours(10, 1, "4.5.0.0", "r337337/r0", per_group=50)      # 5%: a slow start
            + hours(11, 5, "4.5.0.0", "r337337/r0"))
    released, betas = releases.decide(rows, SEED)
    assert len(released) == 1 and betas == set()


def test_one_group_or_few_messages_is_not_a_release():
    one_group = hours(0, 5, *OLD, groups=("EDMC",)) + hours(5, 5, "4.5.0.0", "r1/r0", groups=("EDMC",))
    few = hours(0, 5, *OLD, per_group=50) + hours(5, 5, "4.5.0.0", "r1/r0", per_group=50)
    assert releases.decide(one_group, SEED)[0] == []
    assert releases.decide(few, SEED)[0] == []


def test_a_few_stray_messages_are_not_a_beta():
    rows = hours(0, 30, *OLD) + hours(0, 8, "4.5.0.0", "r1/r0", per_group=1)   # 16 messages
    assert releases.decide(rows, SEED) == ([], set())


def test_older_versions_and_legacy_never_count():
    rows = hours(0, 10, "4.4.2.0", "r1/r0") + hours(0, 10, "3.8.0.2100", "r292171/r0", per_group=5)
    assert releases.decide(rows, SEED) == ([], set())


def test_two_releases_in_a_row():
    rows = (hours(0, 5, *OLD) + hours(5, 5, "4.5.0.0", "r1/r0") + hours(10, 5, "4.5.0.1", "r2/r0"))
    released, _ = releases.decide(rows, SEED)
    assert [r[0] for r in released] == [(4, 5, 0, 0), (4, 5, 0, 1)]


@pytest.fixture
def restore_rules():
    live, beta = rules.LIVE_RELEASES, rules.BETA_BUILDS
    yield
    rules.LIVE_RELEASES, rules.BETA_BUILDS = live, beta


def test_found_releases_and_betas_reach_the_rules(restore_rules):
    since = datetime(2027, 3, 1, 14, tzinfo=timezone.utc)
    rules.set_game_releases([((4, 6, 0, 0), since), ((4, 4, 2, 1), T0)], {("4.6.0.0", "r400000/r0")})
    assert rules.LIVE_RELEASES[-1] == ((4, 6, 0, 0), since)
    assert dict(rules.LIVE_RELEASES)[(4, 4, 2, 1)] == dict(rules.SEED_LIVE_RELEASES)[(4, 4, 2, 1)]
    assert ("4.6.0.0", "r400000/r0") in rules.BETA_BUILDS
    assert rules.SEED_BETA_BUILDS <= rules.BETA_BUILDS
    rules.set_game_releases([], set())
    assert rules.LIVE_RELEASES == rules.SEED_LIVE_RELEASES and rules.BETA_BUILDS == rules.SEED_BETA_BUILDS
