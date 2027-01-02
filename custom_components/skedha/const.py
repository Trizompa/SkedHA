"""Constants for SkedHA."""

from __future__ import annotations

from typing import Final

DOMAIN: Final = "skedha"
VERSION: Final = "0.0.11"  # keep equal to manifest.json (checked by a test)

WEEKDAYS: Final = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")

DEFAULT_CATEGORY: Final = "generic"
# Priority 1 is the highest; 5 the lowest. A schedule may also have no priority (None):
# it then comes after every schedule that has one.
PRIORITY_HIGHEST: Final = 1
PRIORITY_LOWEST: Final = 5
PRIORITY_NONE: Final = "none"  # how services and the UI say "no priority"

MINUTES_PER_DAY: Final = 1440
MINUTES_PER_WEEK: Final = 7 * MINUTES_PER_DAY

# Sun-based times: "sunrise", "sunset-00:15", "sunrise+01:00".
SUN_EVENTS: Final = ("sunrise", "sunset")
MAX_SUN_OFFSET_MINUTES: Final = 6 * 60
# Nominal sun times (equinox) used only to decide whether a slot crosses midnight.
NOMINAL_SUN_MINUTES: Final = {"sunrise": 6 * 60, "sunset": 18 * 60}

# Sun-based slots are checked for overlaps on every day of this horizon.
VALIDATION_HORIZON_DAYS: Final = 366
# How far ahead to look for the next occurrence (sun-based slots may be absent for months).
SEARCH_HORIZON_DAYS: Final = 370

SLOT_ID_BYTES: Final = 4

STORAGE_KEY: Final = DOMAIN
STORAGE_VERSION: Final = 1

# Bus events.
EVENT_SLOT_START: Final = "skedha_slot_start"
EVENT_SLOT_END: Final = "skedha_slot_end"
EVENT_ACTIVE_CHANGED: Final = "skedha_active_changed"

# Reasons carried by slot events.
REASON_TIME: Final = "time"
REASON_ENABLED: Final = "enabled"
REASON_DISABLED: Final = "disabled"
REASON_REMOVED: Final = "removed"

# Event entity types.
EVENT_TYPE_START: Final = "slot_start"
EVENT_TYPE_END: Final = "slot_end"

# Dispatcher signals.
SIGNAL_UPDATE: Final = f"{DOMAIN}_update"
SIGNAL_SCHEDULE_ADDED: Final = f"{DOMAIN}_schedule_added"
SIGNAL_CATEGORIES_CHANGED: Final = f"{DOMAIN}_categories_changed"
SIGNAL_SLOT_EVENT: Final = f"{DOMAIN}_slot_event_{{}}"  # format with the schedule key

NO_WINNER: Final = "none"

# The Lovelace card, served by the integration.
CARD_FILE: Final = "skedha-card.js"
CARD_URL: Final = f"/{DOMAIN}/{CARD_FILE}"

# unique_id prefixes of the per-category sensors: "<prefix><category>"
CATEGORY_SENSOR_PREFIXES: Final = ("category-", "slot-")


def sensor_category(unique_id: str) -> str | None:
    """Category of a per-category sensor, from its unique_id; None for other sensors."""
    for prefix in CATEGORY_SENSOR_PREFIXES:
        if unique_id.startswith(prefix):
            return unique_id.removeprefix(prefix)
    return None
