"""One calendar entity per iCloud calendar (own and shared with you)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.calendar import (
    CalendarEntity,
    CalendarEntityFeature,
    CalendarEvent,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from . import ICloudConfigEntry
from .const import (
    CONF_PROFILES,
    KIND_PERSON,
    PROFILE_COLOR,
    PROFILE_DEFAULT_NEW,
    PROFILE_ICON,
    PROFILE_KIND,
    PROFILE_NAME,
    PROFILE_PICTURE,
)
from .coordinator import CalendarState, ICloudCoordinator


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ICloudConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    known: set[str] = set()

    @callback
    def _add_new_calendars() -> None:
        new = [key for key in coordinator.data if key not in known]
        if new:
            known.update(new)
            async_add_entities(ICloudCalendarEntity(coordinator, entry, key) for key in new)

    _add_new_calendars()
    entry.async_on_unload(coordinator.async_add_listener(_add_new_calendars))


class ICloudCalendarEntity(CoordinatorEntity[ICloudCoordinator], CalendarEntity):
    """Reads, creates, edits and deletes events in one iCloud calendar."""

    _attr_has_entity_name = False

    def __init__(self, coordinator: ICloudCoordinator, entry: ICloudConfigEntry, key: str) -> None:
        super().__init__(coordinator)
        self._key = key
        # No device on purpose: with a device Home Assistant prefixes the entity id with the
        # device name, and the dashboards expect plain ids such as calendar.ellen.
        self._attr_unique_id = f"{entry.entry_id}{key}"

    @property
    def _state(self) -> CalendarState | None:
        return (self.coordinator.data or {}).get(self._key)

    @property
    def available(self) -> bool:
        return self._state is not None and super().available

    @property
    def name(self) -> str | None:
        state = self._state
        return state.info.name if state else None

    @property
    def supported_features(self) -> CalendarEntityFeature:
        state = self._state
        if state is None or not state.info.can_write:
            return CalendarEntityFeature(0)
        return (
            CalendarEntityFeature.CREATE_EVENT
            | CalendarEntityFeature.DELETE_EVENT
            | CalendarEntityFeature.UPDATE_EVENT
        )

    @property
    def _profile(self) -> dict[str, Any]:
        """What you chose for this calendar under Configure → Calendar profiles."""
        profiles = self.coordinator.config_entry.options.get(CONF_PROFILES) or {}
        return profiles.get(self._key, {})

    @property
    def icon(self) -> str | None:
        return self._profile.get(PROFILE_ICON)

    @property
    def entity_picture(self) -> str | None:
        return self._profile.get(PROFILE_PICTURE)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        state = self._state
        if state is None:
            return None
        profile = self._profile
        return {
            "kind": profile.get(PROFILE_KIND, KIND_PERSON),
            "display_name": profile.get(PROFILE_NAME) or state.info.name,
            "color": profile.get(PROFILE_COLOR) or state.info.color,
            "default_for_new_events": bool(profile.get(PROFILE_DEFAULT_NEW)),
            "read_only": not state.info.can_write,
        }

    @property
    def event(self) -> CalendarEvent | None:
        """The event that is running now, or else the next one."""
        state = self._state
        if state is None:
            return None
        now = dt_util.now()
        for event in state.upcoming:
            if event.end_datetime_local > now:
                return event
        return None

    async def async_get_events(
        self, hass: HomeAssistant, start_date: Any, end_date: Any
    ) -> list[CalendarEvent]:
        return await self.coordinator.async_events_between(self._key, start_date, end_date)

    async def async_create_event(self, **kwargs: Any) -> None:
        await self.coordinator.async_create_event(self._key, kwargs)

    async def async_delete_event(
        self,
        uid: str,
        recurrence_id: str | None = None,
        recurrence_range: str | None = None,
    ) -> None:
        await self.coordinator.async_delete_event(self._key, uid, recurrence_id, recurrence_range)

    async def async_update_event(
        self,
        uid: str,
        event: dict[str, Any],
        recurrence_id: str | None = None,
        recurrence_range: str | None = None,
    ) -> None:
        await self.coordinator.async_update_event(
            self._key, uid, event, recurrence_id, recurrence_range
        )
