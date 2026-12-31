"""Turn schedules into real occurrences: dates, time zone, daylight saving, sun times.

Pure Python: the sun is supplied by the caller (in Home Assistant, a wrapper around
its astral helper), so everything here can be tested without Home Assistant.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta, tzinfo

from .const import (
    MINUTES_PER_DAY,
    MINUTES_PER_WEEK,
    SEARCH_HORIZON_DAYS,
    VALIDATION_HORIZON_DAYS,
    WEEKDAYS,
)
from .model import Group, Schedule, Slot, TimeSpec, ValidationError

# (event, local date) -> aware datetime of that event on that date, or None if it does
# not happen (polar day or night).
SunProvider = Callable[[str, date], datetime | None]


@dataclass(frozen=True, slots=True)
class TimelineContext:
    tz: tzinfo
    sun: SunProvider | None = None


@dataclass(frozen=True, slots=True)
class Occurrence:
    """One real slot instance. start/end are UTC datetimes; end is exclusive.

    UTC on purpose: Python compares and subtracts datetimes that share a tzinfo by wall
    clock, which is wrong across daylight-saving changes.
    """

    schedule_id: str
    group_id: str
    slot_id: str
    start: datetime
    end: datetime
    flags: tuple[str, ...]

    def contains(self, moment: datetime) -> bool:
        return self.start <= moment < self.end


# --------------------------------------------------------------------------- local time


def _exists(naive: datetime, tz: tzinfo) -> bool:
    aware = naive.replace(tzinfo=tz, fold=0)
    return aware.astimezone(UTC).astimezone(tz).replace(tzinfo=None) == naive


def local_instant(day: date, minutes: int, tz: tzinfo) -> datetime:
    """Wall-clock time on a local date as an aware datetime.

    A time skipped by a clock change moves forward to the first valid minute
    (02:30 -> 03:00); a repeated time takes its first occurrence.
    """
    naive = datetime.combine(day, time()) + timedelta(minutes=minutes)
    for _ in range(24 * 60):
        if _exists(naive, tz):
            return naive.replace(tzinfo=tz, fold=0)
        naive += timedelta(minutes=1)
    raise RuntimeError(f"No valid local time near {day} +{minutes} min")  # pragma: no cover


def _resolve(spec: TimeSpec, day: date, ctx: TimelineContext) -> datetime | None:
    """The boundary as a UTC datetime, or None if the sun event does not happen that day."""
    if not spec.is_sun:
        return local_instant(day, spec.minutes, ctx.tz).astimezone(UTC)
    if ctx.sun is None:
        raise ValidationError("no_location", "Sun-based times need the home location")
    moment = ctx.sun(spec.event, day)  # type: ignore[arg-type]
    if moment is None:
        return None
    return moment.astimezone(UTC) + timedelta(minutes=spec.offset)


# --------------------------------------------------------------------------- occurrences


def occurrence_on(
    schedule: Schedule, group: Group, slot: Slot, day: date, ctx: TimelineContext
) -> Occurrence | None:
    """The occurrence of a slot that starts on a local date, or None if it does not exist."""
    start = _resolve(slot.start, day, ctx)
    end_day = day + timedelta(days=1) if slot.crosses_midnight else day
    end = _resolve(slot.end, end_day, ctx)
    if start is None or end is None or end <= start:
        return None
    return Occurrence(schedule.id, group.id, slot.id, start, end, slot.flags)


def occurrences_on(schedule: Schedule, day: date, ctx: TimelineContext) -> list[Occurrence]:
    """All occurrences that start on a local date, sorted by start."""
    group = schedule.group_for_day(WEEKDAYS[day.weekday()])
    if group is None:
        return []
    found = (occurrence_on(schedule, group, slot, day, ctx) for slot in group.slots)
    return sorted((o for o in found if o is not None), key=lambda o: o.start)


def iter_occurrences(
    schedule: Schedule, first_day: date, ctx: TimelineContext, days: int
) -> Iterator[Occurrence]:
    """Occurrences starting on first_day and the following days, in start order."""
    for i in range(days):
        yield from occurrences_on(schedule, first_day + timedelta(days=i), ctx)


def current_and_next(
    schedule: Schedule, now: datetime, ctx: TimelineContext
) -> tuple[Occurrence | None, Occurrence | None]:
    """The occurrence running at `now` (start <= now < end) and the next one to start after now.

    Ignores `enabled`: callers decide what a disabled schedule shows.
    """
    now = now.astimezone(UTC)
    today = now.astimezone(ctx.tz).date()
    current: Occurrence | None = None
    upcoming: Occurrence | None = None
    found_on: int | None = None
    # A slot lasts at most 24 h and a sun offset is at most 6 h, so a running occurrence
    # belongs to yesterday or today, and occurrences of consecutive days can interleave by
    # less than a day: once a candidate is found, one more day is enough to be sure.
    for i in range(-1, SEARCH_HORIZON_DAYS):
        if found_on is not None and i > found_on + 1:
            break
        for occ in occurrences_on(schedule, today + timedelta(days=i), ctx):
            if occ.contains(now):
                current = occ
            elif occ.start > now and (upcoming is None or occ.start < upcoming.start):
                upcoming = occ
                if found_on is None:
                    found_on = i
    return current, upcoming


def next_boundary(schedule: Schedule, now: datetime, ctx: TimelineContext) -> datetime | None:
    """The next instant after `now` at which a slot of this schedule starts or ends."""
    current, upcoming = current_and_next(schedule, now, ctx)
    candidates = [o for o in (current and current.end, upcoming and upcoming.start) if o]
    return min(candidates) if candidates else None


# --------------------------------------------------------------------------- overlaps


@dataclass(frozen=True, slots=True)
class _Interval:
    start: float
    end: float
    label: str
    owner: str = ""


def _weekly_intervals(schedule: Schedule) -> list[_Interval]:
    """Fixed-time slots on a weekly circle, in nominal minutes (no calendar needed)."""
    out: list[_Interval] = []
    for group in schedule.groups:
        for slot in group.slots:
            length = (slot.end.minutes - slot.start.minutes) % MINUTES_PER_DAY or MINUTES_PER_DAY
            for day in group.days:
                start = WEEKDAYS.index(day) * MINUTES_PER_DAY + slot.start.minutes
                end = start + length
                label = f"{group.id} {day} {slot.start}-{slot.end}"
                if end <= MINUTES_PER_WEEK:
                    out.append(_Interval(start, end, label, schedule.id))
                else:  # Sunday into Monday
                    out.append(_Interval(start, MINUTES_PER_WEEK, label, schedule.id))
                    out.append(_Interval(0, end - MINUTES_PER_WEEK, label, schedule.id))
    return out


def _dated_intervals(schedule: Schedule, first_day: date, ctx: TimelineContext) -> list[_Interval]:
    """Real occurrences over the validation horizon, for schedules with sun times."""
    labels = {
        slot.id: f"{group.id} {slot.start}-{slot.end}" for group, slot in schedule.iter_slots()
    }
    return [
        _Interval(
            o.start.timestamp(),
            o.end.timestamp(),
            f"{labels[o.slot_id]} on {o.start.astimezone(ctx.tz):%a %d %b %Y}",
            schedule.id,
        )
        for o in iter_occurrences(
            schedule, first_day - timedelta(days=1), ctx, VALIDATION_HORIZON_DAYS + 1
        )
    ]


def _first_overlap(intervals: Iterable[_Interval]) -> tuple[_Interval, _Interval] | None:
    ordered = sorted(intervals, key=lambda i: (i.start, i.end))
    reach: _Interval | None = None
    for item in ordered:
        if reach is not None and item.start < reach.end:
            return reach, item
        if reach is None or item.end > reach.end:
            reach = item
    return None


def _first_cross_overlap(
    a: Sequence[_Interval], b: Sequence[_Interval]
) -> tuple[_Interval, _Interval] | None:
    """First overlap between an interval of `a` and one of `b` (each list is overlap-free)."""
    ordered = sorted([*a, *b], key=lambda i: (i.start, i.end))
    reach: dict[str, _Interval] = {}
    for item in ordered:
        for owner, other in reach.items():
            if owner != item.owner and item.start < other.end:
                return other, item
        current = reach.get(item.owner)
        if current is None or item.end > current.end:
            reach[item.owner] = item
    return None


def _intervals(schedule: Schedule, today: date, ctx: TimelineContext) -> list[_Interval]:
    if schedule.uses_sun:
        return _dated_intervals(schedule, today, ctx)
    return _weekly_intervals(schedule)


def validate_overlaps(schedule: Schedule, today: date, ctx: TimelineContext) -> None:
    """No two slots of one schedule may overlap; adjacent slots are fine.

    Fixed times are checked on the weekly pattern; schedules with sun times are checked
    on every day of the next year, so no season can produce a clash.
    """
    clash = _first_overlap(_intervals(schedule, today, ctx))
    if clash:
        first, second = clash
        raise ValidationError(
            "overlap",
            f"Schedule {schedule.id!r}: slot {second.label} overlaps slot {first.label}",
            schedule=schedule.id,
        )


def validate_priorities(
    schedules: Sequence[Schedule],
    today: date,
    ctx: TimelineContext,
    involving: Iterable[str] | None = None,
) -> None:
    """Schedules of one category whose slots overlap must have different priorities.

    Enabled or not: switching a schedule on must never create a conflict.
    With `involving`, only pairs that include one of those schedule ids are checked.
    """
    focus = None if involving is None else set(involving)
    cache: dict[str, list[_Interval]] = {}

    def intervals(schedule: Schedule) -> list[_Interval]:
        if schedule.key not in cache:
            cache[schedule.key] = _intervals(schedule, today, ctx)
        return cache[schedule.key]

    for i, a in enumerate(schedules):
        for b in schedules[i + 1 :]:
            if a.category != b.category or a.priority != b.priority:
                continue
            if focus is not None and a.key not in focus and b.key not in focus:
                continue
            ia, ib = intervals(a), intervals(b)
            if a.uses_sun != b.uses_sun:  # compare like with like: real dates for both
                ia = _dated_intervals(a, today, ctx)
                ib = _dated_intervals(b, today, ctx)
            clash = _first_cross_overlap(ia, ib)
            if clash:
                raise ValidationError(
                    "priority_conflict",
                    f"Schedules {a.id!r} and {b.id!r} (category {a.category!r}) have "
                    f"overlapping slots and {_same_priority(a.priority)}: give them "
                    f"different priorities",
                    first=a.id,
                    second=b.id,
                )


def _same_priority(priority: int | None) -> str:
    return "no priority" if priority is None else f"the same priority {priority}"
