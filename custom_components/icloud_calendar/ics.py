"""Read and change iCalendar text: expand series, build events, edit one or all occurrences."""

from __future__ import annotations

import copy
import logging
import uuid
from collections.abc import Iterable
from datetime import UTC, date, datetime, timedelta
from typing import Any

import recurring_ical_events
from homeassistant.components.calendar import CalendarEvent
from homeassistant.util import dt as dt_util
from icalendar import Calendar, Event, vRecur

_LOGGER = logging.getLogger(__name__)

THIS_AND_FUTURE = "THISANDFUTURE"
PRODID = "-//Home Assistant//iCloud Calendar//EN"

type Moment = date | datetime


# --- small helpers ---------------------------------------------------------------------------


def _is_date(value: Any) -> bool:
    return isinstance(value, date) and not isinstance(value, datetime)


def _as_utc(value: datetime) -> datetime:
    """Floating times (no zone) are taken to be in Home Assistant's time zone."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=dt_util.get_default_time_zone())
    return value.astimezone(UTC)


def moment_key(value: Moment) -> date | datetime:
    """Something that compares equal for the same instant, whatever zone it was written in."""
    return value if _is_date(value) else _as_utc(value)  # type: ignore[arg-type]


def format_recurrence_id(value: Moment) -> str:
    if _is_date(value):
        return value.strftime("%Y%m%d")  # type: ignore[union-attr]
    return _as_utc(value).strftime("%Y%m%dT%H%M%SZ")  # type: ignore[arg-type]


def parse_recurrence_id(text: str) -> Moment:
    text = text.strip()
    if len(text) == 8 and text.isdigit():
        return datetime.strptime(text, "%Y%m%d").date()
    for pattern in ("%Y%m%dT%H%M%SZ", "%Y%m%dT%H%M%S"):
        try:
            parsed = datetime.strptime(text, pattern)
        except ValueError:
            continue
        return parsed.replace(tzinfo=UTC)
    # Also accept what the frontend may format itself.
    if (parsed_iso := dt_util.parse_datetime(text)) is not None:
        return _as_utc(parsed_iso)
    if (parsed_date := dt_util.parse_date(text)) is not None:
        return parsed_date
    raise ValueError(f"Not a recurrence id: {text!r}")


def parse(text: str) -> Calendar | None:
    """Parse one `.ics` file; a broken file is skipped instead of breaking the whole calendar."""
    try:
        return Calendar.from_ical(text)
    except Exception:  # noqa: BLE001 - icalendar raises many kinds of errors
        _LOGGER.debug("Skipping an event file that could not be read", exc_info=True)
        return None


def calendar_uid(calendar: Calendar) -> str | None:
    for component in calendar.walk("VEVENT"):
        if uid := component.get("uid"):
            return str(uid)
    return None


def _split(calendar: Calendar) -> tuple[Event | None, list[Event]]:
    """The master event of the series and its single-occurrence changes."""
    master = None
    overrides: list[Event] = []
    for component in calendar.walk("VEVENT"):
        if component.get("recurrence-id") is not None:
            overrides.append(component)
        elif master is None:
            master = component
    return master, overrides


def _text(component: Event, name: str) -> str | None:
    value = component.get(name)
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _rrule_text(component: Event | None) -> str | None:
    if component is None or (rule := component.get("rrule")) is None:
        return None
    rule = rule[0] if isinstance(rule, list) else rule
    return rule.to_ical().decode()


def _times(component: Event) -> tuple[Moment, Moment]:
    start = component.decoded("dtstart")
    if component.get("dtend") is not None:
        end = component.decoded("dtend")
    elif component.get("duration") is not None:
        end = start + component.decoded("duration")
    else:
        end = start + timedelta(days=1) if _is_date(start) else start
    if not _is_date(start) and isinstance(start, datetime) and start.tzinfo is None:
        start = start.replace(tzinfo=dt_util.get_default_time_zone())
    if not _is_date(end) and isinstance(end, datetime) and end.tzinfo is None:
        end = end.replace(tzinfo=dt_util.get_default_time_zone())
    return start, end


# --- reading ---------------------------------------------------------------------------------


def occurrences(calendar: Calendar, start: Moment, end: Moment) -> list[CalendarEvent]:
    """Every occurrence of the events in one file that touches [start, end)."""
    master, overrides = _split(calendar)
    rrule = _rrule_text(master)
    # Only real series get a recurrence id; the expander stamps one on every occurrence it
    # returns, also on single events.
    is_series = bool(
        overrides or (master is not None and (master.get("rrule") or master.get("rdate")))
    )
    try:
        found = recurring_ical_events.of(calendar).between(start, end)
    except Exception:  # noqa: BLE001
        _LOGGER.debug("Could not expand an event", exc_info=True)
        return []
    events: list[CalendarEvent] = []
    for component in found:
        try:
            event_start, event_end = _times(component)
        except Exception:  # noqa: BLE001
            continue
        recurrence_id = None
        if is_series:
            original = component.get("recurrence-id")
            recurrence_id = format_recurrence_id(
                component.decoded("recurrence-id") if original is not None else event_start
            )
        events.append(
            CalendarEvent(
                start=event_start,
                end=event_end,
                summary=_text(component, "summary") or "",
                description=_text(component, "description"),
                location=_text(component, "location"),
                uid=_text(component, "uid"),
                recurrence_id=recurrence_id,
                rrule=rrule if is_series else None,
            )
        )
    return events


# --- writing ---------------------------------------------------------------------------------


def _finish(calendar: Calendar) -> str:
    """Serialise, adding the time zone definitions that iCloud insists on."""
    if hasattr(calendar, "add_missing_timezones"):
        try:
            calendar.add_missing_timezones()
        except Exception:  # noqa: BLE001
            _LOGGER.debug("Could not add time zone definitions", exc_info=True)
    return calendar.to_ical().decode()


def serialise(calendar: Calendar) -> str:
    return _finish(calendar)


def _replace(component: Event, name: str, value: Any) -> None:
    component.pop(name, None)
    if value is not None and value != "":
        component.add(name, value)


def _touch(component: Event) -> None:
    now = datetime.now(UTC)
    _replace(component, "dtstamp", now)
    _replace(component, "last-modified", now)
    sequence = component.get("sequence")
    _replace(component, "sequence", (int(sequence) if sequence is not None else 0) + 1)


def _apply_fields(component: Event, fields: dict[str, Any], *, recurring_override: bool) -> None:
    """Copy the fields Home Assistant sent onto an event; fields that are missing stay as they are."""
    if "summary" in fields:
        component.pop("summary", None)
        component.add("summary", fields["summary"] or "")
    for name in ("description", "location"):
        if name in fields:
            _replace(component, name, fields[name])
    if "dtstart" in fields:
        _replace(component, "dtstart", fields["dtstart"])
        # A new start without a new end keeps the old length.
    if "dtend" in fields:
        component.pop("duration", None)
        _replace(component, "dtend", fields["dtend"])
    if "rrule" in fields and not recurring_override:
        rule = fields["rrule"]
        component.pop("rrule", None)
        if rule:
            component.add("rrule", vRecur.from_ical(rule))
    _touch(component)


def new_event(fields: dict[str, Any]) -> tuple[str, str]:
    """A brand new single or recurring event: returns (uid, ics text)."""
    uid = f"{uuid.uuid4()}".upper()
    calendar = Calendar()
    calendar.add("prodid", PRODID)
    calendar.add("version", "2.0")
    event = Event()
    event.add("uid", uid)
    event.add("created", datetime.now(UTC))
    _apply_fields(event, fields, recurring_override=False)
    event.pop("sequence", None)
    calendar.add_component(event)
    return uid, _finish(calendar)


def _find_override(overrides: Iterable[Event], rid: Moment) -> Event | None:
    wanted = moment_key(rid)
    for override in overrides:
        if moment_key(override.decoded("recurrence-id")) == wanted:
            return override
    return None


def _remove_from_calendar(calendar: Calendar, component: Event) -> None:
    calendar.subcomponents = [c for c in calendar.subcomponents if c is not component]


def _until_before(master: Event, rid: Moment) -> Moment:
    """The last moment a series that stops before `rid` may still have an occurrence on."""
    if _is_date(master.decoded("dtstart")):
        return (rid if _is_date(rid) else _as_utc(rid).date()) - timedelta(days=1)  # type: ignore[operator, arg-type]
    return _as_utc(rid) - timedelta(seconds=1)  # type: ignore[arg-type]


def _truncate(calendar: Calendar, master: Event, overrides: list[Event], rid: Moment) -> None:
    """Make a series end just before the occurrence `rid`."""
    rule = master.get("rrule")
    rule = rule[0] if isinstance(rule, list) else rule
    if rule is not None:
        rule.pop("COUNT", None)
        rule["UNTIL"] = [_until_before(master, rid)]
        master.pop("rrule", None)
        master.add("rrule", rule)
    key = moment_key(rid)
    for override in overrides:
        if moment_key(override.decoded("recurrence-id")) >= key:  # type: ignore[operator]
            _remove_from_calendar(calendar, override)
    exdates = master.get("exdate")
    if exdates is not None:
        master.pop("exdate", None)
        for entry in exdates if isinstance(exdates, list) else [exdates]:
            for value in entry.dts:
                if moment_key(value.dt) < key:  # type: ignore[operator]
                    master.add("exdate", value.dt)
    _touch(master)


def _is_first_occurrence(master: Event, rid: Moment) -> bool:
    return moment_key(master.decoded("dtstart")) == moment_key(rid)


def delete_event(calendar: Calendar, recurrence_id: str | None, range_: str | None) -> bool:
    """Remove an event or some occurrences, in place. True when the whole file must go."""
    master, overrides = _split(calendar)
    if master is None or not recurrence_id:
        return True
    rid = parse_recurrence_id(recurrence_id)
    if range_ == THIS_AND_FUTURE:
        if _is_first_occurrence(master, rid):
            return True
        _truncate(calendar, master, overrides, rid)
        return False
    if master.get("rrule") is None and _find_override(overrides, rid) is None:
        return True  # a single event: its only occurrence is the event itself
    if override := _find_override(overrides, rid):
        _remove_from_calendar(calendar, override)
    # The master's own time is the type EXDATE must match.
    master.add("exdate", rid if _is_date(master.decoded("dtstart")) else _as_utc(rid))  # type: ignore[arg-type]
    _touch(master)
    return False


def update_event(
    calendar: Calendar,
    fields: dict[str, Any],
    recurrence_id: str | None,
    range_: str | None,
) -> Calendar | None:
    """Change an event or some occurrences in place.

    Returns a second file when the change splits a series in two ("this and all future").
    """
    master, overrides = _split(calendar)
    if master is None:
        raise ValueError("The file has no event")
    if not recurrence_id:
        _apply_fields(master, fields, recurring_override=False)
        return None
    rid = parse_recurrence_id(recurrence_id)
    if range_ == THIS_AND_FUTURE:
        if _is_first_occurrence(master, rid):
            _apply_fields(master, fields, recurring_override=False)
            return None
        return _split_series(calendar, master, overrides, fields, rid)
    if master.get("rrule") is None and _find_override(overrides, rid) is None:
        _apply_fields(master, fields, recurring_override=False)
        return None
    override = _find_override(overrides, rid)
    if override is None:
        override = _override_from(master, rid)
        calendar.add_component(override)
    _apply_fields(override, fields, recurring_override=True)
    return None


def _override_from(master: Event, rid: Moment) -> Event:
    """A one-occurrence copy of the series, anchored at the occurrence that is being changed."""
    override = copy.deepcopy(master)
    for name in ("rrule", "rdate", "exdate", "exrule", "sequence"):
        override.pop(name, None)
    start, end = _times(master)
    # The occurrence starts exactly at `rid`; write it in the series' own time zone.
    new_start = rid if _is_date(start) else _as_utc(rid).astimezone(start.tzinfo)  # type: ignore[union-attr]
    new_end = new_start + (end - start)  # type: ignore[operator]
    _replace(override, "dtstart", new_start)
    override.pop("dtend", None)
    override.pop("duration", None)
    _replace(override, "dtend", new_end)
    _replace(override, "recurrence-id", new_start)
    return override


def _split_series(
    calendar: Calendar,
    master: Event,
    overrides: list[Event],
    fields: dict[str, Any],
    rid: Moment,
) -> Calendar:
    """Stop the old series before `rid` and start a new series there with the new fields."""
    successor_master = copy.deepcopy(master)
    successor_overrides = [
        copy.deepcopy(o)
        for o in overrides
        if moment_key(o.decoded("recurrence-id")) >= moment_key(rid)  # type: ignore[operator]
    ]
    remaining = _remaining_count(master, rid)
    _truncate(calendar, master, overrides, rid)

    new_uid = f"{uuid.uuid4()}".upper()
    successor = Calendar()
    successor.add("prodid", PRODID)
    successor.add("version", "2.0")
    start, end = _times(master)
    # The edited occurrence defines the new series' start unless the form says otherwise.
    anchor_start = rid if _is_date(start) else _as_utc(rid).astimezone(start.tzinfo)  # type: ignore[union-attr]
    successor_master.pop("exdate", None)
    successor_master.pop("recurrence-id", None)
    _replace(successor_master, "uid", new_uid)
    _replace(successor_master, "dtstart", anchor_start)
    successor_master.pop("dtend", None)
    successor_master.pop("duration", None)
    _replace(successor_master, "dtend", anchor_start + (end - start))  # type: ignore[operator]
    rule = successor_master.get("rrule")
    rule = rule[0] if isinstance(rule, list) else rule
    if rule is not None and remaining is not None:
        rule["COUNT"] = [remaining]
        successor_master.pop("rrule", None)
        successor_master.add("rrule", rule)
    successor_master.pop("sequence", None)
    _apply_fields(successor_master, fields, recurring_override=False)
    successor_master.pop("sequence", None)
    successor.add_component(successor_master)
    for override in successor_overrides:
        _replace(override, "uid", new_uid)
        successor.add_component(override)
    return successor


def _remaining_count(master: Event, rid: Moment) -> int | None:
    """If the series has a COUNT, how many occurrences are left from `rid` on."""
    rule = master.get("rrule")
    rule = rule[0] if isinstance(rule, list) else rule
    if rule is None or "COUNT" not in rule:
        return None
    total = int(rule["COUNT"][0])
    probe = Calendar()
    probe_master = copy.deepcopy(master)
    probe_master.pop("exdate", None)
    probe_rule = probe_master.get("rrule")
    probe_rule = probe_rule[0] if isinstance(probe_rule, list) else probe_rule
    probe_rule.pop("COUNT", None)
    probe_rule["UNTIL"] = [_until_before(master, rid)]
    probe_master.pop("rrule", None)
    probe_master.add("rrule", probe_rule)
    probe.add_component(probe_master)
    start = master.decoded("dtstart")
    begin = start - timedelta(days=1) if _is_date(start) else _as_utc(start) - timedelta(days=1)  # type: ignore[arg-type]
    finish = rid if _is_date(rid) else _as_utc(rid)
    try:
        before = len(recurring_ical_events.of(probe).between(begin, finish))
    except Exception:  # noqa: BLE001
        return None
    return max(total - before, 1)
