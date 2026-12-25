"""A small async CalDAV client that speaks to iCloud (and to any server with the same basics)."""

from __future__ import annotations

import base64
import logging
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from urllib.parse import urljoin, urlsplit
from xml.etree import ElementTree as ET

import aiohttp

from .const import CALDAV_URL, HISTORY_DAYS

_LOGGER = logging.getLogger(__name__)

NS_D = "DAV:"
NS_C = "urn:ietf:params:xml:ns:caldav"
NS_CS = "http://calendarserver.org/ns/"
NS_IC = "http://apple.com/ns/ical/"

_XML_HEAD = '<?xml version="1.0" encoding="utf-8"?>'
_NAMESPACES = f'xmlns:d="{NS_D}" xmlns:c="{NS_C}" xmlns:cs="{NS_CS}" xmlns:ic="{NS_IC}"'
_XML_HEADERS = {"Content-Type": "application/xml; charset=utf-8"}
_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}([0-9a-fA-F]{2})?$")
_REDIRECTS = (301, 302, 307, 308)


class ICloudError(Exception):
    """Something went wrong talking to the calendar server."""


class ICloudAuthError(ICloudError):
    """Wrong Apple ID or app-specific password."""


class ICloudPermissionError(ICloudError):
    """The account may not change this calendar (a read-only shared calendar)."""


class ICloudConflictError(ICloudError):
    """The event was changed somewhere else since it was read."""


class ICloudNotFoundError(ICloudError):
    """The calendar or event does not exist any more."""


def _q(namespace: str, name: str) -> str:
    return f"{{{namespace}}}{name}"


@dataclass(frozen=True)
class CalendarInfo:
    """One calendar in the account."""

    url: str
    name: str
    color: str | None
    ctag: str | None
    can_write: bool

    @property
    def key(self) -> str:
        """The path, which stays the same even if iCloud moves the account to another server."""
        return urlsplit(self.url).path


@dataclass(frozen=True)
class Resource:
    """One `.ics` file on the server: a series (or single event) with all its changes."""

    url: str
    etag: str
    ics: str


def _normalise_color(value: str | None) -> str | None:
    if value and _COLOR_RE.match(value.strip()):
        return value.strip()[:7].upper()
    return None


def _parse_multistatus(text: str) -> list[tuple[str, dict[str, ET.Element]]]:
    """Return (href, properties that the server answered with status 200) per response."""
    try:
        root = ET.fromstring(text)
    except ET.ParseError as err:
        raise ICloudError("The server sent something that is not valid XML") from err
    out: list[tuple[str, dict[str, ET.Element]]] = []
    for response in root.iter(_q(NS_D, "response")):
        href = (response.findtext(_q(NS_D, "href")) or "").strip()
        props: dict[str, ET.Element] = {}
        for propstat in response.findall(_q(NS_D, "propstat")):
            status = propstat.findtext(_q(NS_D, "status")) or ""
            if "200" not in status.split():
                continue
            prop = propstat.find(_q(NS_D, "prop"))
            if prop is not None:
                for child in prop:
                    props[child.tag] = child
        out.append((href, props))
    return out


