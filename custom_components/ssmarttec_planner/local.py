"""Runs the planner's calls against this Home Assistant's own REST and WebSocket API.

The calls run as a dedicated system user ("SSmartTec Smart Home Planner", administrators group) over the local
loopback, exactly as if the planner had connected with an access token - but Home Assistant never has to be
reachable from outside. Only the kinds of call the planner makes are allowed (rooms, dashboards, helpers,
automations / scenes / scripts, energy, backups, Marketplace add-ons); everything else is refused.
"""
from __future__ import annotations

import asyncio
import json
import re
import time
from typing import Any

import aiohttp

from homeassistant.auth.const import GROUP_ID_ADMIN
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import CONF_USER_ID, SYSTEM_USER_NAME

WS_ALLOWED = (
    "get_states", "get_config", "lovelace/", "frontend/", "energy/", "marketplace/",
    "config/area_registry/", "config/floor_registry/", "config/device_registry/", "config/entity_registry/",
    "config/label_registry/", "input_boolean/", "input_number/", "input_text/", "input_select/",
    "homeassistant/expose_entity", "homeassistant/expose_new_entities/", "backup/config/update", "backup/agents/info",
)
REST_ALLOWED = [
    (("GET",), re.compile(r"/api/(config|states)")),
    (("GET",), re.compile(r"/local/.*")),
    (("GET", "POST", "DELETE"), re.compile(r"/api/config/config_entries/(flow|entry)(/[\w.-]+)?(\?[\w=&.-]*)?")),
    (("GET", "POST", "DELETE"), re.compile(r"/api/config/(automation|scene|script)/config/[\w.-]+")),
    (("POST",), re.compile(r"/api/services/(automation|scene|script)/(reload|turn_on|turn_off|trigger)")),
    (("POST",), re.compile(r"/api/services/(input_boolean|input_number|input_select|input_text)/[a-z_]+")),
    (("POST",), re.compile(r"/api/services/downloader/download_file")),
    (("POST",), re.compile(r"/api/services/frontend/(reload_themes|set_theme)")),
]
TOKEN_TTL_S = 20 * 60
UPDATE_ID = re.compile(r"update\.[a-z0-9_]{1,120}")
Z2M_IEEE = re.compile(r"0x[0-9a-f]{16}")        # z2m_rename: only a Zigbee address -> a plain lower-case name
Z2M_NAME = re.compile(r"[a-z0-9_]{1,64}")
Z2M_BASE = re.compile(r"zigbee2mqtt[a-z0-9_]{0,40}")   # base topics the planner may reach


class NotAllowed(Exception):
    """A call the integration doesn't carry for the planner."""


def allowed_ws(msg_type: str) -> bool:
    return isinstance(msg_type, str) and any(msg_type == a or (a.endswith("/") and msg_type.startswith(a)) for a in WS_ALLOWED)


def allowed_rest(method: str, path: str) -> bool:
    return isinstance(path, str) and ".." not in path and any(
        method in methods and rx.fullmatch(path) for methods, rx in REST_ALLOWED)


