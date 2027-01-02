"""Services: create, edit and remove schedules, groups and slots; import and export."""

from __future__ import annotations

import os
from collections.abc import Awaitable, Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import voluptuous as vol
import yaml
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
    callback,
)
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv

from .const import (
    DEFAULT_CATEGORY,
    DOMAIN,
    PRIORITY_HIGHEST,
    PRIORITY_LOWEST,
    PRIORITY_NONE,
)
from .engine import SkedHAEngine
from .model import (
    FlagDef,
    Group,
    Schedule,
    ValidationError,
    flags_to_list,
    new_slot_id,
    normalize,
    parse_time,
    schedule_from_dict,
    schedule_key,
    schedule_to_dict,
    slugify,
    validate_flags,
    validate_structure,
)
from .transfer import (
    MODE_MERGE,
    MODE_REPLACE,
    carry_slot_ids,
    merge_schedule,
    schedules_from_csv,
    schedules_from_data,
)

ATTR_SCHEDULE = "schedule"
ATTR_CATEGORY = "category"
ATTR_GROUP = "group"
ATTR_SLOT = "slot"
ATTR_SLOT_START = "slot_start"

PRIORITY = vol.Any(
    vol.All(vol.Any(None, "", vol.All(cv.string, vol.Lower, PRIORITY_NONE)), lambda _: None),
    vol.All(vol.Coerce(int), vol.Range(min=PRIORITY_HIGHEST, max=PRIORITY_LOWEST)),
)

SLOT_SCHEMA = vol.Schema(
    {
        vol.Optional("id"): cv.string,
        vol.Required("start"): cv.string,
        vol.Required("end"): cv.string,
        vol.Optional("flags", default=list): vol.All(cv.ensure_list, [cv.string]),
    }
)
DAYS = vol.All(cv.ensure_list, [vol.All(cv.string, vol.Lower)])
SLOT_REF = {
    vol.Optional(ATTR_SLOT): cv.string,
    vol.Optional(ATTR_GROUP): cv.string,
    vol.Optional(ATTR_SLOT_START): cv.string,
}

FLAG_SCHEMA = vol.Any(
    cv.string,
    {
        vol.Required("id"): cv.string,
        vol.Optional("name"): cv.string,
        vol.Optional("off_name"): vol.Any(None, cv.string),
    },
)
GROUP_SCHEMA = vol.Schema(
    {
        vol.Optional("id"): cv.string,
        vol.Required("name"): cv.string,
        vol.Optional("days", default=list): DAYS,
        vol.Optional("slots", default=list): vol.All(cv.ensure_list, [SLOT_SCHEMA]),
    }
)

