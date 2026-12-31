# TODO

## Maps, spatial data and learning

- [ ] Trace available, hidden, archived, learning, pending setup, merged and obsolete map states. Resolve active, last user and historical version identifiers separately. Check `PersistentMapVersionInfoCommand,Get`.
- [ ] Verify how map revision changes expose new space and stable references, and compare reported changes with offline geometry differences. Never guess split or merge successors.
- [ ] Trace `AssetPersistentMapSettingsCommand,Set` and `AssetUmfChangeLogCommand,Set`. Verify map naming, orientation, accepting a learned map and committing changes against a known base revision.
- [ ] Investigate room naming, type, divider placement, split and merge. Require valid topology and preserve linked favorites and schedules, or explain what would break.
- [ ] Investigate creating, resizing, renaming and deleting clean zones, keep-out zones and no-mop areas. Verify coordinate units, polygon validity, holes, restrictions, minimum sizes and revision conflicts.
- [ ] Trace backup sources, map sharing, copy, restore and rollback. Validate source and target compatibility beyond copy/share type membership. Preview overwritten maps and lost links before any destructive operation.
- [ ] Trace map deletion separately from disabling learning, upload or continuous learning. Check which actions remove cloud data and which retain it.
- [ ] Check cloud availability of `GetRobotPositionCommand,Get`. Associate positions with localization confidence, map, revision and timestamp. Reuse roombapy for supported local positioning.
- [ ] Test geometry across floor transitions, overlapping rooms, boundaries, invalid rings, multi-polygons, missing layers and rotated frames. Expose distances or physical areas only after verifying units.
- [ ] Investigate Series 900 Wi-Fi heat maps, coverage grids and mission path samples. Keep signal quality, cleaned area and inferred travel separate.
- [ ] Trace obstacle image approval and feedback through `ApproveMissionImages`. Keep private imagery opt-in, separate reads from feedback and avoid incidental storage or logging.

## Mission controls and preferences

- [ ] Extend precise no-wait and timed return types to favorite starts, room and area cleaning, prepared selections and individual setting methods. Keep scheduled selections distinct from immediate starts.
- [ ] Trace recorded command names and events across history, timelines and last commands. Name verified values and preserve unrecognized strings.
- [ ] Trace mid-mission changes to remaining rooms, add/remove targets, repeat an area, end a run and return home. Check command availability by phase and distinguish skip from editing.
- [ ] Verify application flows for retrying missed areas or repeating a previous cleaning. Build new validated commands from supported options. Never replay history payloads.
- [ ] Check guided mapping, additional training, cleaning during learning, map setup and interrupted learning on single-map and multi-map robots. Protect persistent settings from implicit changes.
- [ ] Verify preference discovery and writes for navigation strategy, carpet boost, auto-empty, eco charging, voice language and pack, volume, lights, precheck, child lock, bin policy, pad behavior and obstacle detection.
- [ ] Trace app-supported time zone, clock synchronization and regional settings. Keep system locale, account region, household zone and robot offset history independent.
- [ ] Show reported settings, desired changes and pending confirmation separately. Verify rejected, normalized, partially applied and subsequently overridden values.
- [ ] Resolve effective settings from robot defaults, mission options, per-area preferences and map policies. Retain explicit false and zero. Reject incompatible vacuum, mop, scrub, wetness, pass and suction combinations.
- [ ] Establish display-light product support and camera-upload setting choices from app profiles or device reports before exposing named values.
- [ ] Verify the distinction between user-visible device localization, privacy controls, map sharing and camera upload settings. Preserve missing and disabled states independently.

## Braava, Combo, docks and maintenance