class ICloudClient:
    """CalDAV over aiohttp with Apple ID + app-specific password."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        apple_id: str,
        app_password: str,
        server: str = CALDAV_URL,
    ) -> None:
        self._session = session
        token = base64.b64encode(f"{apple_id}:{app_password}".encode()).decode()
        self._auth = f"Basic {token}"
        self._server = server.rstrip("/")
        self._server_host = urlsplit(self._server).hostname
        self._home: str | None = None

    # --- plumbing -----------------------------------------------------------------------------

    def _trusted(self, url: str) -> bool:
        """The password is only ever sent to the configured server and Apple's own hosts."""
        parts = urlsplit(url)
        host = parts.hostname or ""
        return host == self._server_host or (
            parts.scheme == "https" and host.endswith(".icloud.com")
        )

    async def _request(
        self,
        method: str,
        url: str,
        *,
        body: str | None = None,
        headers: dict[str, str] | None = None,
        ok: tuple[int, ...] = (200, 201, 204, 207),
    ) -> tuple[int, aiohttp.typedefs.LooseHeaders, str]:
        request_headers = {"Authorization": self._auth, **(headers or {})}
        data = body.encode() if body is not None else None
        for _ in range(6):
            if not self._trusted(url):
                raise ICloudError("The server redirected to an address that is not trusted")
            try:
                async with self._session.request(
                    method,
                    url,
                    data=data,
                    headers=request_headers,
                    allow_redirects=False,
                    timeout=aiohttp.ClientTimeout(total=60),
                ) as response:
                    if response.status in _REDIRECTS:
                        location = response.headers.get("Location")
                        if not location:
                            raise ICloudError("The server sent a redirect without an address")
                        url = urljoin(url, location)
                        continue
                    text = await response.text()
                    status, response_headers = response.status, response.headers
            except (aiohttp.ClientError, TimeoutError) as err:
                raise ICloudError(f"Cannot reach the calendar server: {err}") from err
            if status in ok:
                return status, response_headers, text
            if status == 401:
                raise ICloudAuthError("Apple ID or app-specific password was refused")
            if status == 403:
                raise ICloudPermissionError("This account may not change that calendar")
            if status == 404:
                raise ICloudNotFoundError(f"{method} {url} was not found")
            if status in (409, 412):
                raise ICloudConflictError("The event was changed somewhere else")
            raise ICloudError(f"{method} answered {status}")
        raise ICloudError("Too many redirects")

    # --- discovery ----------------------------------------------------------------------------

    async def async_discover_home(self) -> str:
        """Find the URL that holds all of the account's calendars."""
        if self._home:
            return self._home
        body = (
            f"{_XML_HEAD}<d:propfind {_NAMESPACES}><d:prop>"
            "<d:current-user-principal/></d:prop></d:propfind>"
        )
        root_url = f"{self._server}/"
        _, _, text = await self._request(
            "PROPFIND", root_url, body=body, headers={**_XML_HEADERS, "Depth": "0"}
        )
        principal = None
        for _href, props in _parse_multistatus(text):
            node = props.get(_q(NS_D, "current-user-principal"))
            if node is not None and (href := node.findtext(_q(NS_D, "href"))):
                principal = urljoin(root_url, href.strip())
        if principal is None:
            raise ICloudError("The server did not tell who the user is")
        body = (
            f"{_XML_HEAD}<d:propfind {_NAMESPACES}><d:prop>"
            "<c:calendar-home-set/></d:prop></d:propfind>"
        )
        _, _, text = await self._request(
            "PROPFIND", principal, body=body, headers={**_XML_HEADERS, "Depth": "0"}
        )
        for _href, props in _parse_multistatus(text):
            node = props.get(_q(NS_C, "calendar-home-set"))
            if node is not None and (href := node.findtext(_q(NS_D, "href"))):
                self._home = urljoin(principal, href.strip())
                return self._home
        raise ICloudError("The server did not tell where the calendars are")

    async def async_get_calendars(self) -> list[CalendarInfo]:
        """All calendars with events (not reminder lists), including the ones shared with you."""
        home = await self.async_discover_home()
        body = (
            f"{_XML_HEAD}<d:propfind {_NAMESPACES}><d:prop>"
            "<d:resourcetype/><d:displayname/><ic:calendar-color/><cs:getctag/>"
            "<c:supported-calendar-component-set/><d:current-user-privilege-set/>"
            "</d:prop></d:propfind>"
        )
        _, _, text = await self._request(
            "PROPFIND", home, body=body, headers={**_XML_HEADERS, "Depth": "1"}
        )
        calendars: list[CalendarInfo] = []
        for href, props in _parse_multistatus(text):
            kind = props.get(_q(NS_D, "resourcetype"))
            if kind is None or kind.find(_q(NS_C, "calendar")) is None:
                continue
            components = props.get(_q(NS_C, "supported-calendar-component-set"))
            if (
                components is not None
                and len(components)
                and not any(c.get("name") == "VEVENT" for c in components)
            ):
                continue
            name_node = props.get(_q(NS_D, "displayname"))
            color_node = props.get(_q(NS_IC, "calendar-color"))
            ctag_node = props.get(_q(NS_CS, "getctag"))
            privileges = props.get(_q(NS_D, "current-user-privilege-set"))
            can_write = True
            if privileges is not None:
                granted = {child.tag for privilege in privileges for child in privilege}
                can_write = bool(
                    granted & {_q(NS_D, "write-content"), _q(NS_D, "write"), _q(NS_D, "all")}
                )
            calendars.append(
                CalendarInfo(
                    url=urljoin(home, href),
                    name=((name_node.text or "").strip() if name_node is not None else "")
                    or "Calendar",
                    color=_normalise_color(color_node.text if color_node is not None else None),
                    ctag=(ctag_node.text or "").strip() if ctag_node is not None else None,
                    can_write=can_write,
                )
            )
        return calendars

    # --- events -------------------------------------------------------------------------------

    async def async_get_resources(self, calendar_url: str) -> list[Resource]:
        """Download every event file in a calendar (back to HISTORY_DAYS ago)."""
        start = (datetime.now(UTC) - timedelta(days=HISTORY_DAYS)).strftime("%Y%m%dT%H%M%SZ")
        body = (
            f"{_XML_HEAD}<c:calendar-query {_NAMESPACES}><d:prop><d:getetag/>"
            "<c:calendar-data/></d:prop><c:filter>"
            '<c:comp-filter name="VCALENDAR"><c:comp-filter name="VEVENT">'
            f'<c:time-range start="{start}"/></c:comp-filter></c:comp-filter>'
            "</c:filter></c:calendar-query>"
        )
        _, _, text = await self._request(
            "REPORT", calendar_url, body=body, headers={**_XML_HEADERS, "Depth": "1"}
        )
        resources: list[Resource] = []
        for href, props in _parse_multistatus(text):
            data = props.get(_q(NS_C, "calendar-data"))
            if data is None or not (data.text or "").strip():
                continue
            etag_node = props.get(_q(NS_D, "getetag"))
            resources.append(
                Resource(
                    url=urljoin(calendar_url, href),
                    etag=(etag_node.text or "").strip() if etag_node is not None else "",
                    ics=data.text or "",
                )
            )
        return resources

    async def async_get_resource(self, url: str) -> Resource:
        _, headers, text = await self._request("GET", url, ok=(200,))
        return Resource(url=url, etag=str(headers.get("ETag", "")), ics=text)

    async def async_put(
        self, url: str, ics: str, *, etag: str | None = None, create: bool = False
    ) -> None:
        """Create a new event file, or replace one (only if it is still the version we read)."""
        headers = {"Content-Type": "text/calendar; charset=utf-8"}
        if create:
            headers["If-None-Match"] = "*"
        elif etag:
            headers["If-Match"] = etag
        await self._request("PUT", url, body=ics, headers=headers, ok=(200, 201, 204))

    async def async_delete(self, url: str, *, etag: str | None = None) -> None:
        headers = {"If-Match": etag} if etag else {}
        await self._request("DELETE", url, headers=headers, ok=(200, 202, 204))
