"""Run against a real Home Assistant in Docker, with a fake iCloud server. Nothing real is touched."""

import sys
import tempfile
import unittest
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

import aiohttp

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from custom_components.icloud_calendar import config_flow, ics
from custom_components.icloud_calendar.const import DOMAIN
from fake_icloud import HOME, FakeICloud, vevent, wrap
from homeassistant import bootstrap, loader
from homeassistant.auth.const import GROUP_ID_ADMIN
from homeassistant.components.calendar.const import DATA_COMPONENT as CALENDAR_DATA
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util
from icalendar import Calendar

TZ = ZoneInfo("Europe/Copenhagen")
BASE_URL = "http://127.0.0.1:18123"
MARCH = (datetime(2027, 3, 1, tzinfo=TZ), datetime(2027, 4, 1, tzinfo=TZ))
CPH = "TZID=Europe/Copenhagen"


def at(day, hour=0, minute=0, month=3):
    return datetime(2027, month, day, hour, minute, tzinfo=TZ)


def seed(server: FakeICloud) -> None:
    server.add_calendar("ellen", "Ellen")
    server.add_calendar("familie", "Familie", color="#1BADF8FF")
    server.add_calendar("astrid", "Astrid", color="#63DA38FF", writable=False)
    server.add_calendar("reminders", "Påmindelser", components=("VTODO",))
    server.put(
        "ellen",
        "dentist",
        wrap(
            vevent(
                "dentist",
                "Tandlæge",
                f"DTSTART;{CPH}:20270310T100000",
                f"DTEND;{CPH}:20270310T110000",
                "DESCRIPTION:Bring kort",
                "BEGIN:VALARM\r\nACTION:DISPLAY\r\nTRIGGER:-PT15M\r\nDESCRIPTION:Alarm\r\nEND:VALARM",
            )
        ),
    )
    server.put(
        "ellen",
        "holiday",
        wrap(
            vevent("holiday", "Ferie", "DTSTART;VALUE=DATE:20270315", "DTEND;VALUE=DATE:20270318")
        ),
    )
    server.put(
        "ellen",
        "swim",
        wrap(
            vevent(
                "swim",
                "Svømning",
                f"DTSTART;{CPH}:20270302T160000",
                f"DTEND;{CPH}:20270302T170000",
                "RRULE:FREQ=WEEKLY;BYDAY=TU",
            )
        ),
    )
    server.put(
        "ellen",
        "course",
        wrap(
            vevent(
                "course",
                "Kursus",
                f"DTSTART;{CPH}:20270303T090000",
                f"DTEND;{CPH}:20270303T100000",
                "RRULE:FREQ=WEEKLY;COUNT=4;BYDAY=WE",
            )
        ),
    )
    server.put(
        "astrid",
        "school",
        wrap(
            vevent(
                "school", "Skole", f"DTSTART;{CPH}:20270304T080000", f"DTEND;{CPH}:20270304T140000"
            )
        ),
    )


