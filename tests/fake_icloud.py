"""A tiny stand-in for iCloud's CalDAV server, good enough to exercise the integration."""

from __future__ import annotations

import base64
import re
from dataclasses import dataclass, field
from xml.sax.saxutils import escape

from aiohttp import web

PRINCIPAL = "/1234567/principal/"
HOME = "/1234567/calendars/"


@dataclass
class FakeCalendar:
    slug: str
    name: str
    color: str = "#FF2968FF"
    writable: bool = True
    components: tuple[str, ...] = ("VEVENT",)
    ctag: int = 1
    events: dict[str, tuple[str, str]] = field(default_factory=dict)  # file -> (etag, ics)

    @property
    def path(self) -> str:
        return f"{HOME}{self.slug}/"


def wrap(*components: str) -> str:
    body = "\r\n".join(components)
    return f"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//Fake//EN\r\n{body}\r\nEND:VCALENDAR\r\n"


def vevent(uid: str, summary: str, *lines: str) -> str:
    rows = [f"UID:{uid}", f"SUMMARY:{summary}", "DTSTAMP:20261201T000000Z", *lines]
    return "BEGIN:VEVENT\r\n" + "\r\n".join(rows) + "\r\nEND:VEVENT"


class FakeICloud:
    def __init__(self) -> None:
        self.apple_id = "family@example.com"
        self.password = "abcd-efgh-ijkl-mnop"
        self.calendars: dict[str, FakeCalendar] = {}
        self.log: list[tuple[str, str]] = []
        self._etag = 0
        self._runner: web.AppRunner | None = None
        self.port = 0

    # --- test helpers -------------------------------------------------------------------------

    def add_calendar(self, slug: str, name: str, **kwargs) -> FakeCalendar:
        calendar = FakeCalendar(slug, name, **kwargs)
        self.calendars[slug] = calendar
        return calendar

    def put(self, slug: str, uid: str, ics: str) -> None:
        """Change an event "from another device"."""
        calendar = self.calendars[slug]
        self._etag += 1
        calendar.events[f"{uid}.ics"] = (f'"{self._etag}"', ics)
        calendar.ctag += 1

    def remove(self, slug: str, uid: str) -> None:
        calendar = self.calendars[slug]
        calendar.events.pop(f"{uid}.ics", None)
        calendar.ctag += 1

    def ics(self, slug: str, uid: str) -> str:
        return self.calendars[slug].events[f"{uid}.ics"][1]

    def files(self, slug: str) -> list[str]:
        return sorted(self.calendars[slug].events)

    def count(self, method: str) -> int:
        return sum(1 for m, _ in self.log if m == method)

    # --- server -------------------------------------------------------------------------------

    async def start(self) -> str:
        app = web.Application()
        app.router.add_route("*", "/{tail:.*}", self._handle)
        self._runner = web.AppRunner(app)
        await self._runner.setup()
        site = web.TCPSite(self._runner, "127.0.0.1", 0)
        await site.start()
        self.port = self._runner.addresses[0][1]
        return f"http://127.0.0.1:{self.port}"

    async def stop(self) -> None:
        if self._runner:
            await self._runner.cleanup()

    def _authorised(self, request: web.Request) -> bool:
        header = request.headers.get("Authorization", "")
        if not header.startswith("Basic "):
            return False
        sent = base64.b64decode(header[6:]).decode()
        return sent == f"{self.apple_id}:{self.password}"

    @staticmethod
    def _xml(body: str) -> web.Response:
        return web.Response(
            status=207,
            content_type="application/xml",
            text=f'<?xml version="1.0" encoding="utf-8"?>'
            f'<d:multistatus xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav" '
            f'xmlns:cs="http://calendarserver.org/ns/" xmlns:ic="http://apple.com/ns/ical/">'
            f"{body}</d:multistatus>",
        )

    async def _handle(self, request: web.Request) -> web.Response:
        path = request.path
        self.log.append((request.method, path))
        if not self._authorised(request):
            return web.Response(status=401)
        method = request.method
        if method == "PROPFIND":
            return self._propfind(request)
        if method == "REPORT":
            return self._report(path)
        match = re.fullmatch(rf"{re.escape(HOME)}([^/]+)/([^/]+\.ics)", path)
        if not match:
            return web.Response(status=404)
        calendar = self.calendars.get(match.group(1))
        if calendar is None:
            return web.Response(status=404)
        filename = match.group(2)
        if method == "GET":
            if filename not in calendar.events:
                return web.Response(status=404)
            etag, text = calendar.events[filename]
            return web.Response(text=text, headers={"ETag": etag}, content_type="text/calendar")
        if method in ("PUT", "DELETE"):
            if not calendar.writable:
                return web.Response(status=403)
            existing = calendar.events.get(filename)
            if method == "PUT" and request.headers.get("If-None-Match") == "*" and existing:
                return web.Response(status=412)
            if request.headers.get("If-Match") and (
                existing is None or existing[0] != request.headers["If-Match"]
            ):
                return web.Response(status=412)
            if method == "DELETE":
                if existing is None:
                    return web.Response(status=404)
                del calendar.events[filename]
                calendar.ctag += 1
                return web.Response(status=204)
            self._etag += 1
            calendar.events[filename] = (f'"{self._etag}"', (await request.read()).decode())
            calendar.ctag += 1
            return web.Response(
                status=204 if existing else 201, headers={"ETag": f'"{self._etag}"'}
            )
        return web.Response(status=405)

    def _propfind(self, request: web.Request) -> web.Response:
        path = request.path
        if path == "/":
            return self._xml(
                "<d:response><d:href>/</d:href><d:propstat><d:prop><d:current-user-principal>"
                f"<d:href>{PRINCIPAL}</d:href></d:current-user-principal></d:prop>"
                "<d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>"
            )
        if path == PRINCIPAL:
            return self._xml(
                f"<d:response><d:href>{PRINCIPAL}</d:href><d:propstat><d:prop>"
                f"<c:calendar-home-set><d:href>{HOME}</d:href></c:calendar-home-set></d:prop>"
                "<d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>"
            )
        if path == HOME:
            return self._xml("".join(self._calendar_response(c) for c in self.calendars.values()))
        return web.Response(status=404)

    def _calendar_response(self, calendar: FakeCalendar) -> str:
        privileges = "<d:privilege><d:read/></d:privilege>" + (
            "<d:privilege><d:write-content/></d:privilege>" if calendar.writable else ""
        )
        components = "".join(f'<c:comp name="{c}"/>' for c in calendar.components)
        return (
            f"<d:response><d:href>{calendar.path}</d:href><d:propstat><d:prop>"
            "<d:resourcetype><d:collection/><c:calendar/></d:resourcetype>"
            f"<d:displayname>{escape(calendar.name)}</d:displayname>"
            f"<ic:calendar-color>{calendar.color}</ic:calendar-color>"
            f"<cs:getctag>ctag-{calendar.ctag}</cs:getctag>"
            f"<c:supported-calendar-component-set>{components}</c:supported-calendar-component-set>"
            f"<d:current-user-privilege-set>{privileges}</d:current-user-privilege-set>"
            "</d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>"
        )

    def _report(self, path: str) -> web.Response:
        calendar = next((c for c in self.calendars.values() if c.path == path), None)
        if calendar is None:
            return web.Response(status=404)
        rows = "".join(
            f"<d:response><d:href>{calendar.path}{name}</d:href><d:propstat><d:prop>"
            f"<d:getetag>{etag}</d:getetag><c:calendar-data>{escape(text)}</c:calendar-data>"
            "</d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>"
            for name, (etag, text) in sorted(calendar.events.items())
        )
        return self._xml(rows)
