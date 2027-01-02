"""Constructed Classic notification center events."""

import unittest
from calendar import Day
from datetime import UTC, datetime, time

import httpx2

from roombapy_cloud import (
    NotificationAction,
    SurveyActionKind,
    SurveyAnswerKind,
    SurveyQuestionKind,
)
from roombapy_cloud._cloud import Gateway
from roombapy_cloud.account import read_inventory
from roombapy_cloud.notifications import (
    NotificationEvent,
    NotificationFlag,
    NotificationKind,
    NotificationState,
    RecommendationDayScore,
    RecommendationRegion,
    parse_notifications,
)
from roombapy_cloud.surveys import SurveyRecord, SurveyReference, parse_survey
from tests.assertions import present
from tests.fixtures import notification_event


def region(
    room: str, day: str, seconds: float | None, score: float | None
) -> RecommendationRegion:
    week: dict[str, RecommendationDayScore] = {
        name: {"start_time": None, "score": None}
        for name in ("Mon", "Tue", "Wed", "Thur", "Fri", "Sat", "Sun")
    }
    week[day] = {"start_time": seconds, "score": score}
    return {
        "region_id": room,
        "pmap_id": "floor",
        "pmapv_id": "rev",
        "schedule": week,
    }


def schedule_event(regions: list[RecommendationRegion]) -> NotificationEvent:
    row = notification_event("SmartScheduleRecommendation")
    row["event_details"]["details_content"].update(
        {
            "action_payload": [{"numberOfSchedulesToDisplay": "2"}],
            "schedulingVersion": "2.0",
            "timezone": "Europe/Paris",
            "recommendedSchedule": {"regions": regions},
        }
    )
    return row


class Notifications(unittest.TestCase):
    def test_action_destinations_and_unrecognized_values(self) -> None:
        # Constructed events using Classic NotificationCenterConsts.
        for raw, expected in (
            ("koz-v1.0.0", NotificationAction.KEEP_OUT_ZONE),
            ("schedule-v1.0.0", NotificationAction.SCHEDULE),
            ("suggested_schedule", NotificationAction.SUGGESTED_SCHEDULE),
            ("future", NotificationAction.UNKNOWN),
        ):
            row = notification_event()
            row["event_details"]["details_content"]["action_type"] = raw
            (item,) = parse_notifications({"events": [row]}, robot_id="unit")
            self.assertIs(item.action_type, expected)
            self.assertEqual(item.raw_action_type, raw)

    def test_resolved_state_and_read_bit_are_independent(self):
        for kind, flags, expected in (
            ("Notification", 0, NotificationState.UNREAD),
            ("Notification", 2, NotificationState.READ),
            ("Notification", 8 | 2, NotificationState.FEEDBACK_SUBMITTED),
            ("Notification", 1 | 8, NotificationState.DISMISSED),
            ("Notification", 4, NotificationState.DISMISSED),
            ("NpsSurvey", 8, NotificationState.DISMISSED),
            ("BetaSurvey", 8, NotificationState.DISMISSED),
            ("MissionSurvey", 8, NotificationState.DISMISSED),
            ("MapRecommendation", 16, NotificationState.DISMISSED),
            ("Notification", 16, NotificationState.UNREAD),
        ):
            with self.subTest(kind=kind, flags=flags):
                (item,) = parse_notifications(
                    {"events": [notification_event(kind, flags)]},
                    robot_id="unit",
                )
                self.assertIs(item.state, expected)
                self.assertIs(item.is_read, bool(flags & 2))

    def test_distinct_events_preserve_content_and_service_order(self) -> None:
        first = notification_event("Future", 128 | 1024)
        second: NotificationEvent = {
            **notification_event(),
            "event_id": "next",
            "start_time": 10,
        }
        items = parse_notifications(
            {"events": [first, second]}, robot_id="unit"
        )
        self.assertEqual([i.event_id for i in items], ["private-id", "next"])
        first_notice, second_notice = items
        self.assertIs(first_notice.kind, NotificationKind.UNKNOWN)
        self.assertEqual(first_notice.raw_kind, "Future")
        self.assertIn(NotificationFlag.HIGH_PRIORITY, first_notice.flags)
        self.assertEqual(int(first_notice.flags), 1152)
        self.assertIs(second_notice.kind, NotificationKind.NOTIFICATION)
        self.assertIsNone(second_notice.action_type)
        self.assertEqual(
            first_notice.starts_at, datetime(1970, 1, 1, 0, 1, tzinfo=UTC)
        )
        self.assertIsNone(first_notice.ends_at)
        self.assertEqual(first_notice.headline, "private headline")
        self.assertIsNone(first_notice.category)
        self.assertEqual(first_notice.category_id, "category")
        self.assertEqual(first_notice.content[0].text_id, "body")
        self.assertEqual(first_notice.content[0].display_order, 0)
        self.assertIn("raw_kind='Future'", repr(first_notice))
        self.assertIn(
            "NotificationContent(display_order=0,", repr(first_notice)
        )
        self.assertIn("private headline", repr(items))

    def test_schedule_selects_highest_scores_across_rooms_without_shifting_local_time(
        self,
    ):
        row = schedule_event(
            [
                region("3", "Sat", 900, 2),
                region("7", "Sun", 0, 5),
                region("1", "Tue", 85500, 4),
            ]
        )
        (item,) = parse_notifications({"events": [row]}, robot_id="unit")
        first, second = present(item.schedule_recommendation).suggestions
        self.assertEqual(
            (first.room_id, first.day, first.local_time),
            ("7", Day.SUNDAY, time(0)),
        )
        self.assertEqual(
            (second.room_id, second.day, second.local_time),
            ("1", Day.TUESDAY, time(23, 45)),
        )
        self.assertEqual((first.map_id, first.version_id), ("floor", "rev"))

    def test_unusable_schedules_preserve_the_notification(self):
        partial = region("7", "Sat", 900, 2)
        assert "schedule" in partial
        del partial["schedule"]["Tue"]
        for invalid in (
            partial,
            region("7", "Sat", 900, None),
            region("7", "Sat", 900, 0),
            region("7", "Sat", 600, 2),
            region("7", "Sat", 86400, 2),
        ):
            row = schedule_event([region("1", "Wed", 3600, 3), invalid])
            with self.subTest(invalid=invalid):
                (item,) = parse_notifications(
                    {"events": [row]}, robot_id="unit"
                )
                self.assertEqual(item.headline, "private headline")
                self.assertIsNone(item.schedule_recommendation)

    def test_null_action_payload_keeps_notification_and_survey(self):
        row = notification_event()
        content = row["event_details"]["details_content"]
        content["action_payload"] = None
        content["responses"] = [
            {"response_type": "Survey", "survey_id": "one"}
        ]
        (notice,) = parse_notifications({"events": [row]}, robot_id="unit")
        self.assertEqual(notice.content, ())
        self.assertEqual(notice.headline, "private headline")
        self.assertEqual(notice.surveys[0].survey_id, "one")

    def test_empty_events(self):
        self.assertEqual(
            parse_notifications({"events": []}, robot_id="unit"), []
        )


