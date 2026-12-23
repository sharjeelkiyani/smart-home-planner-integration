"""The household: phone logins for the people in the plan, and one "tell everyone's phone" action.

`ssmarttec_planner.notify_household` sends a message to the phone of every person in this home (every Home
Assistant Companion app logged in as a user who is a person here). The planner's automations use it, so nobody
has to type phone names: a new phone that logs in starts getting alerts straight away. With no phone yet the
message is a Home Assistant notification instead.

The planner can also make a person's login (a normal user, never an administrator, plus their person entry) and
reset the password of a login it made. Since 0.6.0 it can also make ONE installer login per home - the SSmartTec
support account, an administrator whose login name starts with "ssmarttec" (no person entry: it isn't someone who
lives here) - and reset that one's password. Since 0.6.2 it can also make shared wall-tablet logins (login name
"tablet…", normal user, home network only, optional end date that this integration enforces every hour), change
their end date / password / on-off, and remove them. Nothing else about users.
"""
from __future__ import annotations

import logging

import voluptuous as vol

from homeassistant.auth.const import GROUP_ID_ADMIN, GROUP_ID_USER
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.helpers import config_validation as cv
from homeassistant.util import slugify

import re

from .const import CONF_ADMIN_USER, CONF_MADE_USERS, CONF_TABLET_USERS, DOMAIN

_LOGGER = logging.getLogger(__name__)
SERVICE = "notify_household"
LOGIN_RX = re.compile(r"[a-z0-9][a-z0-9_.-]{2,39}")       # a login name the household can type on a phone
ADMIN_RX = re.compile(r"ssmarttec[a-z0-9_]{0,20}")       # the installer's own login: always recognisable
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
    if not LOGIN_RX.fullmatch(username) or ADMIN_RX.match(username):
        raise ValueError("the login name needs 3-40 letters, digits, '.', '_' or '-' (and can't start with 'ssmarttec')")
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


async def make_admin(hass: HomeAssistant, entry: ConfigEntry, username: str, password: str) -> dict:
    """The SSmartTec support login for this home: an administrator, one per home, login name "ssmarttec…"."""
    username = str(username or "").strip().lower()
    if not ADMIN_RX.fullmatch(username):
        raise ValueError("the support login name must start with 'ssmarttec' (letters, digits, '_')")
    if len(str(password or "")) < 16:
        raise ValueError("the support password needs 16+ characters")
    if entry.data.get(CONF_ADMIN_USER):
        raise ValueError("this home already has its SSmartTec support login - reset its password instead")
    provider = _provider(hass)
    await provider.async_initialize()
    if any(c.data.get("username", "").lower() == username for c in await provider.async_credentials()):
        raise ValueError(f"the login name '{username}' is already used in this Home Assistant")
    user = await hass.auth.async_create_user("SSmartTec support", group_ids=[GROUP_ID_ADMIN])
    try:
        await provider.async_add_auth(username, password)
        creds = await provider.async_get_or_create_credentials({"username": username})
        await hass.auth.async_link_user(user, creds)
    except Exception:
        await hass.auth.async_remove_user(user)
        raise
    hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_ADMIN_USER: {"user_id": user.id, "username": username}})
    return {"user_id": user.id, "username": username, "address": address(hass)}


async def admin_password(hass: HomeAssistant, entry: ConfigEntry, password: str) -> dict:
    """New password for the SSmartTec support login this integration made (and only that one)."""
    made = entry.data.get(CONF_ADMIN_USER) or {}
    if not made.get("username"):
        raise ValueError("this home has no SSmartTec support login made by the planner yet")
    if len(str(password or "")) < 16:
        raise ValueError("the support password needs 16+ characters")
    await _provider(hass).async_change_password(made["username"], password)
    return {"username": made["username"], "address": address(hass)}


def address(hass: HomeAssistant) -> str:
    """Where the phone app should connect (the home's outside address when it has one)."""
    return str(hass.config.external_url or hass.config.internal_url or "")


# ---------------------------------------------------------------- shared wall tablets (0.6.2)
TABLET_RX = re.compile(r"tablet[a-z0-9_.-]{1,40}")       # a shared tablet's login: always recognisable


def _tablets(entry: ConfigEntry) -> list[dict]:
    return list(entry.data.get(CONF_TABLET_USERS) or [])


