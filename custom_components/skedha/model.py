"""Data model and structural validation for SkedHA.

Pure Python: nothing here imports Home Assistant, so it can be tested on its own.
Overlap checks need real dates (sun times, daylight saving) and live in timeline.py.
"""

from __future__ import annotations

import re
import secrets
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

from .const import (
    DEFAULT_CATEGORY,
    MAX_SUN_OFFSET_MINUTES,
    MINUTES_PER_DAY,
    NOMINAL_SUN_MINUTES,
    PRIORITY_HIGHEST,
    PRIORITY_LOWEST,
    SLOT_ID_BYTES,
    WEEKDAYS,
)

SLUG_RE = re.compile(r"^[a-z0-9]+(?:_[a-z0-9]+)*$")
SLOT_ID_RE = re.compile(r"^[a-z0-9]{1,32}$")
FIXED_RE = re.compile(r"^(\d{1,2}):([0-5]\d)(?::(\d{2}))?$")
SUN_RE = re.compile(r"^(sunrise|sunset)(?:([+-])(\d{1,2}):([0-5]\d))?$")
MAX_SLUG_LENGTH = 64
MAX_NAME_LENGTH = 100


class ValidationError(ValueError):
    """A schedule violates a rule. `code` is stable, `message` is for people."""

    def __init__(self, code: str, message: str, **placeholders: Any) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.placeholders = placeholders


# --------------------------------------------------------------------------- times


@dataclass(frozen=True, slots=True)
class TimeSpec:
    """A slot boundary: a fixed wall-clock time or a sun event with an offset.

    Fixed times are stored as minutes from midnight; 1440 means the next midnight
    ("24:00", or "00:00" used as an end).
    """

    kind: Literal["fixed", "sun"]
    minutes: int = 0
    event: str | None = None
    offset: int = 0

    @property
    def is_sun(self) -> bool:
        return self.kind == "sun"

    @property
    def nominal_minutes(self) -> int:
        """Minutes from midnight, with sun events at their equinox times."""
        if self.kind == "fixed":
            return self.minutes
        return NOMINAL_SUN_MINUTES[self.event] + self.offset  # type: ignore[index]

    def __str__(self) -> str:
        if self.kind == "fixed":
            return f"{self.minutes // 60:02d}:{self.minutes % 60:02d}"
        if not self.offset:
            return str(self.event)
        sign = "+" if self.offset > 0 else "-"
        off = abs(self.offset)
        return f"{self.event}{sign}{off // 60:02d}:{off % 60:02d}"


def parse_time(value: Any, *, is_end: bool) -> TimeSpec:
    """Parse "HH:MM", "HH:MM:00", "24:00" (end only) or a sun time."""
    if not isinstance(value, str):
        raise ValidationError("invalid_time", f"Time must be text, got {value!r}", value=value)
    text = value.strip().lower()

    if match := FIXED_RE.match(text):
        hours, minutes, seconds = int(match[1]), int(match[2]), match[3]
        if seconds is not None and seconds != "00":
            raise ValidationError(
                "invalid_time", f"Seconds are not supported: {value!r}", value=value
            )
        total = hours * 60 + minutes
        if total == MINUTES_PER_DAY:
            if not is_end:
                raise ValidationError(
                    "invalid_time", "24:00 can only be used as an end time", value=value
                )
        elif hours > 23:
            raise ValidationError("invalid_time", f"Invalid time {value!r}", value=value)
        if is_end and total == 0:
            total = MINUTES_PER_DAY  # "00:00" as an end means the next midnight
        return TimeSpec("fixed", minutes=total)

    if match := SUN_RE.match(text):
        offset = 0
        if match[2]:
            offset = int(match[3]) * 60 + int(match[4])
            if offset > MAX_SUN_OFFSET_MINUTES:
                raise ValidationError(
                    "invalid_offset",
                    f"Sun offset is limited to 06:00 hours: {value!r}",
                    value=value,
                )
            if match[2] == "-":
                offset = -offset
        return TimeSpec("sun", event=match[1], offset=offset)

    raise ValidationError(
        "invalid_time",
        f"Invalid time {value!r}: use HH:MM, sunrise or sunset with an optional ±HH:MM offset",
        value=value,
    )


