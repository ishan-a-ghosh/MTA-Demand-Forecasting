"""Verify the production script's error boundaries, including Streamlit reruns."""

import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import pandas as pd
import requests
from streamlit.testing.v1 import AppTest

APP = Path(__file__).resolve().parents[1] / "streamlit"
sys.path.insert(0, str(APP))
import dashboard
import sources
from resilience import InvalidData, NoRecords

PRIVATE = "https://invalid.example/api?token=private-sentinel"


def html(app):
    return "\n".join(
        el.proto.body for el in app.get("html") if not el.proto.body.startswith(("<script>", "<style>"))
    )


class DashboardFailures(unittest.TestCase):
    def setUp(self):
        self.app = AppTest.from_file(str(APP / "app.py"), default_timeout=35)
        self.today = datetime.now(sources.NY).date()

    def check(self):
        self.app.run()
        self.assertFalse(self.app.exception)
        public = html(self.app)
        for unsafe in ("private-sentinel", "Traceback", "FileNotFoundError", "TimeoutError"):
            self.assertNotIn(unsafe, public)
        return public

    def test_missing_inventory_then_recovery(self):
        with (
            patch.object(dashboard, "inventory", side_effect=FileNotFoundError(PRIVATE)),
            self.assertLogs("subway_pulse"),
        ):
            public = self.check()
            self.assertIn("station list is temporarily unavailable", public)
            self.assertEqual(len(self.app.radio), 1)
        with patch.object(
            dashboard, "on_demand", return_value=sources.Result(issue=dashboard.Issue("weather", "timeout"))
        ):
            self.app.button(key="retry_stations").click()
            public = self.check()
        self.assertIn('class="station-title"', public)

    def test_without_daily_or_live(self):
        with (
            patch.object(sources, "batch", side_effect=FileNotFoundError(PRIVATE)),
            patch.object(sources, "weather", side_effect=requests.Timeout(PRIVATE)) as service,
            self.assertLogs("subway_pulse") as logs,
        ):
            public = self.check()
            self.assertIn("Live weather is temporarily unavailable", public)
            self.assertIn("Network forecasts are temporarily unavailable", public)
            self.assertNotIn("Showing the daily forecast", public)
            self.assertIn('class="readings"', public)
            self.assertGreaterEqual(public.count("—"), 6)
            self.assertEqual(len(self.app.selectbox), 1)
            self.assertTrue(self.app.button(key="hourly_data").disabled)
            self.check()
            service.assert_called_once()
            self.app.button(key="retry_forecast").click()
            self.check()
            self.assertEqual(service.call_count, 2)
        self.assertNotIn("private-sentinel", str(logs.output))

    def test_incomplete_history_and_explicit_stale_cache(self):
        self.app.session_state["views"] = "Historical performance"
        public = self.check()
        self.assertIn("Forecast accuracy", public)
        with (
            patch.object(sources, "history", side_effect=InvalidData("Corrupt history")),
            self.assertLogs("subway_pulse"),
        ):
            self.assertIn("Historical data may be stale. Retrieved", self.check())
            self.app.date_input[0].set_value(self.app.date_input[0].value - timedelta(days=1))
            failed = self.check()
            self.assertNotIn("stale", failed)
            self.assertIn("Historical ridership data is temporarily unavailable", failed)
            self.assertIn('class="station-title"', failed)
            self.assertNotIn('class="station-csv"', failed)

    def test_history_hour_is_not_substituted(self):
        self.app.session_state["views"] = "Historical performance"
        self.app.session_state["period"] = "09:00"
        rows = pd.DataFrame(
            {
                sources.TS: pd.date_range("2026-09-16", periods=24, freq="h"),
                sources.SID: 611,
                "prediction": 50.0,
                "forecast": 50.0,
                "hour": range(24),
                "ridership": 70.0,
            }
        )
        rows.loc[9, "forecast"] = float("nan")
        with patch.object(sources, "history", return_value=rows):
            public = self.check()
            self.assertIn("Some hourly predictions are unavailable", public)
            self.assertIn("<strong>—</strong>", public)
            self.assertIn("<dt>Peak hour</dt><dd>—</dd>", public)
            self.assertIn("20.0 riders/hour", public)

    def test_disclose_on_demand_only_when_available(self):
        day = self.today + timedelta(days=1)
        readings = pd.DataFrame(
            {
                sources.TS: sources.service_hours(day, True),
                sources.SID: 611,
                "forecast": 7.0,
                **dict.fromkeys(sources.FIELDS, 1.0),
            }
        )
        result = sources.Result((readings, None, datetime.now(sources.NY)))
        with (
            patch.object(sources, "batch", side_effect=NoRecords("Empty day")),
            patch.object(dashboard, "on_demand", return_value=result) as load,
            self.assertLogs("subway_pulse"),
        ):
            self.assertIn("Showing an on-demand station forecast", self.check())
            load.return_value = sources.Result(issue=dashboard.Issue("weather", "timeout"))
            public = self.check()
            self.assertNotIn("Showing an on-demand", public)
            self.assertIn("Live weather is temporarily unavailable", public)

    def test_unexpected_startup_exception(self):
        with (
            patch.object(dashboard, "render", side_effect=RuntimeError(PRIVATE)),
            self.assertLogs("subway_pulse") as logs,
        ):
            self.assertIn("Subway Pulse couldn’t finish loading", self.check())
        self.assertNotIn("private-sentinel", str(logs.output))
        self.assertIn("RuntimeError", str(logs.output))


if __name__ == "__main__":
    unittest.main()