SCHEMAS: dict[str, vol.Schema] = {
    "create_schedule": vol.Schema(
        {
            vol.Required("name"): cv.string,
            vol.Optional("id"): cv.string,
            vol.Optional("category"): cv.string,
            vol.Optional("priority"): PRIORITY,
            vol.Optional("flags"): vol.All(cv.ensure_list, [FLAG_SCHEMA]),
            vol.Optional("enabled", default=True): cv.boolean,
        }
    ),
    "edit_schedule": vol.Schema(
        {
            vol.Required(ATTR_SCHEDULE): cv.string,
            vol.Optional(ATTR_CATEGORY): cv.string,
            vol.Optional("name"): cv.string,
            vol.Optional("priority"): PRIORITY,
            vol.Optional("flags"): vol.All(cv.ensure_list, [FLAG_SCHEMA]),
        }
    ),
    "set_groups": vol.Schema(
        {
            vol.Required(ATTR_SCHEDULE): cv.string,
            vol.Optional(ATTR_CATEGORY): cv.string,
            vol.Required("groups"): vol.All(cv.ensure_list, [GROUP_SCHEMA]),
        }
    ),
    "edit_category": vol.Schema(
        {
            vol.Required(ATTR_CATEGORY): cv.string,
            vol.Optional("flags"): vol.All(cv.ensure_list, [FLAG_SCHEMA]),
            vol.Optional("priority_logic"): cv.boolean,
        }
    ),
    "reorder": vol.Schema(
        {
            vol.Optional(ATTR_CATEGORY): cv.string,
            vol.Required("order"): vol.All(cv.ensure_list, [cv.string]),
        }
    ),
    "delete_category": vol.Schema({vol.Required(ATTR_CATEGORY): cv.string}),
    "delete_schedule": vol.Schema(
        {vol.Required(ATTR_SCHEDULE): cv.string, vol.Optional(ATTR_CATEGORY): cv.string}
    ),
    "add_group": vol.Schema(
        {
            vol.Required(ATTR_SCHEDULE): cv.string,
            vol.Optional(ATTR_CATEGORY): cv.string,
            vol.Required("name"): cv.string,
            vol.Optional("id"): cv.string,
            vol.Optional("days", default=list): DAYS,
        }
    ),
    "edit_group": vol.Schema(
        {
            vol.Required(ATTR_SCHEDULE): cv.string,
            vol.Optional(ATTR_CATEGORY): cv.string,
            vol.Required(ATTR_GROUP): cv.string,
            vol.Optional("name"): cv.string,
            vol.Optional("days"): DAYS,
        }
    ),
    "remove_group": vol.Schema(
        {
            vol.Required(ATTR_SCHEDULE): cv.string,
            vol.Optional(ATTR_CATEGORY): cv.string,
            vol.Required(ATTR_GROUP): cv.string,
        }
    ),
    "add_slot": vol.Schema(
        {
            vol.Required(ATTR_SCHEDULE): cv.string,
            vol.Optional(ATTR_CATEGORY): cv.string,
            vol.Required(ATTR_GROUP): cv.string,
            vol.Required("start"): cv.string,
            vol.Required("end"): cv.string,
            vol.Optional("flags", default=list): vol.All(cv.ensure_list, [cv.string]),
        }
    ),
    "edit_slot": vol.Schema(
        {
            vol.Required(ATTR_SCHEDULE): cv.string,
            vol.Optional(ATTR_CATEGORY): cv.string,
            **SLOT_REF,
            vol.Optional("start"): cv.string,
            vol.Optional("end"): cv.string,
            vol.Optional("flags"): vol.All(cv.ensure_list, [cv.string]),
        }
    ),
    "remove_slot": vol.Schema(
        {vol.Required(ATTR_SCHEDULE): cv.string, vol.Optional(ATTR_CATEGORY): cv.string, **SLOT_REF}
    ),
    "set_slots": vol.Schema(
        {
            vol.Required(ATTR_SCHEDULE): cv.string,
            vol.Optional(ATTR_CATEGORY): cv.string,
            vol.Required(ATTR_GROUP): cv.string,
            vol.Required("slots"): vol.All(cv.ensure_list, [SLOT_SCHEMA]),
        }
    ),
    "export": vol.Schema(
        {vol.Optional(ATTR_SCHEDULE): cv.string, vol.Optional(ATTR_CATEGORY): cv.string}
    ),
    "import": vol.Schema(
        {
            vol.Exclusive("data", "source"): vol.Any(dict, list),
            vol.Exclusive("path", "source"): cv.string,
            vol.Optional("mode", default=MODE_REPLACE): vol.In([MODE_REPLACE, MODE_MERGE]),
        }
    ),
}


def _engine(hass: HomeAssistant) -> SkedHAEngine:
    entries = hass.config_entries.async_loaded_entries(DOMAIN)
    if not entries:
        raise ServiceValidationError(translation_domain=DOMAIN, translation_key="not_loaded")
    return entries[0].runtime_data


def _error(err: ValidationError) -> ServiceValidationError:
    return ServiceValidationError(
        err.message,
        translation_domain=DOMAIN,
        translation_key="invalid",
        translation_placeholders={"message": err.message},
    )