class LocalHA:
    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass, self.entry = hass, entry
        self._token, self._token_at = "", 0.0
        self._ws: aiohttp.ClientWebSocketResponse | None = None
        self._ws_id = 0
        self._updates: dict[str, dict] = {}      # update_install jobs: entity id -> state / error
        self._lock = asyncio.Lock()
        self._session = async_get_clientsession(hass, verify_ssl=False)

    # ---- the system user the planner's calls run as
    async def async_setup(self) -> None:
        auth = self.hass.auth
        user = await auth.async_get_user(self.entry.data.get(CONF_USER_ID, "")) if self.entry.data.get(CONF_USER_ID) else None
        if user is None:
            user = await auth.async_create_system_user(SYSTEM_USER_NAME, group_ids=[GROUP_ID_ADMIN])
            self.hass.config_entries.async_update_entry(self.entry, data={**self.entry.data, CONF_USER_ID: user.id})
        self._user = user

    async def async_remove_user(self) -> None:
        uid = self.entry.data.get(CONF_USER_ID)
        user = await self.hass.auth.async_get_user(uid) if uid else None
        if user is not None and user.system_generated:
            await self.hass.auth.async_remove_user(user)

    async def _access_token(self) -> str:
        if self._token and time.monotonic() - self._token_at < TOKEN_TTL_S:
            return self._token
        tokens = list(self._user.refresh_tokens.values())
        refresh = tokens[0] if tokens else await self.hass.auth.async_create_refresh_token(self._user)
        self._token, self._token_at = self.hass.auth.async_create_access_token(refresh), time.monotonic()
        return self._token

    @property
    def base_url(self) -> str:
        api = self.hass.config.api
        host = "127.0.0.1" if not api or api.host in ("0.0.0.0", "::", "", None) else api.host
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        port = api.port if api else 8123
        return f"{'https' if api and api.use_ssl else 'http'}://{host}:{port}"

    # ---- one job from the planner
    async def run(self, job: dict) -> dict:
        """{"ok": True, "result": ...} or {"ok": False, "error": "..."} - never raises."""
        try:
            if job.get("t") == "rest":
                return {"ok": True, "result": await self.rest(str(job.get("method") or "GET").upper(), job.get("path"), job.get("body"))}
            if job.get("t") == "ws":
                return {"ok": True, "result": await self.ws(job.get("type"), job.get("payload") or {})}
            if job.get("t") == "person":
                from . import people
                return {"ok": True, "result": await people.make_person(
                    self.hass, self.entry, self._ws_call, job.get("name"), job.get("username"), job.get("password"))}
            if job.get("t") == "person_password":
                from . import people
                return {"ok": True, "result": await people.reset_password(
                    self.hass, self.entry, job.get("username"), job.get("password"))}
            if job.get("t") == "admin_login":
                from . import people
                return {"ok": True, "result": await people.make_admin(
                    self.hass, self.entry, job.get("username"), job.get("password"))}
            if job.get("t") == "admin_password":
                from . import people
                return {"ok": True, "result": await people.admin_password(self.hass, self.entry, job.get("password"))}
            if job.get("t") in ("tablet_login", "tablet_update", "tablet_remove"):
                from . import people
                if job["t"] == "tablet_login":
                    r = await people.make_tablet(self.hass, self.entry, job.get("name"), job.get("username"),
                                                 job.get("password"), job.get("until", ""))
                elif job["t"] == "tablet_update":
                    r = await people.update_tablet(self.hass, self.entry, job.get("username"), job.get("until"),
                                                   job.get("active"), job.get("password"))
                else:
                    r = await people.remove_tablet(self.hass, self.entry, job.get("username"))
                return {"ok": True, "result": r}
            if job.get("t") == "z2m_devices":
                return {"ok": True, "result": await self.z2m_devices()}
            if job.get("t") == "z2m_rename":
                return {"ok": True, "result": await self.z2m_rename(job.get("ieee"), job.get("to"))}
            if job.get("t") == "z2m_permit_join":
                return {"ok": True, "result": await self.z2m_permit_join(job.get("seconds"), job.get("base"))}
            if job.get("t") == "update_install":
                return {"ok": True, "result": self.update_install(job.get("entity_id"), bool(job.get("backup")))}
            if job.get("t") == "update_status":
                return {"ok": True, "result": dict(self._updates)}
            if job.get("t") == "household":
                from . import people
                return {"ok": True, "result": {"phones": people.phones(self.hass), "address": people.address(self.hass)}}
            return {"ok": False, "error": "unknown job"}
        except NotAllowed as err:
            return {"ok": False, "error": f"not allowed by the Home Assistant integration: {err}"}
        except Exception as err:  # noqa: BLE001 - report every failure back to the planner
            return {"ok": False, "error": str(err) or err.__class__.__name__}

    # ---- command center "Install updates": start one update, don't wait (firmware can take many minutes)
    def update_install(self, entity_id: Any, backup: bool) -> dict:
        if not isinstance(entity_id, str) or not UPDATE_ID.fullmatch(entity_id):
            raise NotAllowed(f"update_install {entity_id!r}")
        st = self.hass.states.get(entity_id)
        if st is None or st.state != "on":
            raise ValueError(f"{entity_id} has no update waiting")
        if (self._updates.get(entity_id) or {}).get("state") == "installing":
            return {"started": False, "already": True}
        data = {"entity_id": entity_id}
        if backup and int(st.attributes.get("supported_features") or 0) & 8:
            data["backup"] = True
        self._updates[entity_id] = {"state": "installing", "error": None, "started": time.time()}

        async def _go() -> None:
            try:
                await self.hass.services.async_call("update", "install", data, blocking=True)
                self._updates[entity_id].update(state="done", error=None)
            except Exception as err:  # noqa: BLE001 - kept for the planner to read
                self._updates[entity_id].update(state="failed", error=(str(err) or err.__class__.__name__)[:300])

        self.hass.async_create_background_task(_go(), f"ssmarttec_update_{entity_id}")
        return {"started": True, "backup": bool(data.get("backup"))}

    async def rest(self, method: str, path: str, body: Any) -> dict:
        if not allowed_rest(method, path):
            raise NotAllowed(f"{method} {path}")
        headers = {"Authorization": f"Bearer {await self._access_token()}"}
        async with asyncio.timeout(85):
            async with self._session.request(method, self.base_url + path, headers=headers,
                                             json=body if body is not None else None) as resp:
                text = await resp.text()
                try:
                    data = json.loads(text) if text else None
                except ValueError:
                    data = text
                return {"status": resp.status, "body": data}

    async def _z2m_bridges(self) -> dict[str, set[str]]:
        """Every Zigbee2MQTT bridge in this home and the addresses it knows: {base topic: {0x…}}."""
        return {b: {d["ieee"] for d in devs} for b, devs in (await self._z2m_lists()).items()}

    async def z2m_devices(self) -> dict:
        """Read only: each bridge's devices with their Zigbee2MQTT name, so the planner can see a name that differs
        from the plan's. {"bridges": {base: [{ieee, name, model, vendor, type}]}}"""
        return {"bridges": await self._z2m_lists()}

    async def _z2m_lists(self) -> dict[str, list[dict]]:
        """Every Zigbee2MQTT bridge in this home and its devices, read from the retained <base>/bridge/devices
        messages, so a home with more than one coordinator (zigbee2mqttgarage, …) works too."""
        from homeassistant.components import mqtt
        found: dict[str, list[dict]] = {}

        @callback
        def got(msg) -> None:
            base = msg.topic.split("/", 1)[0]
            if not Z2M_BASE.fullmatch(base):
                return
            try:
                devs = json.loads(msg.payload)
            except (TypeError, ValueError):
                return
            found[base] = [{"ieee": d.get("ieee_address"), "name": str(d.get("friendly_name") or ""),
                            "type": d.get("type") or "", "model": ((d.get("definition") or {}).get("model") or ""),
                            "vendor": ((d.get("definition") or {}).get("vendor") or "")}
                           for d in devs if isinstance(d, dict) and d.get("ieee_address")]

        unsub = await mqtt.async_subscribe(self.hass, "+/bridge/devices", got)
        try:
            await asyncio.sleep(2)
        finally:
            unsub()
        return found

    async def z2m_rename(self, ieee: Any, name: Any) -> dict:
        """Give a Zigbee2MQTT device (still called by its address) the planner's name. Only this one MQTT message is
        carried – not MQTT publishing in general – and only to the bridge that has the device. Home Assistant's entity
        ids are left as they are."""
        if not (isinstance(ieee, str) and Z2M_IEEE.fullmatch(ieee) and isinstance(name, str) and Z2M_NAME.fullmatch(name)):
            raise NotAllowed("z2m_rename needs a Zigbee address (0x…) and a plain lower-case name")
        if not self.hass.services.has_service("mqtt", "publish"):
            raise RuntimeError("MQTT isn't set up in this Home Assistant")
        bridges = await self._z2m_bridges()
        bases = [b for b, ieees in sorted(bridges.items()) if ieee in ieees] or ([] if bridges else ["zigbee2mqtt"])
        if not bases:
            raise RuntimeError(f"no Zigbee2MQTT bridge here knows {ieee}")
        for base in bases:
            await self.hass.services.async_call("mqtt", "publish", {
                "topic": f"{base}/bridge/request/device/rename",
                "payload": json.dumps({"from": ieee, "to": name, "homeassistant_rename": False})}, blocking=True)
        return {"sent": True, "bridges": bases}

    async def z2m_permit_join(self, seconds: Any, base: Any = None) -> dict:
        """Open Zigbee2MQTT for new devices for up to 254 seconds (0 closes it) – "Start pairing" in the planner.
        `base` picks one coordinator (e.g. zigbee2mqttgarage); without it every bridge in the home opens."""
        if not isinstance(seconds, int) or isinstance(seconds, bool) or not 0 <= seconds <= 254:
            raise NotAllowed("z2m_permit_join needs 0-254 seconds")
        if base is not None and not (isinstance(base, str) and Z2M_BASE.fullmatch(base)):
            raise NotAllowed("z2m_permit_join base must be a Zigbee2MQTT base topic")
        if not self.hass.services.has_service("mqtt", "publish"):
            raise RuntimeError("MQTT isn't set up in this Home Assistant")
        bases = [base] if base else (sorted(await self._z2m_bridges()) or ["zigbee2mqtt"])
        for b in bases:
            await self.hass.services.async_call("mqtt", "publish", {
                "topic": f"{b}/bridge/request/permit_join",
                "payload": json.dumps({"value": seconds > 0, "time": seconds})}, blocking=True)
        return {"open_s": seconds, "bridges": bases}

    async def ws(self, msg_type: str, payload: dict) -> Any:
        if not allowed_ws(msg_type):
            raise NotAllowed(str(msg_type))
        return await self._ws_call(msg_type, payload)

    async def _ws_call(self, msg_type: str, payload: dict) -> Any:
        """A WebSocket call without the planner allow-list (only for the integration's own steps)."""
        async with self._lock:
            for attempt in (1, 2):
                try:
                    ws = await self._connect()
                    self._ws_id += 1
                    await ws.send_json({**payload, "id": self._ws_id, "type": msg_type})
                    async with asyncio.timeout(85):
                        while True:
                            msg = await ws.receive_json()
                            if msg.get("id") == self._ws_id and msg.get("type") == "result":
                                if not msg.get("success"):
                                    raise RuntimeError((msg.get("error") or {}).get("message", "failed"))
                                return msg.get("result")
                except (aiohttp.ClientError, ConnectionError, TypeError) as err:   # dropped: reconnect once
                    await self.close()
                    if attempt == 2:
                        raise RuntimeError(f"local WebSocket failed: {err}") from err

    async def _connect(self) -> aiohttp.ClientWebSocketResponse:
        if self._ws is not None and not self._ws.closed:
            return self._ws
        ws = await self._session.ws_connect(self.base_url + "/api/websocket", max_msg_size=0)
        hello = await ws.receive_json()
        if hello.get("type") != "auth_required":
            raise RuntimeError("unexpected WebSocket greeting")
        await ws.send_json({"type": "auth", "access_token": await self._access_token()})
        ok = await ws.receive_json()
        if ok.get("type") != "auth_ok":
            raise RuntimeError("local WebSocket refused the integration's token")
        self._ws, self._ws_id = ws, 0
        return ws

    async def close(self) -> None:
        if self._ws is not None:
            await self._ws.close()
            self._ws = None
