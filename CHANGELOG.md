# Changelog

## 0.3.0

This release expands Classic coverage across maps, missions, maintenance, docks and settings. The HTTP transport dependency changes from `httpx` to `httpx2`; callers passing an explicit client must use `httpx2.AsyncClient`.

- Expose map revision metadata, room type suggestions, map preference checks and point-in-room or saved-zone boundary helpers.
- Preserve plan events and scoped targets separately from visit results, reconcile repeated history windows, identify active map revisions, and expose mission Wi-Fi channels, bar percentages, endpoint readings, optical tracking, landmarks, trip results and measured coverage, dirt and recharge rates.
- Separate battery pack type, manufacturing date and charge cycles; expose verified lifetime counters, catalog links, localized help references, remaining-minutes readings and Braava mop switches.
- Add provisioning and OTA capability fields, secondary dock firmware, dock revision fields and Classic SDK dock state, sealing-fault and bag-warning names.
- Preserve independent household schedules, expose registration metadata, support random and systematic navigation settings on the original Roomba Combo, and keep schedule writes within Classic’s fourteen-entry limit.
- Observe firmware transitions and timestamped connectivity fields, avoid automatic history map requests without persistent map support, and clarify reported install time.
- Require discoverable public state types and documented value semantics, and update the comparative Classic coverage leads.

## 0.2.0b1

This beta expands the public models with new fields and types, and some direct dataclass construction from 0.1.0b1 changes.

- Opt-in obstacle image metadata, app certificate registration, bundle download and caller-key decryption, including review deadlines and live-verified j7 decryption.
- Account-wide state snapshots with per-robot errors, JSON Lines output and new read-only CLI views for dock history, notifications, software, household schedules, Smart Clean schedules and clean scores.
- Map revision comparison, floor-plan and mission-layer SVG export, new-room and extension tracking, visual debris polygons and classification scores.
- Mission history summaries by local day and per-area summaries by exact map revision, plus named mission cycles, phases, timeline markers, incomplete-run classification and typed initiators and commands.
- Broader typed teaming, survey, notification, schedule, readiness, charging-light and room-type data.
- Robot local MQTT password and hardware identifiers exposed on models; dataclass representations show model fields except credentials and sensitive identifiers.
- Fixed Classic app certificate request field names and added the `cryptography` dependency for certificate and image decryption.
- Expanded verification for Classic j7 obstacle images, multi-robot sessions and compatibility coverage.

## 0.1.0b1

First public beta of the async iRobot Home (Classic) cloud client.

- Account and robot discovery, typed state, settings, lifetime data and live watchers.
- Cleaning history, mission timelines, Smart Maps, room and zone geometry, and cleaning estimates.
- Cleaning commands and preferences, favorites, schedules, team operations and maintenance data.
- Read-only command-line interface and an offline mission history example.

A Classic j7 in the US has verified read coverage. Other models and regions, long-running subscriptions and write operations require further physical testing. See [compatibility](docs/compatibility.md).