# --------------------------------------------------------------------------- model


@dataclass(frozen=True, slots=True)
class FlagDef:
    """A flag slots can carry. Flags belong to the category: every schedule in it shares them.

    name is the label when a slot has the flag, off_name (optional) when it has not.
    """

    id: str
    name: str
    off_name: str | None = None


@dataclass(frozen=True, slots=True)
class Slot:
    id: str
    start: TimeSpec
    end: TimeSpec
    flags: tuple[str, ...] = ()

    @property
    def uses_sun(self) -> bool:
        return self.start.is_sun or self.end.is_sun

    @property
    def crosses_midnight(self) -> bool:
        """Whether the slot ends on the day after it starts (decided once, on nominal times)."""
        return self.end.nominal_minutes < self.start.nominal_minutes


@dataclass(frozen=True, slots=True)
class Group:
    id: str
    name: str
    days: tuple[str, ...] = ()
    slots: tuple[Slot, ...] = ()


@dataclass(frozen=True, slots=True)
class Schedule:
    id: str
    name: str
    enabled: bool = True
    category: str = DEFAULT_CATEGORY
    priority: int | None = None
    flags: tuple[FlagDef, ...] = ()
    groups: tuple[Group, ...] = field(default_factory=tuple)

    @property
    def key(self) -> str:
        """Unique inside the integration: the id is unique only within its category."""
        return schedule_key(self.category, self.id)

    @property
    def entity_base(self) -> str:
        """The part of the entity ids after the domain: <category>_<id>."""
        return f"{self.category}_{self.id}"

    @property
    def flag_ids(self) -> tuple[str, ...]:
        return tuple(flag.id for flag in self.flags)

    @property
    def uses_sun(self) -> bool:
        return any(slot.uses_sun for group in self.groups for slot in group.slots)

    def iter_slots(self) -> Iterable[tuple[Group, Slot]]:
        for group in self.groups:
            for slot in group.slots:
                yield group, slot

    def find_slot(self, slot_id: str) -> tuple[Group, Slot] | None:
        for group, slot in self.iter_slots():
            if slot.id == slot_id:
                return group, slot
        return None

    def group_for_day(self, day: str) -> Group | None:
        for group in self.groups:
            if day in group.days:
                return group
        return None


def schedule_key(category: str, schedule_id: str) -> str:
    return f"{category}.{schedule_id}"


def new_slot_id(existing: Iterable[str] = ()) -> str:
    taken = set(existing)
    while True:
        candidate = secrets.token_hex(SLOT_ID_BYTES)
        if candidate not in taken:
            return candidate


def slugify(name: str) -> str:
    """Make an id from a display name: "Garden Lights Evening" -> "garden_lights_evening"."""
    slug = re.sub(r"[^a-z0-9]+", "_", name.strip().lower()).strip("_")
    return slug[:MAX_SLUG_LENGTH].rstrip("_")


# --------------------------------------------------------------------------- from / to dict


