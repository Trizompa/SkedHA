"""Import and export helpers: YAML-shaped data, CSV, merge, keeping slot ids.

Pure Python: no Home Assistant imports.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Mapping
from typing import Any

from .model import Schedule, ValidationError, schedule_from_dict, schedule_to_dict, slugify

CSV_COLUMNS = ("category", "schedule", "group", "days", "start", "end", "flags")
CSV_OPTIONAL = ("category", "flags")
MODE_REPLACE = "replace"
MODE_MERGE = "merge"


def schedules_from_data(data: Any) -> list[dict[str, Any]]:
    """Accept {"schedules": [...]}, a list of schedules or a single schedule."""
    if isinstance(data, Mapping) and "schedules" in data:
        data = data["schedules"]
    if isinstance(data, Mapping):
        data = [data]
    if not isinstance(data, list) or not all(isinstance(item, Mapping) for item in data):
        raise ValidationError(
            "invalid_structure",
            "Import data must be a schedule, a list of them or {schedules: [...]}",
        )
    items = [dict(item) for item in data]
    seen: set[tuple[Any, str]] = set()
    for item in items:
        item.setdefault("id", slugify(str(item.get("name") or "")))
        key = (item.get("category"), item["id"])
        if key in seen:
            raise ValidationError(
                "invalid_structure", f"Schedule {item['id']!r} appears twice in the import"
            )
        seen.add(key)
    return items


def schedules_from_csv(text: str) -> list[dict[str, Any]]:
    """One row per slot: category,schedule,group,days,start,end,flags (header required).

    category and flags are optional columns. A row with empty start and end defines a
    group without slots. Flags are separated by spaces; flags used here and not declared
    are declared automatically.
    """
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    header = [h.strip().lower() for h in (reader.fieldnames or [])]
    missing = [c for c in CSV_COLUMNS if c not in CSV_OPTIONAL and c not in header]
    if missing:
        raise ValidationError(
            "invalid_csv", f"CSV header is missing column(s): {', '.join(missing)}"
        )
    schedules: dict[tuple[str, str], dict[str, Any]] = {}
    for line_no, raw in enumerate(reader, start=2):
        row = {(k or "").strip().lower(): (v or "").strip() for k, v in raw.items()}
        sid, gid = row.get("schedule", ""), row.get("group", "")
        if not sid and not gid:
            continue  # blank line
        if not sid or not gid:
            raise ValidationError(
                "invalid_csv", f"CSV line {line_no}: schedule and group are required"
            )
        category = row.get("category", "")
        schedule = schedules.setdefault((category, sid), {"id": sid, "flags": [], "groups": []})
        if category:
            schedule["category"] = category
        group = next((g for g in schedule["groups"] if g["id"] == gid), None)
        days = row.get("days", "").replace(",", " ").split()
        if group is None:
            group = {"id": gid, "name": gid.replace("_", " ").title(), "days": days, "slots": []}
            schedule["groups"].append(group)
        elif days and days != group["days"]:
            raise ValidationError(
                "invalid_csv",
                f"CSV line {line_no}: group {gid!r} has different days on another line",
            )
        start, end = row.get("start", ""), row.get("end", "")
        if not start and not end:
            continue
        if not start or not end:
            raise ValidationError("invalid_csv", f"CSV line {line_no}: start and end go together")
        flags = row.get("flags", "").split()
        for flag in flags:
            if flag not in schedule["flags"]:
                schedule["flags"].append(flag)
        group["slots"].append({"start": start, "end": end, "flags": flags})
    return list(schedules.values())


def schedules_to_csv(schedules: list[Schedule]) -> str:
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(CSV_COLUMNS)
    for schedule in schedules:
        for group in schedule.groups:
            days = " ".join(group.days)
            if not group.slots:
                writer.writerow([schedule.category, schedule.id, group.id, days, "", "", ""])
            for slot in group.slots:
                writer.writerow(
                    [
                        schedule.category,
                        schedule.id,
                        group.id,
                        days,
                        slot.start,
                        slot.end,
                        " ".join(slot.flags),
                    ]
                )
    return out.getvalue()


def carry_slot_ids(old: Schedule | None, new: dict[str, Any]) -> dict[str, Any]:
    """Give slots without an id the id of the old slot with the same group and start.

    Re-sending a group (card, import) then keeps a running slot "the same slot", so
    changing its end does not end it (spec §4.4); only slots that really disappear do.
    """
    if old is None:
        return new
    known = {(g.id, str(s.start)): s.id for g, s in old.iter_slots()}
    used = {s.get("id") for g in new.get("groups", []) for s in g.get("slots", []) if s.get("id")}
    for group in new.get("groups", []):
        gid = group.get("id") or slugify(str(group.get("name") or ""))
        slots = []
        for slot in group.get("slots", []):
            slot = dict(slot)
            if not slot.get("id"):
                key = (gid, _canonical_start(slot.get("start")))
                if key in known and known[key] not in used:
                    slot["id"] = known[key]
                    used.add(slot["id"])
            slots.append(slot)
        group["slots"] = slots
    return new


def _canonical_start(value: Any) -> str | None:
    from .model import parse_time  # local import keeps the public surface small

    try:
        return str(parse_time(value, is_end=False))
    except ValidationError:
        return None


def merge_schedule(old: Schedule | None, incoming: dict[str, Any], mode: str) -> Schedule:
    """Build the schedule an import produces. Raises ValidationError on bad data."""
    if old is None or mode == MODE_REPLACE:
        data = dict(incoming)
        if old is not None:
            kept = schedule_to_dict(old)
            for key in ("name", "enabled", "category", "priority"):
                if key in kept:
                    data.setdefault(key, kept[key])
            # Flags given as bare ids keep the labels they already had; no flags: keep them.
            known = {f["id"]: f for f in kept["flags"]}
            data["flags"] = [
                known.get(f, {"id": f, "name": f}) if isinstance(f, str) else f
                for f in data.get("flags", kept["flags"]) or []
            ]
        return schedule_from_dict(carry_slot_ids(old, data))

    merged = schedule_to_dict(old)
    for key in ("name", "category", "priority", "enabled"):
        if key in incoming:
            merged[key] = incoming[key]
    known_flags = {f["id"] for f in merged["flags"]}
    for flag in incoming.get("flags") or []:
        flag = {"id": flag} if isinstance(flag, str) else dict(flag)
        if flag.get("id") not in known_flags:
            merged["flags"].append(flag)
            known_flags.add(flag.get("id"))
    groups = {g["id"]: g for g in merged["groups"]}
    for group in incoming.get("groups") or []:
        gid = group.get("id") or slugify(str(group.get("name") or ""))
        if gid in groups:
            target = groups[gid]
            for day in group.get("days") or []:
                if day not in target["days"]:
                    target["days"].append(day)
            target["slots"].extend(dict(s) for s in group.get("slots") or [])
        else:
            new_group = {**group, "id": gid, "slots": [dict(s) for s in group.get("slots") or []]}
            merged["groups"].append(new_group)
            groups[gid] = new_group
    return schedule_from_dict(merged)