class HaCase(unittest.IsolatedAsyncioTestCase):
    """A real Home Assistant (frontend, HTTP, calendar, auth, storage) plus a fake iCloud."""

    async def asyncSetUp(self):
        self.server = FakeICloud()
        seed(self.server)
        url = await self.server.start()
        patcher = patch.object(config_flow, "CALDAV_URL", url)
        patcher.start()
        self.addCleanup(patcher.stop)

        self.temp = tempfile.TemporaryDirectory()
        self.hass = HomeAssistant(self.temp.name)
        self.hass.loop.set_debug(False)
        loader.async_setup(self.hass)
        config = {
            "homeassistant": {
                "name": "Test",
                "time_zone": "Europe/Copenhagen",
                "latitude": 55.0,
                "longitude": 12.0,
                "elevation": 0,
                "unit_system": "metric",
                "country": "DK",
            },
            "persistent_notification": {},
            "calendar": {},
            "frontend": {},
            "http": {"server_port": 18123},
        }
        self.assertIsNotNone(await bootstrap.async_from_config_dict(config, self.hass))
        await self.hass.async_start()
        await self.hass.async_block_till_done()
        owner = await self.hass.auth.async_create_user("Owner", group_ids=[GROUP_ID_ADMIN])
        refresh = await self.hass.auth.async_create_refresh_token(owner, "http://127.0.0.1/")
        self.token = self.hass.auth.async_create_access_token(refresh)

    async def asyncTearDown(self):
        await self.hass.async_stop()
        await self.server.stop()
        self.temp.cleanup()

    # --- helpers ------------------------------------------------------------------------------

    async def add_account(self, password=None, flow_id=None):
        if flow_id is None:
            result = await self.hass.config_entries.flow.async_init(
                DOMAIN, context={"source": "user"}
            )
            self.assertEqual(result["step_id"], "user")
            flow_id = result["flow_id"]
        result = await self.hass.config_entries.flow.async_configure(
            flow_id,
            {"apple_id": "Family@Example.com", "app_password": password or self.server.password},
        )
        if result["type"] == "create_entry":
            self.entry = result["result"]
            await self.hass.async_block_till_done()
        return result

    async def ready(self):
        result = await self.add_account()
        self.assertEqual(result["type"], "create_entry")
        return self.entry

    def entity(self, entity_id):
        return self.hass.data[CALENDAR_DATA].get_entity(entity_id)

    async def events(self, entity_id, window=MARCH):
        return await self.entity(entity_id).async_get_events(self.hass, *window)

    async def ws(self, message):
        async with aiohttp.ClientSession() as session:
            async with session.ws_connect(f"{BASE_URL}/api/websocket") as ws:
                self.assertEqual((await ws.receive_json())["type"], "auth_required")
                await ws.send_json({"type": "auth", "access_token": self.token})
                self.assertEqual((await ws.receive_json())["type"], "auth_ok")
                await ws.send_json({"id": 1, **message})
                return await ws.receive_json()

    async def ws_ok(self, message):
        reply = await self.ws(message)
        self.assertTrue(reply["success"], reply)
        await self.hass.async_block_till_done()
        return reply

    def server_events(self, slug):
        """Every VEVENT on the fake server for one calendar, with its file name."""
        found = []
        for name in self.server.files(slug):
            for component in Calendar.from_ical(self.server.ics(slug, name[:-4])).walk("VEVENT"):
                found.append((name, component))
        return found

    @staticmethod
    def titles(events):
        return sorted((e.start_datetime_local, e.summary) for e in events)


class LoginTests(HaCase):
    async def test_wrong_password_is_refused_and_right_one_creates_the_account(self):
        result = await self.add_account("not-the-password")
        self.assertEqual(result["type"], "form")
        self.assertEqual(result["errors"], {"base": "invalid_auth"})
        result = await self.add_account(flow_id=result["flow_id"])
        self.assertEqual(result["type"], "create_entry")
        self.assertEqual(result["title"], "family@example.com")
        self.assertEqual(self.entry.state, ConfigEntryState.LOADED)

    async def test_same_account_cannot_be_added_twice(self):
        await self.ready()
        result = await self.add_account()
        self.assertEqual(result["type"], "abort")
        self.assertEqual(result["reason"], "already_configured")

    async def test_unreachable_server_gives_a_connection_error(self):
        await self.server.stop()
        result = await self.add_account()
        self.assertEqual(result["errors"], {"base": "cannot_connect"})

    async def test_password_is_only_ever_sent_to_the_configured_server(self):
        await self.ready()
        client = self.entry.runtime_data.client
        self.assertTrue(client._trusted(f"{config_flow.CALDAV_URL}/x"))
        self.assertTrue(client._trusted("https://p12-caldav.icloud.com/1/calendars/"))
        self.assertFalse(client._trusted("http://p12-caldav.icloud.com/1/calendars/"))
        self.assertFalse(client._trusted("https://evil.example.com/"))
        self.assertFalse(client._trusted("https://caldav.icloud.com.evil.example.com/"))