def _require_mapping(value: Any, what: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ValidationError("invalid_structure", f"{what} must be a mapping", what=what)
    return value


def _require_list(value: Any, what: str) -> list[Any]:
    if value is None:
        return []
    if not isinstance(value, (list, tuple)):
        raise ValidationError("invalid_structure", f"{what} must be a list", what=what)
    return list(value)


def _text(value: Any, what: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValidationError("invalid_name", f"{what} must be non-empty text", what=what)
    text = value.strip()
    if len(text) > MAX_NAME_LENGTH:
        raise ValidationError(
            "invalid_name", f"{what} is longer than {MAX_NAME_LENGTH} characters", what=what
        )
    return text


def slot_from_dict(data: Any, *, taken_ids: set[str] | None = None) -> Slot:
    data = _require_mapping(data, "Slot")
    if "start" not in data or "end" not in data:
        raise ValidationError("invalid_structure", "A slot needs start and end")
    slot_id = data.get("id")
    if slot_id is None:
        slot_id = new_slot_id(taken_ids or ())
    if taken_ids is not None:
        taken_ids.add(slot_id)
    flags = data.get("flags") or ()
    if isinstance(flags, str):
        flags = flags.split()
    return Slot(
        id=slot_id,
        start=parse_time(data["start"], is_end=False),
        end=parse_time(data["end"], is_end=True),
        flags=tuple(_require_list(flags, "Slot flags")),
    )


def flags_from_list(raw_flags: Any) -> tuple[FlagDef, ...]:
    """Flags from plain data: ids, or mappings with id, name and optional off_name."""
    flags = []
    for raw in _require_list(raw_flags, "Flags"):
        if isinstance(raw, str):
            raw = {"id": raw}
        raw = _require_mapping(raw, "Flag")
        flag_id = raw.get("id")
        off_name = raw.get("off_name")
        flags.append(
            FlagDef(
                id=flag_id,
                name=_text(raw.get("name", flag_id), "Flag name"),
                off_name=_text(off_name, "Flag off name") if off_name else None,
            )
        )
    return tuple(flags)


def flags_to_list(flags: Iterable[FlagDef]) -> list[dict[str, str]]:
    out = []
    for flag in flags:
        item = {"id": flag.id, "name": flag.name}
        if flag.off_name:
            item["off_name"] = flag.off_name
        out.append(item)
    return out


def validate_flags(flags: Iterable[FlagDef]) -> None:
    seen: set[str] = set()
    for flag in flags:
        _check_slug(flag.id, "Flag id")
        if flag.id in seen:
            raise ValidationError(
                "duplicate_flag", f"Flag {flag.id!r} is declared twice", flag=flag.id
            )
        seen.add(flag.id)


def schedule_from_dict(data: Any) -> Schedule:
    """Build a schedule from plain data (storage, import, services) and validate its structure."""
    data = _require_mapping(data, "Schedule")
    name = _text(data.get("name", data.get("id")), "Schedule name")
    schedule_id = data.get("id") or slugify(name)

    priority = data.get("priority")
    if priority is not None and (
        isinstance(priority, bool)
        or not isinstance(priority, int)
        or not PRIORITY_HIGHEST <= priority <= PRIORITY_LOWEST
    ):
        raise ValidationError(
            "invalid_priority",
            f"Priority must be a whole number from {PRIORITY_HIGHEST} (highest) "
            f"to {PRIORITY_LOWEST} (lowest), or left out for none, got {priority!r}",
        )
    enabled = data.get("enabled", True)
    if not isinstance(enabled, bool):
        raise ValidationError("invalid_structure", "enabled must be true or false")

    flags = flags_from_list(data.get("flags"))

    taken: set[str] = set()
    groups = []
    for raw in _require_list(data.get("groups"), "Groups"):
        raw = _require_mapping(raw, "Group")
        group_name = _text(raw.get("name", raw.get("id")), "Group name")
        days = raw.get("days") or ()
        if isinstance(days, str):
            days = days.replace(",", " ").split()
        slots = tuple(
            slot_from_dict(s, taken_ids=taken) for s in _require_list(raw.get("slots"), "Slots")
        )
        groups.append(
            Group(
                id=raw.get("id") or slugify(group_name),
                name=group_name,
                days=tuple(str(d).strip().lower() for d in _require_list(days, "Days")),
                slots=slots,
            )
        )

    schedule = Schedule(
        id=schedule_id,
        name=name,
        enabled=enabled,
        category=data.get("category") or DEFAULT_CATEGORY,
        priority=priority,
        flags=tuple(flags),
        groups=tuple(groups),
    )
    validate_structure(schedule)
    return normalize(schedule)


def normalize(schedule: Schedule) -> Schedule:
    """Canonical order: weekdays in calendar order, slots by start, flags in declaration order."""
    order = {flag.id: i for i, flag in enumerate(schedule.flags)}
    groups = []
    for group in schedule.groups:
        slots = tuple(
            Slot(s.id, s.start, s.end, tuple(sorted(set(s.flags), key=order.__getitem__)))
            for s in sorted(group.slots, key=lambda s: (s.start.nominal_minutes, str(s.start)))
        )
        days = tuple(d for d in WEEKDAYS if d in group.days)
        groups.append(Group(group.id, group.name, days, slots))
    return Schedule(
        schedule.id,
        schedule.name,
        schedule.enabled,
        schedule.category,
        schedule.priority,
        schedule.flags,
        tuple(groups),
    )


def schedule_to_dict(schedule: Schedule, *, include_ids: bool = True) -> dict[str, Any]:
    """Plain data. With include_ids=False (export) slot ids are left out."""
    groups = []
    for group in schedule.groups:
        slots = []
        for slot in group.slots:
            item: dict[str, Any] = {}
            if include_ids:
                item["id"] = slot.id
            item["start"] = str(slot.start)
            item["end"] = str(slot.end)
            if slot.flags:
                item["flags"] = list(slot.flags)
            slots.append(item)
        groups.append(
            {"id": group.id, "name": group.name, "days": list(group.days), "slots": slots}
        )
    data: dict[str, Any] = {
        "id": schedule.id,
        "name": schedule.name,
        "enabled": schedule.enabled,
        "category": schedule.category,
    }
    if schedule.priority is not None:  # no priority: the key is simply left out
        data["priority"] = schedule.priority
    data["flags"] = flags_to_list(schedule.flags)
    data["groups"] = groups
    return data


def priority_rank(priority: int | None) -> int:
    """Sort key: 1 first, no priority after 5."""
    return PRIORITY_LOWEST + 1 if priority is None else priority


# --------------------------------------------------------------------------- validation


def _check_slug(value: Any, what: str) -> None:
    if not isinstance(value, str) or len(value) > MAX_SLUG_LENGTH or not SLUG_RE.match(value):
        raise ValidationError(
            "invalid_id",
            f"{what} {value!r} must use lowercase letters, digits and single underscores",
            what=what,
            value=value,
        )


def validate_structure(schedule: Schedule) -> None:
    """Rules that need no calendar: ids, days, flags, slot shapes. Raises ValidationError."""
    _check_slug(schedule.id, "Schedule id")
    _check_slug(schedule.category, "Category")

    validate_flags(schedule.flags)
    flag_ids = set(schedule.flag_ids)

    group_ids: set[str] = set()
    day_owner: dict[str, str] = {}
    slot_ids: set[str] = set()
    for group in schedule.groups:
        _check_slug(group.id, "Group id")
        if group.id in group_ids:
            raise ValidationError(
                "duplicate_group", f"Group {group.id!r} is defined twice", group=group.id
            )
        group_ids.add(group.id)

        for day in group.days:
            if day not in WEEKDAYS:
                raise ValidationError(
                    "invalid_day",
                    f"Unknown day {day!r}: use {', '.join(WEEKDAYS)}",
                    day=day,
                )
            if day in day_owner:
                raise ValidationError(
                    "day_in_two_groups",
                    f"Day {day!r} is in group {day_owner[day]!r} and in group {group.id!r}",
                    day=day,
                )
            day_owner[day] = group.id

        for slot in group.slots:
            if not isinstance(slot.id, str) or not SLOT_ID_RE.match(slot.id):
                raise ValidationError("invalid_id", f"Invalid slot id {slot.id!r}")
            if slot.id in slot_ids:
                raise ValidationError(
                    "duplicate_slot_id", f"Slot id {slot.id!r} is used twice", slot=slot.id
                )
            slot_ids.add(slot.id)
            _validate_slot_shape(group, slot)
            for flag in slot.flags:
                if flag not in flag_ids:
                    raise ValidationError(
                        "unknown_flag",
                        f"Slot {slot.start}-{slot.end} in group {group.id!r} uses flag "
                        f"{flag!r}, which the schedule does not declare",
                        flag=flag,
                    )


def _validate_slot_shape(group: Group, slot: Slot) -> None:
    where = f"Slot {slot.start}-{slot.end} in group {group.id!r}"
    if not slot.uses_sun:
        if slot.start.minutes == slot.end.minutes:
            raise ValidationError(
                "zero_length", f"{where} starts and ends at the same time", group=group.id
            )
        return
    if slot.start == slot.end:
        raise ValidationError(
            "zero_length", f"{where} starts and ends at the same time", group=group.id
        )
