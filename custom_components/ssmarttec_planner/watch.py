"""What the installer's command center gets from this home: a health report every few minutes, and safety events
(smoke, CO, gas, leak, alarm triggered) the moment they happen - and when they clear.

The homeowner's own alerts are the home's automations; this only tells the installer's on-call team.
Nothing is sent about lights, presence, cameras' pictures or who is home.
"""
from __future__ import annotations

import asyncio
import logging
import shutil
from collections import deque

from homeassistant.const import EVENT_STATE_CHANGED, STATE_UNAVAILABLE, __version__ as HA_VERSION
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import entity_registry as er

from .api import PlannerApi, PlannerAuthError, PlannerError
from .const import VERSION

_LOGGER = logging.getLogger(__name__)
HEALTH_EVERY_S = 300
BATTERY_LOW = 20
SAFETY = {"smoke": "smoke", "carbon_monoxide": "co", "gas": "gas", "moisture": "leak"}
NOT_DEVICES = ("update", "button", "event", "scene", "script", "automation", "input_boolean", "input_number",
               "input_select", "input_text", "input_datetime", "input_button", "zone", "person", "sun", "weather",
               "conversation", "tts", "stt", "wake_word", "assist_satellite", "todo", "calendar", "group", "timer",
               "counter", "schedule", "image", "notify", "select", "number", "text", "time", "date", "datetime")


# Integrations whose entities are not devices of the home: Browser Mod makes a set for every browser that ever opened
# Home Assistant, and old browsers stay "unavailable" for good.
NOT_HOME_PLATFORMS = ("browser_mod",)
BACKUP_LAST = "sensor.backup_last_successful_automatic_backup"


def _name(st) -> str:
    return str(st.attributes.get("friendly_name") or st.entity_id)


def snapshot(hass: HomeAssistant, disk: tuple[float, float] | None) -> dict:
    """The health report (counts and names only)."""
    reg = er.async_get(hass)
    skip = {e.entity_id for e in reg.entities.values() if e.platform in NOT_HOME_PLATFORMS}
    states = [st for st in hass.states.async_all() if st.entity_id not in skip]
    updates, low, unavailable, cams, zigbee, alarm = [], [], [], [], [], []
    backup = ""
    for st in states:
        dom = st.domain
        if dom == "update" and st.state == "on":
            updates.append(_name(st))
        elif dom == "sensor" and st.attributes.get("device_class") == "battery":
            try:
                if float(st.state) < BATTERY_LOW:
                    low.append({"name": _name(st), "level": round(float(st.state))})
            except ValueError:
                pass
        elif st.entity_id == BACKUP_LAST:                       # not ..._size, which comes after it
            backup = st.state if st.state not in ("unknown", STATE_UNAVAILABLE) else ""
        elif dom == "binary_sensor" and "bridge" in st.entity_id and "connection_state" in st.entity_id and st.state == "off":
            zigbee.append(_name(st))
        elif dom == "alarm_control_panel":
            alarm.append({"name": _name(st), "state": st.state})
        if st.state == STATE_UNAVAILABLE and dom not in NOT_DEVICES:
            (cams if dom == "camera" else unavailable).append(_name(st))
    out = {"ha_version": HA_VERSION, "version": VERSION, "updates": updates[:30], "batteries_low": low[:30],
           "unavailable": len(unavailable), "unavailable_names": unavailable[:30], "cameras_down": cams[:30],
           "zigbee_down": zigbee, "backup_last": backup, "alarm": alarm[:10], "entities": len(states)}
    from .people import phones
    out["phones"] = len(phones(hass))
    if disk:
        out["disk_free_gb"], out["disk_free_pct"] = disk
    return out


def event_of(old, new) -> dict | None:
    """A safety event (or its clearing) from one state change, else None."""
    if new is None:
        return None
    dom = new.domain
    if dom == "binary_sensor" and new.attributes.get("device_class") in SAFETY:
        kind = SAFETY[new.attributes["device_class"]]
        was = old.state if old else None
        if new.state == "on" and was != "on":
            return {"kind": kind, "entity_id": new.entity_id, "name": _name(new)}
        if was == "on" and new.state == "off":
            return {"kind": kind, "entity_id": new.entity_id, "name": _name(new), "cleared": True}
    if dom == "alarm_control_panel":
        was = old.state if old else None
        if new.state == "triggered" and was != "triggered":
            return {"kind": "alarm", "entity_id": new.entity_id, "name": _name(new),
                    "detail": f"Changed by {new.attributes.get('changed_by') or 'a sensor'}"}
        if was == "triggered" and new.state != "triggered":
            return {"kind": "alarm", "entity_id": new.entity_id, "name": _name(new), "cleared": True}
    if dom == "script" and new.entity_id == "script.storm_mode" and new.state == "on" and (not old or old.state != "on"):
        return {"kind": "storm", "entity_id": new.entity_id, "name": "Storm mode"}
    return None


class Watch:
    def __init__(self, hass: HomeAssistant, api: PlannerApi) -> None:
        self.hass, self.api = hass, api
        self.queue: deque[dict] = deque(maxlen=200)      # kept while the internet is down
        self._wake = asyncio.Event()
        self._unsub = None
        self._stop = False
        self.last_health: float | None = None

    @callback
    def _changed(self, event: Event) -> None:
        ev = event_of(event.data.get("old_state"), event.data.get("new_state"))
        if ev:
            self.queue.append(ev)
            self._wake.set()

    def start(self) -> None:
        self._unsub = self.hass.bus.async_listen(EVENT_STATE_CHANGED, self._changed)

    def stop(self) -> None:
        self._stop = True
        self._wake.set()
        if self._unsub:
            self._unsub()

    async def _disk(self):
        def du():
            u = shutil.disk_usage(self.hass.config.config_dir)
            return round(u.free / 1e9, 1), round(100 * u.free / u.total, 1)
        try:
            return await self.hass.async_add_executor_job(du)
        except OSError:
            return None

    async def run(self) -> None:
        """Events straight away (retrying while offline); the health report every HEALTH_EVERY_S."""
        loop = asyncio.get_running_loop()
        next_health = loop.time() + 60
        backoff = 5
        while not self._stop:
            try:
                if self.queue:
                    batch = list(self.queue)[:50]
                    await self.api.events(batch)
                    for _ in batch:
                        self.queue.popleft()
                if loop.time() >= next_health:
                    await self.api.health(snapshot(self.hass, await self._disk()))
                    self.last_health = loop.time()
                    next_health = loop.time() + HEALTH_EVERY_S
                backoff = 5
                wait = 1 if self.queue else max(1.0, next_health - loop.time())
            except PlannerAuthError:
                return                           # the relay starts re-pairing
            except PlannerError as err:
                _LOGGER.debug("command center report failed, retrying in %s s: %s", backoff, err)
                wait, backoff = backoff, min(backoff * 2, 120)
            self._wake.clear()
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=wait)
            except TimeoutError:
                pass