class ReadingTests(HaCase):
    async def test_every_event_calendar_becomes_an_entity_and_reminder_lists_do_not(self):
        await self.ready()
        states = {s.entity_id: s for s in self.hass.states.async_all("calendar")}
        self.assertEqual(sorted(states), ["calendar.astrid", "calendar.ellen", "calendar.familie"])
        self.assertEqual(states["calendar.ellen"].name, "Ellen")
        self.assertEqual(states["calendar.ellen"].attributes["color"], "#FF2968")
        self.assertEqual(states["calendar.familie"].attributes["color"], "#1BADF8")
        self.assertFalse(states["calendar.ellen"].attributes["read_only"])
        self.assertTrue(states["calendar.astrid"].attributes["read_only"])
        self.assertEqual(states["calendar.ellen"].attributes["supported_features"], 7)
        self.assertEqual(states["calendar.astrid"].attributes["supported_features"], 0)

    async def test_series_all_day_events_and_summer_time(self):
        await self.ready()
        events = await self.events("calendar.ellen")
        names = [e.summary for e in sorted(events, key=lambda e: e.start_datetime_local)]
        self.assertEqual(names.count("Svømning"), 5, names)  # Tuesdays 2, 9, 16, 23 and 30 March
        self.assertEqual(names.count("Kursus"), 4)
        self.assertEqual(names.count("Tandlæge"), 1)
        holiday = next(e for e in events if e.summary == "Ferie")
        self.assertEqual((holiday.start, holiday.end), (date(2027, 3, 15), date(2027, 3, 18)))
        self.assertTrue(holiday.all_day)
        swims = sorted((e for e in events if e.summary == "Svømning"), key=lambda e: e.start)
        # Clocks go forward on 28 March: 16:00 stays 16:00 on the wall.
        self.assertEqual(swims[0].start_datetime_local.hour, 16)
        self.assertEqual(swims[-1].start_datetime_local.hour, 16)
        self.assertEqual(swims[-1].start.utcoffset(), timedelta(hours=2))
        self.assertEqual(swims[0].start.utcoffset(), timedelta(hours=1))
        self.assertEqual(swims[0].rrule, "FREQ=WEEKLY;BYDAY=TU")
        self.assertEqual(swims[1].recurrence_id, "20270309T150000Z")
        dentist = next(e for e in events if e.summary == "Tandlæge")
        self.assertIsNone(dentist.recurrence_id)
        self.assertEqual(dentist.description, "Bring kort")

    async def test_the_rest_api_used_by_dashboards_returns_the_events(self):
        await self.ready()
        async with aiohttp.ClientSession() as session:
            async with session.get(
                f"{BASE_URL}/api/calendars/calendar.ellen",
                params={"start": "2027-03-09T00:00:00+01:00", "end": "2027-03-11T00:00:00+01:00"},
                headers={"Authorization": f"Bearer {self.token}"},
            ) as response:
                self.assertEqual(response.status, 200)
                found = await response.json()
        self.assertEqual(sorted(e["summary"] for e in found), ["Kursus", "Svømning", "Tandlæge"])

    async def test_a_running_event_turns_the_calendar_on(self):
        now = datetime.now(UTC)
        fmt = "%Y%m%dT%H%M%SZ"
        self.server.add_calendar("nu", "Nu")
        self.server.put(
            "nu",
            "now",
            wrap(
                vevent(
                    "now",
                    "Lige nu",
                    f"DTSTART:{(now - timedelta(minutes=30)).strftime(fmt)}",
                    f"DTEND:{(now + timedelta(minutes=30)).strftime(fmt)}",
                )
            ),
        )
        await self.ready()
        state = self.hass.states.get("calendar.nu")
        self.assertEqual(state.state, "on")
        self.assertEqual(state.attributes["message"], "Lige nu")

    async def test_changes_made_on_another_device_arrive_without_downloading_everything(self):
        await self.ready()
        reports = self.server.count("REPORT")
        coordinator = self.entry.runtime_data
        await coordinator.async_refresh()
        self.assertEqual(self.server.count("REPORT"), reports, "nothing changed: no download")
        self.server.put(
            "ellen",
            "party",
            wrap(
                vevent(
                    "party",
                    "Fest",
                    f"DTSTART;{CPH}:20270320T180000",
                    f"DTEND;{CPH}:20270320T230000",
                )
            ),
        )
        self.assertNotIn("Fest", [e.summary for e in await self.events("calendar.ellen")])
        await self.hass.services.async_call(DOMAIN, "refresh", {}, blocking=True)
        self.assertIn("Fest", [e.summary for e in await self.events("calendar.ellen")])
        self.server.remove("ellen", "party")
        await coordinator.async_refresh()
        self.assertNotIn("Fest", [e.summary for e in await self.events("calendar.ellen")])


