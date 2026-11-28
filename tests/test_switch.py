"""Breaker switch tests runnable without a Home Assistant installation."""
from __future__ import annotations

import importlib
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch


PACKAGE_NAME = "_eaton_ableedge_switch_tests"
package = ModuleType(PACKAGE_NAME)
package.__path__ = [
    str(Path(__file__).resolve().parents[1] / "custom_components/eaton_ableedge")
]
package.EatonAbleEdgeConfigEntry = object
sys.modules[PACKAGE_NAME] = package


class CoordinatorEntity:
    def __class_getitem__(cls, item):
        return cls

    def __init__(self, coordinator):
        self.coordinator = coordinator


class SwitchEntityDescription:
    def __init__(self, *, key, translation_key):
        self.key = key
        self.translation_key = translation_key


class HomeAssistantError(Exception):
    pass


modules = {
    name: ModuleType(name)
    for name in (
        "homeassistant", "homeassistant.components", "homeassistant.components.switch",
        "homeassistant.core", "homeassistant.exceptions", "homeassistant.helpers",
        "homeassistant.helpers.entity_platform", "homeassistant.helpers.device_registry",
        "homeassistant.helpers.update_coordinator", f"{PACKAGE_NAME}.coordinator",
    )
}
modules["homeassistant.components.switch"].SwitchEntity = type("SwitchEntity", (), {})
modules["homeassistant.components.switch"].SwitchEntityDescription = SwitchEntityDescription
modules["homeassistant.core"].HomeAssistant = object
modules["homeassistant.exceptions"].HomeAssistantError = HomeAssistantError
modules["homeassistant.helpers.entity_platform"].AddEntitiesCallback = object
modules["homeassistant.helpers.device_registry"].DeviceInfo = lambda **kwargs: kwargs
modules["homeassistant.helpers.update_coordinator"].CoordinatorEntity = CoordinatorEntity
modules[f"{PACKAGE_NAME}.coordinator"].EatonAbleEdgeCoordinator = object
with patch.dict(sys.modules, modules):
    switch = importlib.import_module(f"{PACKAGE_NAME}.switch")


class BreakerSwitchTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.coordinator = SimpleNamespace(
            breaker_id="breaker",
            data={},
            client=SimpleNamespace(async_set_breaker_power=AsyncMock()),
            async_request_refresh=AsyncMock(),
        )
        self.entity = switch.EatonAbleEdgeSwitch(
            self.coordinator, switch.SWITCH_DESCRIPTION
        )
        self.entity.async_write_ha_state = lambda: None

    def test_state_uses_contact_position_before_load_status(self) -> None:
        cases = [
            ("Closed", False, True),
            ("Open", True, False),
            ("Unknown", True, None),
            (None, True, True),
            (None, False, False),
            (None, "false", None),
            (None, None, None),
        ]
        for position, load, expected in cases:
            with self.subTest(position=position, load=load):
                self.coordinator.data = {
                    "status": {
                        "remoteContactPosition": {"val": position},
                        "loadStatus": {"val": load},
                    }
                }
                self.assertIs(self.entity.is_on, expected)

    async def test_commands_refresh_and_hold_commanded_state(self) -> None:
        self.coordinator.data = {"status": {"remoteContactPosition": {"val": "Open"}}}
        await self.entity.async_turn_on()
        self.coordinator.client.async_set_breaker_power.assert_awaited_once_with(
            "breaker", on=True
        )
        self.coordinator.async_request_refresh.assert_awaited_once()
        self.assertIs(self.entity.is_on, True)
        self.coordinator.data = {"status": {"remoteContactPosition": {"val": "Closed"}}}
        self.assertIs(self.entity.is_on, True)
        self.assertIsNone(self.entity._pending)

        await self.entity.async_turn_off()
        self.coordinator.client.async_set_breaker_power.assert_awaited_with(
            "breaker", on=False
        )
        self.assertEqual(self.coordinator.async_request_refresh.await_count, 2)

    async def test_command_error_is_reported_without_refresh(self) -> None:
        self.coordinator.client.async_set_breaker_power.side_effect = (
            switch.EatonAbleEdgeApiError("request failed")
        )
        with self.assertRaisesRegex(HomeAssistantError, "request failed"):
            await self.entity.async_turn_on()
        self.coordinator.async_request_refresh.assert_not_awaited()
