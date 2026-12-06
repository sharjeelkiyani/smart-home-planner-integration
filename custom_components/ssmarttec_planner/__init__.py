"""SSmartTec Smart Home Planner: connects this Home Assistant to the planner so a design can be sent in from anywhere.

Pair once with a code; after that the planner's "Send to Home Assistant", "Match devices" and "Import" work through
this integration, which connects out to the planner (no address, token, port forward or VPN needed).
"""
from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_URL, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import PlannerApi, PlannerAuthError, PlannerError
from .const import CONF_KEY
from . import people
from .local import LocalHA
from .relay import Relay
from .watch import Watch

PLATFORMS = [Platform.SENSOR]

type PlannerConfigEntry = ConfigEntry[Relay]


async def async_setup_entry(hass: HomeAssistant, entry: PlannerConfigEntry) -> bool:
    api = PlannerApi(async_get_clientsession(hass), entry.data[CONF_URL], entry.data[CONF_KEY])
    try:
        me = await api.me()
    except PlannerAuthError as err:
        raise ConfigEntryAuthFailed(str(err)) from err
    except PlannerError as err:
        raise ConfigEntryNotReady(str(err)) from err
    local = LocalHA(hass, entry)
    await local.async_setup()
    relay = Relay(hass, entry, api, local, me)
    entry.runtime_data = relay
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_create_background_task(hass, relay.run(), "ssmarttec_planner relay")
    relay.watch = Watch(hass, api)              # health reports + safety events for the installer's command center
    relay.watch.start()
    entry.async_create_background_task(hass, relay.watch.run(), "ssmarttec_planner command center")
    people.register(hass)                       # ssmarttec_planner.notify_household: every household phone
    return True


async def async_unload_entry(hass: HomeAssistant, entry: PlannerConfigEntry) -> bool:
    relay = entry.runtime_data
    relay.stop()
    if getattr(relay, "watch", None):
        relay.watch.stop()
    await relay.local.close()
    people.unregister(hass)
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: PlannerConfigEntry) -> None:
    """Removing the integration also removes the system user the planner's calls ran as."""
    await LocalHA(hass, entry).async_remove_user()