class CreatingTests(HaCase):
    async def test_service_creates_timed_and_all_day_events_that_iphones_can_read(self):
        await self.ready()
        await self.hass.services.async_call(
            "calendar",
            "create_event",
            {
                "entity_id": "calendar.familie",
                "summary": "Middag hos mormor",
                "description": "Tag kage med",
                "location": "Aarhus",
                "start_date_time": "2027-03-12 17:00:00",
                "end_date_time": "2027-03-12 20:00:00",
            },
            blocking=True,
        )
        await self.hass.services.async_call(
            "calendar",
            "create_event",
            {
                "entity_id": "calendar.familie",
                "summary": "Fridag",
                "start_date": "2027-03-20",
                "end_date": "2027-03-21",
            },
            blocking=True,
        )
        await self.hass.async_block_till_done()
        self.assertEqual(len(self.server.files("familie")), 2)
        texts = [self.server.ics("familie", name[:-4]) for name in self.server.files("familie")]
        timed = next(t for t in texts if "Middag" in t)
        self.assertIn("BEGIN:VTIMEZONE", timed, "iCloud needs the zone definition")
        self.assertIn("DTSTART;TZID=Europe/Copenhagen:20270312T170000", timed)
        self.assertIn("LOCATION:Aarhus", timed)
        allday = next(t for t in texts if "Fridag" in t)
        self.assertIn("DTSTART;VALUE=DATE:20270320", allday)
        events = await self.events("calendar.familie")
        self.assertEqual(
            self.titles(events),
            [(at(12, 17), "Middag hos mormor"), (at(20), "Fridag")],
        )

    async def test_a_recurring_event_can_be_created_from_the_dashboard(self):
        await self.ready()
        await self.ws_ok(
            {
                "type": "calendar/event/create",
                "entity_id": "calendar.familie",
                "event": {
                    "dtstart": "2027-03-05T18:00:00+01:00",
                    "dtend": "2027-03-05T19:00:00+01:00",
                    "summary": "Fredagsmad",
                    "rrule": "FREQ=WEEKLY;COUNT=3",
                },
            }
        )
        events = await self.events("calendar.familie")
        self.assertEqual([e.summary for e in events], ["Fredagsmad"] * 3)
        self.assertEqual(events[0].rrule, "FREQ=WEEKLY;COUNT=3")

    async def test_read_only_calendars_cannot_be_changed(self):
        await self.ready()
        before = list(self.server.log)
        reply = await self.ws(
            {
                "type": "calendar/event/create",
                "entity_id": "calendar.astrid",
                "event": {
                    "dtstart": "2027-03-05T18:00:00+01:00",
                    "dtend": "2027-03-05T19:00:00+01:00",
                    "summary": "Nej",
                },
            }
        )
        self.assertFalse(reply["success"])
        with self.assertRaises(HomeAssistantError):
            await self.entry.runtime_data.async_delete_event(
                "/1234567/calendars/astrid/", "school", None, None
            )
        self.assertFalse([m for m, _ in self.server.log[len(before) :] if m in ("PUT", "DELETE")])


