"""The household: phone logins for the people in the plan, and one "tell everyone's phone" action.

`ssmarttec_planner.notify_household` sends a message to the phone of every person in this home (every Home
Assistant Companion app logged in as a user who is a person here). The planner's automations use it, so nobody
has to type phone names: a new phone that logs in starts getting alerts straight away. With no phone yet the
message is a Home Assistant notification instead.

The planner can also make a person's login (a normal user, never an administrator, plus their person entry) and
reset the password of a login it made - nothing else about users.
"""
from __future__ import annotations

import logging

import voluptuous as vol

from homeassistant.auth.const import GROUP_ID_USER
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.helpers import config_validation as cv
from homeassistant.util import slugify

from .const import CONF_MADE_USERS, DOMAIN

_LOGGER = logging.getLogger(__name__)
SERVICE = "notify_household"
SCHEMA = vol.Schema({vol.Required("message"): cv.string, vol.Optional("title"): cv.string,
                     vol.Optional("data"): dict})


@callback
def phones(hass: HomeAssistant) -> list[str]:
    """notify services (without 'notify.') of the household's phones."""
    users = {st.attributes.get("user_id") for st in hass.states.async_all("person")} - {None, ""}
    out: list[str] = []
    for entry in hass.config_entries.async_entries("mobile_app"):
        if users and entry.data.get("user_id") not in users:
            continue                              # an installer's phone, not someone who lives here
        svc = "mobile_app_" + slugify(entry.data.get("device_name") or "")
        if svc not in out and hass.services.has_service("notify", svc):
            out.append(svc)
    return out


@callback
def register(hass: HomeAssistant) -> None:
    if hass.services.has_service(DOMAIN, SERVICE):
        return

    async def notify_household(call: ServiceCall) -> None:
        payload = {"message": call.data["message"]}
        if call.data.get("title"):
            payload["title"] = call.data["title"]
        if call.data.get("data"):
            payload["data"] = call.data["data"]
        targets = phones(hass)
        if not targets:
            await hass.services.async_call("persistent_notification", "create",
                                           {"title": payload.get("title") or "Home", "message": payload["message"]})
            return
        for svc in targets:
            try:
                await hass.services.async_call("notify", svc, payload, blocking=True)
            except Exception as err:  # noqa: BLE001 - one phone failing must not stop the others
                _LOGGER.warning("household alert to %s failed: %s", svc, err)

    hass.services.async_register(DOMAIN, SERVICE, notify_household, schema=SCHEMA)


@callback
def unregister(hass: HomeAssistant) -> None:
    hass.services.async_remove(DOMAIN, SERVICE)


def _provider(hass: HomeAssistant):
    for p in hass.auth.auth_providers:
        if p.type == "homeassistant":
            return p
    raise ValueError("Home Assistant's own logins are switched off in configuration.yaml")


def _made(entry: ConfigEntry) -> list[dict]:
    return list(entry.data.get(CONF_MADE_USERS) or [])


async def make_person(hass: HomeAssistant, entry: ConfigEntry, ws, name: str, username: str, password: str) -> dict:
    """A normal (non-admin) login + person entry. `ws` runs a WebSocket call as the integration's user."""
    name, username = str(name or "").strip()[:40], str(username or "").strip().lower()[:40]
    if not name or not username or len(str(password or "")) < 10:
        raise ValueError("name, login name and a password of 10+ characters are needed")
    provider = _provider(hass)
    await provider.async_initialize()
    if any(c.data.get("username", "").lower() == username for c in await provider.async_credentials()):
        raise ValueError(f"the login name '{username}' is already used in this Home Assistant")
    user = await hass.auth.async_create_user(name, group_ids=[GROUP_ID_USER])
    try:
        await provider.async_add_auth(username, password)
        creds = await provider.async_get_or_create_credentials({"username": username})
        await hass.auth.async_link_user(user, creds)
        person = await ws("person/create", {"name": name, "user_id": user.id, "device_trackers": []})
    except Exception:
        await hass.auth.async_remove_user(user)
        raise
    hass.config_entries.async_update_entry(entry, data={
        **entry.data, CONF_MADE_USERS: [*_made(entry), {"user_id": user.id, "username": username}][-50:]})
    return {"user_id": user.id, "username": username, "person": (person or {}).get("id"), "address": address(hass)}


async def reset_password(hass: HomeAssistant, entry: ConfigEntry, username: str, password: str) -> dict:
    """Only for logins this integration made."""
    username = str(username or "").strip().lower()
    if not any(m.get("username") == username for m in _made(entry)):
        raise ValueError("that login wasn't made by the planner")
    if len(str(password or "")) < 10:
        raise ValueError("the password needs 10+ characters")
    await _provider(hass).async_change_password(username, password)
    return {"username": username, "address": address(hass)}


def address(hass: HomeAssistant) -> str:
    """Where the phone app should connect (the home's outside address when it has one)."""
    return str(hass.config.external_url or hass.config.internal_url or "")
