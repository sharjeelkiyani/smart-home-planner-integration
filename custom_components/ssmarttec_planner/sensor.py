"""One sensor: is the planner connected, and which orders use this Home Assistant."""
from __future__ import annotations

from datetime import datetime, timezone

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.const import CONF_URL, EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import PlannerConfigEntry
from .const import DOMAIN, SIGNAL_STATE, VERSION

STATES = ["connecting", "online", "offline", "needs_pairing"]


async def async_setup_entry(hass: HomeAssistant, entry: PlannerConfigEntry, add: AddEntitiesCallback) -> None:
    add([PlannerStatus(entry)])


class PlannerStatus(SensorEntity):
    _attr_has_entity_name = True
    _attr_translation_key = "status"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = STATES
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_should_poll = False

    def __init__(self, entry: PlannerConfigEntry) -> None:
        self._entry = entry
        self._attr_unique_id = f"{entry.entry_id}_status"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)}, name="Smart Home Planner", manufacturer="SSmartTec",
            model="Planner connection", sw_version=VERSION, entry_type=DeviceEntryType.SERVICE,
            configuration_url=entry.data[CONF_URL])

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(async_dispatcher_connect(self.hass, SIGNAL_STATE.format(self._entry.entry_id), self._changed))

    @callback
    def _changed(self) -> None:
        self.async_write_ha_state()

    @property
    def native_value(self) -> str:
        return self._entry.runtime_data.state

    @property
    def extra_state_attributes(self) -> dict:
        relay = self._entry.runtime_data
        return {
            "planner": self._entry.data[CONF_URL],
            "orders": [f"{o['name']} ({o['status']})" for o in (relay.me or {}).get("orders", [])],
            "changes_from_planner": relay.jobs_done,
            "last_change": datetime.fromtimestamp(relay.last_job, timezone.utc).isoformat() if relay.last_job else None,
            "error": relay.error or None,
        }
