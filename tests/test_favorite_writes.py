"""Synthetic requests from Android FavoriteProvider and CommandDef serializers."""

import json
import unittest
from dataclasses import replace
from typing import cast, override
from unittest.mock import patch

import httpx2

from roombapy_cloud import (
    Cleaning,
    CleaningPasses,
    CleaningPreferences,
    CloudResponseError,
    FavoriteDraft,
)
from roombapy_cloud._cloud import Gateway
from roombapy_cloud.account import AccountRobot, read_inventory
from roombapy_cloud.commands import AreaTarget, AreaType
from roombapy_cloud.favorites import (
    FavoriteRecord,
    FavoriteWriteRecord,
    parse_favorites,
)
from roombapy_cloud.maps import parse_smart_maps


class FavoriteWrites(unittest.IsolatedAsyncioTestCase):
    @override
    def __init__(self, methodName: str = "runTest") -> None:
        super().__init__(methodName)
        self.requests: list[httpx2.Request]
        self.response: httpx2.Response
        self.client: Gateway
        self.mop: AccountRobot
        self.vacuum: AccountRobot
        self.draft: FavoriteDraft

    @override
    async def asyncSetUp(self) -> None:
        self.requests = []
        self.response = httpx2.Response(200, json={"favorite_id": "created"})

        def respond(request: httpx2.Request) -> httpx2.Response:
            self.requests.append(request)
            return self.response

        http = await self.enterAsyncContext(
            httpx2.AsyncClient(
                base_url="https://account.example/stage/",
                transport=httpx2.MockTransport(respond),
                follow_redirects=True,
            )
        )
        self.client = Gateway(http, app_id="app")
        self.mop, self.vacuum = read_inventory(
            {
                "robots": {
                    "mop": {"sku": "m610020", "password": "dummy"},
                    "vacuum": {
                        "sku": "i710020",
                        "password": "dummy",
                        "cap": {"maps": 3, "pmaps": 5, "multiPass": 2},
                    },
                }
            }
        ).robots
        self.draft = FavoriteDraft.for_robot(
            self.vacuum, "Morning", color="#627791", display_order=2
        )

    async def test_named_favorite_uses_one_robot_and_keeps_target_options(
        self,
    ):
        (floor,) = parse_smart_maps(
            [
                {
                    "pmap_id": "floor",
                    "active_pmapv_id": "active",
                    "user_pmapv_id": "edited",
                    "active_pmapv_details": {
                        "regions": [{"id": "3", "name": "Room"}],
                        "zones": [{"id": "3", "name": "Desk"}],
                    },
                }
            ],
            robot_id="vacuum",
        )
        draft = FavoriteDraft.for_robot(
            self.vacuum,
            "Morning",
            color="#627791",
            display_order=2,
            areas=[
                floor.room(
                    "Room",
                    preferences=CleaningPreferences(
                        passes=CleaningPasses.SINGLE
                    ),
                ),
                floor.zone("Desk"),
            ],
            ordered=True,
        )
        await self.client.create_favorite(draft)
        body = cast(
            "FavoriteWriteRecord", json.loads(self.requests[0].content)
        )
        (command,) = body["commanddefs"]
        self.assertEqual(
            command,
            {
                "command": "start",
                "id": "1",
                "robot_id": "vacuum",
                "select_all": False,
                "ordered": 1,
                "pmap_id": "floor",
                "user_pmapv_id": "edited",
                "regions": [
                    {
                        "region_id": "3",
                        "type": "rid",
                        "params": {"twoPass": False, "noAutoPasses": True},
                    },
                    {"region_id": "3", "type": "zid"},
                ],
            },
        )

    async def test_empty_favorite_selection_cannot_become_whole_home(self):
        with self.assertRaises(ValueError):
            FavoriteDraft.for_robot(
                self.vacuum,
                "Morning",
                color="#627791",
                display_order=2,
                areas=[],
            )
        with self.assertRaises(ValueError):
            FavoriteDraft.for_robot(
                self.vacuum,
                "Morning",
                color="#627791",
                display_order=2,
                ordered=True,
            )
        self.assertEqual(self.requests, [])

    async def test_create_whole_home_favorite(self):
        with patch("roombapy_cloud.favorites.time", return_value=1700000000.9):
            result = await self.client.create_favorite(self.draft)
        self.assertEqual(result, "created")
        (request,) = self.requests
        self.assertEqual(request.method, "POST")
        self.assertEqual(
            str(request.url), "https://account.example/stage/v1/user/favorites"
        )
        self.assertEqual(
            json.loads(request.content),
            {
                "version": "1.0.0",
                "name": "Morning",
                "color": "#627791",
                "display_order": 2,
                "default": False,
                "deleted": False,
                "hidden": False,
                "cloud_capable": True,
                "modification_secs": "1700000000",
                "order": "",
                "commanddefs": [
                    {
                        "id": "1",
                        "robot_id": "vacuum",
                        "command": "start",
                        "select_all": True,
                    }
                ],
            },
        )

    async def test_replace_preserves_metadata_and_escapes_path(self):
        (saved,) = parse_favorites(
            [
                {
                    "favorite_id": "id/one",
                    "name": "Old",
                    "default": True,
                    "hidden": True,
                    "cloud_capable": False,
                    "recommendation_id": "rec",
                }
            ]
        )
        self.response = httpx2.Response(200, json={"favorite_id": "id/one"})
        await self.client.replace_favorite(saved, self.draft)
        (request,) = self.requests
        self.assertEqual(request.method, "PUT")
        self.assertEqual(
            request.url.raw_path, b"/stage/v1/user/favorites/id%2Fone"
        )
        body = cast("FavoriteWriteRecord", json.loads(request.content))
        self.assertEqual(body["order"], "series")
        self.assertIs(body["default"], True)
        self.assertIs(body["hidden"], True)
        self.assertIs(body["cloud_capable"], False)
        assert "recommendation_id" in body
        self.assertEqual(body["recommendation_id"], "rec")
        self.assertEqual(body["name"], "Morning")
        self.assertEqual(saved.name, "Old")

    async def test_delete_only_the_saved_account_favorite(self):
        (favorite,) = parse_favorites([{"favorite_id": "id/one?#"}])
        self.response = httpx2.Response(204)
        await self.client.delete_favorite(favorite)
        (request,) = self.requests
        self.assertEqual(request.method, "DELETE")
        self.assertEqual(
            request.url.raw_path, b"/stage/v1/user/favorites/id%2Fone%3F%23"
        )
        self.assertEqual(request.content, b"")

    async def test_delete_does_not_follow_redirects_or_repeat_failures(self):
        (favorite,) = parse_favorites([{"favorite_id": "saved"}])
        for status in (307, 404, 503):
            self.response = httpx2.Response(
                status, headers={"Location": "/other"}
            )
            with self.assertRaises(CloudResponseError):
                await self.client.delete_favorite(favorite)
        self.assertEqual(len(self.requests), 3)

    async def test_invalid_ids_cannot_target_the_collection(self):
        for key in ("", ".", "..", "-1", None):
            with self.assertRaisesRegex(ValueError, "favorite ID"):
                parse_favorites(
                    [
                        cast(
                            "FavoriteRecord",
                            cast("object", {"favorite_id": key}),
                        )
                    ]
                )

    async def test_editor_trims_ascii_whitespace_only(self):
        draft = replace(self.draft, name=" \t\n\v\f\rMorning  room\u00a0 \t")
        await self.client.create_favorite(draft)
        self.assertEqual(
            json.loads(self.requests[0].content)["name"], "Morning  room\u00a0"
        )

    async def test_teaming_uses_per_robot_command_ids_and_preserves_area_order(
        self,
    ):
        (floor,) = parse_smart_maps(
            [
                {
                    "pmap_id": "floor",
                    "active_pmapv_id": "active",
                    "user_pmapv_id": "user",
                    "active_pmapv_details": {
                        "regions": [{"id": "3", "name": "Room"}],
                        "zones": [{"id": "3", "name": "Desk"}],
                    },
                }
            ],
            robot_id="vacuum",
        )
        first = Cleaning(
            robot=self.vacuum,
            smart_map=floor,
            ordered=True,
            targets=(
                AreaTarget("3", AreaType.ZONE),
                AreaTarget("3", AreaType.ROOM),
            ),
            preferences=CleaningPreferences(passes=CleaningPasses.DOUBLE),
        )
        await self.client.create_favorite(
            replace(self.draft, cleanings=(first, Cleaning(robot=self.mop)))
        )
        body = cast(
            "FavoriteWriteRecord", json.loads(self.requests[0].content)
        )
        self.assertEqual(body["order"], "")
        self.assertEqual(
            body["commanddefs"],
            [
                {
                    "command": "start",
                    "robot_id": "vacuum",
                    "id": "1",
                    "select_all": False,
                    "ordered": 1,
                    "pmap_id": "floor",
                    "user_pmapv_id": "user",
                    "params": {"twoPass": True, "noAutoPasses": True},
                    "regions": [
                        {"region_id": "3", "type": "zid"},
                        {"region_id": "3", "type": "rid"},
                    ],
                },
                {
                    "command": "start",
                    "robot_id": "mop",
                    "id": "1",
                    "select_all": True,
                },
            ],
        )

    async def test_reject_unusable_teams_before_create_or_replace(self):
        (saved,) = parse_favorites([{"favorite_id": "routine"}])
        second_vacuum, unsupported = read_inventory(
            {
                "robots": {
                    "other": {"sku": "s910020", "password": "dummy"},
                    "unsupported": {
                        "sku": "i115020",
                        "password": "dummy",
                        "cap": {"team": 1},
                    },
                }
            }
        ).robots
        for robots in (
            (self.vacuum, second_vacuum),
            (self.mop, unsupported),
            (self.vacuum, self.mop, second_vacuum),
            (self.vacuum, replace(self.mop, robot_id=self.vacuum.robot_id)),
        ):
            draft = replace(
                self.draft,
                cleanings=tuple(Cleaning(robot=r) for r in robots),
            )
            with self.assertRaises(ValueError):
                await self.client.create_favorite(draft)
            with self.assertRaises(ValueError):
                await self.client.replace_favorite(saved, draft)
        self.assertEqual(self.requests, [])
        await self.client.create_favorite(
            replace(self.draft, cleanings=(Cleaning(robot=unsupported),))
        )
        self.assertEqual(len(self.requests), 1)

    async def test_unconfirmed_write_is_not_repeated(self):
        (saved,) = parse_favorites([{"favorite_id": "original"}])
        with self.assertRaisesRegex(ValueError, "different favorite"):
            await self.client.replace_favorite(saved, self.draft)
        for document in ({"favorite_id": "-1"}, {}, {"favorite_id": 7}):
            self.response = httpx2.Response(200, json=document)
            with self.assertRaisesRegex(ValueError, "favorite ID"):
                await self.client.create_favorite(self.draft)
        self.response = httpx2.Response(
            307, headers={"Location": "https://other.example/"}
        )
        with self.assertRaises(CloudResponseError):
            await self.client.replace_favorite(saved, self.draft)
        self.assertEqual(len(self.requests), 5)

    async def test_invalid_drafts_and_smart_clean_are_rejected_before_writing(
        self,
    ):
        (saved,) = parse_favorites(
            [
                cast(
                    "FavoriteRecord",
                    cast(
                        "object",
                        {
                            "favorite_id": "auto",
                            "smart_clean": {},
                            "commanddefs": [{"command": "start"}],
                        },
                    ),
                )
            ]
        )
        with self.assertRaises(ValueError):
            await self.client.replace_favorite(saved, self.draft)
        with self.assertRaises(ValueError):
            await self.client.create_favorite(
                replace(self.draft, cleanings=())
            )
        self.assertEqual(self.requests, [])
