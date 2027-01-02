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
- [ ] Resolve obstacle event types and class labels. Check how Classic distinguishes partially reviewed images and superseded missions.
- [ ] Trace obstacle image approval and feedback through `ApproveMissionImages`. Keep private imagery opt-in, separate reads from feedback and avoid incidental storage or logging.

## Mission controls and preferences

- [ ] Trace mid-mission changes to remaining rooms, add/remove targets, repeat an area, end a run and return home. Check command availability by phase and distinguish skip from editing.
- [ ] Verify application flows for retrying missed areas or repeating a previous cleaning. Build new validated commands from supported options. Never replay history payloads.
- [ ] Check guided mapping, additional training, cleaning during learning, map setup and interrupted learning on single-map and multi-map robots. Protect persistent settings from implicit changes.
- [ ] Verify preference discovery and writes on physical models for carpet boost, auto-empty, eco charging, voice language and pack, volume, lights, precheck, child lock, bin policy, pad behavior and obstacle detection.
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
- [ ] Expose remaining battery health, charge history, dock contact and battery replacement signals where reported. Battery type, manufacturing date and charge cycles are already exposed separately. Require evidence before inferring degradation or predicting replacement dates.

## Households, teaming and Smart Clean

- [ ] Resolve household membership, robot roles and assignments when one account spans several homes. Scope recommendations, scores and quiet periods to the correct home.
- [ ] Verify the mop-specific command for recurring vacuum-then-mop actions and area triggers separately from vacuum fan settings. Check primary failures, secondary readiness, cancellations and cross-deployment routing.
- [ ] Track a team from registration through primary cleaning, handoff, secondary cleaning and final report. Handle mismatched team IDs, expired events, a missing partner and independent reconnects.
- [ ] Reconcile partially completed team schedule changes. Show what registration, schedule linking or removal actually succeeded before offering explicit recovery steps.
- [ ] Trace Smart Clean recommendation expiry, ranking, rejected areas, user edits and feedback. Check whether the app permits modifying or saving a recommendation as a regular favorite.
- [ ] Identify who updated Smart Clean favorites and room scores. Verify how favorite order affects single and paired jobs.
- [ ] Verify score freshness, room associations and errors on each map. Keep unavailable scores distinct from clean rooms and retain robot-specific differences on shared floors.
- [ ] Resolve Smart Clean and quiet-hour schedule collisions with normal and recurring team jobs. Inspect group membership and one-time dates before allowing scoped changes.

## Notifications, diagnostics and device lifecycle

- [ ] Trace account event retention, older pages, unread counts, edited events and dismissal. Verify `SetNotificationState`, `SetNotificationDelete` and `SetNotificationResponse` separately.
- [ ] Associate notifications with the correct mission, fault, recommendation or survey. Check late and duplicate events after reconnect and preserve unknown structured content.
- [ ] Verify survey expiry, answer submission and confirmation. Keep follow-up questions and links read-only until the caller explicitly acts.
- [ ] Expose actionable fault context including readiness, fatality, robot versus dock origin, prior interruptions and localized help where supported. Preserve unknown numeric values for diagnosis.
- [ ] Verify installed component versions, available software, progress, last success, failure and recovery. Distinguish a cloud update offer from an installed version. Treat update initiation as a separate high-impact operation.
- [ ] Check hardware and registration changes across replacement, transfer, refurbishment and factory reset. Keep current and prior serial numbers private and distinct.
- [ ] Investigate cloud-side sharing, invitations, ownership roles, household administration and device removal. Keep irreversible operations outside ordinary cleanup and require an explicit product decision before implementing them.
- [ ] Classify onboarding, Wi-Fi setup, Matter commissioning, OTA, diagnostic uploads and reset commands by transport and user impact. Record local-only and unsupported paths without adding speculative public methods.

## Optional capabilities

