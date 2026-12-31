"""One device per category: it holds the entities of every schedule in that category."""

from __future__ import annotations

from typing import Any

from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo

from .const import DOMAIN, VERSION


def category_identifier(category: str) -> tuple[str, str]:
    return (DOMAIN, f"category-{category}")


def category_title(category: str) -> str:
    return category.replace("_", " ").title()


def category_device_fields(category: str) -> dict[str, Any]:
    """Fields for DeviceInfo and for device_registry.async_get_or_create."""
    return {
        "identifiers": {category_identifier(category)},
        "name": category_title(category),
        "manufacturer": "Trizompa",
        "model": "SkedHA",
        "sw_version": VERSION,
        "entry_type": DeviceEntryType.SERVICE,
    }


def category_device_info(category: str) -> DeviceInfo:
    return DeviceInfo(**category_device_fields(category))