class EditingTests(HaCase):
    async def update(
        self, uid, event, recurrence_id=None, recurrence_range=None, entity="calendar.ellen"
    ):
        message = {"type": "calendar/event/update", "entity_id": entity, "uid": uid, "event": event}
        if recurrence_id:
            message["recurrence_id"] = recurrence_id
        if recurrence_range:
            message["recurrence_range"] = recurrence_range
        return await self.ws_ok(message)

    async def delete(self, uid, recurrence_id=None, recurrence_range=None, entity="calendar.ellen"):
        message = {"type": "calendar/event/delete", "entity_id": entity, "uid": uid}
        if recurrence_id:
            message["recurrence_id"] = recurrence_id
        if recurrence_range:
            message["recurrence_range"] = recurrence_range
        return await self.ws_ok(message)

    async def test_editing_a_single_event_keeps_everything_else_on_it(self):
        await self.ready()
        await self.update(
            "dentist",
            {
                "dtstart": "2027-03-10T13:00:00+01:00",
                "dtend": "2027-03-10T14:30:00+01:00",
                "summary": "Tandlæge (flyttet)",
                "description": "Bring kort",
                "location": "Skolegade 1",
            },
        )
        text = self.server.ics("ellen", "dentist")
        self.assertIn("SUMMARY:Tandlæge (flyttet)", text)
        self.assertIn("LOCATION:Skolegade 1", text)
        self.assertIn("BEGIN:VALARM", text, "reminders are kept")
        self.assertIn("SEQUENCE:1", text)
        events = [e for e in await self.events("calendar.ellen") if e.uid == "dentist"]
        self.assertEqual(
            [(e.start_datetime_local, e.end_datetime_local) for e in events],
            [(at(10, 13), at(10, 14, 30))],
        )

    async def test_clearing_description_and_location_removes_them(self):
        await self.ready()
        await self.update(
            "dentist",
            {
                "dtstart": "2027-03-10T10:00:00+01:00",
                "dtend": "2027-03-10T11:00:00+01:00",
                "summary": "Tandlæge",
                "description": "",
                "location": "",
            },
        )
        text = self.server.ics("ellen", "dentist")
        self.assertNotIn("DESCRIPTION:Bring kort", text)
        self.assertNotIn("LOCATION", text)

    async def test_changing_one_occurrence_leaves_the_rest_of_the_series_alone(self):
        await self.ready()
        await self.update(
            "swim",
            {
                "dtstart": "2027-03-09T17:00:00+01:00",
                "dtend": "2027-03-09T18:00:00+01:00",
                "summary": "Svømning (lang)",
            },
            recurrence_id="20270309T150000Z",
        )
        components = [c for _, c in self.server_events("ellen") if str(c["uid"]) == "swim"]
        self.assertEqual(len(components), 2)
        self.assertEqual(sum(1 for c in components if c.get("recurrence-id") is not None), 1)
        swims = sorted(
            (e for e in await self.events("calendar.ellen") if e.uid == "swim"),
            key=lambda e: e.start,
        )
        self.assertEqual(len(swims), 5)
        self.assertEqual(
            [(e.start_datetime_local.day, e.start_datetime_local.hour, e.summary) for e in swims],
            [
                (2, 16, "Svømning"),
                (9, 17, "Svømning (lang)"),
                (16, 16, "Svømning"),
                (23, 16, "Svømning"),
                (30, 16, "Svømning"),
            ],
        )
        # The changed occurrence keeps its original identity, so it can be changed again.
        again = next(e for e in swims if e.summary == "Svømning (lang)")
        self.assertEqual(again.recurrence_id, "20270309T150000Z")
        await self.update(
            "swim",
            {
                "dtstart": "2027-03-09T18:00:00+01:00",
                "dtend": "2027-03-09T19:00:00+01:00",
                "summary": "Svømning (sen)",
            },
            recurrence_id=again.recurrence_id,
        )
        self.assertEqual(
            len([c for _, c in self.server_events("ellen") if str(c["uid"]) == "swim"]), 2
        )

    async def test_deleting_one_occurrence_skips_just_that_day(self):
        await self.ready()
        await self.delete("swim", recurrence_id="20270316T150000Z")
        self.assertIn("EXDATE", self.server.ics("ellen", "swim"))
        days = sorted(
            e.start_datetime_local.day
            for e in await self.events("calendar.ellen")
            if e.uid == "swim"
        )
        self.assertEqual(days, [2, 9, 23, 30])

    async def test_this_and_all_future_splits_the_series(self):
        await self.ready()
        await self.update(
            "swim",
            {
                "dtstart": "2027-03-16T16:30:00+01:00",
                "dtend": "2027-03-16T17:30:00+01:00",
                "summary": "Svømning (nyt hold)",
            },
            recurrence_id="20270316T150000Z",
            recurrence_range="THISANDFUTURE",
        )
        self.assertEqual(len(self.server.files("ellen")), 5, "the new series is its own file")
        swims = sorted(
            (e for e in await self.events("calendar.ellen") if e.summary.startswith("Svømning")),
            key=lambda e: e.start,
        )
        self.assertEqual(
            [
                (e.start_datetime_local.day, e.start_datetime_local.strftime("%H:%M"), e.summary)
                for e in swims
            ],
            [
                (2, "16:00", "Svømning"),
                (9, "16:00", "Svømning"),
                (16, "16:30", "Svømning (nyt hold)"),
                (23, "16:30", "Svømning (nyt hold)"),
                (30, "16:30", "Svømning (nyt hold)"),
            ],
        )
        self.assertEqual(len({e.uid for e in swims}), 2)

    async def test_this_and_all_future_on_the_first_occurrence_changes_the_whole_series(self):
        await self.ready()
        await self.update(
            "swim",
            {
                "dtstart": "2027-03-02T15:00:00+01:00",
                "dtend": "2027-03-02T16:00:00+01:00",
                "summary": "Svømning tidligt",
            },
            recurrence_id="20270302T150000Z",
            recurrence_range="THISANDFUTURE",
        )
        self.assertEqual(len(self.server.files("ellen")), 4)
        swims = [e for e in await self.events("calendar.ellen") if e.uid == "swim"]
        self.assertEqual({e.summary for e in swims}, {"Svømning tidligt"})
        self.assertEqual({e.start_datetime_local.hour for e in swims}, {15})

    async def test_deleting_this_and_all_future_ends_the_series_and_a_counted_series_too(self):
        await self.ready()
        await self.delete(
            "swim", recurrence_id="20270316T150000Z", recurrence_range="THISANDFUTURE"
        )
        await self.delete(
            "course", recurrence_id="20270317T080000Z", recurrence_range="THISANDFUTURE"
        )
        days = sorted(
            e.start_datetime_local.day
            for e in await self.events("calendar.ellen")
            if e.uid == "swim"
        )
        self.assertEqual(days, [2, 9])
        course = sorted(
            e.start_datetime_local.day
            for e in await self.events("calendar.ellen")
            if e.uid == "course"
        )
        self.assertEqual(course, [3, 10])
        self.assertNotIn("COUNT", self.server.ics("ellen", "course"))

    async def test_splitting_a_counted_series_keeps_the_total_number_of_occurrences(self):
        await self.ready()
        await self.update(
            "course",
            {
                "dtstart": "2027-03-17T10:00:00+01:00",
                "dtend": "2027-03-17T11:00:00+01:00",
                "summary": "Kursus (senere)",
            },
            recurrence_id="20270317T080000Z",
            recurrence_range="THISANDFUTURE",
        )
        courses = sorted(
            (e for e in await self.events("calendar.ellen") if e.summary.startswith("Kursus")),
            key=lambda e: e.start,
        )
        self.assertEqual(
            [(e.start_datetime_local.day, e.start_datetime_local.hour, e.summary) for e in courses],
            [
                (3, 9, "Kursus"),
                (10, 9, "Kursus"),
                (17, 10, "Kursus (senere)"),
                (24, 10, "Kursus (senere)"),
            ],
        )

    async def test_deleting_a_whole_event_removes_its_file(self):
        await self.ready()
        await self.delete("holiday")
        self.assertNotIn("holiday.ics", self.server.files("ellen"))
        self.assertNotIn("Ferie", [e.summary for e in await self.events("calendar.ellen")])

    async def test_an_all_day_event_can_become_a_timed_event(self):
        await self.ready()
        await self.update(
            "holiday",
            {
                "dtstart": "2027-03-15T09:00:00+01:00",
                "dtend": "2027-03-15T10:00:00+01:00",
                "summary": "Ferie",
            },
        )
        holiday = next(e for e in await self.events("calendar.ellen") if e.summary == "Ferie")
        self.assertFalse(holiday.all_day)
        self.assertEqual(holiday.start_datetime_local, at(15, 9))

    async def test_a_clash_with_another_device_is_reported_and_nothing_is_overwritten(self):
        await self.ready()
        self.server.put(
            "ellen",
            "dentist",
            wrap(
                vevent(
                    "dentist",
                    "Tandlæge (ændret på iPhone)",
                    f"DTSTART;{CPH}:20270310T100000",
                    f"DTEND;{CPH}:20270310T110000",
                )
            ),
        )
        reply = await self.ws(
            {
                "type": "calendar/event/update",
                "entity_id": "calendar.ellen",
                "uid": "dentist",
                "event": {
                    "dtstart": "2027-03-10T10:00:00+01:00",
                    "dtend": "2027-03-10T11:00:00+01:00",
                    "summary": "Min ændring",
                },
            }
        )
        self.assertFalse(reply["success"])
        self.assertIn("changed on another device", reply["error"]["message"])
        self.assertIn("ændret på iPhone", self.server.ics("ellen", "dentist"))
        await self.hass.async_block_till_done()
        titles = [e.summary for e in await self.events("calendar.ellen")]
        self.assertIn("Tandlæge (ændret på iPhone)", titles, "the copy was reloaded")


