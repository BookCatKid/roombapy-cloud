"""Renewable Classic gateway sessions."""

import asyncio
from collections import defaultdict
from collections.abc import (
    AsyncGenerator,
    Awaitable,
    Callable,
    Coroutine,
    Generator,
)
from contextlib import ExitStack, aclosing, asynccontextmanager, contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from io import BytesIO
from time import time
from types import TracebackType
from typing import NotRequired, Self, TypedDict

import awscrt.auth as auth
import awscrt.http as http
import httpx

from ._aws import await_crt
from ._broker import Authorization, Broker, BrokerToken, authorizations
from ._http import gateway_error, send
from .account import (
    AccountInventory,
    AccountRobot,
    LoginPayload,
    read_inventory,
)
from .discovery import MqttRoute
from .exceptions import (
    RoombaCloudAuthError,
    RoombaCloudConnectionError,
)


class _Credentials(TypedDict):
    AccessKeyId: str
    SecretKey: str
    SessionToken: str
    CognitoId: str
    Expiration: str


class LoginResponse(LoginPayload):
    """Decoded result of a successful Classic account login. Keep private."""

    credentials: _Credentials
    connection_tokens: NotRequired[list[BrokerToken]]


@dataclass(frozen=True, slots=True)
class _Login:
    cognito_id: str = field(repr=False)
    inventory: AccountInventory = field(repr=False)
    provider: auth.AwsCredentialsProvider = field(repr=False)
    expires_at: datetime
    groups: dict[str | None, Authorization] = field(repr=False)
    app_cert: str | None = field(repr=False)

    def require_robot(self, robot: AccountRobot) -> AccountRobot:
        current = self.inventory.current_robot(robot)
        if current is None:
            raise ValueError("Robot or deployment absent from current login")
        return current