def _flags(raw: list[Any], old: tuple[FlagDef, ...] = ()) -> tuple[FlagDef, ...]:
    """Flags from a service call. A flag given by id only keeps the labels it had."""
    known = {f.id: f for f in old}
    out = []
    for item in raw:
        if isinstance(item, str):
            out.append(known.get(item, FlagDef(item, item)))
            continue
        prev = known.get(item["id"])
        off_name = item["off_name"] if "off_name" in item else (prev.off_name if prev else None)
        out.append(
            FlagDef(
                item["id"],
                (item.get("name") or (prev.name if prev else item["id"])).strip(),
                off_name.strip() if off_name and off_name.strip() else None,
            )
        )
    flags = tuple(out)
    validate_flags(flags)
    return flags


def _checked(schedule: Schedule) -> Schedule:
    validate_structure(schedule)
    return normalize(schedule)


def _group(schedule: Schedule, group_id: str) -> Group:
    for group in schedule.groups:
        if group.id == group_id:
            return group
    raise ValidationError(
        "unknown_group", f"Schedule {schedule.id!r} has no group {group_id!r}", group=group_id
    )


def _with_group(schedule: Schedule, new_group: Group) -> Schedule:
    return replace(
        schedule, groups=tuple(new_group if g.id == new_group.id else g for g in schedule.groups)
    )


def _find_slot(schedule: Schedule, data: dict[str, Any]) -> tuple[Group, Any]:
    if slot_id := data.get(ATTR_SLOT):
        found = schedule.find_slot(slot_id)
        if found is None:
            raise ValidationError(
                "unknown_slot", f"Schedule {schedule.id!r} has no slot {slot_id!r}"
            )
        return found
    if ATTR_GROUP in data and ATTR_SLOT_START in data:
        group = _group(schedule, data[ATTR_GROUP])
        wanted = str(parse_time(data[ATTR_SLOT_START], is_end=False))
        for slot in group.slots:
            if str(slot.start) == wanted:
                return group, slot
        raise ValidationError(
            "unknown_slot", f"Group {group.id!r} has no slot starting at {wanted}"
        )
    raise ValidationError(
        "invalid_structure", "Give either slot (the slot id) or group and slot_start"
    )


def _target(engine: SkedHAEngine, data: dict[str, Any]) -> Schedule:
    return engine.schedule(data[ATTR_SCHEDULE], data.get(ATTR_CATEGORY))


# --------------------------------------------------------------------------- handlers


async def _create_schedule(engine: SkedHAEngine, data: dict[str, Any]) -> ServiceResponse:
    sid = data.get("id") or slugify(data["name"])
    schedule = schedule_from_dict(
        {
            "id": sid,
            "name": data["name"],
            "category": data.get(ATTR_CATEGORY),
            "priority": data.get("priority"),
            "flags": data.get("flags", []),
            "enabled": data["enabled"],
        }
    )
    if schedule.key in engine.schedules:
        raise ValidationError(
            "schedule_exists",
            f"Schedule {sid!r} already exists in category {schedule.category!r}",
        )
    await engine.async_apply({schedule.key: schedule})
    return {"schedule": sid, "category": schedule.category}


async def _edit_schedule(engine: SkedHAEngine, data: dict[str, Any]) -> ServiceResponse:
    old = _target(engine, data)
    new = old
    if "name" in data:
        new = replace(new, name=data["name"].strip())
    if "priority" in data:
        new = replace(new, priority=data["priority"])
    flags = None
    if "flags" in data:  # flags belong to the category: this changes every schedule in it
        flags = {old.category: _flags(data["flags"], engine.category_flags.get(old.category, ()))}
    if not new.name:
        raise ValidationError("invalid_name", "Schedule name must be non-empty text")
    await engine.async_apply(
        {old.key: _checked(new)}, renamed=[old.key] if new.name != old.name else [], flags=flags
    )
    return None


def _category_members(engine: SkedHAEngine, category: str) -> list[Schedule]:
    members = [s for s in engine.schedules.values() if s.category == category]
    if not members:
        raise ValidationError(
            "unknown_category", f"Category {category!r} does not exist", category=category
        )
    return members


