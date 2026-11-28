"""Switch platform for Eaton AbleEdge breakers."""
from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity, SwitchEntityDescription
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import EatonAbleEdgeConfigEntry
from .api import EatonAbleEdgeApiError
from .entity import EatonAbleEdgeEntity

SWITCH_DESCRIPTION = SwitchEntityDescription(
    key="breaker",
    translation_key="breaker",
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: EatonAbleEdgeConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the breaker switch."""
    async_add_entities([EatonAbleEdgeSwitch(entry.runtime_data, SWITCH_DESCRIPTION)])


class EatonAbleEdgeSwitch(EatonAbleEdgeEntity, SwitchEntity):
    """Control the breaker's remote contacts."""

    @property
    def is_on(self) -> bool | None:
        """Report the remote contact position, or load status if unavailable."""
        position = self._get_value(("status", "remoteContactPosition", "val"))
        if position == "Closed":
            return True
        if position == "Open":
            return False
        if position is not None:
            return None
        load_status = self._get_value(("status", "loadStatus", "val"))
        return load_status if isinstance(load_status, bool) else None

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Close the remote contacts."""
        await self._async_set_power(on=True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Open the remote contacts."""
        await self._async_set_power(on=False)

    async def _async_set_power(self, *, on: bool) -> None:
        """Send a command and refresh the reported state."""
        try:
            await self.coordinator.client.async_set_breaker_power(
                self.coordinator.breaker_id, on=on
            )
        except EatonAbleEdgeApiError as err:
            raise HomeAssistantError(f"Unable to control Eaton breaker: {err}") from err
        await self.coordinator.async_request_refresh()