class AccountTests(HaCase):
    async def test_a_changed_password_asks_for_a_new_one_and_recovers(self):
        entry = await self.ready()
        self.server.password = "new-new-new-new"
        await entry.runtime_data.async_refresh()
        await self.hass.async_block_till_done()
        flows = [
            f
            for f in self.hass.config_entries.flow.async_progress()
            if f["context"]["source"] == "reauth"
        ]
        self.assertEqual(len(flows), 1)
        result = await self.hass.config_entries.flow.async_configure(
            flows[0]["flow_id"], {"app_password": "wrong-wrong-wrong-wrong"}
        )
        self.assertEqual(result["errors"], {"base": "invalid_auth"})
        result = await self.hass.config_entries.flow.async_configure(
            flows[0]["flow_id"], {"app_password": "new-new-new-new"}
        )
        self.assertEqual(result["type"], "abort")
        self.assertEqual(result["reason"], "reauth_successful")
        await self.hass.async_block_till_done()
        self.assertEqual(entry.state, ConfigEntryState.LOADED)
        self.assertEqual(entry.data["app_password"], "new-new-new-new")

    async def test_options_choose_which_calendars_are_shown_and_how_often_to_check(self):
        entry = await self.ready()
        result = await self.hass.config_entries.options.async_init(entry.entry_id)
        self.assertEqual(result["type"], "menu")
        result = await self.hass.config_entries.options.async_configure(
            result["flow_id"], {"next_step_id": "general"}
        )
        self.assertEqual(result["step_id"], "general")
        result = await self.hass.config_entries.options.async_configure(
            result["flow_id"],
            {"scan_interval": 300, "calendars": [f"{HOME}ellen/"]},
        )
        self.assertEqual(result["type"], "create_entry")
        await self.hass.async_block_till_done()
        self.assertEqual(self.hass.states.get("calendar.ellen").state, "off")
        for gone in ("calendar.familie", "calendar.astrid"):
            self.assertEqual(self.hass.states.get(gone).state, "unavailable")
        self.assertEqual(entry.runtime_data.update_interval, timedelta(seconds=300))

    async def test_removing_the_account_removes_the_calendars(self):
        entry = await self.ready()
        await self.hass.config_entries.async_remove(entry.entry_id)
        await self.hass.async_block_till_done()
        self.assertEqual(self.hass.states.async_all("calendar"), [])