async def _edit_category(engine: SkedHAEngine, data: dict[str, Any]) -> ServiceResponse:
    category = data[ATTR_CATEGORY]
    _category_members(engine, category)
    flags = None
    if "flags" in data:
        flags = {category: _flags(data["flags"], engine.category_flags.get(category, ()))}
    priority_off = None
    if "priority_logic" in data:
        priority_off = set(engine.priority_off)
        if data["priority_logic"]:
            priority_off.discard(category)
        else:
            priority_off.add(category)
    await engine.async_apply({}, flags=flags, priority_off=priority_off)
    return None


async def _reorder(engine: SkedHAEngine, data: dict[str, Any]) -> ServiceResponse:
    """Order shown by the card: schedules of one category, or the categories themselves."""
    keys = list(engine.schedules)
    if ATTR_CATEGORY in data:
        category = data[ATTR_CATEGORY]
        members = {s.id: s.key for s in _category_members(engine, category)}
        unknown = [sid for sid in data["order"] if sid not in members]
        if unknown:
            raise ValidationError(
                "unknown_schedule", f"Schedule {unknown[0]!r} is not in category {category!r}"
            )
        wanted = [members[sid] for sid in dict.fromkeys(data["order"])]
        wanted += [k for k in keys if k in members.values() and k not in wanted]
        slots = iter(wanted)  # the category keeps its places; its members swap among them
        keys = [next(slots) if k in members.values() else k for k in keys]
    else:
        by_cat: dict[str, list[str]] = {}
        for key, schedule in engine.schedules.items():
            by_cat.setdefault(schedule.category, []).append(key)
        unknown = [c for c in data["order"] if c not in by_cat]
        if unknown:
            raise ValidationError(
                "unknown_category", f"Category {unknown[0]!r} does not exist", category=unknown[0]
            )
        cats = list(dict.fromkeys(data["order"])) + [c for c in by_cat if c not in data["order"]]
        keys = [k for c in cats for k in by_cat[c]]
    await engine.async_reorder(keys)
    return None


async def _delete_category(engine: SkedHAEngine, data: dict[str, Any]) -> ServiceResponse:
    members = _category_members(engine, data[ATTR_CATEGORY])
    await engine.async_apply({s.key: None for s in members})
    return None


async def _set_groups(engine: SkedHAEngine, data: dict[str, Any]) -> ServiceResponse:
    """Replace every group of a schedule in one go (the card's Save)."""
    schedule = _target(engine, data)
    groups = []
    taken: set[str] = set()
    for raw in data["groups"]:
        gid = raw.get("id") or slugify(raw["name"]) or "group"
        base, n = gid, 2
        while gid in taken:  # two new groups with the same name
            gid, n = f"{base}_{n}", n + 1
        taken.add(gid)
        groups.append(
            {
                "id": gid,
                "name": raw["name"],
                "days": list(raw["days"]),
                "slots": [dict(sl) for sl in raw["slots"]],
            }
        )
    sent = {"groups": groups}
    # Slots sent again with the same group and start keep their id: a running slot goes on.
    carry_slot_ids(schedule, sent)
    as_dict = schedule_to_dict(schedule)
    as_dict["groups"] = sent["groups"]
    new = schedule_from_dict(as_dict)
    await engine.async_apply({schedule.key: new})
    return {"groups": [{"id": g.id, "slot_ids": [sl.id for sl in g.slots]} for g in new.groups]}


async def _delete_schedule(engine: SkedHAEngine, data: dict[str, Any]) -> ServiceResponse:
    schedule = _target(engine, data)
    await engine.async_apply({schedule.key: None})
    return None


async def _add_group(engine: SkedHAEngine, data: dict[str, Any]) -> ServiceResponse:
    schedule = _target(engine, data)
    gid = data.get("id") or slugify(data["name"])
    new = replace(
        schedule,
        groups=(*schedule.groups, Group(gid, data["name"].strip(), tuple(data["days"]), ())),
    )
    await engine.async_apply({schedule.key: _checked(new)})
    return {"group": gid}


