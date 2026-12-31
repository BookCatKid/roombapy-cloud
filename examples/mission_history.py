"""Run with python examples/mission_history.py after installing roombapy-cloud.

All HTTP requests use synthetic responses. No account or robot is needed.
"""

import asyncio
import json
from pathlib import Path
from typing import cast

import httpx

from roombapy_cloud import (
    MissionOutcome,
    RoombaCloudClient,
    RoomVisit,
)


async def show_history(cloud: RoombaCloudClient) -> None:
    for robot in await cloud.robots():
        print(robot.name or robot.sku)
        history = await cloud.mission_history(
            robot, resolve_names=True, include_reports=True
        )
        for mission in history:
            result = mission.outcome
            if isinstance(result, MissionOutcome):
                result = result.name.lower()
            duration = f"{mission.duration_minutes} min"
            print(
                f"  Mission {mission.number} · {result or 'unknown'} · {duration}"
            )
            if mission.evacuation_reports:
                print(
                    f"    Evacuation reports · {len(mission.evacuation_reports)}"
                )
            for report in mission.teaming_reports or ():
                print(f"    Team result · {report.status}")
            if mission.visits is None:
                print("    No visit timeline reported")
                continue
            for visit in mission.visits:
                kind = "Room" if isinstance(visit, RoomVisit) else "Zone"
                status = visit.status or "unknown"
                print(
                    f"    {kind} · {visit.name or 'unnamed'} · {status} · {visit.net_elapsed}"
                )


async def main() -> None:
    responses = cast(
        "dict[str, object]",
        json.loads(Path(__file__).with_name("responses.json").read_text()),
    )

    def respond(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=responses[request.url.path])

    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http,
        RoombaCloudClient("demo@example.org", "offline", http=http) as cloud,
    ):
        await show_history(cloud)


if __name__ == "__main__":
    asyncio.run(main())