class ProfileTests(HaCase):
    ELLEN = f"{HOME}ellen/"
    FAMILIE = f"{HOME}familie/"

    async def options_step(self, entry, step):
        flows = self.hass.config_entries.options
        result = await flows.async_init(entry.entry_id)
        self.assertEqual(result["type"], "menu")
        return await flows.async_configure(result["flow_id"], {"next_step_id": step})

    async def test_calendars_start_as_persons_with_icloud_name_and_colour(self):
        await self.ready()
        attributes = self.hass.states.get("calendar.ellen").attributes
        self.assertEqual(attributes["kind"], "person")
        self.assertEqual(attributes["display_name"], "Ellen")
        self.assertEqual(attributes["color"], "#FF2968")
        self.assertFalse(attributes["default_for_new_events"])
        self.assertNotIn("icon", attributes)
        self.assertNotIn("entity_picture", attributes)

    async def test_a_calendar_can_become_a_person_with_name_colour_icon_picture(self):
        entry = await self.ready()
        flows = self.hass.config_entries.options
        result = await self.options_step(entry, "profiles")
        self.assertEqual(result["step_id"], "profiles")
        result = await flows.async_configure(result["flow_id"], {"calendar": self.ELLEN})
        self.assertEqual(result["step_id"], "profile")
        self.assertEqual(result["description_placeholders"]["calendar"], "Ellen")
        result = await flows.async_configure(
            result["flow_id"], {"kind": "person", "picture": "ellen.jpg"}
        )
        self.assertEqual(result["errors"], {"picture": "invalid_picture"})
        result = await flows.async_configure(
            result["flow_id"],
            {
                "kind": "person",
                "name": "Mor",
                "color": [10, 132, 255],
                "icon": "mdi:face-woman",
                "picture": "/local/ellen.jpg",
                "default_new": True,
            },
        )
        self.assertEqual(result["step_id"], "profiles", "back to the list to set up another")
        result = await flows.async_configure(result["flow_id"], {"calendar": self.FAMILIE})
        result = await flows.async_configure(result["flow_id"], {"kind": "category"})
        self.assertEqual(result["step_id"], "profiles")
        result = await flows.async_configure(result["flow_id"], {})
        self.assertEqual(result["type"], "create_entry")
        await self.hass.async_block_till_done()

        ellen = self.hass.states.get("calendar.ellen")
        self.assertEqual(ellen.attributes["kind"], "person")
        self.assertEqual(ellen.attributes["display_name"], "Mor")
        self.assertEqual(ellen.attributes["color"], "#0A84FF")
        self.assertEqual(ellen.attributes["icon"], "mdi:face-woman")
        self.assertEqual(ellen.attributes["entity_picture"], "/local/ellen.jpg")
        self.assertTrue(ellen.attributes["default_for_new_events"])
        self.assertEqual(ellen.name, "Ellen", "the entity keeps the iCloud name")
        familie = self.hass.states.get("calendar.familie").attributes
        self.assertEqual(familie["kind"], "category")
        self.assertEqual(familie["color"], "#1BADF8")
        self.assertFalse(familie["default_for_new_events"])
        self.assertEqual(self.hass.states.get("calendar.astrid").attributes["kind"], "person")

    async def test_the_profile_form_remembers_and_the_interval_form_keeps_profiles(self):
        entry = await self.ready()
        flows = self.hass.config_entries.options
        result = await self.options_step(entry, "profiles")
        result = await flows.async_configure(result["flow_id"], {"calendar": self.ELLEN})
        result = await flows.async_configure(result["flow_id"], {"kind": "person", "name": "Mor"})
        result = await flows.async_configure(result["flow_id"], {})
        await self.hass.async_block_till_done()

        result = await self.options_step(entry, "profiles")
        result = await flows.async_configure(result["flow_id"], {"calendar": self.ELLEN})
        schema = {str(key): key for key in result["data_schema"].schema}
        self.assertEqual(schema["name"].description["suggested_value"], "Mor")
        flows.async_abort(result["flow_id"])

        result = await self.options_step(entry, "general")
        result = await flows.async_configure(
            result["flow_id"], {"scan_interval": 60, "calendars": []}
        )
        self.assertEqual(result["type"], "create_entry")
        await self.hass.async_block_till_done()
        self.assertEqual(entry.options["scan_interval"], 60)
        self.assertEqual(entry.options["profiles"][self.ELLEN]["name"], "Mor")
        self.assertEqual(self.hass.states.get("calendar.ellen").attributes["kind"], "person")

    async def test_clearing_a_profile_field_removes_it(self):
        entry = await self.ready()
        flows = self.hass.config_entries.options
        result = await self.options_step(entry, "profiles")
        result = await flows.async_configure(result["flow_id"], {"calendar": self.ELLEN})
        result = await flows.async_configure(
            result["flow_id"], {"kind": "person", "name": "Mor", "icon": "mdi:account"}
        )
        await flows.async_configure(result["flow_id"], {})
        await self.hass.async_block_till_done()
        self.assertEqual(self.hass.states.get("calendar.ellen").attributes["icon"], "mdi:account")

        result = await self.options_step(entry, "profiles")
        result = await flows.async_configure(result["flow_id"], {"calendar": self.ELLEN})
        result = await flows.async_configure(result["flow_id"], {"kind": "person"})
        await flows.async_configure(result["flow_id"], {})
        await self.hass.async_block_till_done()
        attributes = self.hass.states.get("calendar.ellen").attributes
        self.assertEqual(attributes["display_name"], "Ellen")
        self.assertNotIn("icon", attributes)


