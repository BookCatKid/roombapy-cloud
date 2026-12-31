"""Typed access to calls recorded by the MQTT publisher mock."""

import json
from typing import NamedTuple, NotRequired, TypedDict, cast
from unittest.mock import AsyncMock

from roombapy_cloud.commands import CommandPayload
from roombapy_cloud.shadows import ReportedFields


class PublishCall(NamedTuple):
    args: tuple[str, bytes]
    kwargs: dict[str, object]


class DesiredShadowState(TypedDict):
    desired: ReportedFields


class ShadowPublication(TypedDict):
    state: DesiredShadowState
    version: NotRequired[int]
    clientToken: NotRequired[str]


class PublisherMock:
    def __init__(self) -> None:
        self.publish: AsyncMock = AsyncMock()

    @property
    def last(self) -> PublishCall:
        calls = self.calls
        if not calls:
            raise AssertionError("No MQTT publication")
        return calls[-1]

    @property
    def last_command(self) -> CommandPayload:
        topic, payload = self.last.args
        assert topic.endswith("/cmd")
        return cast("CommandPayload", json.loads(payload))

    @property
    def last_shadow_update(self) -> ReportedFields:
        topic, payload = self.last.args
        assert topic.endswith("/update")
        update = cast("ShadowPublication", json.loads(payload))
        return update["state"]["desired"]

    @property
    def calls(self) -> list[PublishCall]:
        result: list[PublishCall] = []
        for call in self.publish.await_args_list:
            topic, payload = cast("tuple[object, ...]", call.args)
            assert isinstance(topic, str)
            assert isinstance(payload, bytes)
            # Python's call recording guarantees string keyword names.
            kwargs = cast("dict[str, object]", call.kwargs)
            result.append(PublishCall((topic, payload), kwargs))
        return result