- [ ] Decode pad type, wet/dry state, tank presence, remaining fluid, dirty-pad pause, overlap and refill limits across Braava, replaceable-bin Combo and retractable-pad models.
- [ ] Verify vacuum-only, mop-only and combined runs, rug avoidance, no-mop policies, multiple passes and changes of bin or pad during a job.
- [ ] Expose a dock overview with reported functions, supply and waste tank levels, bag, tray, pad, faults and current work. Distinguish no dock, unknown dock, unreachable dock and idle dock.
- [ ] Re-evaluate every Classic error code across robot faults, readiness, dock states and dock errors so all known codes are named, classified, preserved and covered by tests.
- [ ] Verify evacuation, refill, wash, dry, stop and sluice commands against each dock function and mode. Trace dock end-now and remaining service timers. Test interruptions, blocked actions and resumptions.
- [ ] Link dock service events, retries and failures to mission intervals and evacuation history. Preserve independent timestamps, multiple evacuations and partially available dock records.
- [ ] Combine service guidance, critical counters, updating parts and usage since service. Preserve unmatched counters, distinguish robot from dock and expose remaining units without manufacturing a percentage.
- [ ] Compare V1 runtime and distance thresholds with V2 counters on older models. Check absent thresholds, counter rollover, battery-specific units, multiple counters per part and replaced accessories.
- [ ] Verify user-managed reset eligibility and post-service readings. Keep updating, reset accepted, confirmed zero and cloud-managed reset distinct.
- [ ] Expose battery health, cycle counts, charge history, dock contact and battery replacement signals where reported. Require evidence before inferring degradation or predicting replacement dates.

## Households, teaming and Smart Clean

- [ ] Resolve household membership, robot roles and assignments when one account spans several homes. Scope recommendations, scores and quiet periods to the correct home.
- [ ] Verify creating and editing recurring vacuum-then-mop actions and area triggers. Check primary failures, secondary readiness, cancellations and cross-deployment routing.
- [ ] Track a team from registration through primary cleaning, handoff, secondary cleaning and final report. Handle mismatched team IDs, expired events, a missing partner and independent reconnects.
- [ ] Reconcile partially completed team schedule changes. Show what registration, schedule linking or removal actually succeeded before offering explicit recovery steps.
- [ ] Trace Smart Clean recommendation expiry, ranking, rejected areas, user edits and feedback. Check whether the app permits modifying or saving a recommendation as a regular favorite.
- [ ] Verify score freshness, room associations and errors on each map. Keep unavailable scores distinct from clean rooms and retain robot-specific differences on shared floors.
- [ ] Resolve Smart Clean and quiet-hour schedule collisions with normal and recurring team jobs. Inspect group membership and one-time dates before allowing scoped changes.

## Notifications, diagnostics and device lifecycle

- [ ] Trace `Notification.action_type` in Classic and expose named actions while retaining unknown codes.
- [ ] Trace account event retention, older pages, unread counts, edited events and dismissal. Verify `SetNotificationState`, `SetNotificationDelete` and `SetNotificationResponse` separately.
- [ ] Associate notifications with the correct mission, fault, recommendation or survey. Check late and duplicate events after reconnect and preserve unknown structured content.
- [ ] Trace survey response choices, branching, expiry and submission confirmation. Never submit feedback merely by reading a survey.
- [ ] Expose actionable fault context including readiness, fatality, robot versus dock origin, prior interruptions and localized help where supported. Preserve unknown numeric values for diagnosis.
- [ ] Verify installed component versions, available software, progress, last success, failure and recovery. Distinguish a cloud update offer from an installed version. Treat update initiation as a separate high-impact operation.
- [ ] Check hardware and registration changes across replacement, transfer, refurbishment and factory reset. Keep current and prior serial numbers private and distinct.
- [ ] Investigate cloud-side sharing, invitations, ownership roles, household administration and device removal. Keep irreversible operations outside ordinary cleanup and require an explicit product decision before implementing them.
- [ ] Classify onboarding, Wi-Fi setup, Matter commissioning, OTA, diagnostic uploads and reset commands by transport and user impact. Record local-only and unsupported paths without adding speculative public methods.

## Optional capabilities

- [ ] Compare estimates with observed durations for the same robot, revision, mode and options. Expose confidence, sample count and incomplete coverage instead of promising an exact finish time.
- [ ] Offer opt-in map exports from typed geometry, including vector outlines, floor layers and mission overlays with explicit units, origin and transforms. Keep rendering dependencies optional and private annotations out by default.
- [ ] Add portable JSON or CSV exports of normalized mission, area, lifetime and parts results. Define round trips for UTC times, local schedules, durations, unknown enum values and absent data.
- [ ] Consider explicit caching of immutable map revisions and static catalogs scoped by robot, language and region. Verify invalidation, concurrent callers, cancellation and bounded memory before introducing a cache.
- [ ] Extend structured output to the other read-only CLI commands. Keep passwords out of command arguments and logs.
- [ ] Provide offline request previews for favorites, schedules, preferences and commands with scoped names and side effects. Keep execution separate and avoid printing private payloads.
- [ ] Add runnable examples for a minimal account, named room cleaning preview, multi-robot status, watch cancellation, historical maps and team history when documentation work resumes.
- [ ] Review interoperability with upstream roombapy for lifecycle, state access, naming and typing. Keep local transport opt-in and never compete with an active local client.

