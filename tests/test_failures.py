"""Offline fault injection. Run from the project root with the Streamlit environment."""

import importlib.util
import json
import sys
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock, patch

import numpy as np
import pandas as pd
import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "streamlit"))
sys.path.insert(0, str(ROOT))
import forecast
import presentation
import sources
from resilience import Context, InvalidData, Issue, NoRecords, report, request_json
from sources import NY, SID, TS, day_data, history, on_demand, recover, service_hours

DAY = date(2026, 9, 16)
CTX = Context(611, DAY, "09:00", "live")
SECRET = "private-sentinel"


def response(status, value=None):
    r = requests.Response()
    r.status_code = status
    r.url = "https://weather.invalid/private?api_key=" + SECRET
    r._content = json.dumps(value).encode()
    return r


class PolicyTests(unittest.TestCase):
    def request(self, session):
        return request_json(
            session, "https://weather.invalid", {}, timeout=(2, 5), component="weather", context=CTX
        )

    @patch("resilience.time.sleep")
    def test_retry_budget_and_exponential_delay(self, sleep):
        client = Mock()
        client.get.side_effect = [requests.Timeout(SECRET), response(503), response(200, {"ok": True})]
        with self.assertLogs("subway_pulse") as logs:
            self.assertEqual(self.request(client), {"ok": True})
        self.assertNotIn(SECRET, str(logs.output))
        self.assertEqual([c.args[0] for c in sleep.call_args_list], [0.35, 0.7])
        self.assertEqual(client.get.call_count, 3)
        client.get.reset_mock()
        client.get.side_effect = requests.ConnectionError(SECRET)
        with self.assertLogs("subway_pulse"), self.assertRaises(requests.ConnectionError):
            self.request(client)
        self.assertEqual(client.get.call_count, 3)

    def test_no_retry_for_invalid_requests_or_malformed_data(self):
        for code in (400, 401, 403, 404, 422, 429, 200):
            r = response(code)
            r.headers["Retry-After"] = "120"
            r._content = SECRET.encode()
            client = Mock()
            client.get.return_value = r
            with self.assertRaises(requests.RequestException):
                self.request(client)
            client.get.assert_called_once()

    def test_safe_diagnostics_preserve_chain_and_context(self):
        with self.assertLogs("subway_pulse") as logs:
            try:
                try:
                    response(401).raise_for_status()
                except requests.HTTPError as cause:
                    raise RuntimeError(f"SELECT * FROM users /home/{SECRET} alice@invalid.example") from cause
            except RuntimeError as error:
                issue = report("weather", error, CTX)
        line = logs.output[0]
        for private in (SECRET, "https:", "users", "alice@", "SELECT", "/home/"):
            self.assertNotIn(private, line + issue.message)
        event = json.loads(line[line.index("{") :])
        self.assertEqual(event["station"], 611)
        self.assertEqual(event["hour"], "09:00")
        self.assertEqual(event["date"], str(DAY))
        self.assertTrue(event["exception"][0]["frames"])
        self.assertEqual(event["exception"][1]["http_status"], 401)
        self.assertIn("Something went wrong", Issue("other", "unexpected").message)

    def test_scoped_stale_and_cooldown(self):
        state = {}
        key = (611, DAY, "09:00", "live")
        recover(state, "weather", key, CTX, lambda: "valid")
        failing = Mock(side_effect=ValueError(SECRET))
        with self.assertLogs("subway_pulse"):
            first = recover(state, "weather", key, CTX, failing)
            self.assertEqual(first.data, "valid")
            self.assertIsNotNone(first.stale_at)
            recover(state, "weather", key, CTX, failing)
            failing.assert_called_once()
            for i, changed in enumerate([8, DAY + timedelta(days=1), "10:00", "batch"]):
                alternative = key[:i] + (changed,) + key[i + 1 :]
                self.assertIsNone(recover(state, "weather", alternative, CTX, failing).data)
        self.assertNotIn(SECRET, repr(state))

    @unittest.skipUnless(importlib.util.find_spec("sqlalchemy"), "Install ETL dependencies for SQL test")
    def test_database_outage_disposes_and_exits(self):
        from resilience import run_job
        from sqlalchemy.exc import OperationalError

        import etl_pipeline as etl

        engine = Mock()
        engine.begin.side_effect = OperationalError("SELECT " + SECRET, {}, OSError(SECRET))
        with (
            patch.dict("os.environ", DATABASE_URL="postgresql://private:" + SECRET + "@invalid"),
            patch.object(etl, "create_engine", return_value=engine),
            patch.object(etl, "load_dotenv"),
            self.assertLogs("subway_pulse") as logs,
            self.assertRaises(SystemExit) as failure,
        ):
            run_job("database", etl.main)
        self.assertEqual(failure.exception.code, 1)
        self.assertIn("OperationalError", str(logs.output))
        self.assertNotIn(SECRET, str(logs.output))
        engine.dispose.assert_called_once()


