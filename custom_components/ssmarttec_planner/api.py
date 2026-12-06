"""Talks to the Smart Home Planner's /api/ha/v1 (pairing, then jobs with a connection key)."""
from __future__ import annotations

import asyncio
from typing import Any

import aiohttp


class PlannerError(Exception):
    """The planner could not be reached or answered with an error."""


class PlannerAuthError(PlannerError):
    """The connection key is unknown or was removed in the planner."""


class PlannerBusy(PlannerError):
    """Too many pairing requests or failed tries - wait a while."""


class NotAPlanner(PlannerError):
    """That address answers, but isn't a Smart Home Planner with the integration API."""


class PlannerApi:
    def __init__(self, session: aiohttp.ClientSession, url: str, key: str = "") -> None:
        self._session = session
        self.url = url.rstrip("/")
        self._key = key

    async def _call(self, method: str, path: str, body: dict | None = None, timeout: float = 20) -> Any:
        headers = {"Authorization": f"Bearer {self._key}"} if self._key else {}
        try:
            async with asyncio.timeout(timeout):
                resp = await self._session.request(method, f"{self.url}/api/ha/v1{path}", json=body, headers=headers,
                                                   allow_redirects=False)
                async with resp:
                    if resp.status == 401:
                        raise PlannerAuthError(await _error(resp))
                    if resp.status == 429:
                        raise PlannerBusy(await _error(resp))
                    if resp.status >= 300 or resp.content_type != "application/json":
                        raise NotAPlanner(f"{self.url} answered {resp.status} - is this the Smart Home Planner's address?")
                    return await resp.json()
        except (aiohttp.ClientError, TimeoutError) as err:
            raise PlannerError(f"can't reach {self.url}: {err}") from err

    async def hello(self) -> dict:
        data = await self._call("GET", "/hello")
        if data.get("app") != "smart-home-planner":
            raise NotAPlanner(f"{self.url} isn't a Smart Home Planner")
        return data

    async def pair_start(self, info: dict) -> dict:
        return await self._call("POST", "/pair/start", info)

    async def pair_bundle(self, info: dict) -> dict:
        """Connect with an order's server-bundle token (one time): {key, link_id, order, order_name}."""
        return await self._call("POST", "/pair/bundle", info)

    async def pair_poll(self, poll: str) -> dict:
        return await self._call("POST", "/pair/poll", {"poll": poll})

    async def me(self) -> dict:
        return await self._call("GET", "/me")

    async def next_jobs(self, meta: dict, wait: int, results: list[dict] | None = None) -> list[dict]:
        """Hands in the answers to the last jobs and waits up to `wait` seconds for new ones (one request)."""
        data = await self._call("POST", "/jobs/next", {**meta, "wait": wait, "results": results or []}, timeout=wait + 20)
        return data.get("jobs") or []

    async def health(self, report: dict) -> None:
        """This home's health report for the installer's command center."""
        await self._call("POST", "/health", report)

    async def events(self, events: list[dict]) -> None:
        """Safety events (smoke, CO, gas, leak, alarm) for the command center."""
        await self._call("POST", "/events", {"events": events})

    async def result(self, job_id: int, payload: dict) -> None:
        await self._call("POST", f"/jobs/{int(job_id)}", payload, timeout=60)


async def _error(resp: aiohttp.ClientResponse) -> str:
    try:
        return (await resp.json()).get("error") or resp.reason or str(resp.status)
    except (aiohttp.ContentTypeError, ValueError):
        return resp.reason or str(resp.status)
