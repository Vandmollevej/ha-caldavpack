"""Keeps a local copy of the iCloud calendars and writes changes back."""

from __future__ import annotations

import asyncio
import dataclasses
import logging
from datetime import timedelta
from typing import Any

from homeassistant.components.calendar import CalendarEvent
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util
from icalendar import Calendar

from . import ics
from .client import (
    CalendarInfo,
    ICloudAuthError,
    ICloudClient,
    ICloudConflictError,
    ICloudError,
    ICloudNotFoundError,
    ICloudPermissionError,
    Resource,
)
from .const import (
    CONF_CALENDARS,
    CONF_SCAN_INTERVAL,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    UPCOMING_DAYS,
)

_LOGGER = logging.getLogger(__name__)


@dataclasses.dataclass
class CalendarState:
    """Everything known about one calendar."""

    info: CalendarInfo
    resources: dict[str, Resource]
    parsed: dict[str, Calendar]
    uids: dict[str, str]
    upcoming: list[CalendarEvent]


def _parse_resources(
    resources: list[Resource],
) -> tuple[dict[str, Resource], dict[str, Calendar], dict[str, str]]:
    by_url: dict[str, Resource] = {}
    parsed: dict[str, Calendar] = {}
    uids: dict[str, str] = {}
    for resource in resources:
        calendar = ics.parse(resource.ics)
        if calendar is None or (uid := ics.calendar_uid(calendar)) is None:
            continue
        by_url[resource.url] = resource
        parsed[resource.url] = calendar
        uids[uid] = resource.url
    return by_url, parsed, uids


def compute_upcoming(parsed: dict[str, Calendar]) -> list[CalendarEvent]:
    """Events that are running now or start within the next UPCOMING_DAYS, earliest first."""
    now = dt_util.now()
    found: list[CalendarEvent] = []
    for calendar in parsed.values():
        found.extend(
            event
            for event in ics.occurrences(
                calendar, now - timedelta(days=1), now + timedelta(days=UPCOMING_DAYS)
            )
            if event.end_datetime_local > now
        )
    found.sort(key=lambda event: (event.start_datetime_local, event.end_datetime_local))
    return found[:200]


