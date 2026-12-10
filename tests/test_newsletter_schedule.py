import unittest
from datetime import datetime, timezone

from newsletter_schedule import local_datetime_to_utc, next_recurring_send


class NewsletterScheduleTests(unittest.TestCase):
    def test_rejects_nonexistent_local_time_during_daylight_saving_transition(self):
        with self.assertRaisesRegex(ValueError, "daylight-saving"):
            local_datetime_to_utc(datetime(2025, 3, 9, 2, 30), "America/New_York")

    def test_weekly_schedule_skips_nonexistent_daylight_saving_time(self):
        after = datetime(2025, 3, 8, 12, 0, tzinfo=timezone.utc)
        next_send = next_recurring_send(
            "weekly",
            "America/New_York",
            6,
            "02:30",
            after,
        )
        self.assertEqual(next_send, datetime(2025, 3, 16, 6, 30))

    def test_monthly_schedule_skips_nonexistent_daylight_saving_time(self):
        after = datetime(2025, 3, 1, 12, 0, tzinfo=timezone.utc)
        next_send = next_recurring_send(
            "monthly",
            "America/New_York",
            9,
            "02:30",
            after,
        )
        self.assertEqual(next_send, datetime(2025, 4, 9, 6, 30))

