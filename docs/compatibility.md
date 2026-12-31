# Compatibility

roombapy-cloud is for connected devices supported by iRobot Home (Classic). Devices that require the separate Roomba Home application (Prime/V4) are out of scope. A retail model name alone does not establish which operations the robot supports; the client uses reported capabilities.

## Current real-world coverage

| Device | Evidence | Still to verify |
| --- | --- | --- |
| Classic j7, firmware 24.29.3, US region | Account sign-in, mission history, persistent maps, geometry, settings and initial state snapshots, schedules, lifetime counters, maintenance reads, obstacle image metadata and encrypted bundle decryption | Spontaneous state updates, automatic cloud session renewal and physical outcomes of cloud commands |
| Other Classic 600, 800, 900, e, i, s, j, Essential, Essential 2, 10 Max, Combo and Wichita models | Offline test cases and selected family-level implementation evidence | Operation-by-operation physical testing |
| Classic Braava mops, compatible docks and multi-robot households | Offline cases | Physical features, account routing and mixed robot operations |
| Other account regions | Country selection is implemented | Real account sign-in and service availability |

## How evidence is assessed

- Physical tests cover only the model, firmware, region and operation actually tested.
- An initial snapshot and an ordinary update are different observations. A quiet watch does not establish event delivery or renewal.
- Portable tests exercise model parsing, request construction, local broker behavior and resource cleanup with synthetic data. They do not prove that a particular robot accepted a write or moved.
- Unsupported and unreported features are distinct. Missing values are not substituted with false, zero or an empty collection.
- Local robot transport and positioning belong to [roombapy](https://github.com/pschmitt/roombapy), not the cloud client.

## Reporting compatibility problems

Please include the robot model, firmware version, account region, feature being tested and observed behavior. If including logs, remove account identifiers, credentials, tokens, device identifiers and private map data. See [TODO.md](../TODO.md) for open verification work.
