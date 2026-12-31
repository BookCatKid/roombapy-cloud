"""Async bridge for AWS CRT callback futures."""

import asyncio
from collections.abc import Callable, Generator
from concurrent.futures import Future
from contextlib import contextmanager
from typing import Protocol

import awscrt.mqtt_request_response as mqtt


class _Stream(Protocol):
    def open(self) -> None: ...


class StreamTransport(Protocol):
    def create_stream(
        self, options: mqtt.StreamingOperationOptions, /
    ) -> _Stream: ...


class ShadowTransport(StreamTransport, Protocol):
    def make_request(
        self, options: mqtt.RequestOptions, /
    ) -> Future[mqtt.Response]: ...


async def await_crt[T](
    future: Future[T], *, lost: asyncio.Future[None] | None = None
) -> T:
    """Stop waiting on session loss or cancellation without cancelling CRT."""
    loop = asyncio.get_running_loop()
    ready = asyncio.Event()

    def finished(_completed: Future[T] | asyncio.Future[None]) -> None:
        try:
            _ = loop.call_soon_threadsafe(ready.set)
        except RuntimeError:
            if not loop.is_closed():
                raise

    # Keep the result on the CRT future until a live waiter consumes it.
    future.add_done_callback(finished)
    if lost is not None:
        lost.add_done_callback(finished)
    try:
        _ = await ready.wait()
    finally:
        if lost is not None:
            _ = lost.remove_done_callback(finished)
    if not future.done():
        raise ConnectionError("MQTT session ended before completion")
    if future.cancelled():
        raise asyncio.CancelledError
    return future.result()


def require_payload(payload: bytes | None) -> bytes:
    """Classic MQTT responses and reports carry a JSON document."""
    if payload is None:
        raise ValueError("Missing MQTT payload")
    return payload


type StreamEvent = mqtt.SubscriptionStatusEvent | mqtt.IncomingPublishEvent


@contextmanager
def subscription(
    client: StreamTransport,
    topic: str,
    lost: asyncio.Future[None] | None = None,
) -> Generator[asyncio.Queue[StreamEvent]]:
    """Keep a CRT stream open while its caller consumes events."""
    events: asyncio.Queue[StreamEvent] = asyncio.Queue()
    with listen(client, topic, events.put_nowait, lost):
        yield events


@contextmanager
def listen(
    client: StreamTransport,
    topic: str,
    receive: Callable[[StreamEvent], None],
    lost: asyncio.Future[None] | None,
) -> Generator[None]:
    """Deliver one subscription's callbacks on the caller's event loop."""
    loop = asyncio.get_running_loop()
    stream: _Stream | None = None

    def enqueue(event: StreamEvent) -> None:
        if stream is not None:
            _ = loop.call_soon_threadsafe(receive, event)

    def interrupted(_: asyncio.Future[None]) -> None:
        nonlocal stream
        if stream is None:
            return
        # Release the CRT subscription even when the consumer is paused.
        stream = None
        receive(
            mqtt.SubscriptionStatusEvent(
                mqtt.SubscriptionStatusEventType.SUBSCRIPTION_HALTED
            )
        )

    stream = client.create_stream(
        mqtt.StreamingOperationOptions(
            subscription_topic_filter=topic,
            subscription_status_listener=enqueue,
            incoming_publish_listener=enqueue,
        )
    )
    try:
        if lost is not None:
            lost.add_done_callback(interrupted)
        stream.open()
        yield
    finally:
        stream = None
        if lost is not None:
            _ = lost.remove_done_callback(interrupted)