class ICloudCoordinator(DataUpdateCoordinator[dict[str, CalendarState]]):
    """One per Apple ID. Data is keyed by the calendar's path on the server."""

    config_entry: ConfigEntry

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, client: ICloudClient) -> None:
        interval = int(entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL))
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=timedelta(seconds=interval),
        )
        self.client = client
        self.all_calendars: list[CalendarInfo] = []
        self._locks: dict[str, asyncio.Lock] = {}

    # --- reading ------------------------------------------------------------------------------

    async def _async_update_data(self) -> dict[str, CalendarState]:
        try:
            calendars = await self.client.async_get_calendars()
        except ICloudAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except ICloudError as err:
            raise UpdateFailed(str(err)) from err
        self.all_calendars = calendars

        wanted = set(self.config_entry.options.get(CONF_CALENDARS) or [])
        previous = self.data or {}
        result: dict[str, CalendarState] = {}
        for info in calendars:
            if wanted and info.key not in wanted:
                continue
            old = previous.get(info.key)
            if old is not None and info.ctag and old.info.ctag == info.ctag:
                result[info.key] = dataclasses.replace(old, info=info)
                continue
            try:
                resources = await self.client.async_get_resources(info.url)
            except ICloudAuthError as err:
                raise ConfigEntryAuthFailed(str(err)) from err
            except ICloudError as err:
                _LOGGER.warning("Could not read calendar %s: %s", info.name, err)
                if old is not None:
                    result[info.key] = dataclasses.replace(old, info=info)
                continue
            by_url, parsed, uids = await self.hass.async_add_executor_job(
                _parse_resources, resources
            )
            result[info.key] = CalendarState(info, by_url, parsed, uids, [])
        # What is "next" changes with the clock even when nothing on the server did.
        for state in result.values():
            state.upcoming = await self.hass.async_add_executor_job(compute_upcoming, state.parsed)
        return result

    async def async_events_between(self, key: str, start: Any, end: Any) -> list[CalendarEvent]:
        """Every occurrence in [start, end) of one calendar, expanded from the local copy."""
        state = (self.data or {}).get(key)
        if state is None:
            return []

        def _expand() -> list[CalendarEvent]:
            events: list[CalendarEvent] = []
            for calendar in list(state.parsed.values()):
                events.extend(ics.occurrences(calendar, start, end))
            events.sort(key=lambda event: event.start_datetime_local)
            return events

        return await self.hass.async_add_executor_job(_expand)

    # --- writing ------------------------------------------------------------------------------

    def _lock(self, key: str) -> asyncio.Lock:
        return self._locks.setdefault(key, asyncio.Lock())

    def _writable(self, key: str) -> CalendarState:
        state = (self.data or {}).get(key)
        if state is None:
            raise HomeAssistantError("The calendar is not available right now")
        if not state.info.can_write:
            raise HomeAssistantError(
                "This calendar is shared with you as read-only and cannot be changed"
            )
        return state

    async def _write(self, key: str, action: Any) -> None:
        """Run a change, turn server errors into messages, and bring the local copy up to date."""
        try:
            await action()
        except ICloudConflictError as err:
            await self.async_request_refresh()
            raise HomeAssistantError(
                "The event was changed on another device. It has been reloaded: try again."
            ) from err
        except ICloudNotFoundError as err:
            await self.async_request_refresh()
            raise HomeAssistantError("The event no longer exists.") from err
        except ICloudPermissionError as err:
            raise HomeAssistantError(
                "iCloud refused the change: you may only read this calendar."
            ) from err
        except ICloudError as err:
            raise HomeAssistantError(f"iCloud could not save the change: {err}") from err

    async def _reload_resources(self, key: str, changed: list[str], removed: list[str]) -> None:
        """Fetch the files that changed (and drop those that are gone) without a full download."""
        state = self.data[key]
        resources = dict(state.resources)
        for url in removed:
            resources.pop(url, None)
        for url in changed:
            resources[url] = await self.client.async_get_resource(url)
        by_url, parsed, uids = await self.hass.async_add_executor_job(
            _parse_resources, list(resources.values())
        )
        # The server's own change counter moved too; leave ours stale on purpose so the next
        # check downloads the calendar again and also picks up edits from other devices.
        new_state = CalendarState(state.info, by_url, parsed, uids, [])
        new_state.upcoming = await self.hass.async_add_executor_job(compute_upcoming, parsed)
        self.async_set_updated_data({**self.data, key: new_state})

    def _resource_for(self, state: CalendarState, uid: str) -> Resource:
        url = state.uids.get(uid)
        if url is None or url not in state.resources:
            raise HomeAssistantError("The event was not found. Reload the calendar and try again.")
        return state.resources[url]

    async def async_create_event(self, key: str, fields: dict[str, Any]) -> None:
        state = self._writable(key)
        uid, text = ics.new_event(fields)
        url = f"{state.info.url}{uid}.ics"

        async def action() -> None:
            await self.client.async_put(url, text, create=True)
            await self._reload_resources(key, [url], [])

        async with self._lock(key):
            await self._write(key, action)
        self._expire_ctag(key)

    async def async_delete_event(
        self, key: str, uid: str, recurrence_id: str | None, recurrence_range: str | None
    ) -> None:
        state = self._writable(key)
        resource = self._resource_for(state, uid)
        calendar = ics.parse(resource.ics)
        if calendar is None:
            raise HomeAssistantError("The event could not be read")
        whole = ics.delete_event(calendar, recurrence_id, recurrence_range)

        async def action() -> None:
            if whole:
                await self.client.async_delete(resource.url, etag=resource.etag or None)
                await self._reload_resources(key, [], [resource.url])
            else:
                await self.client.async_put(
                    resource.url, ics.serialise(calendar), etag=resource.etag or None
                )
                await self._reload_resources(key, [resource.url], [])

        async with self._lock(key):
            await self._write(key, action)
        self._expire_ctag(key)

    async def async_update_event(
        self,
        key: str,
        uid: str,
        fields: dict[str, Any],
        recurrence_id: str | None,
        recurrence_range: str | None,
    ) -> None:
        state = self._writable(key)
        resource = self._resource_for(state, uid)
        calendar = ics.parse(resource.ics)
        if calendar is None:
            raise HomeAssistantError("The event could not be read")
        successor = ics.update_event(calendar, fields, recurrence_id, recurrence_range)

        async def action() -> None:
            changed = [resource.url]
            await self.client.async_put(
                resource.url, ics.serialise(calendar), etag=resource.etag or None
            )
            if successor is not None:
                new_url = f"{state.info.url}{ics.calendar_uid(successor)}.ics"
                await self.client.async_put(new_url, ics.serialise(successor), create=True)
                changed.append(new_url)
            await self._reload_resources(key, changed, [])

        async with self._lock(key):
            await self._write(key, action)
        self._expire_ctag(key)

    def _expire_ctag(self, key: str) -> None:
        """Forget the server's change counter so the next check re-downloads this calendar."""
        if self.data and key in self.data:
            state = self.data[key]
            state.info = dataclasses.replace(state.info, ctag=None)
