"""Sanitized Classic reports and synthetic account fixtures."""

from datetime import UTC, datetime, timedelta

from roombapy_cloud.commands import CommandPayload
from roombapy_cloud.missions import HistoryRecord
from roombapy_cloud.notifications import NotificationEvent
from roombapy_cloud.session import LoginResponse
from roombapy_cloud.shadows import MissionStatusFields

LEWIS_FAVORITE_START: CommandPayload = {
    "command": "start",
    "favorite_id": "morning",
    "initiator": "localApp",
    "ordered": 1,
    "pmap_id": "floor",
    "regions": [
        {"region_id": "2", "type": "rid"},
        {"region_id": "9", "type": "rid"},
    ],
    "robot_id": "downstairs",
    "select_all": False,
    "time": 1642498286,
    "user_pmapv_id": "revision",
}

MISSION: HistoryRecord = {
    "nMssn": 1901,
    "done": "cncl",
    "done_raw": "usrEnd",
    "dockedAtStart": True,
    "durationM": 0,
    "softwareVer": "sapphire+24.29.3+fixture",
    "doneM": 0,
    "flags": 32,
    "initiator": "schedule",
    "pauseId": 0,
    "runM": 0,
    "timestamp": 1577880981,
}

# Shared by the Sapphire and Topaz Android simulator histories.
MISSION_108: HistoryRecord = {
    "nMssn": 108,
    "softwareVer": "sapphire+fixture",
    "startTime": 1643362179,
    "timestamp": 1643363280,
    "done": "ok",
    "done_raw": "ok",
    "dockedAtStart": True,
    "durationM": 17,
    "runM": 17,
    "doneM": 0,
    "flags": 1056,
    "pauseId": 0,
    "initiator": "localApp",
}

MISSION_STATUS: MissionStatusFields = {
    "cycle": "none",
    "phase": "charge",
    "error": 0,
    "notReady": 0,
    "nMssn": 822,
    "mssnM": 0,
    "expireM": 0,
    "rechrgM": 0,
}


def login_response(number: int = 1, *, minutes: int = 60) -> LoginResponse:
    return {
        "credentials": {
            "AccessKeyId": f"test-id-{number}",
            "SecretKey": "test-only",
            "SessionToken": f"temporary-{number}",
            "CognitoId": "synthetic",
            "Expiration": (
                datetime.now(UTC) + timedelta(minutes=minutes)
            ).strftime("%Y-%m-%dT%H:%M:%S%z"),
        },
        "robots": {
            "mop": {
                "sku": "m610820",
                "svcDeplId": "robot",
                "password": "dummy",
                "cap": {},
            }
        },
    }


def notification_event(
    kind: str = "Notification", flags: int = 0
) -> NotificationEvent:
    return {
        "robot_id": "unit",
        "event_id": "private-id",
        "event_type": "HKC",
        "start_time": 60,
        "event_state": flags,
        "event_details": {
            "details_type": kind,
            "details_content_id": 7,
            "details_content_version": 2,
            "details_content": {
                "headline_text": "private headline",
                "category_title_id": "category",
                "action_payload": [
                    {"content_text_id": "body", "display_order": 0}
                ],
            },
        },
    }
