"""Keeps asking the planner for work and runs it here (Home Assistant only ever connects out)."""
from __future__ import annotations

import asyncio
import logging
import time

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import __version__ as HA_VERSION
from homeassistant.core import HomeAssistant
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.network import NoURLAvailableError, get_url

from .api import PlannerApi, PlannerAuthError, PlannerError
from .const import LONG_POLL_S, SIGNAL_STATE, VERSION
from .local import LocalHA

_LOGGER = logging.getLogger(__name__)
ME_EVERY_S = 600


class Relay:
    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, api: PlannerApi, local: LocalHA, me: dict) -> None:
        self.hass, self.entry, self.api, self.local = hass, entry, api, local
        self.state = "connecting"
        self.error = ""
        self.jobs_done = 0
        self.last_job: float | None = None
        self.me = me
        self._me_at = time.monotonic()
        self._stop = False

    def _meta(self) -> dict:
        try:
            base = get_url(self.hass, allow_external=False, allow_cloud=False)
        except NoURLAvailableError:
            base = self.local.base_url
        return {"name": self.hass.config.location_name or "Home Assistant", "ha_version": HA_VERSION,
                "version": VERSION, "base_url": base}

    def _set(self, state: str, error: str = "") -> None:
        if (state, error) != (self.state, self.error):
            self.state, self.error = state, error
            async_dispatcher_send(self.hass, SIGNAL_STATE.format(self.entry.entry_id))

    async def run(self) -> None:
        backoff = 5
        results: list[dict] = []           # answers handed in with the next request for work
        while not self._stop:
            try:
                if time.monotonic() - self._me_at > ME_EVERY_S:
                    self.me, self._me_at = await self.api.me(), time.monotonic()
                    async_dispatcher_send(self.hass, SIGNAL_STATE.format(self.entry.entry_id))
                jobs = await self.api.next_jobs(self._meta(), LONG_POLL_S, results)
                results = []
                self._set("online")
                backoff = 5
                for job in jobs:
                    out = await self.local.run(job)
                    if not out["ok"]:
                        _LOGGER.debug("planner job %s failed: %s", job.get("id"), out["error"])
                    results.append({"id": job["id"], **out})
                    self.jobs_done += 1
                    self.last_job = time.time()
                if jobs:
                    async_dispatcher_send(self.hass, SIGNAL_STATE.format(self.entry.entry_id))
            except PlannerAuthError as err:
                self._set("needs_pairing", str(err))
                self.entry.async_start_reauth(self.hass)
                return
            except PlannerError as err:
                self._set("offline", str(err))
                _LOGGER.debug("planner unreachable, retrying in %s s: %s", backoff, err)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 120)

    def stop(self) -> None:
        self._stop = True
