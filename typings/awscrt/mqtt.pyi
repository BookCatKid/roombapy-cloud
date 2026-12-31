"""Used AWS CRT MQTT declarations, following installed public docstrings."""

from concurrent.futures import Future
from dataclasses import dataclass
from enum import IntEnum
from typing import Protocol, TypedDict

from .exceptions import AwsCrtError
from .http import HttpProxyOptions, HttpRequest
from .io import ClientBootstrap, ClientTlsContext, SocketOptions

class QoS(IntEnum):
    AT_MOST_ONCE = 0
    AT_LEAST_ONCE = 1
    EXACTLY_ONCE = 2

class ConnectReturnCode(IntEnum):
    ACCEPTED = 0
    UNACCEPTABLE_PROTOCOL_VERSION = 1
    IDENTIFIER_REJECTED = 2
    SERVER_UNAVAILABLE = 3
    BAD_USERNAME_OR_PASSWORD = 4
    NOT_AUTHORIZED = 5

class Will:
    def __init__(
        self,
        topic: str,
        qos: QoS,
        payload: str | bytes | bytearray,
        retain: bool,
    ) -> None: ...

@dataclass
class OnConnectionSuccessData:
    return_code: ConnectReturnCode | None = None
    session_present: bool = False

@dataclass
class OnConnectionFailureData:
    error: AwsCrtError | None = None

@dataclass
class OnConnectionClosedData: ...

class ConnectionResult(TypedDict):
    session_present: bool

class PublishResult(TypedDict):
    packet_id: int

class SubscribeResult(TypedDict):
    packet_id: int
    topic: str
    qos: QoS

class ConnectionInterrupted(Protocol):
    def __call__(
        self, connection: Connection, error: AwsCrtError, **kwargs: object
    ) -> None: ...

class ConnectionResumed(Protocol):
    def __call__(
        self,
        connection: Connection,
        return_code: ConnectReturnCode,
        session_present: bool,
        **kwargs: object,
    ) -> None: ...

class ConnectionSuccess(Protocol):
    def __call__(
        self, connection: Connection, callback_data: OnConnectionSuccessData
    ) -> None: ...

class ConnectionFailure(Protocol):
    def __call__(
        self, connection: Connection, callback_data: OnConnectionFailureData
    ) -> None: ...

class ConnectionClosed(Protocol):
    def __call__(
        self, connection: Connection, callback_data: OnConnectionClosedData
    ) -> None: ...

class MessageCallback(Protocol):
    def __call__(
        self,
        *,
        topic: str,
        payload: bytes,
        dup: bool,
        qos: QoS,
        retain: bool,
        **kwargs: object,
    ) -> None: ...

class HandshakeTransform(Protocol):
    def __call__(
        self, transform_args: WebsocketHandshakeTransformArgs, **kwargs: object
    ) -> None: ...

class Client:
    def __init__(
        self,
        bootstrap: ClientBootstrap | None = None,
        tls_ctx: ClientTlsContext | None = None,
    ) -> None: ...

class Connection:
    def __init__(
        self,
        client: Client,
        host_name: str,
        port: int,
        client_id: str,
        clean_session: bool = True,
        on_connection_interrupted: ConnectionInterrupted | None = None,
        on_connection_resumed: ConnectionResumed | None = None,
        reconnect_min_timeout_secs: int = 5,
        reconnect_max_timeout_secs: int = 60,
        keep_alive_secs: int = 1200,
        ping_timeout_ms: int = 3000,
        protocol_operation_timeout_ms: int = 0,
        will: Will | None = None,
        username: str | None = None,
        password: str | None = None,
        socket_options: SocketOptions | None = None,
        use_websockets: bool = False,
        websocket_proxy_options: HttpProxyOptions | None = None,
        websocket_handshake_transform: HandshakeTransform | None = None,
        proxy_options: HttpProxyOptions | None = None,
        on_connection_success: ConnectionSuccess | None = None,
        on_connection_failure: ConnectionFailure | None = None,
        on_connection_closed: ConnectionClosed | None = None,
        disable_metrics: bool = False,
    ) -> None: ...
    def connect(self) -> Future[ConnectionResult]: ...
    def disconnect(self) -> Future[dict[str, object]]: ...
    def publish(
        self,
        topic: str,
        payload: str | bytes | bytearray,
        qos: QoS,
        retain: bool = False,
    ) -> tuple[Future[PublishResult], int]: ...
    def subscribe(
        self, topic: str, qos: QoS, callback: MessageCallback | None = None
    ) -> tuple[Future[SubscribeResult], int]: ...

class WebsocketHandshakeTransformArgs:
    mqtt_connection: Connection
    http_request: HttpRequest
    def set_done(self, exception: Exception | None = None) -> None: ...
