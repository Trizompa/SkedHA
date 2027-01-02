# SkedHA

Time-slot scheduler for Home Assistant with per-slot flags, day groups and empty schedules.

SkedHA tells you **when** a schedule is inside a slot and **with which flags**. It never
controls devices itself: your automations, scripts or Node-RED flows react to its entities and
events and do the actual work.

> Status: early release (0.0.x). The data format may still change; a migration is provided when it does.

## Features

- **Schedules with day groups**: one schedule (for example "Main" in the heating category) holds groups such as
  "Working Days" (Mon–Fri) and "Weekend" (Sat–Sun), each with its own list of slots.
- **Slots** with a start and an end: fixed times (`06:30`), `24:00`, or sun times with an offset
  (`sunrise`, `sunset-00:15`, `sunrise+01:00`). Slots can cross midnight. 1 minute to 24 hours.
- **Custom flags per slot**: each category declares its own yes/no flags (for example `boost`,
  shown as "Boost" when on and "Normal" when off), shared by all its schedules; every slot says
  which ones are on.
- **Empty schedules** are allowed.
- **Categories and priorities**: overlapping schedules of the same category are resolved by
  priority (1 is the highest, 5 the lowest; a schedule without priority comes last), with one sensor per category saying which schedule wins. Categories are independent.
- **Exact start and end signals**: every slot produces one start and one end, even when slots
  touch each other, cross midnight or are overridden.
- **Safe editing**: changing a running slot does not cut it short; it ends at its original time.
  Removing it ends it at once.
- **Import / export** as YAML-shaped data or CSV (spreadsheet friendly).
- Correct across **midnight** and **daylight saving** changes.
- **Lovelace card** included: categories, schedules and slots on one card, loaded automatically.

## Installation (HACS)

1. In HACS, open the menu (⋮) → **Custom repositories**.
2. Add `https://github.com/Trizompa/SkedHA` with type **Integration**.
3. Install **SkedHA** and restart Home Assistant.
4. Go to **Settings → Devices & services → Add integration → SkedHA**.

Requires Home Assistant 2026.10.0 or newer.

## Concepts

```yaml
id: main                # fixed, unique within the category, used in entity ids
name: Main              # display name, can change
enabled: true
category: heating       # default: generic; fixed, used in entity ids
priority: 2             # 1 (highest) to 5 (lowest); leave out for none (always last)
flags:                  # shared by every schedule of the category
  - {id: boost, name: Boost, off_name: Normal}
groups:
  - id: working_days
    name: Working Days
    days: [mon, tue, wed, thu, fri]
    slots:
      - {start: "06:30", end: "07:00", flags: [boost]}
      - {start: "18:00", end: "19:00"}
  - id: weekend
    name: Weekend
    days: [sat, sun]
    slots:
      - {start: "sunset-00:30", end: "23:00"}
```

Rules:

- A day belongs to at most one group of a schedule; days in no group have no slots.
- A slot belongs to the day it starts on. If the end is before the start it ends the next day.
  `00:00` and `24:00` as an end both mean the next midnight.
- Slots of one schedule never overlap (checked for every day of the coming year when sun times
  are used). Touching slots (end = next start) are fine and stay separate.
- With sun times, whether a slot crosses midnight is decided once using equinox times
  (sunrise 06:00, sunset 18:00): `sunset → sunrise` always crosses midnight, `18:00 → sunset` never.
  On days when the end falls before the start (for example `18:00 → sunset` in winter) the slot
  does not happen.
- A time skipped by a daylight-saving change moves forward to the first valid minute; a repeated
  time uses its first occurrence.

## Entities

Each category is one device (for example **Heating**) that holds the entities of all its
schedules and the category sensor. Entity ids contain the category and the schedule id, so two
categories can each have a schedule called `main`. The category of a schedule cannot change
(export it, delete it and import it with another category to move it).

For each schedule:

| Entity | Example | State |
|---|---|---|
| Switch | `switch.skedha_heating_main` | the schedule is enabled |
| Binary sensor | `binary_sensor.skedha_heating_main_slot` | on while enabled and inside a slot |
| Event (disabled by default) | `event.skedha_heating_main` | last `slot_start` / `slot_end` |

Binary sensor attributes: `flags` (for example `{boost: true}`), `slot_start`, `slot_end`, `group`,
`slot_id`, `next_start`, `next_end`, `next_flags`, `last_start`, `last_end`, `overridden`, `category`.

