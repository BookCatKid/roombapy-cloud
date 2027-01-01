"""Classic account MQTT connections, shared within an authorized device group."""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TypedDict

import awscrt.io as io
import awscrt.mqtt as mqtt
import awscrt.mqtt_request_response as rr
from awscrt.exceptions import AwsCrtError

from ._aws import await_crt
from .client import ShadowClient
from .controls import ControlClient
from .discovery import MqttRoute
from .exceptions import (
    RoombaCloudAuthError,
    RoombaCloudConnectionError,
    RoombaCloudServiceError,
)


class BrokerToken(TypedDict):
    client_id: str
    iot_authorizer_name: str
    iot_signature: str
    iot_token: str
    devices: list[str]
    expires: int


@dataclass(frozen=True, slots=True)
class Authorization:
    client_id: str = field(repr=False)
    name: str = field(repr=False)
    signature: str = field(repr=False)
    token: str = field(repr=False)
    expires: int
    devices: frozenset[str] = field(repr=False)
    serves_account: bool


def authorizations(
    tokens: list[BrokerToken],
) -> dict[str | None, Authorization]:
    """Index device groups. The first group with devices also serves the account."""
    groups: dict[str | None, Authorization] = {}
    for entry in tokens:
        devices = entry["devices"]
        if not devices:
            continue
        group = Authorization(
            client_id=entry["client_id"],
            name=entry["iot_authorizer_name"],
            signature=entry["iot_signature"],
            token=entry["iot_token"],
            expires=entry["expires"],
            devices=frozenset(devices),
            serves_account=None not in groups,
        )
        if not all(
            (group.client_id, group.name, group.signature, group.token)
        ):
            raise RoombaCloudServiceError("Incomplete MQTT authorization")
        if not all(group.devices):
            raise RoombaCloudServiceError("Invalid MQTT device assignment")
        for device in group.devices:
            groups[device] = group
        if group.serves_account:
            groups[None] = group
    return groups


def _connection(
    host: str, group: Authorization, interrupted: Callable[..., None]
) -> mqtt.Connection:
    def handshake(
        transform_args: mqtt.WebsocketHandshakeTransformArgs, **_kwargs: object
    ) -> None:
        headers = transform_args.http_request.headers
        headers.add("x-amz-customauthorizer-name", group.name)
        headers.add("x-amz-customauthorizer-signature", group.signature)
        headers.add("x-irobot-auth", group.token)
        transform_args.set_done()

    return mqtt.Connection(
        mqtt.Client(tls_ctx=io.ClientTlsContext(io.TlsContextOptions())),
        host_name=host,
        port=443,
        client_id=group.client_id,
        use_websockets=True,
        websocket_handshake_transform=handshake,
        on_connection_interrupted=interrupted,
        clean_session=True,
        keep_alive_secs=300,
        disable_metrics=True,
    )


class Broker:
    """Discard interrupted sessions so an uncertain command cannot be replayed."""

    def __init__(self, host: str, group: Authorization) -> None:
        self.group: Authorization = group
        loop = asyncio.get_running_loop()
        self.lost: asyncio.Future[None] = loop.create_future()

        lost = self.lost

        def mark_lost() -> None:
            if not lost.done():
                lost.set_result(None)

        def interrupted(
            connection: mqtt.Connection, **_kwargs: object
        ) -> None:
            connection.disconnect()
            loop.call_soon_threadsafe(mark_lost)

        self._connection: mqtt.Connection = _connection(
            host, group, interrupted
        )
        self.reports: rr.Client
        self._controls: dict[MqttRoute, ControlClient] = {}

    async def connect(self) -> None:
        opening = asyncio.wrap_future(self._connection.connect())
        try:
            await asyncio.shield(opening)
        except asyncio.CancelledError:
            # CRT cannot disconnect until the initial CONNACK completes.
            await asyncio.gather(opening, return_exceptions=True)
            if opening.exception() is not None and not self.lost.done():
                self.lost.set_result(None)
            raise
        except Exception as exc:
            # CRT has already closed a failed initial connection.
            if not self.lost.done():
                self.lost.set_result(None)
            if exc.args and isinstance(exc.args[0], mqtt.ConnectReturnCode):
                if exc.args[0] in (
                    mqtt.ConnectReturnCode.BAD_USERNAME_OR_PASSWORD,
                    mqtt.ConnectReturnCode.NOT_AUTHORIZED,
                ):
                    raise RoombaCloudAuthError(
                        "MQTT authorization rejected"
                    ) from exc
                raise RoombaCloudConnectionError(
                    "MQTT connection rejected"
                ) from exc
            if isinstance(exc, (AwsCrtError, OSError)):
                raise RoombaCloudConnectionError(
                    "MQTT connection failed"
                ) from exc
            raise
        self.reports = rr.Client(
            self._connection,
            rr.ClientOptions(
                max_request_response_subscriptions=16,
                max_streaming_subscriptions=32,
            ),
        )

    async def close(self) -> None:
        self._controls.clear()
        if not self.lost.done():
            self.lost.set_result(None)
            await await_crt(self._connection.disconnect())

    async def publish(
        self, topic: str, payload: bytes, /, *, qos: int, retain: bool
    ) -> None:
        if self.lost.done():
            raise RoombaCloudConnectionError("MQTT session ended")
        try:
            future, _ = self._connection.publish(
                topic, payload, mqtt.QoS(qos), retain
            )
            _ = await await_crt(future, lost=self.lost)
        except (AwsCrtError, OSError) as exc:
            raise RoombaCloudConnectionError(
                "Command delivery is uncertain"
            ) from exc

    def shadows(
        self, route: MqttRoute, lost: asyncio.Future[None] | None = None
    ) -> ShadowClient:
        return ShadowClient(
            self.reports,
            iot_topic_prefix=route.iot_topic_prefix,
            lost=self.lost if lost is None else lost,
        )

    def controls(self, route: MqttRoute) -> ControlClient:
        if route not in self._controls:
            self._controls[route] = ControlClient(
                self,
                robot_topic_prefix=route.robot_topic_prefix,
                iot_topic_prefix=route.iot_topic_prefix,
                lost=self.lost,
            )
        return self._controls[route]
