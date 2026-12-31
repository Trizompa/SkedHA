"""Test helpers from whichever Home Assistant test package is installed.

- pytest-homeassistant: official, Home Assistant 2026.11 and later.
- pytest-homeassistant-custom-component: community package, up to 2026.10.
"""

try:
    from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
except ImportError:  # Home Assistant 2026.10
    from pytest_homeassistant_custom_component.common import (
        MockConfigEntry,
        async_fire_time_changed,
    )

__all__ = ["MockConfigEntry", "async_fire_time_changed"]