**When to enable the event entity.** The binary sensor is enough when slots never touch. When
one slot ends exactly where the next one starts (10:00–10:20 and 10:20–10:40), the binary sensor
stays `on` and no state change marks the second start. The bus events (see [Events](#events))
always mark it, and so does the state of `sensor.skedha_<category>_slot` (see below), which is
the safest choice in Node-RED because a state survives restarts. The event entity
gives the same exact start and end, with the flags, as a normal entity: use it when you build
automations in the UI editor (trigger **Entity → Event received** on `event.skedha_<category>_<id>`,
event type `slot_start` or `slot_end`). To enable it, open the category device, select the event
entity and turn on **Enabled** in its settings.

For each category in use: `sensor.skedha_<category>_active`. Its state is the id of the
winning schedule, or `none`. Attributes: `schedule`, `flags`, `slot_start`, `slot_end`, `group`,
`slot_id`, `candidates` (all schedules inside a slot now, highest priority first).

For each category in use: `sensor.skedha_<category>_slot` (timestamp). Its state is the start of
the winning slot, or `unknown` when no slot is running. It changes on every new slot, also when two
slots touch and when a higher priority takes over or ends. Unlike an event, a state is never lost
on a restart or a reconnection: compare `schedule` + state with the last slot you handled to know
whether a slot is new. Attributes: `schedule`, `slot_end`, `flags`, `group`, `slot_id`.

## Behaviour

- **Switch turned off during a slot**: the slot ends at once (`reason: disabled`).
- **Switch turned on during a slot**: the slot starts at once (`reason: enabled`).
- **A new or edited slot that already contains the current time** starts at its next occurrence.
- **Restart of Home Assistant**: the state is restored without events.
- **Nested priorities**: when a higher-priority slot ends inside a lower-priority one, the lower
  one resumes until its own end (`resumed: true` in `skedha_active_changed`).
- Schedules of the same category whose slots overlap must have different priorities (two
  schedules without priority count as the same). To clear a priority, set it to `none`.
- **Priority logic** can be disabled per category (`skedha.edit_category` with
  `priority_logic: false`, or the category settings in the card). Then every schedule runs on
  its own: slots of different schedules may overlap, priorities are ignored, nobody is
  overridden, there is no `skedha_active_changed` event and no `_active` / `_slot` category
  sensors. Useful for lights, where several schedules can be on together. Turning it back on is
  refused while schedules overlap with the same priority.

## Events

`skedha_slot_start` and `skedha_slot_end`:

```yaml
category: heating
schedule: main
entity_id: binary_sensor.skedha_heating_main_slot
group: working_days
slot_id: 3f9a1c2e
start: "2027-01-04T06:30:00+00:00"   # scheduled time
end: "2027-01-04T07:00:00+00:00"
flags: {boost: true}
reason: time                          # time | enabled | disabled | removed
overridden: false
fired_at: "2027-01-04T06:30:00.412+00:00"
```

At the same instant all ends come before all starts. `skedha_active_changed` carries
`category`, `from`, `to`, `resumed` and the winning slot's data.

## Actions

| Action | Purpose |
|---|---|
| `skedha.create_schedule` | create an empty schedule (`name`, `id`, `category`, `priority`, `flags`, `enabled`) |
| `skedha.edit_schedule` | change `name`, `priority` or the flags of its category (the id and the category never change) |
| `skedha.delete_schedule` | delete a schedule and its entities |
| `skedha.set_groups` | replace all groups of a schedule, with days and slots, in one go |
| `skedha.edit_category` | set the flags of a category (`id`, `name`, `off_name`) and its `priority_logic` |
| `skedha.delete_category` | delete every schedule of a category |
| `skedha.reorder` | set the order schedules (of one `category`) or categories are shown in; only visual |
| `skedha.add_group` / `edit_group` / `remove_group` | manage day groups |
| `skedha.add_slot` | add a slot, returns its `slot_id` |
| `skedha.edit_slot` / `remove_slot` | change or remove a slot, by `slot` (id) or `group` + `slot_start` |
| `skedha.set_slots` | replace all slots of a group at once |
| `skedha.export` | return schedules as data (all, one `category`, or one `schedule`) |
| `skedha.import` | import from `data` or a `.yaml` / `.csv` file inside the config folder, `mode: replace` or `merge` |

Actions that work on a schedule take `schedule` (its id) and, only when the same id exists in
more than one category, `category`.

Enable or disable a schedule with `switch.turn_on` / `switch.turn_off`.

Example:

```yaml
action: skedha.add_slot
data:
  schedule: main
  group: working_days
  start: "06:30"
  end: "07:00"
  flags: [boost]
```

## Card

The integration serves a Lovelace card and loads it on every dashboard, so there is no resource
to add. Add it to a dashboard:

```yaml
type: custom:skedha-card
category: heating        # optional: open this category directly
schedule: main           # optional: open only this schedule's slots
back_path: /lovelace/0   # optional: where Back goes from the first screen
default_duration: 15     # optional: minutes of a new slot
```

With `schedule` the card shows only the slots of that schedule, and **Back** goes straight to
`back_path` (after a warning if there are unsaved changes); without `back_path` there is no Back.
`category` can be left out when the schedule id is used in one category only.

Three screens:

1. **Categories**: tap one to open it; long-press (or right-click) for its flag names or to delete it.
2. **Schedules** of a category: priority (hidden when the category has priority logic disabled), on/off switch (long-press), new schedules with their
   groups of days; long-press (or right-click) a name to rename it, change its groups or delete it.
   **Reorder** (here and on the first screen) changes only the order shown; priority decides.
3. **Slots** of a schedule: a 24-hour timeline, start and duration of each slot, the flag of the
   category. **+ Time Slot** adds a slot at a fixed time, **+ Event Slot** one that follows
   sunrise or sunset with an offset (shown on the timeline where it falls today). Changes wait
   in a list until you save them all at once.

### CSV format

One row per slot, header required; the `category` and `flags` columns are optional. A row
without start and end defines a group without slots. Flags are separated by spaces.

```csv
category,schedule,group,days,start,end,flags
heating,main,working_days,mon tue wed thu fri,06:30,07:00,boost
heating,main,weekend,sat sun,,,
lighting,garden,every_day,mon tue wed thu fri sat sun,sunset-00:15,23:00,
```

Without a category, a row belongs to the existing schedule with that id, or to `generic`.

## Development

```bash
uv venv --python 3.14
uv pip install -r requirements_test.txt
uv pip install -r requirements_test.txt \
  -c .venv/lib/python3.14/site-packages/homeassistant/package_constraints.txt
.venv/bin/python -m pytest
```

The second install pins every dependency to the versions Home Assistant itself uses.
`requirements_test.txt` uses the official `pytest-homeassistant` package (current Home Assistant);
`requirements_test_min.txt` tests the oldest supported version. Do not install both in one environment.

## License

MIT, see [LICENSE](LICENSE).
