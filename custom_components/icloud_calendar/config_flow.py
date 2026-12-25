"""Set up iCloud Calendar with an Apple ID and an app-specific password."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import probatio
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.core import callback
from homeassistant.helpers import selector
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .client import ICloudAuthError, ICloudClient, ICloudError
from .const import (
    CALDAV_URL,
    CONF_APP_PASSWORD,
    CONF_APPLE_ID,
    CONF_CALENDARS,
    CONF_PROFILES,
    CONF_SCAN_INTERVAL,
    CONF_SERVER,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    KIND_CATEGORY,
    KIND_PERSON,
    MAX_SCAN_INTERVAL,
    MIN_SCAN_INTERVAL,
    PROFILE_COLOR,
    PROFILE_DEFAULT_NEW,
    PROFILE_ICON,
    PROFILE_KIND,
    PROFILE_NAME,
    PROFILE_PICTURE,
)

CONF_CALENDAR_PICK = "calendar"


def _password() -> Any:
    return selector.TextSelector(
        selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
    )


def _interval() -> Any:
    return selector.NumberSelector(
        selector.NumberSelectorConfig(
            min=MIN_SCAN_INTERVAL,
            max=MAX_SCAN_INTERVAL,
            step=10,
            mode=selector.NumberSelectorMode.BOX,
            unit_of_measurement="s",
        )
    )


async def _check_login(hass: Any, server: str, apple_id: str, password: str) -> str | None:
    """Try the login. Returns an error key, or None when it works."""
    client = ICloudClient(async_get_clientsession(hass), apple_id, password, server)
    try:
        await client.async_get_calendars()
    except ICloudAuthError:
        return "invalid_auth"
    except ICloudError:
        return "cannot_connect"
    return None


class ICloudCalendarConfigFlow(ConfigFlow, domain=DOMAIN):
    """One entry per Apple ID."""

    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            apple_id = user_input[CONF_APPLE_ID].strip().lower()
            error = await _check_login(
                self.hass, CALDAV_URL, apple_id, user_input[CONF_APP_PASSWORD].strip()
            )
            if error is None:
                await self.async_set_unique_id(apple_id)
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=apple_id,
                    data={
                        CONF_APPLE_ID: apple_id,
                        CONF_APP_PASSWORD: user_input[CONF_APP_PASSWORD].strip(),
                        CONF_SERVER: CALDAV_URL,
                    },
                )
            errors["base"] = error
        schema = probatio.Schema(
            {
                probatio.Required(CONF_APPLE_ID): selector.TextSelector(
                    selector.TextSelectorConfig(type=selector.TextSelectorType.EMAIL)
                ),
                probatio.Required(CONF_APP_PASSWORD): _password(),
            }
        )
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(schema, user_input or {}),
            errors=errors,
        )

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            password = user_input[CONF_APP_PASSWORD].strip()
            error = await _check_login(
                self.hass,
                entry.data.get(CONF_SERVER, CALDAV_URL),
                entry.data[CONF_APPLE_ID],
                password,
            )
            if error is None:
                return self.async_update_reload_and_abort(
                    entry, data_updates={CONF_APP_PASSWORD: password}
                )
            errors["base"] = error
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=probatio.Schema({probatio.Required(CONF_APP_PASSWORD): _password()}),
            description_placeholders={"apple_id": entry.data[CONF_APPLE_ID]},
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return ICloudCalendarOptionsFlow()


def _hex_to_rgb(value: str | None) -> list[int] | None:
    if not value:
        return None
    return [int(value[i : i + 2], 16) for i in (1, 3, 5)]


def _rgb_to_hex(value: list[int]) -> str:
    return "#{:02X}{:02X}{:02X}".format(*(int(v) for v in value))


class ICloudCalendarOptionsFlow(OptionsFlow):
    """Check interval and calendars to show, and what each calendar is (person or category)."""

    def __init__(self) -> None:
        self._options: dict[str, Any] | None = None
        self._calendar: str | None = None

    @property
    def _working(self) -> dict[str, Any]:
        """The options as they will be saved; changes pile up until the flow is finished."""
        if self._options is None:
            self._options = dict(self.config_entry.options)
        return self._options

    def _calendars(self) -> list[Any]:
        coordinator = getattr(self.config_entry, "runtime_data", None)
        return list(coordinator.all_calendars) if coordinator is not None else []

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        menu = ["general"]
        if self._calendars():
            menu.append("profiles")
        return self.async_show_menu(step_id="init", menu_options=menu)

    async def async_step_general(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            options = self._working
            options[CONF_SCAN_INTERVAL] = int(user_input[CONF_SCAN_INTERVAL])
            options[CONF_CALENDARS] = user_input.get(CONF_CALENDARS, [])
            return self.async_create_entry(data=options)
        fields: dict[Any, Any] = {probatio.Required(CONF_SCAN_INTERVAL): _interval()}
        if calendars := self._calendars():
            fields[probatio.Optional(CONF_CALENDARS)] = selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=[
                        selector.SelectOptionDict(value=info.key, label=info.name)
                        for info in calendars
                    ],
                    multiple=True,
                    mode=selector.SelectSelectorMode.LIST,
                )
            )
        suggested = {CONF_SCAN_INTERVAL: DEFAULT_SCAN_INTERVAL, **self._working}
        return self.async_show_form(
            step_id="general",
            data_schema=self.add_suggested_values_to_schema(probatio.Schema(fields), suggested),
        )

    async def async_step_profiles(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Pick a calendar to set up; submitting with nothing picked saves everything."""
        if user_input is not None:
            if not (key := user_input.get(CONF_CALENDAR_PICK)):
                return self.async_create_entry(data=self._working)
            self._calendar = key
            return await self.async_step_profile()
        profiles = self._working.get(CONF_PROFILES, {})
        schema = probatio.Schema(
            {
                probatio.Optional(CONF_CALENDAR_PICK): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=[
                            selector.SelectOptionDict(
                                value=info.key,
                                label=(
                                    f"{info.name} ({profiles[info.key][PROFILE_KIND]})"
                                    if info.key in profiles
                                    else info.name
                                ),
                            )
                            for info in self._calendars()
                        ],
                        mode=selector.SelectSelectorMode.DROPDOWN,
                    )
                )
            }
        )
        return self.async_show_form(step_id="profiles", data_schema=schema)

    async def async_step_profile(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        info = next((c for c in self._calendars() if c.key == self._calendar), None)
        if info is None:
            return await self.async_step_profiles()
        profiles = dict(self._working.get(CONF_PROFILES, {}))
        current = profiles.get(info.key, {})
        errors: dict[str, str] = {}
        if user_input is not None:
            picture = (user_input.get(PROFILE_PICTURE) or "").strip()
            if picture and not picture.startswith(("/", "http://", "https://")):
                errors[PROFILE_PICTURE] = "invalid_picture"
            else:
                profile: dict[str, Any] = {PROFILE_KIND: user_input[PROFILE_KIND]}
                if name := (user_input.get(PROFILE_NAME) or "").strip():
                    profile[PROFILE_NAME] = name
                if color := user_input.get(PROFILE_COLOR):
                    profile[PROFILE_COLOR] = _rgb_to_hex(color)
                if icon := user_input.get(PROFILE_ICON):
                    profile[PROFILE_ICON] = icon
                if picture:
                    profile[PROFILE_PICTURE] = picture
                if user_input.get(PROFILE_DEFAULT_NEW):
                    profile[PROFILE_DEFAULT_NEW] = True
                profiles[info.key] = profile
                self._working[CONF_PROFILES] = profiles
                return await self.async_step_profiles()
        fields: dict[Any, Any] = {
            probatio.Required(PROFILE_KIND, default=KIND_PERSON): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=[KIND_PERSON, KIND_CATEGORY],
                    translation_key="calendar_kind",
                    mode=selector.SelectSelectorMode.LIST,
                )
            ),
            probatio.Optional(PROFILE_NAME): selector.TextSelector(),
            probatio.Optional(PROFILE_COLOR): selector.ColorRGBSelector(),
            probatio.Optional(PROFILE_ICON): selector.IconSelector(),
            probatio.Optional(PROFILE_PICTURE): selector.TextSelector(),
            probatio.Optional(PROFILE_DEFAULT_NEW, default=False): selector.BooleanSelector(),
        }
        suggested = {
            **current,
            PROFILE_COLOR: _hex_to_rgb(current.get(PROFILE_COLOR)),
            **(user_input or {}),
        }
        return self.async_show_form(
            step_id="profile",
            data_schema=self.add_suggested_values_to_schema(probatio.Schema(fields), suggested),
            description_placeholders={"calendar": info.name, "icloud_color": info.color or "-"},
            errors=errors,
        )