async def _edit_group(engine: SkedHAEngine, data: dict[str, Any]) -> ServiceResponse:
    schedule = _target(engine, data)
    group = _group(schedule, data[ATTR_GROUP])
    if "name" in data:
        group = replace(group, name=data["name"].strip())
    if "days" in data:
        group = replace(group, days=tuple(data["days"]))
    await engine.async_apply({schedule.key: _checked(_with_group(schedule, group))})
    return None


async def _remove_group(engine: SkedHAEngine, data: dict[str, Any]) -> ServiceResponse:
    schedule = _target(engine, data)
    group = _group(schedule, data[ATTR_GROUP])
    new = replace(schedule, groups=tuple(g for g in schedule.groups if g.id != group.id))
    await engine.async_apply({schedule.key: new})
    return None


async def _add_slot(engine: SkedHAEngine, data: dict[str, Any]) -> ServiceResponse:
    from .model import Slot

    schedule = _target(engine, data)
    group = _group(schedule, data[ATTR_GROUP])
    slot = Slot(
        new_slot_id(s.id for _, s in schedule.iter_slots()),
        parse_time(data["start"], is_end=False),
        parse_time(data["end"], is_end=True),
        tuple(data["flags"]),
    )
    new = _with_group(schedule, replace(group, slots=(*group.slots, slot)))
    await engine.async_apply({schedule.key: _checked(new)})
    return {"slot_id": slot.id}


async def _edit_slot(engine: SkedHAEngine, data: dict[str, Any]) -> ServiceResponse:
    schedule = _target(engine, data)
    group, slot = _find_slot(schedule, data)
    if "start" in data:
        slot = replace(slot, start=parse_time(data["start"], is_end=False))
    if "end" in data:
        slot = replace(slot, end=parse_time(data["end"], is_end=True))
    if "flags" in data:
        slot = replace(slot, flags=tuple(data["flags"]))
    group = replace(group, slots=tuple(slot if s.id == slot.id else s for s in group.slots))
    await engine.async_apply({schedule.key: _checked(_with_group(schedule, group))})
    return None


async def _remove_slot(engine: SkedHAEngine, data: dict[str, Any]) -> ServiceResponse:
    schedule = _target(engine, data)
    group, slot = _find_slot(schedule, data)
    group = replace(group, slots=tuple(s for s in group.slots if s.id != slot.id))
    await engine.async_apply({schedule.key: _with_group(schedule, group)})
    return None


async def _set_slots(engine: SkedHAEngine, data: dict[str, Any]) -> ServiceResponse:
    schedule = _target(engine, data)
    group = _group(schedule, data[ATTR_GROUP])
    # A slot sent again with the same start keeps its id, so a running slot is not "removed".
    sent = {"groups": [{"id": group.id, "slots": [dict(s) for s in data["slots"]]}]}
    carry_slot_ids(replace(schedule, groups=(group,)), sent)
    as_dict = schedule_to_dict(schedule)
    for item in as_dict["groups"]:
        if item["id"] == group.id:
            item["slots"] = sent["groups"][0]["slots"]
    new = schedule_from_dict(as_dict)
    await engine.async_apply({schedule.key: new})
    return {"slot_ids": [s.id for s in _group(new, group.id).slots]}


async def _export(engine: SkedHAEngine, data: dict[str, Any]) -> ServiceResponse:
    if ATTR_SCHEDULE in data:
        chosen = [_target(engine, data)]
    else:
        chosen = [
            s
            for s in engine.schedules.values()
            if ATTR_CATEGORY not in data or s.category == data[ATTR_CATEGORY]
        ]
    return {"schedules": [schedule_to_dict(s, include_ids=False) for s in chosen]}