- [ ] Compare estimates with observed durations for the same robot, revision, mode and options. Expose confidence, sample count and incomplete coverage instead of promising an exact finish time.
- [ ] Add portable JSON or CSV exports of normalized mission, area, lifetime and parts results. Define round trips for UTC times, local schedules, durations, unknown enum values and absent data.
- [ ] Consider explicit caching of immutable map revisions and static catalogs scoped by robot, language and region. Verify invalidation, concurrent callers, cancellation and bounded memory before introducing a cache.
- [ ] Provide offline request previews for favorites, schedules, preferences and commands with scoped names and side effects. Keep execution separate and avoid printing private payloads.
- [ ] Add runnable examples for a minimal account, named room cleaning preview, multi-robot status, watch cancellation, historical maps and team history when documentation work resumes.
- [ ] Review interoperability with upstream roombapy for lifecycle, state access, naming and typing. Keep local transport opt-in and never compete with an active local client.

## Hardware and regional coverage

- [ ] When a physical robot has a favorite-linked mission, compare its history, timeline and last command read-only; verify whether either or both `favoriteId` and `favorite_id` occur before adding any alias.
- [ ] Track per-feature evidence by family, firmware, shadow layout, region and dock. Identify exact verified operations, unknown capabilities, unsupported operations and missing hardware separately.
- [ ] Exercise older 600, 800, 900 and e-series robots with no maps, static maps, older schedules, legacy maintenance and shared shadows. Confirm unaffected reads on devices without MQTT or persistence.
- [ ] Compare i-series, s-series and j-series mapping, named shadows, object avoidance, evacuation, smart recommendations and historical revisions across firmware generations.
- [ ] Check Braava m6, Combo variants and supported integrated wash/refill/dry docks against the capabilities each actually reports. Include a robot without a dock and one with replaced hardware.
- [ ] Verify regional discovery and localization in North America, Europe, Asia-Pacific and China where accounts are available. Check country override, missing locale, localized catalogs and robot endpoints distinct from account endpoints.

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
- [ ] Expose Classic navigation statistics or cleaning rates only if the original app, firmware or real reports establish their fields and units.
- [ ] Trace whether Classic exposes live-view timeline events and their end statuses. Verify active and planned area status codes separately from finished visits.
- [ ] Resolve remaining mop/travel timeline status codes only if the app or firmware supplies named meanings.
- [ ] Evaluate remaining upstream local-transport feature candidates separately; document model/firmware boundaries before proposing changes.
- [ ] Follow up on upstream typed commands with opt-in confirmation of fresh reported state (no automatic resend), then direct control helpers and remaining mission parameters.

## Comparative Classic coverage audit

### Priority: older Classic robots and history

- [ ] Verify next and previous windows on a 980 or i7 retaining more than 100 missions. The Classic 7.18 serializer selects `maxReports` or `maxAge`. The j7 returned no continuation headers in the tested windows. Confirm the actual cursor, page order, repeated boundary records, short and empty pages, and omitted timelines before adding an iterator.
- [ ] Obtain i3+ and older reports with reverse order or a shared mission-end timestamp on several visits. The Lewis, Sapphire, Ruby and Topaz histories have nonchronological events but no shared-end example. Compare adjacent room, zone and travel boundaries with true end times. Preserve repeated visits, uncertain completion and traversal-only crossings without inferring cleaning from area thresholds.
- [ ] Verify number reuse after replacement and rollover, plus delayed publication of conflicting terminal reports. Compare the same robot’s status, lifetime counters and successive windows before and after publication. Topaz’s simulator shows counter 124 but no matching history. Keep number-only evidence and conflicting reports ambiguous until a stable identity is proven.

### Battery, maintenance and fault observations