class AccountSession:
    """Share one login across gateway requests. The callback must obtain a fresh login each time.

    Use as an async context manager. Closing releases local credentials and
    cancels pending login work without changing the remote account.
    """

    def __init__(self, login: Callable[[], Awaitable[LoginResponse]]) -> None:
        self._login: Callable[[], Awaitable[LoginResponse]] = login
        self._current: _Login | None = None
        self._pending: asyncio.Task[_Login] | None = None
        self._closed: bool = False
        self._brokers: dict[tuple[str, str], Broker] = {}
        self._broker_locks: defaultdict[tuple[str, str], asyncio.Lock] = (
            defaultdict(asyncio.Lock)
        )
        self._operations: set[asyncio.Task[object]] = set()
        self._subscriptions: set[ExitStack] = set()
        self._watches: dict[
            asyncio.Future[None], tuple[AccountRobot, bool]
        ] = {}

    async def __aenter__(self) -> Self:
        if self._closed:
            raise RuntimeError("Account session is closed")
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        """Cancel pending operations before closing established connections."""
        self._closed = True
        self._current = None
        while self._subscriptions:
            self._subscriptions.pop().close()
        tasks = list(self._operations)
        if self._pending is not None:
            tasks.append(self._pending)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

        brokers, self._brokers = self._brokers, {}
        self._broker_locks.clear()
        await asyncio.gather(*(broker.close() for broker in brokers.values()))

    async def broker(
        self,
        robot: AccountRobot,
        route: MqttRoute,
        *,
        account: bool = False,
        check: Callable[[AccountRobot], None] | None = None,
    ) -> tuple[Broker, AccountRobot]:
        key = None if account else robot.robot_id
        broker = await self.session_step(
            lambda: self._get_broker(robot, route.host, key, check)
        )
        if broker is None:
            raise RoombaCloudConnectionError("Account session is closed")
        return broker

    async def _mqtt_login(self, key: str | None) -> _Login:
        login = await self._active_login()
        group = login.groups.get(key)
        if group and group.expires <= time():
            self._current = None
            return await self._active_login()
        return login

    async def _get_broker(
        self,
        robot: AccountRobot,
        host: str,
        key: str | None,
        check: Callable[[AccountRobot], None] | None,
    ) -> tuple[Broker, AccountRobot]:
        while True:
            login = await self._mqtt_login(key)
            group = login.groups.get(key)
            target = login.require_robot(robot)
            if check is not None:
                check(target)
            if not group or group.expires <= time():
                raise RoombaCloudAuthError(
                    "Missing or expired MQTT authorization"
                )
            route = (host, group.client_id)
            async with self._broker_locks[route]:
                if login is not self._current or group.expires <= time():
                    continue
                existing = self._brokers.get(route)
                if existing is not None:
                    if existing.group == group and not existing.lost.done():
                        return existing, target
                    await existing.close()
                    del self._brokers[route]
                broker = Broker(host, group)
                try:
                    await broker.connect()
                    if self._closed:
                        raise RoombaCloudConnectionError(
                            "Account session is closed"
                        )
                except BaseException:
                    await broker.close()
                    raise
                if login is not self._current:
                    await broker.close()
                    continue
                self._brokers[route] = broker
                return broker, target

    async def watch[T](
        self,
        robot: AccountRobot,
        route: MqttRoute,
        stream: Callable[
            [Broker, AccountRobot, asyncio.Future[None]], AsyncGenerator[T]
        ],
        *,
        account: bool = False,
    ) -> AsyncGenerator[T]:
        """Reopen established streams after loss, renewal or a layout change."""
        while not self._closed:
            try:
                broker, target = await self.broker(
                    robot, route, account=account
                )
            except RoombaCloudConnectionError:
                if self._closed:
                    return
                raise
            established = False
            async with (
                self._watch_lifetime(broker, target, account=account) as ended,
                aclosing(stream(broker, target, ended)) as updates,
            ):

                async def read() -> T | None:
                    return await anext(updates, None)

                while not self._closed:
                    remaining = broker.group.expires - time()
                    if remaining <= 0 or ended.done():
                        break
                    deadline = asyncio.timeout(remaining)
                    try:
                        async with deadline:
                            item = await self.session_step(read)
                    except TimeoutError:
                        if not deadline.expired():
                            raise
                        break
                    except RoombaCloudConnectionError:
                        if not ended.done():
                            raise
                        break
                    if item is None:
                        return
                    if ended.done():
                        break
                    established = True
                    yield item
            if (
                self._current is not None
                and not self._current.inventory.includes(robot)
            ):
                return
            if not established and not self._closed:
                raise RoombaCloudConnectionError(
                    "MQTT session ended before the first snapshot"
                )

    @asynccontextmanager
    async def _watch_lifetime(
        self, broker: Broker, robot: AccountRobot, *, account: bool
    ) -> AsyncGenerator[asyncio.Future[None]]:
        """End a single stream without disconnecting other robots."""
        ended: asyncio.Future[None] = (
            asyncio.get_running_loop().create_future()
        )

        def disconnected(_: asyncio.Future[None]) -> None:
            if not ended.done():
                ended.set_result(None)

        self._watches[ended] = robot, account
        broker.lost.add_done_callback(disconnected)
        try:
            yield ended
        finally:
            _ = broker.lost.remove_done_callback(disconnected)
            del self._watches[ended]

    @contextmanager
    def watch_scope(self) -> Generator[ExitStack]:
        """Release a suspended generator's stream even between reads."""
        if self._closed:
            raise RuntimeError("Account session is closed")
        with ExitStack() as stack:
            self._subscriptions.add(stack)
            try:
                yield stack
            finally:
                self._subscriptions.discard(stack)

    async def session_step[T](
        self, start: Callable[[], Coroutine[object, object, T]]
    ) -> T | None:
        """Stop a pending operation when this session closes."""
        if self._closed:
            return None
        task = asyncio.create_task(start())
        self._operations.add(task)
        try:
            value = await task
            return None if self._closed else value
        except asyncio.CancelledError:
            caller = asyncio.current_task()
            if self._closed and caller is not None and not caller.cancelling():
                return None
            raise
        finally:
            self._operations.discard(task)

    async def inventory(
        self, *, refresh: bool = False
    ) -> tuple[AccountInventory, frozenset[str]]:
        """Read the inventory and current device assignments from one login."""
        login = await self._active_login(refresh=refresh)
        now = time()
        live = frozenset(
            key
            for key, group in login.groups.items()
            if key is not None and group.expires > now
        )
        return login.inventory, live

    @property
    def app_certificate(self) -> str | None:
        """Application certificate from the current login, if reported."""
        return None if self._current is None else self._current.app_cert

    async def robots(
        self, *, refresh: bool = False
    ) -> tuple[AccountRobot, ...]:
        """Return the Classic robots from the current login."""
        return (await self._active_login(refresh=refresh)).inventory.robots

    async def current_robot(
        self, robot: AccountRobot, *, live: bool = False
    ) -> AccountRobot:
        """Resolve a retained robot, renewing expired live access on request."""
        login = (
            await self._mqtt_login(robot.robot_id)
            if live
            else await self._active_login()
        )
        return login.require_robot(robot)

    async def _renew(self) -> _Login:
        response = await self._login()
        credentials = response["credentials"]
        if not all(
            (
                credentials["AccessKeyId"],
                credentials["SecretKey"],
                credentials["SessionToken"],
                credentials["CognitoId"],
            )
        ):
            raise RoombaCloudAuthError("Incomplete Classic login credentials")
        expiration = datetime.fromisoformat(credentials["Expiration"])
        if expiration.tzinfo is None or expiration <= datetime.now(UTC):
            raise RoombaCloudAuthError(
                "Missing time zone or expired Classic login"
            )
        app_cert = response.get("app_cert")
        login = _Login(
            cognito_id=credentials["CognitoId"],
            inventory=read_inventory(response),
            provider=auth.AwsCredentialsProvider.new_static(
                credentials["AccessKeyId"],
                credentials["SecretKey"],
                credentials["SessionToken"],
            ),
            expires_at=expiration,
            groups=authorizations(response.get("connection_tokens", [])),
            app_cert=app_cert if type(app_cert) is str else None,
        )
        if self._closed:
            raise RuntimeError("Account session is closed")
        self._current = login
        for ended, (robot, account) in self._watches.items():
            current = login.inventory.current_robot(robot)
            if not ended.done() and (
                current is None
                or (
                    not account
                    and current.supports_named_shadows
                    != robot.supports_named_shadows
                )
            ):
                ended.set_result(None)
        active = set(login.groups.values())
        for route, broker in tuple(self._brokers.items()):
            if broker.group not in active:
                async with self._broker_locks[route]:
                    if self._brokers.get(route) is broker:
                        del self._brokers[route]
                        await broker.close()
        return login

    def _finished(self, task: asyncio.Task[_Login]) -> None:
        if self._pending is task:
            self._pending = None
        if not task.cancelled():
            task.exception()

    async def _active_login(self, *, refresh: bool = False) -> _Login:
        if self._closed:
            raise RuntimeError("Account session is closed")
        refresh_before = datetime.now(UTC) + timedelta(minutes=10)
        if (
            not refresh
            and self._pending is None
            and self._current is not None
            and self._current.expires_at > refresh_before
        ):
            return self._current
        if self._pending is None:
            self._pending = asyncio.create_task(self._renew())
            self._pending.add_done_callback(self._finished)
        return await asyncio.shield(self._pending)

    async def _login_for(self, robots: tuple[AccountRobot, ...]) -> _Login:
        login = await self._active_login()
        for robot in robots:
            _ = login.require_robot(robot)
        return login

    async def send_signed(
        self,
        client: httpx.AsyncClient,
        request: httpx.Request,
        robots: tuple[AccountRobot, ...],
        region: str,
    ) -> httpx.Response:
        login = await self._login_for(robots)
        content_type = "application/json; charset=utf-8"
        headers = http.HttpHeaders(
            [
                ("Host", request.headers["host"]),
                ("Accept", content_type),
                ("Content-Type", content_type),
            ]
        )
        aws_request = http.HttpRequest(
            method=request.method,
            path=request.url.raw_path.decode("ascii"),
            headers=headers,
            body_stream=BytesIO(request.content) if request.content else None,
        )
        config = auth.AwsSigningConfig(
            credentials_provider=login.provider,
            region=region,
            service="execute-api",
            signed_body_header_type=auth.AwsSignedBodyHeaderType.X_AMZ_CONTENT_SHA_256,
        )
        await await_crt(auth.aws_sign_request(aws_request, config))
        if self._closed:
            raise RuntimeError("Account session is closed")
        request.headers.update(list(aws_request.headers))
        response = await send(client, request)
        if response.is_success:
            return response
        error = gateway_error(response)
        if isinstance(error, RoombaCloudAuthError) and login is self._current:
            self._current = None
        raise error
