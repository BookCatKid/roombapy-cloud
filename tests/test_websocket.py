"""Loopback Classic WebSocket login with synthetic device groups."""

import asyncio
import json
import ssl
import unittest
from importlib.util import find_spec
from pathlib import Path
from typing import TYPE_CHECKING, cast, override
from unittest.mock import patch

import awscrt.io as io
import awscrt.mqtt as mqtt
import httpx2

from roombapy_cloud import (
    Control,
    RoombaCloudAuthError,
    RoombaCloudClient,
    RoombaCloudConnectionError,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from websockets.asyncio.server import ServerConnection
    from websockets.http11 import Request

    from roombapy_cloud.account import AccountRobot


@unittest.skipUnless(
    find_spec("trustme") and find_spec("websockets"),
    "Requires trustme and the websockets development dependency",
)
class WebSocketTests(unittest.IsolatedAsyncioTestCase):
    @override
    def __init__(self, methodName: str = "runTest") -> None:
        super().__init__(methodName)
        self.requests: list[Request]
        self.packets: list[bytes]
        self.refusal: int
        self.stall_first: bool
        self.waiting: asyncio.Event
        self.closed: asyncio.Event
        self.release: asyncio.Event
        self.logins: int
        self.client: RoombaCloudClient
        self.robot: AccountRobot
        self.other: AccountRobot

    @override
    async def asyncSetUp(self) -> None:
        import trustme
        from websockets.asyncio.server import serve
        from websockets.typing import Subprotocol

        ca = trustme.CA()
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ca.issue_cert("localhost").configure_cert(context)
        self.requests = []
        self.packets = []
        self.refusal = 5
        self.stall_first = False
        self.waiting = asyncio.Event()
        self.closed = asyncio.Event()
        self.release = asyncio.Event()
        server = await self.enterAsyncContext(
            serve(
                self.accept,
                "127.0.0.1",
                0,
                ssl=context,
                subprotocols=[Subprotocol("mqtt")],
            )
        )
        port = cast("object", server.sockets[0].getsockname()[1])
        assert isinstance(port, int)

        class TestTLS(io.TlsContextOptions):
            @override
            def __init__(self) -> None:
                super().__init__()
                self.override_default_trust_store(ca.cert_pem.bytes())

        self.enterContext(patch.object(io, "TlsContextOptions", TestTLS))
        init = cast("Callable[..., None]", mqtt.Connection.__init__)

        def loopback(
            connection: mqtt.Connection, client: mqtt.Client, **options: object
        ) -> None:
            self.assertEqual(options["port"], 443)
            self.assertEqual(options["host_name"], "localhost")
            options["port"] = port
            init(connection, client, **options)

        self.enterContext(patch.object(mqtt.Connection, "__init__", loopback))
        responses = cast(
            "dict[str, object]",
            json.loads(
                (
                    Path(__file__).parents[1] / "examples" / "responses.json"
                ).read_text()
            ),
        )
        endpoints = cast(
            "dict[str, object]", responses["/v1/discover/endpoints"]
        )
        deployments = cast(
            "dict[str, dict[str, object]]", endpoints["deployments"]
        )
        deployments["demo"].update(
            mqtt="localhost", iotTopics="test/iot", irbtTopics="test/robots"
        )
        self.logins = 0

        def respond(request: httpx2.Request) -> httpx2.Response:
            data = responses[request.url.path]
            if request.url.path == "/v2/login":
                self.logins += 1
                login = cast("dict[str, object]", data)
                login["connection_tokens"] = [
                    {
                        "client_id": "test-group",
                        "iot_authorizer_name": "test-site",
                        "iot_token": f"synthetic-{self.logins}",
                        "iot_signature": "test-signature",
                        "devices": ["downstairs"],
                        "expires": 2147483647,
                    },
                    {
                        "client_id": "other-group",
                        "iot_authorizer_name": "test-site",
                        "iot_token": "other",
                        "iot_signature": "other-signature",
                        "devices": ["upstairs"],
                        "expires": 2147483647,
                    },
                ]
            return httpx2.Response(200, json=data)

        http = await self.enterAsyncContext(
            httpx2.AsyncClient(transport=httpx2.MockTransport(respond))
        )
        self.client = await self.enterAsyncContext(
            RoombaCloudClient("demo@example.org", "demo", http=http)
        )
        self.robot, self.other = await self.client.robots()

    async def accept(self, websocket: "ServerConnection") -> None:
        assert websocket.request is not None
        self.requests.append(websocket.request)
        connect = await websocket.recv(decode=False)
        # MQTT 3.1.1, clean session and the Classic 300-second keepalive.
        self.assertEqual(connect[4:12], b"MQTT\x04\x02\x01\x2c")
        self.packets.append(connect)
        if self.stall_first and connect.endswith(b"test-group"):
            self.waiting.set()
            await self.release.wait()
            await websocket.send(bytes([0x20, 2, 0, self.refusal]))
            await websocket.wait_closed()
            self.closed.set()
            return
        await websocket.send(bytes([0x20, 2, 0, self.refusal]))
        if not self.refusal:
            publish = await websocket.recv(decode=False)
            self.packets.append(publish)
            # Short QoS 1 PUBLISH, packet identifier follows the topic.
            offset = 4 + int.from_bytes(publish[2:4], "big")
            await websocket.send(b"\x40\x02" + publish[offset : offset + 2])
            await websocket.wait_closed()

    async def test_reconnect_after_denial_uses_fresh_login_without_replay(
        self,
    ):
        async with asyncio.timeout(8):
            with self.assertRaises(RoombaCloudConnectionError):
                await self.client.send_command(self.robot, Control.PAUSE)
            self.assertEqual(self.logins, 1)
            self.assertEqual(len(self.packets), 1)
            await self.client.disconnect()
            await self.client.connect()
            self.refusal = 0
            await self.client.send_command(self.robot, Control.STOP)
        self.assertEqual(self.logins, 2)
        first, second = self.requests
        self.assertEqual(first.path, "/mqtt")
        self.assertEqual(
            first.headers["x-amz-customauthorizer-name"], "test-site"
        )
        self.assertEqual(
            first.headers["x-amz-customauthorizer-signature"], "test-signature"
        )
        self.assertEqual(first.headers["x-irobot-auth"], "synthetic-1")
        self.assertEqual(second.headers["x-irobot-auth"], "synthetic-2")
        initial, renewed, command = self.packets
        self.assertTrue(initial.endswith(b"test-group"))
        self.assertTrue(renewed.endswith(b"test-group"))
        self.assertEqual(command[0], 0x32)
        self.assertIn(b"test/robots/things/downstairs/cmd", command)
        self.assertEqual(
            json.loads(command[command.index(b"{") :])["command"], "stop"
        )

    async def test_broker_unavailable_keeps_valid_login(self):
        self.refusal = 3
        async with asyncio.timeout(8):
            with self.assertRaises(RoombaCloudConnectionError) as caught:
                await self.client.send_command(self.robot, Control.STOP)
        self.assertNotIsInstance(caught.exception, RoombaCloudAuthError)
        await self.client.robots()
        self.assertEqual(self.logins, 1)

    async def test_independent_brokers_and_shutdown_during_connect(self):
        self.stall_first = True
        self.refusal = 0
        pending = asyncio.create_task(
            self.client.send_command(self.robot, Control.PAUSE)
        )
        try:
            async with asyncio.timeout(8):
                await self.waiting.wait()
                await self.client.send_command(self.other, Control.STOP)
                self.assertFalse(pending.done())
                self.assertFalse(self.closed.is_set())
                asyncio.get_running_loop().call_soon(self.release.set)
                await self.client.disconnect()
                with self.assertRaises(RoombaCloudConnectionError):
                    await pending
                await self.closed.wait()
        finally:
            self.release.set()
            pending.cancel()
            await asyncio.gather(pending, return_exceptions=True)
        self.assertEqual(len(self.packets), 3)
        self.assertIn(b"things/upstairs/cmd", self.packets[-1])

    async def test_caller_cancellation_survives_a_late_refusal(self):
        self.stall_first = True
        async with asyncio.timeout(8):
            pending = asyncio.create_task(
                self.client.send_command(self.robot, Control.PAUSE)
            )
            await self.waiting.wait()
            pending.cancel()
            self.release.set()
            with self.assertRaises(asyncio.CancelledError):
                await pending
            await self.closed.wait()
        self.assertTrue(self.client.connected)
        self.assertEqual(len(self.packets), 1)