def _read_import_file(config_dir: str, path: str) -> list[dict[str, Any]]:
    base = Path(config_dir).resolve()
    target = (base / path).resolve() if not os.path.isabs(path) else Path(path).resolve()
    if base != target and base not in target.parents:
        raise ValidationError("invalid_path", f"Import files must be inside {base}")
    if not target.is_file():
        raise ValidationError("invalid_path", f"File not found: {target}")
    text = target.read_text(encoding="utf-8")
    if target.suffix.lower() == ".csv":
        return schedules_from_csv(text)
    if target.suffix.lower() in (".yaml", ".yml"):
        try:
            return schedules_from_data(yaml.safe_load(text))
        except yaml.YAMLError as err:
            raise ValidationError("invalid_yaml", f"YAML error in {target.name}: {err}") from err
    raise ValidationError("invalid_path", "Import files must end in .yaml, .yml or .csv")


async def _import(engine: SkedHAEngine, data: dict[str, Any]) -> ServiceResponse:
    if "path" in data:
        items = await engine.hass.async_add_executor_job(
            _read_import_file, engine.hass.config.config_dir, data["path"]
        )
    elif "data" in data:
        items = schedules_from_data(data["data"])
    else:
        raise ValidationError("invalid_structure", "Give data or path")
    changed: dict[str, Schedule | None] = {}
    renamed = []
    for item in items:
        # Without a category, an existing schedule with that id is meant (if there is only one).
        category = item.get(ATTR_CATEGORY)
        if not category:
            existing = engine.find(item["id"])
            category = existing.category if existing else DEFAULT_CATEGORY
            item = {**item, ATTR_CATEGORY: category}
        if "flags" not in item and category in engine.category_flags:
            item = {**item, "flags": flags_to_list(engine.category_flags[category])}
        key = schedule_key(category, item["id"])
        old = engine.schedules.get(key)
        changed[key] = merge_schedule(old, item, data["mode"])
        if old and changed[key].name != old.name:
            renamed.append(key)
    await engine.async_apply(changed, renamed=renamed)
    return {"schedules": [{"category": s.category, "schedule": s.id} for s in changed.values()]}


Handler = Callable[[SkedHAEngine, dict[str, Any]], Awaitable[ServiceResponse]]

HANDLERS: dict[str, tuple[Handler, SupportsResponse]] = {
    "create_schedule": (_create_schedule, SupportsResponse.OPTIONAL),
    "edit_schedule": (_edit_schedule, SupportsResponse.NONE),
    "delete_schedule": (_delete_schedule, SupportsResponse.NONE),
    "set_groups": (_set_groups, SupportsResponse.OPTIONAL),
    "edit_category": (_edit_category, SupportsResponse.NONE),
    "delete_category": (_delete_category, SupportsResponse.NONE),
    "reorder": (_reorder, SupportsResponse.NONE),
    "add_group": (_add_group, SupportsResponse.OPTIONAL),
    "edit_group": (_edit_group, SupportsResponse.NONE),
    "remove_group": (_remove_group, SupportsResponse.NONE),
    "add_slot": (_add_slot, SupportsResponse.OPTIONAL),
    "edit_slot": (_edit_slot, SupportsResponse.NONE),
    "remove_slot": (_remove_slot, SupportsResponse.NONE),
    "set_slots": (_set_slots, SupportsResponse.OPTIONAL),
    "export": (_export, SupportsResponse.ONLY),
    "import": (_import, SupportsResponse.OPTIONAL),
}


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    for name, (handler, supports) in HANDLERS.items():

        async def run(call: ServiceCall, handler: Handler = handler) -> ServiceResponse:
            engine = _engine(hass)
            try:
                if handler is _export:
                    return await handler(engine, dict(call.data))
                async with engine.lock:
                    result = await handler(engine, dict(call.data))
            except ValidationError as err:
                raise _error(err) from err
            return result if call.return_response else None

        hass.services.async_register(
            DOMAIN, name, run, schema=SCHEMAS[name], supports_response=supports
        )
