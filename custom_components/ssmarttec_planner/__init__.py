"""SSmartTec Smart Home Planner: connects this Home Assistant to the planner so a design can be sent in from anywhere.

Pair once with a code; after that the planner's "Send to Home Assistant", "Match devices" and "Import" work through
this integration, which connects out to the planner (no address, token, port forward or VPN needed).
"""
from __future__ import annotations

import logging
import os
from datetime import timedelta

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_URL, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_track_time_interval

from .api import PlannerApi, PlannerAuthError, PlannerError
from .const import CONF_KEY, VERSION
from . import people
from .local import LocalHA
from .relay import Relay
from .watch import Watch

_LOGGER = logging.getLogger(__name__)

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
    await _frontend(hass)                       # the wall-tablet script on every page (shared tablets stay on their board)

    async def _tablets(_now=None):              # shared tablet logins past their end date are switched off
        try:
            await people.tablets_due(hass, entry)
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("tablet end dates: %s", err)
    entry.async_on_unload(async_track_time_interval(hass, _tablets, timedelta(hours=1)))
    entry.async_create_background_task(hass, _tablets(), "ssmarttec_planner tablet end dates")
    return True


LOADER_URL = "/ssmarttec_planner/sst-loader.js"


async def _frontend(hass: HomeAssistant) -> None:
    """Load /local/ssmarttec/sst-wall.js on every page via a tiny loader (once per Home Assistant start)."""
    if hass.data.get("ssmarttec_planner_loader"):
        return
    hass.data["ssmarttec_planner_loader"] = True
    try:
        from homeassistant.components import frontend
        from homeassistant.components.http import StaticPathConfig
        path = os.path.join(os.path.dirname(__file__), "frontend", "sst-loader.js")
        await hass.http.async_register_static_paths([StaticPathConfig(LOADER_URL, path, False)])
        frontend.add_extra_js_url(hass, LOADER_URL + "?v=" + VERSION)
    except Exception as err:  # noqa: BLE001 - never stop the integration for this
        _LOGGER.warning("wall-tablet loader not added: %s", err)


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