class IcsUnitTests(unittest.TestCase):
    def setUp(self):
        dt_util.set_default_time_zone(TZ)

    def test_recurrence_ids_round_trip(self):
        for value in (date(2027, 3, 9), datetime(2027, 3, 9, 15, 0, tzinfo=UTC)):
            self.assertEqual(ics.parse_recurrence_id(ics.format_recurrence_id(value)), value)
        self.assertEqual(ics.format_recurrence_id(at(9, 16)), "20270309T150000Z")

    def test_a_broken_file_is_skipped(self):
        self.assertIsNone(ics.parse("this is not a calendar"))

    def test_a_series_with_a_changed_occurrence_expands_correctly(self):
        calendar = ics.parse(
            wrap(
                vevent(
                    "a",
                    "Hold",
                    "DTSTART;VALUE=DATE:20270301",
                    "DTEND;VALUE=DATE:20270302",
                    "RRULE:FREQ=DAILY;COUNT=3",
                ),
                vevent(
                    "a",
                    "Hold (ændret)",
                    "RECURRENCE-ID;VALUE=DATE:20270302",
                    "DTSTART;VALUE=DATE:20270302",
                    "DTEND;VALUE=DATE:20270303",
                ),
            )
        )
        found = ics.occurrences(calendar, date(2027, 3, 1), date(2027, 3, 10))
        self.assertEqual([e.summary for e in found], ["Hold", "Hold (ændret)", "Hold"])
        self.assertEqual([e.recurrence_id for e in found], ["20270301", "20270302", "20270303"])


if __name__ == "__main__":
    unittest.main()