def _save_tablets(hass: HomeAssistant, entry: ConfigEntry, rows: list[dict]) -> None:
    hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_TABLET_USERS: rows[-20:]})


def _until(v) -> str:
    v = str(v or "").strip()
    if v and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", v):
        raise ValueError("the end date must look like 2027-01-31")
    return v


def _expired(until: str) -> bool:
    from homeassistant.util import dt as dt_util
    return bool(until) and dt_util.now().date().isoformat() > until


async def make_tablet(hass: HomeAssistant, entry: ConfigEntry, name: str, username: str, password: str, until: str = "") -> dict:
    """A shared wall tablet's login: a normal user (never an administrator, no person entry - it isn't someone who
    lives here, so it gets no phone alerts) that only works inside the home network, optionally until a date."""
    name, username, until = str(name or "").strip()[:40], str(username or "").strip().lower()[:41], _until(until)
    if not name or not TABLET_RX.fullmatch(username) or len(str(password or "")) < 10:
        raise ValueError("a name, a login name starting with 'tablet' and a password of 10+ characters are needed")
    provider = _provider(hass)
    await provider.async_initialize()
    if any(c.data.get("username", "").lower() == username for c in await provider.async_credentials()):
        raise ValueError(f"the login name '{username}' is already used in this Home Assistant")
    user = await hass.auth.async_create_user(name, group_ids=[GROUP_ID_USER], local_only=True)
    try:
        await provider.async_add_auth(username, password)
        creds = await provider.async_get_or_create_credentials({"username": username})
        await hass.auth.async_link_user(user, creds)
    except Exception:
        await hass.auth.async_remove_user(user)
        raise
    if _expired(until):
        await hass.auth.async_update_user(user, is_active=False)
    _save_tablets(hass, entry, [*_tablets(entry), {"user_id": user.id, "username": username, "until": until}])
    return {"user_id": user.id, "username": username, "until": until, "active": user.is_active, "address": local_address(hass)}


async def update_tablet(hass: HomeAssistant, entry: ConfigEntry, username: str, until=None, active=None, password=None) -> dict:
    """Change a tablet login the planner made: end date, on / off, new password. Nothing else."""
    username = str(username or "").strip().lower()
    rows = _tablets(entry)
    row = next((r for r in rows if r.get("username") == username), None)
    user = row and await hass.auth.async_get_user(row["user_id"])
    if not row or not user:
        raise ValueError("that tablet login wasn't made by the planner")
    if until is not None:
        row["until"] = _until(until)
    if password is not None:
        if len(str(password)) < 10:
            raise ValueError("the password needs 10+ characters")
        await _provider(hass).async_change_password(username, password)
    want = user.is_active if active is None else bool(active)
    if _expired(row.get("until", "")):
        want = False
    if want != user.is_active:
        await hass.auth.async_update_user(user, is_active=want)
    _save_tablets(hass, entry, rows)
    return {"user_id": user.id, "username": username, "until": row.get("until", ""), "active": want, "address": local_address(hass)}


async def remove_tablet(hass: HomeAssistant, entry: ConfigEntry, username: str) -> dict:
    username = str(username or "").strip().lower()
    rows = _tablets(entry)
    row = next((r for r in rows if r.get("username") == username), None)
    if not row:
        raise ValueError("that tablet login wasn't made by the planner")
    user = await hass.auth.async_get_user(row["user_id"])
    if user:
        await hass.auth.async_remove_user(user)
    provider = _provider(hass)
    await provider.async_initialize()
    try:
        await provider.async_remove_auth(username)
    except Exception:  # noqa: BLE001 - already gone with the user
        pass
    _save_tablets(hass, entry, [r for r in rows if r.get("username") != username])
    return {"username": username, "removed": True}


async def tablets_due(hass: HomeAssistant, entry: ConfigEntry) -> list[str]:
    """Switch off every tablet login past its end date (runs every hour, even when the planner can't be reached)."""
    off = []
    for row in _tablets(entry):
        if not _expired(row.get("until", "")):
            continue
        user = await hass.auth.async_get_user(row.get("user_id", ""))
        if user and user.is_active:
            await hass.auth.async_update_user(user, is_active=False)
            off.append(row["username"])
    return off


def local_address(hass: HomeAssistant) -> str:
    """Where a tablet inside the home connects (the home's own address first)."""
    return str(hass.config.internal_url or hass.config.external_url or "")
