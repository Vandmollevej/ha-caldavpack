# Local verification

## Version 0.1.0

The integration was tested against a real, isolated Home Assistant **2026.12.1** (official stable container, image digest `sha256:fabc5f84d03dec802ed41cf744f6b66440d5b02a93ab5760d30e6b18d0abd630`, Python 3.14). Each test boots a full Home Assistant with the real frontend, HTTP server, WebSocket API, calendar component, auth system and storage. iCloud is replaced by a small fake CalDAV server (`tests/fake_icloud.py`) that behaves like iCloud on the points that matter (login, `current-user-principal` → `calendar-home-set` discovery, per-calendar change counter, ETags, `If-Match`/`If-None-Match`, read-only shared calendars, reminder lists). No real Apple account, calendar or household device is touched.

33 tests pass. What they prove:

- **Profiles.** Under Configure → Calendar profiles each calendar can be set as person or category with display name, colour, icon, picture and "pre-selected for new events". They show as the attributes `kind`, `display_name`, `color`, `default_for_new_events`, `icon` and `entity_picture`. Unset calendars are persons with the iCloud name and colour. A bad picture path is refused, the form remembers earlier answers, a cleared field is removed, and the interval form keeps the profiles.
- **Login.** A wrong password is refused with a clear error and the right one creates the entry; the same Apple ID cannot be added twice; an unreachable server gives a connection error. The password is only ever sent to the configured server and to HTTPS `*.icloud.com` hosts (a redirect to anywhere else is refused).
- **Calendars.** Every event calendar becomes `calendar.<name>` (for example `calendar.ellen`); reminder lists are skipped; the Apple Calendar colour is the `color` attribute; a calendar shared as read-only has `read_only: true` and offers no create/edit/delete.
- **Reading.** Single events, all-day events, weekly series and series with a count are expanded correctly, also across the switch to summer time (16:00 stays 16:00). The dashboard REST API (`/api/calendars/...`) returns them. A running event turns the calendar `on`.
- **Changes from other devices.** A change on another device shows up at the next check (or the `icloud_calendar.refresh` service); when nothing changed, nothing is downloaded (the server's change counter is compared first).
- **Creating.** The `calendar.create_event` service and the dashboard's WebSocket create work for timed events, all-day events and recurring events; the written files include the time zone definition iCloud needs.
- **Editing.** One event; clearing description/location; keeping alarms and other fields untouched; all-day → timed. For recurring events: this occurrence only (it keeps its identity and can be changed again), this and all future occurrences (the series is split in two, a counted series keeps its total), and the first occurrence (changes the whole series).
- **Deleting.** A whole event, one occurrence (skipped with `EXDATE`), this and all future (series ends; `COUNT` is replaced), also for counted series.
- **Safety.** If the event was changed on another device since it was read, nothing is overwritten: you get "changed on another device", and the local copy is reloaded. Read-only calendars are never written.
- **Account.** A password that stops working starts Home Assistant's re-authentication, a wrong new password is refused, the right one reloads the entry. Options (check interval, which calendars) take effect; removing the account removes the calendars.

## Not tested

A real iCloud account, shared calendars with real permissions, iCloud's own quirks (it may reject something the fake accepts), the Home Assistant Companion app, the family calendar card, other Home Assistant versions and Apple's invitations/attendees. Test with a spare event first (see `INSTALL_DA.md`, step 6).

## Reproduce

Everything runs in Docker; nothing is installed on the host and the project is mounted read-only.

```powershell
docker run --rm -e PYTHONDONTWRITEBYTECODE=1 --mount "type=bind,source=$($PWD.Path),target=/work,readonly" --entrypoint python ghcr.io/home-assistant/home-assistant:2026.12.1 -m unittest discover -s /work/tests -v
```

The suite takes about a minute. Lint and formatting:

```powershell
docker run --rm -e PYTHONDONTWRITEBYTECODE=1 --mount "type=bind,source=$($PWD.Path),target=/work,readonly" --entrypoint sh ghcr.io/home-assistant/home-assistant:2026.12.1 -c 'python -m pip install --quiet --root-user-action=ignore ruff && ruff check --no-cache --config /work/pyproject.toml /work/custom_components /work/tests && ruff format --check --no-cache --config /work/pyproject.toml /work/custom_components /work/tests'
```