- [ ] Obtain repeated 980 part reports across service and subsequent use. Verify whether -1 persists for untracked parts, whether a reset is offered, and what readback confirms. Android 7.18 sends -1 through its updating branch. Do not infer a permanent state from one report.
- [ ] Verify powered-on totals, charging failure and abort history, chemistry-specific counts and battery capacity scaling on older and newer models. Sapphire separates `bbsys` RBB_RUN_TIME (ids 1/2) from cleaning time (ids 5/6); `nLithF` counts non-zero `APP_CHARGE_ABORT` events, `nChgErr` counts non-zero fatal charging-error reports, and `estCap` saves the 16-bit `BatteryRawData` value on `APP_CHARGE_COMPLETE` without scaling. Compare with the existing cycle, charge and mission averages and installed pack readings. Avoid health forecasts.
- [ ] Verify per-run pause, lift, stuck and stall observations against the corresponding lifetime counters. Resolve the remaining pickup and stuck ambiguities before naming these totals; Sapphire/Ruby/Stingray/Soho/Lewis cliff writers sum all eight lifetime cliff slots into `nCliffsF` and write zero to `nCliffsR`. Preserve missing sensor reports independently.
- [ ] Collect a lower-battery mission with timestamped `batPct` at start, every dock arrival and recharge departure, and finish. Check each field timestamp against phase boundaries and mission identity. J7 100%-battery missions 955 and 956 supplied start, dock and finish phases without a recharge; no simulator history supplies recharge samples. Sapphire offline thresholds would refuse a 2% start, trigger recharge below 0x15% (≤20%), and resume at 85% or an 85-minute fallback; use a start around 13–20% for a future test. Separate consumption from charge added and require complete legs before exposing totals or testing estimates.
- [ ] Join part counters and usage to faults and localized cleaning or replacement guidance only on verified part identities. Check whether help references apply to the same model, locale and service action. Preserve multiple matches. Keep translations, reminders and snooze policy in consumers.

### Mission analytics, live observations and map semantics

- [ ] Collect completed reports and contemporaneous predictions with the same robot, floor, exact revision, target and explicit operating mode. The six Android history sets omit mode. Separate full-home, travel, interrupted, skipped, recharging and docking intervals. Compare sample count, dispersion and median prediction error without assigning a mode from present settings.
- [ ] Verify by-mode room use from reported per-area modes on matching revisions. Define observation windows for streaks, usage and wear trends, and channel changes before inferring continuity. Use the paired report counts and rates already exposed by mission and daily summaries. Keep missing observations visible.
- [ ] Verify explicit recovery after a stuck event using a live timeline with pause, resume and partial cancellation, then its delayed history. Lewis 110 has five completed visits starting after error 24. A finish marker or later visit does not prove recovery, publication or readiness for a new job. Compare phase, fault, readiness and observation timestamps across transitions.
- [ ] Find a Classic mission coverage-strategy field independent of settings `navStrategy`, pass overlap, operating mode and pad category. Available Classic app/firmware have no `coverageStrategy`/`coverage_strategy` mission field; Android `NavStrategy` (`Random`, `Systematic`, `Invalid`) is a settings value. Verify a model-specific writer before offering more choices. The R111840 simulator supports random and systematic navigation. Check availability on physical models.
- [ ] Pair complete local poses from roombapy with simultaneous Classic UMF readings for one robot, floor and revision. A partial j7 capture matched the active map and room route in UMF coordinates but began with a stale pose and dropped after 90 s. Verify axis origin, handedness, units, confidence, resets and discontinuities before transforming paths. Room and saved-zone containment and edge classification already operate on map coordinates.
- [ ] Reproduce the j8+ mismatch with the exact prepared payload and current robot metadata. Sapphire checks map ID and a supplied user revision; a j7 room-only start accepted the older supplied user revision while the active robot revision differed. Verify legacy room-only active revision versus modern user revision for rooms and zones, and correlate refusal 24 with history 224 before attributing a specific conflict. Never omit the version or replay a command.
- [ ] Verify older robot schedule capacities below Sapphire’s applied 21-entry limit and concurrent editor updates. Classic 7.18 rejects more than 14 multi-entry rows; the j7 accepted, echoed and restored 21 rows exactly. Verify any lower device limits. Compare a real `sched=2` Topaz readback with Soho’s `cmdStr` and Topaz’s simulated `cmd`. Preserve larger existing snapshots on reads.

Do not duplicate existing Classic cloud control, capability decoding, schedule/favorite management, mission and area summaries, typed geometry, revision comparison, SVG export, dock history, scores, notifications or teaming. HA entity state, persistent caches, UI rendering and curated floorplans, automation policies, presence scheduling, automatic retries and battery-aware start orchestration belong to applications. Non-Classic map editing, live map streaming and commands are not evidence for Classic support.

### Field-by-field compatibility leads

The following concrete candidates expand the audit above. A named wire field in another library is not proof of its meaning or Classic availability. Check each against the current Classic app, relevant firmware or sanitized observations before adding a model property. Related tasks above should be closed together once the corresponding evidence and behavior are complete.

#### Classic history and live metrics

