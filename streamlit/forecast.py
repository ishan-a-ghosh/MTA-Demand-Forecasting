"""Station-level inference using New York service dates and hourly forecast weather."""

from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import requests
from resilience import InvalidData, request_json

NY = ZoneInfo("America/New_York")
ROOT = Path(__file__).resolve().parent
FIELDS = ["temperature_2m", "relative_humidity_2m", "precipitation", "snowfall", "wind_speed_10m"]
UNITS = ["°C", "%", "mm", "cm", "km/h"]


def load_model():
    import joblib
    import xgboost as xgb

    model = xgb.Booster(model_file=ROOT / "best_model.ubj")
    model.set_param({"device": "cpu", "nthread": 2})
    return joblib.load(ROOT / "preprocessor.joblib"), model


def fetch(lat, lon, context=None):
    params = {
        "latitude": round(lat, 5),
        "longitude": round(lon, 5),
        "hourly": ",".join(FIELDS),
        "timezone": "America/New_York",
        "timeformat": "unixtime",
        "forecast_days": 16,
        "temperature_unit": "celsius",
        "wind_speed_unit": "kmh",
        "precipitation_unit": "mm",
    }
    with requests.Session() as session:
        data = request_json(
            session,
            "https://api.open-meteo.com/v1/forecast",
            params,
            timeout=(2, 5),
            component="weather",
            context=context,
        )
    if not isinstance(data, dict) or not isinstance(data.get("hourly"), dict):
        raise InvalidData("Missing hourly weather")
    for key, coordinate in [("latitude", lat), ("longitude", lon)]:
        if key in data and not abs(float(data[key]) - coordinate) <= 0.25:
            raise InvalidData("Weather location mismatch")
    return data, datetime.now(NY)


def parse(data, day):
    if any(data["hourly_units"].get(k) != v for k, v in zip(FIELDS, UNITS)):
        raise InvalidData("Weather units differ from the model inputs.")
    w = pd.DataFrame(data["hourly"])
    w.index = pd.to_datetime(w.time, unit="s", utc=True).dt.tz_convert(NY)
    expected = pd.date_range(day, day + timedelta(days=1), freq="h", tz=NY, inclusive="left")
    w = w.reindex(expected)[FIELDS].astype(float)
    if not np.isfinite(w.values).all():
        raise InvalidData("Incomplete hourly weather")
    if (
        not w.relative_humidity_2m.between(0, 100).all()
        or (w[["precipitation", "wind_speed_10m", "snowfall"]] < 0).any().any()
    ):
        raise InvalidData("Invalid weather range")
    return w


def predict(w, station_id, borough, artifacts):
    import holidays
    import xgboost as xgb

    pre, booster = artifacts
    d = w.copy()
    day = d.index[0].date()
    holiday = holidays.US(years=[day.year - 1, day.year, day.year + 1]).get(day)
    d = d.assign(
        station_complex_id=int(station_id),
        borough=borough,
        year=d.index.year,
        month=d.index.month,
        hour=d.index.hour,
        weekday=d.index.dayofweek,
        public_holiday=int(bool(holiday)),
    )
    matrix = pre.transform(d[pre.feature_names_in_])
    if matrix.shape[1] != booster.num_features():
        raise InvalidData("The preprocessor does not match the model.")
    d["prediction"] = booster.predict(xgb.DMatrix(matrix, nthread=2))
    if not np.isfinite(d.prediction).all():
        raise InvalidData("Nonfinite model output")
    d["forecast"] = d.prediction.clip(lower=0)
    return d.rename_axis("transit_timestamp").reset_index(), holiday
