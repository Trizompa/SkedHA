"""The running part of SkedHA: one timer, slot starts and ends, priorities, events.

Every evaluation looks at all schedules at the same instant, so the order of events is
always: every slot_end, then every slot_start, then skedha_active_changed.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from functools import lru_cache
from typing import Any

import homeassistant.util.dt as dt_util
from astral.sun import sunrise, sunset
from homeassistant.const import EVENT_CORE_CONFIG_UPDATE
from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_track_point_in_utc_time
from homeassistant.helpers.sun import get_astral_observer

from .const import (
    DOMAIN,
    EVENT_ACTIVE_CHANGED,
    EVENT_SLOT_END,
    EVENT_SLOT_START,
    EVENT_TYPE_END,
    EVENT_TYPE_START,
    NO_WINNER,
    REASON_DISABLED,
    REASON_ENABLED,
    REASON_REMOVED,
    REASON_TIME,
    SIGNAL_CATEGORIES_CHANGED,
    SIGNAL_SCHEDULE_ADDED,
    SIGNAL_SLOT_EVENT,
    SIGNAL_UPDATE,
)
from .model import (
    FlagDef,
    Schedule,
    ValidationError,
    flags_from_list,
    flags_to_list,
    priority_rank,
    schedule_from_dict,
    schedule_key,
    schedule_to_dict,
)
from .store import SkedHAStore, empty_data
from .timeline import (
    Occurrence,
    TimelineContext,
    current_and_next,
    validate_overlaps,
    validate_priorities,
)

_LOGGER = logging.getLogger(__name__)


@dataclass
class Runtime:
    """What a schedule is doing right now."""

    active: Occurrence | None = None  # the frozen running occurrence (spec §4.4)
    last_start: datetime | None = None
    last_end: datetime | None = None
    overridden: bool = False
    skip: tuple[str, datetime] | None = None  # occurrence that must wait for its next turn
    current: Occurrence | None = None  # what the timeline says is running now
    upcoming: Occurrence | None = None


@dataclass
class Winner:
    schedule_id: str | None = None  # id within the category
    key: str | None = None
    occurrence: Occurrence | None = None
    candidates: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class _SlotEvent:
    kind: str  # EVENT_TYPE_START / EVENT_TYPE_END
    key: str  # schedule key: <category>.<id>
    occurrence: Occurrence
    reason: str
    overridden: bool


def sun_provider(hass: HomeAssistant) -> Callable[[str, Any], datetime | None]:
    observer = get_astral_observer(hass)
    tz = dt_util.get_default_time_zone()
    funcs = {"sunrise": sunrise, "sunset": sunset}

    @lru_cache(maxsize=4096)
    def provider(event: str, day: Any) -> datetime | None:
        try:
            return funcs[event](observer, day, tzinfo=tz)
        except ValueError:  # the sun does not rise or set that day
            return None

    return provider


def _iso(moment: datetime | None) -> str | None:
    return dt_util.as_local(moment).isoformat() if moment else None


class SkedHAEngine:
    """Owns the schedules, their runtime state, the timer and the store."""

    def __init__(self, hass: HomeAssistant, store: SkedHAStore, entry_id: str) -> None:
        self.hass = hass
        self.entry_id = entry_id
        self.store = store
        self.schedules: dict[str, Schedule] = {}
        self.runtime: dict[str, Runtime] = {}
        self.winners: dict[str, Winner] = {}
        # Flags belong to the category; every schedule in it carries a copy of them.
        self.category_flags: dict[str, tuple[FlagDef, ...]] = {}
        # Categories with priority logic disabled: every schedule runs on its own, slots may
        # overlap, no winner.
        self.priority_off: set[str] = set()
        self.lock = asyncio.Lock()
        self._ctx: TimelineContext | None = None
        self._unsub_timer: CALLBACK_TYPE | None = None
        self._unsub_config: CALLBACK_TYPE | None = None

    # ------------------------------------------------------------------ lifecycle

    @property
    def ctx(self) -> TimelineContext:
        if self._ctx is None:
            self._ctx = TimelineContext(dt_util.get_default_time_zone(), sun_provider(self.hass))
        return self._ctx

    async def async_load(self) -> None:
        data = await self.store.async_load() or empty_data()
        for raw in data.get("schedules", []):
            try:
                schedule = schedule_from_dict(raw)
            except ValidationError as err:
                _LOGGER.error("Ignoring stored schedule %s: %s", raw.get("id"), err.message)
                continue
            self.schedules[schedule.key] = schedule
            self.runtime[schedule.key] = self._restore_runtime(
                schedule, data.get("runtime", {}).get(schedule.key, {})
            )
        stored = {}
        for category, raw in (data.get("categories") or {}).items():
            if raw.get("priority_logic") is False:
                self.priority_off.add(category)
            try:
                stored[category] = flags_from_list(raw.get("flags"))
            except ValidationError as err:
                _LOGGER.error("Ignoring stored flags of category %s: %s", category, err.message)
        # Before 0.0.4 flags lived on each schedule: their union becomes the category's.
        self.schedules, self.category_flags = self._share_flags(self.schedules, stored, {})
        self.priority_off &= self.categories

    def _restore_runtime(self, schedule: Schedule, raw: Mapping[str, Any]) -> Runtime:
        runtime = Runtime(
            last_start=dt_util.parse_datetime(raw["last_start"]) if raw.get("last_start") else None,
            last_end=dt_util.parse_datetime(raw["last_end"]) if raw.get("last_end") else None,
        )
        active = raw.get("active")
        if active and schedule.enabled and schedule.find_slot(active["slot_id"]):
            occurrence = Occurrence(
                schedule.id,
                active["group_id"],
                active["slot_id"],
                dt_util.parse_datetime(active["start"]).astimezone(UTC),
                dt_util.parse_datetime(active["end"]).astimezone(UTC),
                tuple(active.get("flags", ())),
            )
            if occurrence.end > dt_util.utcnow():
                runtime.active = occurrence  # still running: keep it frozen, silently
        return runtime

    @callback
    def async_start(self) -> None:
        """Compute the state after a (re)start. No events (spec §4.5)."""
        self._unsub_config = self.hass.bus.async_listen(
            EVENT_CORE_CONFIG_UPDATE, self._async_core_config_updated
        )
        self.sync_devices()
        self._evaluate(startup=True)

    @callback
    def async_stop(self) -> None:
        if self._unsub_timer:
            self._unsub_timer()
            self._unsub_timer = None
        if self._unsub_config:
            self._unsub_config()
            self._unsub_config = None

    @callback
    def _async_core_config_updated(self, _event: Event) -> None:
        self._ctx = None  # time zone or location may have changed
        self._evaluate()

    # ------------------------------------------------------------------ changes

    @property
    def categories(self) -> set[str]:
        return {s.category for s in self.schedules.values()}

    @property
    def priority_categories(self) -> set[str]:
        """Categories where one schedule wins (priority logic enabled)."""
        return self.categories - self.priority_off

    @staticmethod
    def _share_flags(
        schedules: Mapping[str, Schedule],
        current: Mapping[str, tuple[FlagDef, ...]],
        changed: Mapping[str, Schedule | None],
        exact: Mapping[str, tuple[FlagDef, ...]] | None = None,
    ) -> tuple[dict[str, Schedule], dict[str, tuple[FlagDef, ...]]]:
        """Give every schedule the flags of its category.

        A category keeps its flags; flags that a changed schedule brings and the category
        lacks are added to it. `exact` replaces the flags of a category: slots lose the
        flags that are gone. Categories without schedules lose their flags.
        """
        flags = {c: tuple(f) for c, f in current.items()}
        for category, new_flags in (exact or {}).items():
            flags[category] = tuple(new_flags)
        ordered = [s for k, s in schedules.items() if k not in changed] + [
            s for s in changed.values() if s is not None
        ]
        for schedule in ordered:
            base = flags.get(schedule.category)
            if base is None:
                flags[schedule.category] = schedule.flags
                continue
            known = {f.id for f in base}
            extra = tuple(f for f in schedule.flags if f.id not in known)
            if extra and schedule.category not in (exact or {}):
                flags[schedule.category] = base + extra
        result = {}
        for key, schedule in schedules.items():
            cat_flags = flags[schedule.category]
            if schedule.flags != cat_flags:
                keep = {f.id for f in cat_flags}
                schedule = replace(
                    schedule,
                    flags=cat_flags,
                    groups=tuple(
                        replace(
                            g,
                            slots=tuple(
                                replace(sl, flags=tuple(f for f in sl.flags if f in keep))
                                for sl in g.slots
                            ),
                        )
                        for g in schedule.groups
                    ),
                )
            result[key] = schedule
        used = {s.category for s in result.values()}
        return result, {c: f for c, f in flags.items() if c in used}

    def validate(
        self,
        changed: Mapping[str, Schedule | None],
        flags: Mapping[str, tuple[FlagDef, ...]] | None = None,
        priority_off: set[str] | None = None,
    ) -> tuple[dict[str, Schedule], dict[str, tuple[FlagDef, ...]]]:
        """Check a set of changes against everything else.

        Returns the resulting schedules and category flags.
        """
        merged = dict(self.schedules)
        for sid, schedule in changed.items():
            if schedule is None:
                merged.pop(sid, None)
            else:
                merged[sid] = schedule
        result, category_flags = self._share_flags(merged, self.category_flags, changed, flags)
        # Schedules whose flags or slots changed through their category count as changed.
        changed = dict(changed)
        for key, schedule in result.items():
            if key not in changed and schedule != self.schedules.get(key):
                changed[key] = schedule
        bases: dict[str, str] = {}
        for key, schedule in result.items():
            other = bases.setdefault(schedule.entity_base, key)
            if other != key:
                raise ValidationError(
                    "entity_clash",
                    f"Schedules {other!r} and {key!r} would get the same entity ids "
                    f"(*.{DOMAIN}_{schedule.entity_base})",
                )
        today = dt_util.now().date()
        for schedule in changed.values():
            if schedule is not None:
                validate_overlaps(schedule, today, self.ctx)
        off = self.priority_off if priority_off is None else priority_off
        # A category that turns priority logic on: all its schedules must agree.
        turned_on = self.priority_off - off
        involving = [sid for sid, s in changed.items() if s is not None]
        involving += [k for k, s in result.items() if s.category in turned_on]
        validate_priorities(
            [s for s in result.values() if s.category not in off],
            today,
            self.ctx,
            involving=involving,
        )
        return result, category_flags

    async def async_apply(
        self,
        changed: Mapping[str, Schedule | None],
        *,
        renamed: Iterable[str] = (),
        flags: Mapping[str, tuple[FlagDef, ...]] | None = None,
        priority_off: set[str] | None = None,
    ) -> None:
        """Validate, commit, save and re-evaluate. Raises ValidationError, changing nothing.

        `flags` sets the flags of whole categories (see _share_flags); `priority_off` the
        categories with priority logic disabled.
        """
        result, category_flags = self.validate(changed, flags, priority_off)
        changed = {
            **changed,
            **{k: s for k, s in result.items() if k not in changed and s != self.schedules[k]},
        }
        old = self.schedules
        old_categories = self.categories
        added = [sid for sid in result if sid not in old]
        removed = [sid for sid in old if sid not in result]
        enabled_now = {
            sid for sid in result if sid in old and result[sid].enabled and not old[sid].enabled
        }

        old_priority = self.priority_categories
        self.schedules = result
        self.category_flags = category_flags
        self.priority_off = (
            self.priority_off if priority_off is None else set(priority_off)
        ) & self.categories
        for sid in added:
            self.runtime[sid] = Runtime()
        await self._async_save()

        for sid in added:
            async_dispatcher_send(self.hass, SIGNAL_SCHEDULE_ADDED, sid)
        self.sync_devices(removed)
        # "Edited" means the timing changed (groups, slots, flags), not a switch or a rename:
        # a switch turned on mid-slot starts the slot at once (spec §3, B).
        edited = {
            sid
            for sid, s in changed.items()
            if s is not None
            and (sid not in old or s.groups != old[sid].groups or s.flag_ids != old[sid].flag_ids)
        }
        self._evaluate(enabled_now=enabled_now, edited=edited, removed=removed)
        for sid in removed:
            self.runtime.pop(sid, None)
        if self.categories != old_categories or self.priority_categories != old_priority:
            async_dispatcher_send(self.hass, SIGNAL_CATEGORIES_CHANGED)

    @callback
    def sync_devices(self, removed: Iterable[str] = ()) -> None:
        """One device per category: create it, put the entities in it, drop empty ones.

        Also removes the entities of deleted schedules.
        """
        from homeassistant.helpers import device_registry as dr
        from homeassistant.helpers import entity_registry as er

        from .const import sensor_category
        from .device import category_device_fields, category_identifier

        dev_reg = dr.async_get(self.hass)
        ent_reg = er.async_get(self.hass)
        devices: dict[str, str] = {}
        for category in self.categories:
            devices[category] = dev_reg.async_get_or_create(
                config_entry_id=self.entry_id, **category_device_fields(category)
            ).id
        removed = set(removed)
        for entity in er.async_entries_for_config_entry(ent_reg, self.entry_id):
            category = sensor_category(entity.unique_id) if entity.domain == "sensor" else None
            if category is not None:
                target = devices.get(category)
            else:
                sid = entity.unique_id.rsplit("-", 1)[0]
                schedule = self.schedules.get(sid)
                if sid in removed or schedule is None:
                    ent_reg.async_remove(entity.entity_id)
                    continue
                target = devices[schedule.category]
            if target and entity.device_id != target:
                ent_reg.async_update_entity(entity.entity_id, device_id=target)
        keep = {category_identifier(c) for c in self.categories}
        for device in dr.async_entries_for_config_entry(dev_reg, self.entry_id):
            if not device.identifiers & keep:
                dev_reg.async_remove_device(device.id)

    async def async_reorder(self, keys: list[str]) -> None:
        """Set the order schedules are kept and shown in. Only visual: priorities decide.

        Keys left out keep their relative order after the given ones. Categories are shown in
        the order their first schedule appears.
        """
        order = [k for k in dict.fromkeys(keys) if k in self.schedules]
        order += [k for k in self.schedules if k not in order]
        self.schedules = {k: self.schedules[k] for k in order}
        await self._async_save()
        async_dispatcher_send(self.hass, SIGNAL_UPDATE)

    async def _async_save(self) -> None:
        await self.store.async_save(self._data_to_save())

    def _data_to_save(self) -> dict[str, Any]:
        runtime = {}
        for sid, rt in self.runtime.items():
            if sid not in self.schedules:
                continue
            item: dict[str, Any] = {
                "last_start": rt.last_start.isoformat() if rt.last_start else None,
                "last_end": rt.last_end.isoformat() if rt.last_end else None,
                "active": None,
            }
            if rt.active:
                item["active"] = {
                    "group_id": rt.active.group_id,
                    "slot_id": rt.active.slot_id,
                    "start": rt.active.start.isoformat(),
                    "end": rt.active.end.isoformat(),
                    "flags": list(rt.active.flags),
                }
            runtime[sid] = item
        return {
            "schedules": [schedule_to_dict(s) for s in self.schedules.values()],
            "categories": {
                c: {"flags": flags_to_list(f), "priority_logic": c not in self.priority_off}
                for c, f in sorted(self.category_flags.items())
            },
            "runtime": runtime,
        }

    # ------------------------------------------------------------------ evaluation

    @callback
    def _timer_fired(self, _now: datetime) -> None:
        self._unsub_timer = None
        self._evaluate()

    @callback
    def _evaluate(
        self,
        *,
        startup: bool = False,
        enabled_now: Iterable[str] = (),
        edited: Iterable[str] = (),
        removed: Iterable[str] = (),
    ) -> None:
        now = dt_util.utcnow()
        enabled_now, edited = set(enabled_now), set(edited)
        ends: list[_SlotEvent] = []
        starts: list[_SlotEvent] = []
        state_changed = False

        # Schedules being deleted end their running slot.
        for sid in removed:
            rt = self.runtime.get(sid)
            if rt and rt.active:
                ends.append(
                    _SlotEvent(EVENT_TYPE_END, sid, rt.active, REASON_REMOVED, rt.overridden)
                )
                rt.active = None

        for sid, schedule in self.schedules.items():
            rt = self.runtime.setdefault(sid, Runtime())
            rt.current, rt.upcoming = current_and_next(schedule, now, self.ctx)

            # 1. End what has to end.
            if rt.active is not None:
                reason = None
                if not schedule.enabled:
                    reason = REASON_DISABLED
                elif schedule.find_slot(rt.active.slot_id) is None:
                    reason = REASON_REMOVED
                elif rt.active.end <= now:
                    reason = REASON_TIME
                if reason:
                    ends.append(_SlotEvent(EVENT_TYPE_END, sid, rt.active, reason, rt.overridden))
                    rt.last_end = rt.active.end if reason == REASON_TIME else now
                    if reason == REASON_TIME:
                        # An edited slot may still "contain" now (e.g. end moved later):
                        # the occurrence that just ended must not start again.
                        rt.skip = (rt.active.slot_id, rt.active.start)
                    rt.active = None
                    state_changed = True

            cur = rt.current
            key = (cur.slot_id, cur.start) if cur else None
            if rt.skip is not None and rt.skip != key:
                rt.skip = None  # the skipped occurrence is over

            if not schedule.enabled or cur is None:
                continue

            # 2. A slot that already runs when it is created or edited waits (spec §4.4, D).
            if sid in edited and cur.start < now:
                if rt.active is None or (rt.active.slot_id, rt.active.start) != key:
                    rt.skip = key
                continue
            if rt.active is not None or rt.skip == key:
                continue

            # 3. Start it.
            rt.active = cur
            rt.last_start = cur.start
            state_changed = True
            if not startup:
                reason = REASON_ENABLED if sid in enabled_now else REASON_TIME
                starts.append(_SlotEvent(EVENT_TYPE_START, sid, cur, reason, False))

        started_ids = {e.key for e in starts}
        winner_changes = self._resolve_winners(startup=startup, started_ids=started_ids)

        if not startup:
            for item in ends:
                self._fire_slot_event(item, now)
            for item in starts:
                rt = self.runtime[item.key]
                self._fire_slot_event(
                    _SlotEvent(item.kind, item.key, item.occurrence, item.reason, rt.overridden),
                    now,
                )
            for data in winner_changes:
                self.hass.bus.async_fire(EVENT_ACTIVE_CHANGED, data)

        async_dispatcher_send(self.hass, SIGNAL_UPDATE)
        if state_changed or ends:
            self.store.async_delay_save(self._data_to_save, 0)
        self._schedule_timer(now)

    def _resolve_winners(self, *, startup: bool, started_ids: set[str]) -> list[dict[str, Any]]:
        changes = []
        by_category: dict[str, list[Schedule]] = {}
        for schedule in self.schedules.values():
            by_category.setdefault(schedule.category, []).append(schedule)

        for category in set(self.winners) - set(by_category):
            del self.winners[category]

        for category, members in by_category.items():
            if category in self.priority_off:
                # Every schedule runs on its own: nobody wins, nobody is overridden.
                for schedule in members:
                    self.runtime[schedule.key].overridden = False
                self.winners.pop(category, None)
                continue
            running = [s for s in members if s.enabled and self.runtime[s.key].active is not None]
            running.sort(
                key=lambda s: (
                    priority_rank(s.priority),
                    self.runtime[s.key].active.start,  # type: ignore[union-attr]
                    s.id,
                )
            )
            winner = running[0] if running else None
            for schedule in members:
                rt = self.runtime[schedule.key]
                rt.overridden = rt.active is not None and schedule is not winner

            previous = self.winners.get(category, Winner())
            occurrence = self.runtime[winner.key].active if winner else None
            self.winners[category] = Winner(
                winner.id if winner else None,
                winner.key if winner else None,
                occurrence,
                [s.id for s in running],
            )

            if startup:
                continue
            if (previous.key, previous.occurrence) == (winner and winner.key, occurrence):
                continue
            data: dict[str, Any] = {
                "category": category,
                "from": previous.schedule_id or NO_WINNER,
                "to": winner.id if winner else NO_WINNER,
                "resumed": winner is not None and winner.key not in started_ids,
            }
            if winner and occurrence:
                data.update(self._occurrence_data(winner, occurrence))
            changes.append(data)
        return changes

    def _occurrence_data(self, schedule: Schedule, occ: Occurrence) -> dict[str, Any]:
        return {
            "schedule": schedule.id,
            "group": occ.group_id,
            "slot_id": occ.slot_id,
            "start": _iso(occ.start),
            "end": _iso(occ.end),
            "flags": self.flags_dict(schedule, occ),
        }

    @staticmethod
    def flags_dict(schedule: Schedule, occ: Occurrence | None) -> dict[str, bool] | None:
        if occ is None:
            return None
        return {flag: flag in occ.flags for flag in schedule.flag_ids}

    def _fire_slot_event(self, item: _SlotEvent, now: datetime) -> None:
        schedule = self.schedules.get(item.key)
        category, schedule_id = item.key.split(".", 1)
        if schedule is None:  # deleted schedule: describe it from the occurrence
            flags = {flag: True for flag in item.occurrence.flags}
        else:
            flags = self.flags_dict(schedule, item.occurrence)
        data = {
            "category": category,
            "schedule": schedule_id,
            "entity_id": f"binary_sensor.{DOMAIN}_{category}_{schedule_id}_slot",
            "group": item.occurrence.group_id,
            "slot_id": item.occurrence.slot_id,
            "start": _iso(item.occurrence.start),
            "end": _iso(item.occurrence.end),
            "flags": flags,
            "reason": item.reason,
            "overridden": item.overridden,
            "fired_at": dt_util.as_local(now).isoformat(),
        }
        self.hass.bus.async_fire(
            EVENT_SLOT_START if item.kind == EVENT_TYPE_START else EVENT_SLOT_END, data
        )
        async_dispatcher_send(self.hass, SIGNAL_SLOT_EVENT.format(item.key), item.kind, data)

    def _schedule_timer(self, now: datetime) -> None:
        if self._unsub_timer:
            self._unsub_timer()
            self._unsub_timer = None
        moments = []
        for sid in self.schedules:
            rt = self.runtime[sid]
            for moment in (
                rt.active and rt.active.end,
                rt.current and rt.current.end,
                rt.upcoming and rt.upcoming.start,
            ):
                if moment and moment > now:
                    moments.append(moment)
        if moments:
            self._unsub_timer = async_track_point_in_utc_time(
                self.hass, self._timer_fired, min(moments)
            )

    # ------------------------------------------------------------------ read helpers

    def find(self, schedule_id: str, category: str | None = None) -> Schedule | None:
        """The schedule with this id; the category is needed only when the id is ambiguous."""
        if category is not None:
            return self.schedules.get(schedule_key(category, schedule_id))
        found = [s for s in self.schedules.values() if s.id == schedule_id]
        if len(found) > 1:
            cats = ", ".join(sorted(s.category for s in found))
            raise ValidationError(
                "ambiguous_schedule",
                f"Schedule {schedule_id!r} exists in several categories ({cats}): give category",
            )
        return found[0] if found else None

    def schedule(self, schedule_id: str, category: str | None = None) -> Schedule:
        schedule = self.find(schedule_id, category)
        if schedule is None:
            where = f" in category {category!r}" if category else ""
            raise ValidationError(
                "unknown_schedule", f"Schedule {schedule_id!r} does not exist{where}"
            )
        return schedule

    def is_on(self, sid: str) -> bool:
        schedule = self.schedules.get(sid)
        rt = self.runtime.get(sid)
        return bool(schedule and schedule.enabled and rt and rt.active)