class SourceTests(unittest.TestCase):
    def setUp(self):
        self.row = pd.Series({"borough": "Manhattan", "latitude": 40.76, "longitude": -73.98})
        self.hours = service_hours(DAY, True)
        self.weather = pd.DataFrame({field: 1.0 for field in forecast.FIELDS}, index=self.hours)

    def test_incomplete_or_mismatched_weather(self):
        payload = {"hourly": {"time": [0]}, "hourly_units": dict(zip(forecast.FIELDS, forecast.UNITS))}
        for field in forecast.FIELDS:
            payload["hourly"][field] = [0]
        with self.assertRaises(InvalidData):
            forecast.parse(payload, DAY)
        payload["hourly_units"][forecast.FIELDS[0]] = "unexpected"
        with self.assertRaises(InvalidData):
            forecast.parse(payload, DAY)
        with (
            patch.object(forecast, "request_json", return_value={"hourly": {}, "latitude": 0}),
            self.assertRaises(InvalidData),
        ):
            forecast.fetch(40.74, -73.92)

    def test_correct_cause_and_safe_station_fallback(self):
        state = {}
        updated = datetime.now(NY)
        records = pd.DataFrame({SID: 611, TS: self.hours, "forecast": 1.0})
        with (
            patch.object(sources, "weather", return_value=({}, updated)),
            patch.object(sources, "parse", return_value=self.weather),
            patch.object(sources, "artifacts") as artifacts,
            patch.object(sources, "predict", return_value=(records, None)) as predict,
            self.assertLogs("subway_pulse"),
        ):
            self.assertIsNone(on_demand(state, self.row, CTX).issue)
            predict.side_effect = RuntimeError(SECRET)
            stale = on_demand(state, self.row, CTX)
            self.assertEqual(stale.issue.component, "forecast")
            self.assertEqual(stale.stale_at, updated)
            self.assertIsNone(on_demand(state, self.row, Context(8, DAY)).data)
            artifacts.side_effect = FileNotFoundError(SECRET)
            broken = on_demand({}, self.row, CTX)
            self.assertEqual(broken.issue.component, "model")
            self.assertNotIn("weather", broken.issue.message)
            with patch.object(sources, "weather", side_effect=requests.Timeout(SECRET)):
                self.assertEqual(on_demand(state, self.row, CTX).stale_at, updated)
                another_hour = Context(611, DAY, "10:00", "live")
                self.assertIsNone(on_demand(state, self.row, another_hour).data)
                self.assertIsNone(on_demand(state, self.row, Context(611, DAY, mode="daily")).data)

    def test_missing_history_never_becomes_zero(self):
        frame = pd.DataFrame(
            {TS: service_hours(DAY, False)[1:], SID: 611, "prediction": 9.0, "ridership": np.nan}
        )
        with patch.object(pd, "read_parquet", return_value=frame):
            result = history(DAY, (1, 2), (611,))
        self.assertEqual(len(result), 24)
        self.assertTrue(pd.isna(result.forecast.sum(min_count=24)))
        self.assertEqual(presentation.comparison(result).count("—"), 2)
        self.assertEqual(presentation.weather_readings(None).count("—"), 3)
        self.assertEqual(presentation.statistics(None, None).count("—"), 3)
        self.assertIn(">0<", presentation.statistics(0, None))
        result.loc[3, "ridership"] = 3
        self.assertIn("(partial)", presentation.comparison(result))
        self.assertIn("6.0 riders/hour", presentation.comparison(result))
        self.assertIn("—", presentation.network_summary(pd.Series([np.nan, 9]), "All day"))
        with patch.object(pd, "read_parquet", return_value=frame.iloc[:0]), self.assertRaises(NoRecords):
            history(DAY, (2, 3), (611,))

    def test_batch_duplicates_nan_and_expiry(self):
        frame = pd.DataFrame(
            {
                TS: self.hours,
                SID: 611,
                "prediction": 12.0,
                "forecast": 12.0,
                "retrieved_at": datetime.now(NY) - timedelta(days=2),
            }
        )
        stations = pd.DataFrame(index=[611])
        with (
            patch.object(pd, "read_parquet", return_value=frame),
            patch.object(sources, "version", return_value=(9, 8)),
        ):
            result = day_data({}, DAY, True, stations, CTX)
            self.assertIsNotNone(result.stale_at)
            self.assertIsNone(result.issue)
            frame.loc[0, "forecast"] = np.nan
            with self.assertRaises(InvalidData):
                sources.batch(DAY, (9, 7), (611,))
            frame.loc[0, TS] = frame.loc[1, TS]
            with self.assertRaises(InvalidData):
                sources.batch(DAY, (9, 6), (611,))

    def test_unsupported_dates_and_dst(self):
        from dashboard import valid_day

        for invalid in (None, "2026-09-16", DAY - timedelta(days=1), DAY + timedelta(days=1)):
            self.assertFalse(valid_day(invalid, DAY, DAY))
        self.assertEqual(len(service_hours(date(2026, 3, 8), True)), 23)
        self.assertEqual(len(service_hours(date(2026, 11, 1), True)), 25)


if __name__ == "__main__":
    unittest.main()
