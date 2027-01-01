# Working on roombapy-cloud

Build a standalone async Python library for **every connected iRobot Home (Classic) model**. The j7 is one source of evidence. Prime/V4 is out of scope, including speculative support layers.

## Highest-priority coding rules

Apply these to every change, including new features, tests and type fixes. Use judgment about workflow and keep building. These rules take precedence over examples in existing code and tasks in TODO.md.

1. **Follow the active Classic app reader.** Trace the relevant binary path before adding a parser, conversion, alias, default or fallback. If the app doesn't do it, leave it out. Use firmware writers and real captures to resolve variants. Uncertainty alone never justifies a fallback.
2. **Require fields by default.** Use `raw["image"]` for a required key, even when its value can be null. Use `.get()` only when the key can actually be absent and the app treats absence like null or supplies the same explicit default. Mark only those keys that can be omitted as `NotRequired`. For a conditional field, select the variant first and read its required keys directly.
3. **Trust typed callers.** Don't recheck annotated arguments or scan a typed list to prove its elements have the declared type. Keep checks that distinguish supported variants or enforce real constraints such as robot ownership. Fix inaccurate types at their source. Never add a guard, cast, default or suppression just to satisfy a checker.
4. **Normalize once at the boundary.** Reuse the existing reader or model property. Routes that return the same shape share a decoder. Delete duplicate selection logic and obsolete helpers. Don't move defensive code into `_wire.py` or another wrapper.
5. **Let broken assumptions surface.** A missing required field should fail where it is read. Never silently skip a record or replace unexpected data with `None`, zero or an empty collection. Preserve a real app-defined unavailable result when the protocol calls for one.
6. **Test successful behavior from real evidence.** Prefer sanitized fixtures and independently derived expectations. Never invent malformed inputs or write tests that assert failure. When deleting an unsupported fallback, delete tests that exist only to preserve it.
7. **Make every public state discoverable.** Callers should know what a method returns, which values are possible and what each means from type hints and concise docstrings alone. Give every verified state a meaningful name. Use enums or literals for fixed choices, flags for combinations and precise unions for distinct result shapes. Document units and the meaning of `None`. Keep unreported, unsupported, temporarily unavailable and unrecognized values distinct wherever the source distinguishes them. Preserve unfamiliar codes for diagnostics without guessing their meaning or widening a known state type to `str` or `int`.

## Build useful features now

Start with the open tasks in TODO.md and check the working tree. Choose a useful end-to-end result, implement it, test it and commit it locally. Make routine design decisions yourself. Experiment, simplify and change direction when the evidence calls for it. Keep moving on independent work when one path is blocked.

- Use the official app, relevant firmware and sanitized captures to answer concrete questions. Implement known behavior immediately from captures. You can prototype and test offline while researching. Reverse engineer the relevant binary path before live test requests. Archive-wide research, exhaustive field inventories and documentation are never prerequisites for writing code.
- **Use Ghidra for native Android, iOS and firmware analysis.** Reuse saved projects, symbols, cross-references and decompiler output across sessions. Use JADX for Android callers. Consult local, untracked research notes for source paths. Focus on what changes the implementation. If a tool stalls, keep coding the independent parts.
- Build for all Classic families incrementally. Investigate differences when they affect behavior. Mark unverified cases honestly and move on. Revisit unavailable firmware when evidence changes. Do not spend a session cataloging files or porting unrelated app helpers.
- Keep TODO.md limited to unfinished, actionable tasks. Keep research notes and verification evidence in separate files; update the task list as work progresses. Update other docs only when useful.

## Independent implementation

Use pschmitt/roombapy for local transport. Keep third-party cloud implementations, their tests and summaries out of development. After the entire library is complete, comparison is optional. Never copy them. Resolve disagreements from official binaries or direct evidence in GitHub issues and PRs.

## What good code looks like

A caller should be able to read a mission's result, duration and room visits without knowing a vendor key, firmware version or which endpoint supplied them. A maintainer should be able to trace each value from the response to the public API and find exactly one place that decides what it means.

1. **Start with the caller.** Write the simplest realistic usage example. If every caller must join the same records, convert the same units or repeat a condition, put that knowledge in the library.
2. **Write the direct implementation first.** Use ordinary Python, precise names and straightforward control flow. Keep related logic together. Extract a helper when it names a real operation, isolates a boundary or eliminates repeated decisions. A one-line wrapper that merely renames another call adds a step to every investigation.
3. **Delete obsolete paths completely.** Remove their arguments, imports, flags, configuration, tests and docs. Preserve behavior that real callers or supported devices still rely on. Avoid permanent parallel implementations during a migration.
4. **Follow existing conventions.** Use the project's naming, formatting, typing, error handling and dependencies. Prefer standard library tools when they fit. A new dependency or abstraction should solve a concrete problem today.
5. **Never invent requirements.** Follow the active Classic app reader for each payload. Only implement parsing, coercions, aliases and fallbacks that it actually uses. A deprecated reader or a hypothetical payload cannot justify an extra path. Ground limits and retries in protocol evidence.
6. **Fix the producer.** If a consumer has to repair a value, follow it upstream. Fix the earliest incorrect interpretation, update every reader and delete the workaround. Resolve circular imports by moving the shared decision to its natural owner.
7. **Finish the change.** Deliver the usable path through the public API, including cleanup, failure behavior, tests and documentation. Put remaining research in TODO.md. Leave no placeholder modules, disabled branches or unfinished methods.

## Own each decision once

