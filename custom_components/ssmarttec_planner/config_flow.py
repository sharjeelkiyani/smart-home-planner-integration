"""Pair this Home Assistant with the Smart Home Planner.

Home Assistant asks the planner for a 6-digit code and shows it; the installer types that code into the order
(Home Assistant tab → Connect). Home Assistant then collects its connection key by itself - nothing to copy.
"""
from __future__ import annotations

import asyncio
import time
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlsplit

import voluptuous as vol

from homeassistant.config_entries import SOURCE_REAUTH, ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_URL
from homeassistant.const import __version__ as HA_VERSION
from homeassistant.helpers import instance_id
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.network import NoURLAvailableError, get_url
from homeassistant.helpers.selector import TextSelector, TextSelectorConfig, TextSelectorType

from .api import NotAPlanner, PlannerApi, PlannerBusy, PlannerError
from .const import CONF_KEY, CONF_LINK_ID, DEFAULT_URL, DOMAIN, VERSION

URL = TextSelector(TextSelectorConfig(type=TextSelectorType.URL))
POLL_S = 2
PAIR_TIMEOUT_S = 10 * 60


def _clean_url(url: str) -> str:
    url = (url or "").strip().rstrip("/")
    if url and "://" not in url:
        url = "https://" + url
    return url


class PairExpired(Exception):
    """Nobody typed the code in within 10 minutes."""


class PlannerConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self) -> None:
        self._url = DEFAULT_URL
        self._pair: dict = {}
        self._pair_task: asyncio.Task | None = None

    def _api(self) -> PlannerApi:
        return PlannerApi(async_get_clientsession(self.hass), self._url)

    async def _start_pairing(self) -> dict[str, str]:
        try:
            base = get_url(self.hass, allow_external=False, allow_cloud=False)
        except NoURLAvailableError:
            base = ""
        try:
            await self._api().hello()
            self._pair = await self._api().pair_start({
                "name": self.hass.config.location_name or "Home Assistant", "uuid": await instance_id.async_get(self.hass),
                "ha_version": HA_VERSION, "version": VERSION, "base_url": base})
        except PlannerBusy:
            return {"base": "pair_busy"}
        except NotAPlanner:
            return {"base": "not_a_planner"}
        except PlannerError:
            return {"base": "cannot_connect"}
        self._pair_task = None
        return {}

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            self._url = _clean_url(user_input[CONF_URL])
            await self.async_set_unique_id(urlsplit(self._url).netloc.lower())
            self._abort_if_unique_id_configured()
            errors = await self._start_pairing()
            if not errors:
                return await self.async_step_pair()
        return self.async_show_form(step_id="user", errors=errors, data_schema=vol.Schema(
            {vol.Required(CONF_URL, default=(user_input or {}).get(CONF_URL, DEFAULT_URL)): URL}))

    async def _wait_for_code(self) -> dict:
        api, poll = self._api(), self._pair["poll"]
        deadline = time.monotonic() + min(PAIR_TIMEOUT_S, int(self._pair.get("expires_in") or PAIR_TIMEOUT_S))
        while time.monotonic() < deadline:
            try:
                answer = await api.pair_poll(poll)
            except PlannerError:          # internet blip: keep waiting
                answer = {"status": "waiting"}
            if answer.get("status") == "approved" and answer.get("key"):
                return answer
            if answer.get("status") not in ("waiting", None):
                raise PairExpired
            await asyncio.sleep(POLL_S)
        raise PairExpired

    async def async_step_pair(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if self._pair_task is None:
            self._pair_task = self.hass.async_create_task(self._wait_for_code())
        if not self._pair_task.done():
            code = self._pair.get("code", "")
            return self.async_show_progress(
                step_id="pair", progress_action="pair", progress_task=self._pair_task,
                description_placeholders={"code": f"{code[:3]} {code[3:]}", "url": self._url})
        return self.async_show_progress_done(next_step_id="pair_finish")

    async def async_step_pair_finish(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        task, self._pair_task = self._pair_task, None
        try:
            answer = task.result() if task else {}
        except (PairExpired, asyncio.CancelledError):
            return self.async_abort(reason="pair_expired")
        data = {CONF_URL: self._url, CONF_KEY: answer["key"], CONF_LINK_ID: answer.get("link_id")}
        if self.source == SOURCE_REAUTH:
            return self.async_update_reload_and_abort(self._get_reauth_entry(), data_updates=data)
        return self.async_create_entry(title=f"Smart Home Planner ({urlsplit(self._url).netloc})", data=data)

    # ---- the key was removed in the planner: pair again
    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        self._url = entry_data[CONF_URL]
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = await self._start_pairing()
            if not errors:
                return await self.async_step_pair()
        return self.async_show_form(step_id="reauth_confirm", errors=errors, description_placeholders={"url": self._url})