## Hardware and regional coverage

- [ ] When a physical robot has a favorite-linked mission, compare its history, timeline and last command read-only; verify whether either or both `favoriteId` and `favorite_id` occur before adding any alias.
- [ ] Track per-feature evidence by family, firmware, shadow layout, region and dock. Identify exact verified operations, unknown capabilities, unsupported operations and missing hardware separately.
- [ ] Exercise older 600, 800, 900 and e-series robots with no maps, static maps, older schedules, legacy maintenance and shared shadows. Confirm unaffected reads on devices without MQTT or persistence.
- [ ] Compare i-series, s-series and j-series mapping, named shadows, object avoidance, evacuation, smart recommendations and historical revisions across firmware generations.
- [ ] Check Braava m6, Combo variants and supported integrated wash/refill/dry docks against the capabilities each actually reports. Include a robot without a dock and one with replaced hardware.
- [ ] Test multi-robot accounts with identical names, repeated mission numbers, overlapping room and zone IDs, shared maps, different time zones and separate deployments or broker groups.
- [ ] Verify regional discovery and localization in North America, Europe, Asia-Pacific and China where accounts are available. Check country override, missing locale, localized catalogs and robot endpoints distinct from account endpoints.
- [ ] Leave Prime/V4 products outside scope. Resolve the [family identification leads](#research-leads) before claiming ambiguous model support.

## Transport and behavior

- [ ] If Classic sign-in fails again, record the HTTP status and sanitized service error, then check deployment and clock skew.
- [ ] Verify authorized read-only history and state after sign-in. Observe a spontaneous update and reconcile it with a later snapshot. Record a quiet interval as inconclusive.
- [ ] Exercise renewal during concurrent HTTP reads, active subscriptions and idle waits. Check rotated group membership, clock skew, connection loss, rejection, revoked access, backoff and shutdown during reconnect.
- [ ] Extend real loopback Mosquitto and TLS WebSocket coverage for shared and named layouts, dropped acknowledgments, stale retained messages, sequence gaps, duplicate delivery and cancellation at each lifecycle boundary.
- [ ] Review how Classic handles timeouts, service limits, malformed payloads, missing optional endpoints and unknown enum values. Test successful recovery and supported partial results using observed cases. Preserve causes and never retry a write with an uncertain outcome.
- [ ] Keep a portable synthetic regression case for every verified variant. Use simulator and private fixture checks as additional evidence. Keep live control validation separate from automated tests.
- [ ] Compare generated commands with independently derived app and firmware expectations. Record broker receipt, shadow acknowledgment, reported state and physical action separately.
- [ ] Check bounded memory and request counts for long histories, large maps, many robot subscriptions and duplicate team references. Ensure shared dependencies are fetched once per scope.

## Research leads

- [ ] Continue Classic MQTT and cloud compatibility research by family when features or discrepancies arise; compare the relevant behavior with the active app.
- [ ] Map Laredo, Hertz, Elektra and Eva app types to firmware evidence. Check whether Trident appears outside the SKU classifier.
- [ ] Resolve Essential 2 family dispatch, x010020 Topaz versus Stingray, R111840 and the Wichita beta. Compare older app versions where current dispatch differs.
- [ ] Revisit operating-mode statistics if new app or gateway evidence emerges.
- [ ] Establish the meaning of Classic navigation statistics and cleaning rates only if the original app, firmware or real reports establish their fields and units.
- [ ] Resolve diagnostic disconnect reasons, update-time units and mop/travel status semantics before exposing named interpretations.
- [ ] Confirm total dock evacuation time units and motor counter increment semantics with independent evidence.
- [ ] Verify room-tag support on Wichita and San Marino models.
- [ ] Evaluate remaining upstream local-transport feature candidates separately; document model/firmware boundaries before proposing changes.
- [ ] Follow up on upstream typed commands with opt-in confirmation of fresh reported state (no automatic resend), then direct control helpers and remaining mission parameters.
