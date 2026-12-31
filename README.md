# roombapy-cloud

Async Python library for iRobot Home (Classic) cloud services. Read cleaning history, monitor robots and manage cleanings from one client for your account. No local MQTT connection is required. Use [roombapy](https://github.com/pschmitt/roombapy) for local communication and positioning.

This is an unofficial early beta. The target is every connected Classic Roomba and Braava model, not devices that use the separate Roomba Home app (Prime/V4). Cloud reads have been tested on a Classic j7 in the US; other models, regions, long-running subscriptions and many write operations still need real-world testing. See [compatibility](https://github.com/BookCatKid/roombapy-cloud/blob/main/docs/compatibility.md).

## Installation

Python 3.12 or later is required. Once the first beta is published to PyPI, install it with:

```sh
python -m pip install --pre roombapy-cloud
```

From a source checkout, use `uv sync` for development or `uv pip install .` in an existing environment.

## Getting started

Sign in to your own iRobot account and read recent cleaning history. Dates and durations are returned as typed values; a missing measurement is not treated as zero.

```python
import asyncio
from getpass import getpass

from roombapy_cloud import RoombaCloudClient


async def main() -> None:
    email = input("Email: ").strip()
    password = getpass("Password: ")

    async with RoombaCloudClient(email, password) as cloud:
        for robot in await cloud.robots():
            print(robot.name or robot.sku, robot.software_version)
            for mission in await cloud.mission_history(robot, limit=5):
                print(
                    mission.started_at,
                    mission.outcome,
                    mission.duration_minutes,
                )


asyncio.run(main())
```

The client detects the system country. Pass `country_code="GB"`, for example, if the account uses a different region. The context manager closes the client's connections. Use `uv run python examples/mission_history.py` to try a working history example with synthetic data and no account or robot.

## What you can do

The `RoombaCloudClient` is the entry point for cloud operations. The examples below assume an open `cloud` client and a `robot` from `await cloud.robots()`.

| Feature | API |
| --- | --- |
| Account inventory | `robots()`, `inventory()`, `resolve_robot()` |
| Robot state and settings | `state()`, `states()`, `settings()`, `current_job()`, `available_actions()` |
| Live updates | `watch()`, `watch_all()`, `watch_settings()`, `watch_schedule()` |
| Cleaning history | `mission_history()`, `mission_detail()`, `household_history()`, `area_history()` |
| Maps and estimates | `smart_maps()`, `map_geometry()`, `mission_map()`, `time_estimates()` |
| Obstacle images | `obstacle_image_metadata()`, `obstacle_image_url()`, `obstacle_image_bundle()`, `obstacle_images()` |
| Cleaning controls | `start()`, `pause()`, `resume()`, `stop()`, `dock()`, `clean_rooms()`, `clean_areas()` |
| Planning | `schedule()`, `upcoming_cleanings()`, `favorites()`, `preview_selection()` |
| Maintenance | `lifetime()`, `maintenance_parts()`, `maintenance_alerts()` |

Features depend on the robot's reported capabilities. For example, a model without persistent maps cannot clean named rooms, but history and ordinary cleaning control can still be available.

### Live state

Use `await cloud.states()` for a one-time snapshot of all account robots.
Each result has either a state or an individual service error, in account order.

The async iterator yields a current snapshot followed by updates. Close it when you stop watching, even if the account client remains open.

```python
from contextlib import aclosing

async with aclosing(cloud.watch(robot)) as updates:
    async for state in updates:
        print(state.battery_percent, state.mission)
```

### Offline history summaries

The summary retains unknown measurements and counts how many reports
contributed to each total, without fetching any additional data.

```python
from zoneinfo import ZoneInfo

from roombapy_cloud import MissionHistorySummary, summarize_missions_by_day

missions = await cloud.mission_history(robot, limit=30)
summary = MissionHistorySummary.from_missions(missions)
print(summary.completed_count, summary.report_count)
print(summary.area_sqft.total, summary.area_sqft.report_count)

for day, totals in summarize_missions_by_day(
    missions, timezone=ZoneInfo("America/Los_Angeles")
).items():
    print(day, totals.cleaning_minutes.total)
```

Whole reports are assigned to their local start day; an unknown start
is grouped under `None`. Area and time totals include reported values
from all outcomes, including interrupted runs. Use `area_history()`
for per-room, per-zone and per-floor summaries tied to exact map revisions.
The `floors` results count overlapping visits only once on each revision.

### Maps and schedules

Resolve names against the robot's maps rather than guessing between duplicate names. Reads are independent of changes to the robot.

```python
for floor in await cloud.smart_maps(robot):
    print(floor.name, floor.rooms)

schedule = await cloud.schedule(robot, resolve_names=True)
for entry in schedule.entries or ():
    print(entry.days, entry.local_time, entry.enabled)
```

To compare old and new saved map geometry from the same robot and floor,
use `compare_map_revisions(old.floor, new.floor)`. Unmatched IDs are reported
without guessing which old room became a new one. Missing layers stay unknown.

Schedule times are local to the robot. The enabled flag is separate from the global schedule hold. The library keeps unknown values distinct from known empty lists, disabled settings and zero measurements.

### Obstacle images

Obstacle images are opt-in private mission data. Reading metadata does not
download image bytes, and the library does not write images to disk or send
feedback. Image metadata exposes integer microsecond timestamps, positions,
classification labels and bounding boxes with `x`, `y`, `width` and `height`.

The caller owns the app installation ID, RSA private key and optional
certificate. Keep them in your own secure storage; the library only keeps the
current values in memory.

```python
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from roombapy_cloud import AppInfo, RoombaCloudClient

# Load a stable installation ID and its RSA key from caller-owned storage.
app_key = serialization.load_pem_private_key(
    Path("app-key.pem").read_bytes(), password=None
)
app = AppInfo(Path("app-id.txt").read_text().strip(), "1.0", "en", "my-client")

async with RoombaCloudClient(
    email,
    password,
    app=app,
    app_private_key=app_key,
) as cloud:
    for image in await cloud.obstacle_images(robot, mission.number):
        print(image.image_id, len(image.data))
```

If login omits `app_cert`, constructing the client with `app_private_key`
registers that public key through Classic `/CreateAppCertificate` once during
connect. That is an account write associating the key with your app
installation ID. To avoid repeating it after reconnecting, persist the
certificate returned by `cloud.app_certificate` and pass it as
`app_certificate=`. You can also call `await cloud.create_app_certificate()`
explicitly after connecting. A stable official-style ID such as
`ANDROID-<UUID>` and the same RSA key are what make the certificate reusable.

Reads stay separate from downloads and feedback:

```python
metadata = await cloud.obstacle_image_metadata(robot, mission.number)
print(metadata.approval_status, [image.image_id for image in metadata.images])

bundle = await cloud.obstacle_image_bundle(robot, mission.number)
for image in bundle.decrypt_images(
    app_id=cloud.application_id,
    private_key=app_key,
    image_ids=["selected-image-id"],
):
    print(image.image_id, len(image.data))
```

`metadata` lists the manifest and obstacle images without downloading bytes.
`obstacle_image_bundle()` downloads and unpacks only the requested mission
bundle. `obstacle_images()` and `bundle.decrypt_images()` validate the app-key
association and SHA-256 hashes before returning decoded bytes; selecting an
unknown `image_id` raises `ValueError`. The library does not send image review
feedback.

The robot must already be registered in the iRobot app. Classic reports that
as `user_cert=True` on the robot; image methods refuse a robot without it
instead of registering a robot epoch key. The library does not create, upload
or persist app identities, app certificates, RSA private keys or robot
registration keys.

### Control a robot

Commands may move the robot or change its settings. Choose the exact intended robot and check its capabilities before calling a write method. Most cloud writes have only been verified offline. A successful request does not by itself establish that the robot performed the action.

## Command-line interface

The included CLI prompts for credentials, without requiring a password in the shell command.

```sh
roombapy-cloud robots
roombapy-cloud history --robot Downstairs --limit 5 --areas
roombapy-cloud maps
roombapy-cloud schedule --estimates
roombapy-cloud quiet-hours
roombapy-cloud smart-clean-schedules
roombapy-cloud clean-scores --robot Downstairs
roombapy-cloud dock-history --robot Downstairs
roombapy-cloud notifications
roombapy-cloud software
roombapy-cloud state --json
roombapy-cloud watch --json
```

Use `--robot NAME` with per-robot commands to select one robot by its exact, unique name. The `watch` command streams state until interrupted; `--json` on `state` and `watch` emits one JSON object per line, with missing values represented as null. Run `roombapy-cloud --help` for all options. The CLI reads data; write operations are available through the Python API.

## Development and feedback

Contributions and bug reports are welcome, particularly from people testing other Classic robots. Please include your model, firmware, account region, what happened and redacted logs. Never post credentials, tokens, serial numbers or private map data.

With [uv](https://docs.astral.sh/uv/) and [Mosquitto 2.0 or later](https://mosquitto.org/) installed, run:

```sh
uv sync --locked
make -k check
```

Tests use synthetic responses and local test brokers; the portable suite requires no live account. See [TODO.md](https://github.com/BookCatKid/roombapy-cloud/blob/main/TODO.md) for remaining work.

Licensed under the [GNU Lesser General Public License v3.0 only](https://github.com/BookCatKid/roombapy-cloud/blob/main/LICENSE).