- [ ] Find a cloud-delivered `signal` sample with field timestamps and establish its Classic route. Stingray reads `rssi` and `noise` from the interface and computes `snr` by subtraction. Trace unavailable sentinels and verify freshness before exposing dBm and dB. Signal group 1 differs from the status and presence groups.
- [ ] Confirm legacy visit codes and whether 1 always implies another pass. Soho and Daredevil/Lewis map CleanStatus 2 (interrupted) to 2 and aborted/cancelled to 3; Daredevil emits 1 only for finished with remaining passes. Ruby, Stingray and Sapphire use a different coverage-status table (4→6, 5→5, 6/7→8, 8→4, 9→7; 1→1 only when its bool is false) and are the only observed writers of code 4. Keep code 4 distinct from the app’s UPCOMING grouping and do not generalize its reason to older builds.
- [ ] Trace gateway outcomes paired with firmware `timeboxEnd`, `usrSlp`, `usrSpt` and `batcncl`. Lewis 118 and 112 pair `plcDoc` with `cncl`. Sapphire and Marconi tables establish raw strings, while Android 7.18 `MissionHistoryItem` recognizes only `ok`, `full`, `stuck`, `cncl`, `bat`, `schErr`, `busy`, `none`, `inc` and `empty`; none of these extra strings have an app classification. Keep original spelling and gateway result separate.
- [ ] Verify a physical 980 returning zero-duration paused reports and compare gateway history with its runtime and lifetime shadows. Both 2.4.6-3 Wi-Fi images list `mission`, `bbrun` and `bbmssn` separately. Confirm whether any history response is aggregate-only. Never equate window length with lifetime missions.

#### Lifetime, charging, battery and consumables

- [ ] Establish the scale and reset window of `RBB_ESTIMATED_CAPACITY` (`bbchg3.estCap`) from a calibrated pack reading on the same robot. Sapphire writes RBB id `0x29` from the 16-bit `BatteryRawData` field on `APP_CHARGE_COMPLETE` without scaling. Verify the 980, NiMH and modern lithium writers separately. The simulator values alone cannot establish mAh or a health percentage.
- [ ] Find a physical 900-series report with `nLithChrg` and `nNimhChrg` and verify each count across a pack change. Available modern cleantrack builds have no writer for them; only the 2.4.6-3 Wi-Fi key lists mention these keys. Keep chemistry counts separate from installed chemistry and energy.
- [ ] Trace powered-on time separately from cleaning runtime on older families and confirm charge abort/error history. Sapphire `bbsys` maps RBB_RUN_TIME_HOURS/MINUTES (ids 1/2), while `_rbb_update_cleaning_time` increments RBB_CLEANING_TIME ids 5/6. `nLithF` increments only for non-zero `APP_CHARGE_ABORT` events; `nChgErr` counts non-zero fatal charging-error reports. Keep these independent of the robot's average cycle, job and charge minutes.
- [ ] Verify reset ownership on older firmware with an omitted `reset_by` and compare after a genuine service. The Classic dashboard uses User versus Cloud for reset controls and initializes an omitted value to User. Do not use this as the identity of the previous operator.
- [ ] Preserve an older minutes-only part response separately from `count_remaining`. Android 7.18 `CoreRobotHealthCountType` lists only `Minutes`, `Missions`, `ComboMissions`, `Evacs`, `Battery` and `PadWashesUsed`; no V2 square-feet counter exists, and `FEET` belongs only to legacy V1 `Distance` thresholds. Do not substitute V1 distance thresholds or legacy minutes for `count_remaining`.

#### Map version metadata and localization

- [ ] Confirm shared-map ownership of `robot_pmapv_id` through a newly learned map or revision change. Successive j7 post-mission revisions kept `robot_pmapv_id` equal to the active version and current state map while `user_pmapv_id` stayed fixed; compare both participants on a shared map.
- [ ] Trace what advances `last_pmapv_ts` when it differs from both root and active creation times. On j7 it matched each newly created active revision’s `create_time`; compare further revision lists to `SmartMap.last_version_at` (UTC seconds). Do not use it to choose a floor.
- [ ] Reproduce distinct active and committed user revisions on i7+ and s9+ with the same map. Verify the selected revision for history, display and targeting as each advances. The j7 read returned distinct active and user geometry.
- [ ] Verify rotation, sign and pivot using at least two known non-collinear positions and orientations from the same exact revision. Compare the UMF robot and user angles with revision metadata and local readings. Keep display rotation separate from physical localization.