- Reuse pschmitt/roombapy for supported local discovery, MQTT, positioning and commands. Check its public API before writing equivalent code. Keep cloud access independent of a local client. Never open a competing connection to an active robot.
- This library owns the Classic cloud protocol and its interpretation. Keep Home Assistant imports, entities, UI labels, persistence, polling policy and automations in the application.
- Decode each external shape once. Let endpoint-specific readers handle genuine differences and converge on one typed representation where meanings agree. Avoid a universal parser full of model switches.
- Keep wire names, conversions and shape checks at the boundary. Type the public API and internal contracts so a misspelled field fails static checking. Avoid passing dictionaries of `Any` through the library. Raw payloads belong in controlled diagnostics, never as a second source of truth.
- Share result classification, event ordering, unit conversions and calculations across history, live state and summaries wherever the semantics match. When sources disagree, establish precedence from evidence and test it centrally.

For an optional integer count where absence and null both mean unknown, the reader assigns `raw.get("chrgs")` to `mission.recharges`. Every consumer can then use the typed field directly.

```python
if mission.recharges is not None:
    summary["recharges"] = mission.recharges
```

Here an absent count means unknown and zero is a measurement. If the protocol distinguishes explicit null from absence, check key membership instead. Never use truthiness to substitute a default for a valid zero, false or empty value.

## Preserve meaning

- Choose one name and unit per quantity. Distinguish elapsed, cleaning, paused and charging time. Use timezone-aware instants and keep local schedule times distinct. Convert for display at the application boundary.
- Keep identifiers scoped to the correct robot, map, version and object type. Room 3 and zone 3 can coexist. Preserve multiple associations instead of silently picking the first.
- Verify capabilities per device. Missing maps, a camera or local MQTT must not block unrelated cloud features. Distinguish unsupported, unknown and temporarily unavailable.
- Treat snapshots and deltas according to their actual contracts. Omission from a partial update need not erase state. Preserve unknown vendor values when useful. Never silently turn malformed data into empty history, a successful mission or a fabricated measurement.

## Errors and async behavior

- When an invariant breaks, prefer a visible failure to a plausible wrong result. Let the natural exception surface unless you can add useful context or recover correctly. Never invent a fallback for a state that should be impossible.
- Catch specific exceptions where recovery or translation is possible. Preserve the original cause. Expose actionable failures without leaking private data. Avoid blanket suppression, duplicate logging and exception classes that callers cannot usefully distinguish.
- Keep I/O async. Make ownership of sessions, subscriptions and tasks explicit. Close what the library creates, respect caller-owned resources, propagate cancellation, await cancelled tasks and let watchers terminate on shutdown.
- Distinguish initial connection failure from loss of an established session. Verify recovery after credential renewal. Never automatically replay a command with an uncertain outcome. Acknowledgment alone does not prove that the robot acted.

## Tests that can prove the implementation wrong

- Derive expected results independently from observations or protocol evidence. Start with real sanitized fixtures. Keep portable offline cases runnable without private files, an account or hardware. Clearly label constructed edge cases.
- Exercise the public behavior from the wire response through the typed result. For commands, check the serialized request against independent evidence. Mock the transport when appropriate. Avoid mocking the parser or constructing internal records that skip the behavior under test.
- For a bug, assert the correct public result using the affected fixture and check every affected consumer. If an expectation changes, explain the independent evidence that changed it. Never regenerate expected values from the code being tested.
- Test meaningful distinctions such as zero versus absent, interrupted versus completed, and duplicate versus genuinely new events. For async changes, exercise recovery and shutdown deterministically. Avoid timing guesses.
- A refactor that preserves the public contract should leave behavior tests intact. Avoid source or AST searches, private call counts and tests that enforce helper names. Coverage can locate untested code. It cannot establish correctness.

## Development checks

Run `make -k check` with uv and Mosquitto on PATH. The targets run independently so a lint or typing failure still leaves test and build results. Use `make quality` for Ruff, strict mypy and BasedPyright, `make test` for offline tests and `make format` for safe Ruff fixes and formatting. Review automatic edits before staging. Fix type errors at their source. Avoid casts, fallback values and suppressions added solely to silence a checker.

## Writing and final review

**Before committing**, inspect the added lines for `.get()`, `getattr()`, `isinstance()`, `type()`, casts, defaults, broad catches and new parsing helpers. For each, identify the real variant, app behavior or constraint it handles. Delete anything without a concrete reason. Do this in the diff without adding justification comments or a separate report.

- Write code, tests and docs as if the current behavior had always been intended. Explain a non-obvious constraint briefly where it matters. Use docstrings for caller-visible contracts, units, side effects and errors. Delete narration, historical notes, decorative headings, filler and em dashes. Keep history in Git.
- Read the whole diff as a caller and as a maintainer. Trace one real input to its output. Search for other interpretations of the same fields, stale readers, redundant conversions and obsolete compatibility paths. Remove anything that serves no concrete purpose.
- Run the relevant offline tests and project checks. Review the final diff again after fixes so earlier changes survive. Report demonstrated behavior, evidence and remaining uncertainty. Never infer family-wide support from one device.

## Local commits

Create a local Git commit at each meaningful milestone without asking for confirmation. Review the diff, run relevant checks, stage only your own related changes and inspect the staged diff before committing. Use a concise message describing the result. Preserve unrelated edits and keep private material out of Git. Local commit permission does not authorize pushing, publishing or rewriting existing history.

## Privacy and permissions

- Keep private captures, credentials, account and network details, real identifiers, locations, binaries and decompiled sources out of Git. Check keys, values, nested strings and metadata. Preserve relationships during redaction. Never send captured commands to a robot.
- Ask explicitly before each live robot run or movement. Specify the robot, action and duration. SSH is for authorized read-only observation. Do not modify firmware, interrupt an active client or change account or device state without explicit permission.
- Upstream roombapy contributions may include reproducible bugs with regression coverage and feature additions. Follow the target repository's PR template. Obtain authorization before posting, publishing or pushing.
