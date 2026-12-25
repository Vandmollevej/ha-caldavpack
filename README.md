# iCloud Calendar

A Home Assistant integration that talks CalDAV directly to iCloud and gives every iCloud calendar (your own and the ones shared with you) a real `calendar` entity.

- Read, create, edit and delete events, including recurring ones ("this event", "this and all future events", "all events").
- Works with the standard Home Assistant calendar API, so every dashboard card that can create/edit/delete events (and the built-in Calendar panel) works against it.
- Each calendar entity has `color` (from Apple Calendar), `read_only` (shared read-only calendars) and, from Configure → Calendar profiles, `kind` (`person` or `category`), `display_name`, `default_for_new_events`, `icon` and `entity_picture`.
- Login with an Apple Account email and an app-specific password. Changes made on an iPhone show up within the check interval (default 2 minutes); changes made here are written to iCloud at once.
- Nothing is sent anywhere except `caldav.icloud.com` and Apple's own `*.icloud.com` hosts.

See `INSTALL_DA.md` (Danish) for installation and `TESTING.md` for what has been verified.

Limits (iCloud's own): calendars cannot be created or shared from here, replying to invitations is not supported, and iCloud does not push changes to third parties, so other devices' changes arrive by checking regularly.