class Surveys(unittest.IsolatedAsyncioTestCase):
    async def test_read_survey_uses_event_and_survey_ids(self) -> None:
        row = notification_event()
        row["event_id"] = "evt&1"
        row["event_details"]["details_content"]["responses"] = [
            {"response_type": "Survey", "survey_id": "first/one"},
            {"response_type": "Survey", "survey_id": "second"},
        ]
        (notification,) = parse_notifications(
            {"events": [row]}, robot_id="unit"
        )
        first, second = notification.surveys
        self.assertEqual(second.survey_id, "second")
        self.assertIn("first/one", repr(first))
        (robot,) = read_inventory(
            {"robots": {"unit": {"sku": "i710020", "password": "dummy"}}}
        ).robots

        def respond(request: httpx2.Request) -> httpx2.Response:
            self.assertEqual(request.method, "GET")
            self.assertEqual(
                request.url.raw_path,
                b"/v1/insights/surveys/first%2Fone?event_id=evt%261",
            )
            return httpx2.Response(
                200,
                json={
                    "survey_id": "first/one",
                    "event_id": "evt&1",
                    "questions": [
                        {
                            "question_id": "q",
                            "question_type": "rating_nps",
                            "value": "Rate the result",
                            "answers": [
                                {
                                    "answer_id": "score",
                                    "answer_type": "rating",
                                    "min_value": 0,
                                    "max_value": 10,
                                    "min_value_text_id": "unlikely",
                                    "max_value_text_id": "likely",
                                }
                            ],
                        },
                        {
                            "question_id": "q2",
                            "question_type": "radio",
                            "value": "Choose",
                            "answers": [
                                {
                                    "answer_id": "yes",
                                    "answer_type": "text",
                                    "value": "Yes",
                                },
                                {
                                    "answer_id": "no",
                                    "answer_type": "text",
                                    "value": "No",
                                },
                            ],
                        },
                    ],
                },
            )

        async with httpx2.AsyncClient(
            base_url="https://gateway.example",
            transport=httpx2.MockTransport(respond),
        ) as http:
            cloud = Gateway(http, app_id="demo")
            with self.assertRaisesRegex(ValueError, "another robot"):
                await cloud.survey(
                    robot, SurveyReference("other", "event", "survey")
                )
            survey = await cloud.survey(robot, first)
        rating, choice = survey.questions
        self.assertIs(rating.kind, SurveyQuestionKind.NET_PROMOTER_SCORE)
        self.assertIs(rating.answers[0].kind, SurveyAnswerKind.RATING)
        self.assertEqual(rating.answers[0].minimum_text_id, "unlikely")
        self.assertEqual(rating.answers[0].maximum_text_id, "likely")
        self.assertIs(choice.kind, SurveyQuestionKind.SINGLE_CHOICE)
        self.assertIs(choice.answers[0].kind, SurveyAnswerKind.TEXT)
        self.assertEqual(choice.answers[0].actions, ())
        self.assertEqual(survey.reference, first)
        self.assertEqual(
            (rating.answers[0].minimum, rating.answers[0].maximum), (0, 10)
        )
        self.assertEqual(
            [answer.value for answer in choice.answers], ["Yes", "No"]
        )
        self.assertIn("Rate the result", repr(survey))

    async def test_answer_actions_preserve_nested_questions_and_links(
        self,
    ) -> None:
        # Constructed from Classic SurveyActionPayload and SurveyQuestion.
        link = "https://example.org/help"
        hidden = {
            "answer_id": "first",
            "answer_type": "hidden",
            "actions": [
                {
                    "action_type": "open_url_browser",
                    "action_payload": {"url": link},
                }
            ],
        }
        follow_up = {
            "question_id": "more",
            "question_type": "image",
            "value": "Which one?",
            "title_id": "choose",
            "subtitle_id": "details",
            "image_id": "detail",
            "answers": [hidden],
        }
        negative = {
            "answer_id": "no",
            "answer_type": "text",
            "value": "Needs work",
            "image_id": "thumb",
            "actions": [
                {
                    "action_type": "show_question",
                    "action_payload": {"questions": [follow_up]},
                },
                {
                    "action_type": "open_url_web_view",
                    "action_payload": {"url": link},
                },
            ],
        }
        question_data = {
            "question_id": "result",
            "question_type": "thumbs_up_down",
            "value": "How did it go?",
            "answers": [negative],
        }
        requests: list[str] = []

        def respond(request: httpx2.Request) -> httpx2.Response:
            requests.append(f"{request.method} {request.url.path}")
            return httpx2.Response(
                200, json={"survey_id": "one", "questions": [question_data]}
            )

        (robot,) = read_inventory(
            {"robots": {"unit": {"sku": "i710020", "password": "dummy"}}}
        ).robots
        async with httpx2.AsyncClient(
            base_url="https://gateway.example",
            transport=httpx2.MockTransport(respond),
        ) as http:
            survey = await Gateway(http, app_id="demo").survey(
                robot, SurveyReference("unit", "event", "one")
            )
        self.assertEqual(requests, ["GET /v1/insights/surveys/one"])
        (root,) = survey.questions
        self.assertIs(root.kind, SurveyQuestionKind.THUMBS_UP_DOWN)
        (answer,) = root.answers
        self.assertEqual(answer.image_id, "thumb")
        branch, web = answer.actions
        self.assertIs(branch.kind, SurveyActionKind.SHOW_QUESTION)
        (question,) = branch.questions
        self.assertIs(question.kind, SurveyQuestionKind.IMAGE)
        self.assertEqual(question.title_id, "choose")
        self.assertEqual(question.subtitle_id, "details")
        self.assertEqual(question.image_id, "detail")
        (hidden,) = question.answers
        self.assertIs(hidden.kind, SurveyAnswerKind.HIDDEN)
        (browser,) = hidden.actions
        self.assertIs(browser.kind, SurveyActionKind.OPEN_BROWSER)
        self.assertEqual(browser.url, link)
        self.assertIs(web.kind, SurveyActionKind.OPEN_WEB_VIEW)
        self.assertEqual(web.questions, ())
        self.assertIn(link, repr(survey))

    def test_survey_response_cannot_switch_event_or_survey(self):
        reference = SurveyReference("unit", "event", "one")
        data: SurveyRecord = {"survey_id": "one", "questions": []}
        self.assertEqual(parse_survey(data, reference=reference).questions, ())
        for change in ({"event_id": "other"}, {"survey_id": "other"}):
            self.assertRaises(
                ValueError,
                parse_survey,
                {**data, **change},
                reference=reference,
            )
