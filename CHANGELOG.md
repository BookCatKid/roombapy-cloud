# Changelog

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