#### Dock, profiles and model capabilities

- [ ] Determine how quiet-mode support and spoken prompts are advertised by each family. No Classic app/firmware `cap.dSpot` field exists; Android only has unrelated Altadena `didSpotClean` callbacks and firmware has quiet-navigation flags without a capability key. The live j7 reports `pose:2` and `lang:2`; keep local positioning in roombapy and verify whether language selection implies spoken prompts.
- [ ] Determine whether the registration `name` ever differs from the editable account name and whether it identifies a product. Keep the registered family, series, variant and built-as SKU independent of profile selection. Compare a replacement with different built-as and current SKUs.
- [ ] Obtain a nonempty Classic automation and matching connection list. Android’s AutomationProvider reads account-level leave/return routines separately from household schedules. Validate enabled and one-time flags, day and time windows, favorites versus robot commands, connection availability and scope. An empty service list alone cannot establish routine support.

#### Additional parser discrepancies and specific timeline fields

- [ ] Pair an ordinary i7 charging dock and an idle Clean Base with real reports. The library adds evacuation capability from any numeric dock state, including 300, while Android `DockStatusProvider::createEvacDockData` maps 300 to `EvacuationDockMode.Invalid` and `ReadyStatusContentSpec` builds the action only for `Ready` (states 301, 305 or 355 with bin present). Do not advertise `EVACUATE` from numeric state alone; missing firmware or part number cannot distinguish the dock types.
- [ ] Map `bbchg.smberr` error/status codes without treating them as a cumulative count. Sapphire appends the 16-bit `BatteryRawData` field at `+0x40` to queue id 3 when non-zero error bytes `+0x45`/`+0x46` change, and the sender reads slot 0 as a scalar; the live j7 values were non-monotonic. Do not treat `bbrun.nStuck` as a dedicated stuck counter: Sapphire increments RBB id `0x25` from fatal/recoverable AppNotification paths.
- [ ] Obtain an untouched older daily schedule and compare with Atlantis’s seven disabled zero-time entries. Classic requires seven cycle, hour and minute values. Confirm whether the gateway omits the whole schedule or supplies nulls before setup. Preserve disabled times without padding.
- [ ] Verify a real hidden or deleted Classic map response and distinguish a missing map from `visible=false`. Compare the list header orientation with the downloaded revision across a user rotation. The two readings remain separate.
- [ ] Obtain a multi-subregion timeline and confirm `conPasses` and `passCount` values and resets between passes and rooms. Sapphire unpacks `CleanRegionEventArg`: multi-subregion passes `required_passes + 1` to `conPasses`, single-subregion passes `pass_id + 1` to `passCount`, and the multi-subregion selector is a separate boolean field.
- [ ] Pair a timestamped evacuation timeline carrying `state` or `error` with dock history for the same mission, including a retry. The Android examples have 126 evacuation intervals without these details. Keep intervals and service reports independent until the join is verified.
- [ ] Obtain a household response with `robot_pmap_sharing` and compare it with member capabilities and an individual map’s share permission. Household robot record creation is exposed separately. Check re-association before deriving ownership age.
- [ ] Look for a Classic exception or one-time Do Not Disturb override in an actual household response and its consuming reader. The 7.18 frequency table only registers ONCE and WEEKLY. Verify biweekly, monthly, after/until, append/exclude and reminder fields independently before expanding those types. Keep partially understood groups read-only.

#### Remaining concrete map and part leads

- [ ] Obtain a Combo j9+ c975840 counter report for part 135 and verify `count_type`, used and remaining counts against completed missions and runtime minutes. The US catalog confirms a cleaning pad and two SKUs but no unit. Keep Braava pad identities separate.
- [ ] Observe a post-service report with `count_used` but no `count_remaining` and compare later readings of that part generation. Preserve unknown remaining values even when legacy minutes are present. Label any separate same-generation estimates explicitly.
- [ ] Verify `last_updated_ts` across an ordinary increment and a reset. On j7 it stayed absent for part 48 and unchanged on parts 46 and 47 across two cleaning missions. Avoid assuming a service date or calculating wear rate from it.
