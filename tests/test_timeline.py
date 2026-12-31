"""Tests for occurrences: midnight, daylight saving, sun times, overlaps and priorities."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from astral import Observer
from astral.sun import sunrise, sunset

from custom_components.skedha.model import ValidationError, schedule_from_dict
from custom_components.skedha.timeline import (
    TimelineContext,
    current_and_next,
    local_instant,
    next_boundary,
    occurrences_on,
    validate_overlaps,
    validate_priorities,
)

LONDON = ZoneInfo("Europe/London")
ROME = ZoneInfo("Europe/Rome")
ALL_DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
TODAY = date(2027, 1, 4)  # a Monday


def astral_sun(lat: float, lon: float, tz: ZoneInfo):
    observer = Observer(latitude=lat, longitude=lon)
    funcs = {"sunrise": sunrise, "sunset": sunset}

    def provider(event: str, day: date):
        try:
            return funcs[event](observer, day, tzinfo=tz)
        except ValueError:
            return None

    return provider


LONDON_CTX = TimelineContext(LONDON, astral_sun(51.5, -0.12, LONDON))


def at(y, m, d, hh=0, mm=0, tz=LONDON) -> datetime:
    return datetime(y, m, d, hh, mm, tzinfo=tz)


def sched(groups, **extra):
    return schedule_from_dict({"name": "Test", "flags": ["comfort"], "groups": groups, **extra})


def one(days, *slots, name="G"):
    return {"name": name, "days": days, "slots": [{"start": s, "end": e} for s, e in slots]}


# --------------------------------------------------------------------------- basics


def test_simple_occurrence_with_flags():
    s = sched(
        [
            {
                "name": "WD",
                "days": ["mon"],
                "slots": [{"start": "06:30", "end": "07:00", "flags": ["comfort"]}],
            }
        ]
    )
    (occ,) = occurrences_on(s, TODAY, LONDON_CTX)
    assert (occ.start, occ.end) == (at(2027, 1, 4, 6, 30), at(2027, 1, 4, 7))
    assert occ.flags == ("comfort",)
    assert occurrences_on(s, TODAY + timedelta(days=1), LONDON_CTX) == []


def test_current_and_next_and_boundaries():
    s = sched([one(["mon"], ("06:30", "07:00"), ("18:00", "18:30"))])
    cur, nxt = current_and_next(s, at(2027, 1, 4, 6, 45), LONDON_CTX)
    assert cur.start == at(2027, 1, 4, 6, 30)
    assert nxt.start == at(2027, 1, 4, 18)
    assert next_boundary(s, at(2027, 1, 4, 6, 45), LONDON_CTX) == at(2027, 1, 4, 7)

    # Exactly at the end: no longer current.
    cur, nxt = current_and_next(s, at(2027, 1, 4, 7), LONDON_CTX)
    assert cur is None and nxt.start == at(2027, 1, 4, 18)

    # After the last slot of Monday the next one is the following Monday.
    cur, nxt = current_and_next(s, at(2027, 1, 4, 19), LONDON_CTX)
    assert cur is None and nxt.start == at(2027, 1, 11, 6, 30)


def test_empty_schedule_has_nothing():
    s = sched([])
    assert current_and_next(s, at(2027, 1, 4, 12), LONDON_CTX) == (None, None)
    assert next_boundary(s, at(2027, 1, 4, 12), LONDON_CTX) is None


def test_one_minute_slot():
    s = sched([one(["mon"], ("06:00", "06:01"))])
    cur, _ = current_and_next(s, at(2027, 1, 4, 6, 0), LONDON_CTX)
    assert cur is not None
    assert current_and_next(s, at(2027, 1, 4, 6, 1), LONDON_CTX)[0] is None


# --------------------------------------------------------------------------- midnight


def test_slot_crossing_midnight_belongs_to_start_day():
    s = sched([one(["fri"], ("23:00", "01:00"))])
    (occ,) = occurrences_on(s, date(2027, 1, 8), LONDON_CTX)
    assert (occ.start, occ.end) == (at(2027, 1, 8, 23), at(2027, 1, 9, 1))
    cur, _ = current_and_next(s, at(2027, 1, 9, 0, 30), LONDON_CTX)  # Saturday 00:30
    assert cur == occ


def test_sunday_into_monday():
    s = sched([one(["sun"], ("23:00", "01:00"))])
    cur, _ = current_and_next(s, at(2027, 1, 11, 0, 30), LONDON_CTX)  # Monday 00:30
    assert cur.start == at(2027, 1, 10, 23)


def test_adjacent_slots_hand_over_at_the_same_instant():
    s = sched([one(["mon"], ("06:00", "07:00"), ("07:00", "08:00"))])
    validate_overlaps(s, TODAY, LONDON_CTX)
    cur, nxt = current_and_next(s, at(2027, 1, 4, 7), LONDON_CTX)
    assert cur.start == at(2027, 1, 4, 7)
    assert nxt is None or nxt.start > at(2027, 1, 4, 8)


def test_24_hour_slots_every_day_are_not_merged():
    s = sched([one(ALL_DAYS, ("00:00", "24:00"))])
    validate_overlaps(s, TODAY, LONDON_CTX)
    cur, _ = current_and_next(s, at(2027, 1, 4, 0), LONDON_CTX)
    assert (cur.start, cur.end) == (at(2027, 1, 4), at(2027, 1, 5))
    assert next_boundary(s, at(2027, 1, 4, 12), LONDON_CTX) == at(2027, 1, 5)


def test_uncovered_days_are_skipped():
    s = sched([one(["sat", "sun"], ("08:00", "08:30"))])
    _, nxt = current_and_next(s, at(2027, 1, 4, 12), LONDON_CTX)
    assert nxt.start == at(2027, 1, 9, 8)


# --------------------------------------------------------------------------- overlaps


@pytest.mark.parametrize(
    "groups",
    [
        [one(["mon"], ("06:00", "07:00"), ("06:30", "08:00"))],
        [one(["mon"], ("06:00", "07:00"), ("06:00", "06:30"))],
        # Friday 23:00-01:00 against Saturday 00:30 in another group.
        [one(["fri"], ("23:00", "01:00"), name="WD"), one(["sat"], ("00:30", "02:00"), name="WE")],
        # Sunday into Monday against Monday 00:30.
        [one(["sun"], ("23:00", "01:00"), name="A"), one(["mon"], ("00:30", "02:00"), name="B")],
        [one(ALL_DAYS, ("00:00", "24:00"), ("12:00", "12:05"))],
    ],
)
def test_overlaps_rejected(groups):
    with pytest.raises(ValidationError) as err:
        validate_overlaps(sched(groups), TODAY, LONDON_CTX)
    assert err.value.code == "overlap"


# --------------------------------------------------------------------------- daylight saving


def test_local_instant_skips_the_spring_gap_forward():
    # London: 2027-03-28 clocks go 01:00 -> 02:00.
    assert local_instant(date(2027, 3, 28), 90, LONDON) == at(2027, 3, 28, 2, 0)
    # Rome: 02:00 -> 03:00, the example in the spec.
    assert local_instant(date(2027, 3, 28), 150, ROME) == datetime(2027, 3, 28, 3, 0, tzinfo=ROME)


def test_repeated_autumn_hour_uses_first_occurrence():
    # London: 2027-10-31 clocks go 02:00 -> 01:00; 01:30 happens twice.
    first = local_instant(date(2027, 10, 31), 90, LONDON)
    assert first.astimezone(UTC) == datetime(2027, 10, 31, 0, 30, tzinfo=UTC)


def test_dst_slot_inside_the_gap_does_not_exist_that_day():
    s = sched([one(ALL_DAYS, ("01:10", "01:50"))])
    assert occurrences_on(s, date(2027, 3, 28), LONDON_CTX) == []
    assert len(occurrences_on(s, date(2027, 3, 29), LONDON_CTX)) == 1


def test_occurrences_are_utc():
    s = sched([one(["mon"], ("06:30", "07:00"))])
    (occ,) = occurrences_on(s, TODAY, LONDON_CTX)
    assert occ.start.tzinfo is UTC and occ.end.tzinfo is UTC


def test_repeated_autumn_hour_slot_is_ordered_correctly():
    # 01:30-01:45 on the autumn day starts at the first 01:30 (BST) and lasts 15 minutes.
    s = sched([one(ALL_DAYS, ("01:30", "01:45"))])
    (occ,) = occurrences_on(s, date(2027, 10, 31), LONDON_CTX)
    assert occ.start == datetime(2027, 10, 31, 0, 30, tzinfo=UTC)
    assert occ.end - occ.start == timedelta(minutes=15)


def test_dst_days_change_real_duration():
    s = sched([one(ALL_DAYS, ("00:30", "03:00"))])
    (spring,) = occurrences_on(s, date(2027, 3, 28), LONDON_CTX)
    (autumn,) = occurrences_on(s, date(2027, 10, 31), LONDON_CTX)
    assert spring.end - spring.start == timedelta(hours=1, minutes=30)
    assert autumn.end - autumn.start == timedelta(hours=3, minutes=30)


# --------------------------------------------------------------------------- sun


def test_sun_offsets():
    s = sched([one(["mon"], ("sunset-00:15", "23:00"), ("sunrise+00:30", "sunrise+01:00"))])
    morning, evening = occurrences_on(s, TODAY, LONDON_CTX)
    real_sunset = sunset(Observer(51.5, -0.12), TODAY, tzinfo=LONDON)
    real_sunrise = sunrise(Observer(51.5, -0.12), TODAY, tzinfo=LONDON)
    assert evening.start == real_sunset - timedelta(minutes=15)
    assert morning.start == real_sunrise + timedelta(minutes=30)


def test_sunset_to_sunrise_crosses_midnight():
    s = sched([one(["mon"], ("sunset", "sunrise"))])
    (occ,) = occurrences_on(s, TODAY, LONDON_CTX)
    assert occ.start.astimezone(LONDON).date() == TODAY
    assert occ.end.astimezone(LONDON).date() == TODAY + timedelta(days=1)
    assert occ.end.astimezone(LONDON).hour == 8  # winter sunrise in London


def test_fixed_to_sunset_is_absent_in_winter_and_present_in_summer():
    s = sched([one(ALL_DAYS, ("18:00", "sunset"))])
    assert occurrences_on(s, date(2027, 1, 4), LONDON_CTX) == []
    (summer,) = occurrences_on(s, date(2027, 6, 21), LONDON_CTX)
    assert summer.start == at(2027, 6, 21, 18)
    assert summer.end.astimezone(LONDON).hour == 21
    # Searching from winter finds the first day of the season when it exists again.
    _, nxt = current_and_next(s, at(2027, 1, 4, 12), LONDON_CTX)
    assert nxt is not None and date(2027, 3, 1) < nxt.start.date() < date(2027, 4, 15)


def test_seasonal_overlap_with_a_fixed_slot_is_rejected():
    # Sunset at 21:20 in June but 16:00 in winter: 20:00-21:00 clashes only in summer.
    s = sched([one(ALL_DAYS, ("sunset", "22:00"), ("20:00", "21:00"))])
    with pytest.raises(ValidationError) as err:
        validate_overlaps(s, TODAY, LONDON_CTX)
    assert err.value.code == "overlap"
    assert "2027" in err.value.message  # names the first clashing date


def test_sun_slot_that_never_clashes_is_accepted():
    s = sched([one(ALL_DAYS, ("sunset", "23:30"), ("23:30", "23:45"))])
    validate_overlaps(s, TODAY, LONDON_CTX)


def test_polar_night_has_no_sunrise():
    oslo = ZoneInfo("Europe/Oslo")
    ctx = TimelineContext(oslo, astral_sun(69.65, 18.96, oslo))  # Tromsø
    s = sched([one(ALL_DAYS, ("sunrise", "sunrise+01:00"))])
    assert occurrences_on(s, date(2027, 12, 21), ctx) == []
    assert len(occurrences_on(s, date(2027, 3, 21), ctx)) == 1


def test_sun_times_without_location_are_an_error():
    s = sched([one(["mon"], ("sunset", "23:00"))])
    with pytest.raises(ValidationError) as err:
        occurrences_on(s, TODAY, TimelineContext(LONDON))
    assert err.value.code == "no_location"


# --------------------------------------------------------------------------- priorities


def prio(sid, slot, *, category="heating", priority=3, enabled=True, days=ALL_DAYS):
    return schedule_from_dict(
        {
            "id": sid,
            "name": sid,
            "category": category,
            "priority": priority,
            "enabled": enabled,
            "groups": [one(days, slot)],
        }
    )


def test_same_priority_with_overlap_rejected_even_if_disabled():
    a = prio("main", ("06:00", "08:00"))
    b = prio("backup", ("07:00", "07:30"), enabled=False)
    with pytest.raises(ValidationError) as err:
        validate_priorities([a, b], TODAY, LONDON_CTX)
    assert err.value.code == "priority_conflict"


def test_two_without_priority_overlap_rejected():
    a = prio("main", ("06:00", "08:00"), priority=None)
    b = prio("backup", ("07:00", "07:30"), priority=None)
    with pytest.raises(ValidationError, match="no priority") as err:
        validate_priorities([a, b], TODAY, LONDON_CTX)
    assert err.value.code == "priority_conflict"


@pytest.mark.parametrize(
    "b",
    [
        prio("backup", ("07:00", "07:30"), priority=1),  # different priority
        prio("lights", ("07:00", "07:30"), category="lighting"),  # different category
        prio("away", ("08:00", "09:00")),  # same priority, adjacent only
        prio("fallback", ("07:00", "07:30"), priority=None),  # priority vs none
        prio("weekend", ("07:00", "07:30"), days=["sat"]),
    ],
)
def test_priority_cases_accepted(b):
    a = prio("main", ("06:00", "08:00"), days=["mon", "tue", "wed", "thu", "fri"])
    validate_priorities([a, b], TODAY, LONDON_CTX)


def test_same_priority_with_seasonal_sun_overlap_rejected():
    a = prio("evening", ("20:00", "21:00"), category="lighting")
    b = prio("dusk", ("sunset", "22:00"), category="lighting")
    with pytest.raises(ValidationError) as err:
        validate_priorities([a, b], TODAY, LONDON_CTX)
    assert err.value.code == "priority_conflict"
