"""Saved Classic favorite editing with the Android CommandDef layout."""

import json
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import httpx2

from roombapy_cloud import CleaningPasses, FavoriteDraft, RoombaCloudClient
from roombapy_cloud.account import read_inventory
from roombapy_cloud.commands import AreaType
from roombapy_cloud.favorites import parse_favorites
from roombapy_cloud.maps import parse_smart_maps
from tests.assertions import present


class FavoriteEditor(unittest.IsolatedAsyncioTestCase):
    async def test_rename_keeps_saved_areas_and_metadata(self) -> None:
        # Android favorites_json_data index 4 with synthetic identifiers.
        path = Path(__file__).parents[1] / "examples" / "responses.json"
        command = {
            "command": "start",
            "id": "1",
            "robot_id": "downstairs",
            "select_all": False,
            "ordered": 1,
            "pmap_id": "floor",
            "user_pmapv_id": "edited",
            "regions": [{"region_id": "3", "type": "rid"}],
        }
        metadata = {
            "color": "#B8866A",
            "display_order": 0,
            "default": True,
            "deleted": False,
            "hidden": False,
            "cloud_capable": True,
            "order": "series",
            "version": "1.0.0",
            "commanddefs": [command],
        }
        responses: dict[str, object] = {
            **json.loads(path.read_text()),
            "/v1/user/favorites": [
                {**metadata, "favorite_id": "morning", "name": "Morning"}
            ],
            "/v1/downstairs/pmaps": [
                {
                    "pmap_id": "floor",
                    "active_pmapv_id": "active",
                    "user_pmapv_id": "edited",
                    "active_pmapv_details": {
                        "regions": [{"id": "3", "name": "Kitchen"}]
                    },
                }
            ],
        }
        paths: list[str] = []

        def respond(request: httpx2.Request) -> httpx2.Response:
            paths.append(request.url.path)
            if request.url.path == "/v1/user/favorites/morning":
                self.assertEqual(request.method, "PUT")
                self.assertEqual(
                    json.loads(request.content),
                    {
                        **metadata,
                        "name": "Breakfast",
                        "modification_secs": "123",
                    },
                )
                return httpx2.Response(200, json={"favorite_id": "morning"})
            return httpx2.Response(200, json=responses[request.url.path])

        async with (
            httpx2.AsyncClient(
                transport=httpx2.MockTransport(respond)
            ) as http,
            RoombaCloudClient(
                "demo@example.org", "dummy", http=http
            ) as client,
        ):
            (saved,) = await client.favorites()
            draft = await client.favorite_draft(saved)
            self.assertEqual(draft.name, "Morning")
            (cleaning,) = draft.cleanings
            self.assertEqual(
                present(cleaning.smart_map).room("Kitchen").area_id, "3"
            )
            with patch("roombapy_cloud.favorites.time", return_value=123):
                await client.replace_favorite(
                    saved, replace(draft, name="Breakfast")
                )
        self.assertEqual(
            paths[3:],
            [
                "/v1/user/favorites",
                "/v1/downstairs/pmaps",
                "/v1/user/favorites/morning",
            ],
        )

    def test_team_draft_preserves_editor_order_and_per_area_options(
        self,
    ) -> None:
        robots = read_inventory(
            {
                "robots": {
                    "mop": {"sku": "m610020", "password": "dummy"},
                    "vac": {
                        "sku": "i710020",
                        "password": "dummy",
                        "cap": {"maps": 3, "pmaps": 5, "multiPass": 2},
                    },
                }
            }
        ).robots
        maps = parse_smart_maps(
            [
                {
                    "pmap_id": "floor",
                    "active_pmapv_id": "active",
                    "user_pmapv_id": "edited",
                    "active_pmapv_details": {
                        "regions": [{"id": "3", "name": "Kitchen"}],
                        "zones": [{"id": "3", "name": "Table"}],
                    },
                }
            ],
            robot_id="vac",
        )
        (saved,) = parse_favorites(
            [
                {
                    "favorite_id": "pair",
                    "name": "Morning",
                    "color": "#AE72A3",
                    "order": "series",
                    "commanddefs": [
                        {
                            "id": "1",
                            "robot_id": "vac",
                            "command": "start",
                            "select_all": False,
                            "pmap_id": "floor",
                            "user_pmapv_id": "edited",
                            "ordered": 1,
                            "regions": [
                                {"type": "zid", "region_id": "3"},
                                {
                                    "type": "rid",
                                    "region_id": "3",
                                    "params": {
                                        "twoPass": False,
                                        "noAutoPasses": True,
                                    },
                                },
                            ],
                        },
                        {
                            "id": "1",
                            "robot_id": "mop",
                            "command": "start",
                            "select_all": True,
                        },
                    ],
                }
            ]
        )
        draft = FavoriteDraft.from_saved(saved, robots, smart_maps=maps)
        vacuum, mop = draft.cleanings
        self.assertEqual(
            (vacuum.robot.robot_id, mop.robot.robot_id), ("vac", "mop")
        )
        self.assertTrue(vacuum.ordered)
        zone, room = vacuum.targets
        self.assertIs(zone.kind, AreaType.ZONE)
        self.assertIs(room.kind, AreaType.ROOM)
        self.assertIs(present(room.preferences).passes, CleaningPasses.SINGLE)
        self.assertIsNone(mop.smart_map)
