"""Validate inputs before caching. Last-known-good results belong to one session."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
from forecast import FIELDS, NY, fetch, load_model, parse, predict
from resilience import TRANSIENT, InvalidData, Issue, NoRecords, boundary

import streamlit as st

ROOT = Path(__file__).resolve().parent
SID = "station_complex_id"
TS = "transit_timestamp"
# One daily publication plus a grace period for a delayed job.
BATCH_AGE = timedelta(hours=30)
LIVE_AGE = timedelta(minutes=30)


@dataclass
class Result:
    data: object = None
    issue: Issue | None = None
    stale_at: datetime | None = None


def recover(state, name, key, context, load, *, max_age=timedelta(hours=24)):
    """Keep at most one successful value per source. Never persist an exception.

    Rerunning a widget must not restart a failed request loop. Manual retry
    removes the failure marker. Transient errors can also recover on refresh.
    """
    saved = "_saved_" + name
    blocked = "_failed_" + name
    now = datetime.now(NY)
    prior = state.get(blocked)
    if prior and prior[0] == key and (prior[1] is None or now < prior[1]):
        issue = prior[2]
    else:
        with boundary(name, context) as outcome:
            value = load()
        issue = outcome.issue
        if not issue:
            if max_age:
                state[saved] = (key, now, value)
            state.pop(blocked, None)
            return Result(value)
        # Only known transient conditions may be retried by a timed rerun.
        retry_at = now + timedelta(minutes=5) if issue.category in TRANSIENT else None
        state[blocked] = (key, retry_at, issue)
    cached = state.get(saved)
    if cached and cached[0] == key and timedelta(0) <= now - cached[1] <= max_age:
        return Result(cached[2], issue, cached[1])
    return Result(issue=issue)


def version(path):
    stat = path.stat()
    return stat.st_mtime_ns, stat.st_size


def require(frame, fields):
    if not frame.columns.is_unique or not set(fields).issubset(frame.columns):
        raise InvalidData("Required fields are missing or duplicated")


@st.cache_data(show_spinner=False, max_entries=2)
def inventory(revision):
    frame = pd.read_parquet(ROOT / "stations.parquet")
    require(frame, [SID, "station_complex", "borough", "latitude", "longitude"])
    if (
        frame.empty
        or not pd.api.types.is_integer_dtype(frame[SID])
        or not frame[SID].is_unique
        or frame[SID].isna().any()
        or not frame.latitude.between(40, 42).all()
        or not frame.longitude.between(-75, -72).all()
        or frame[["longitude", "latitude"]].isna().any().any()
    ):
        raise InvalidData("Invalid station inventory")
    for field in ("station_complex", "borough"):
        if not frame[field].map(lambda text: isinstance(text, str) and 0 < len(text.strip()) < 256).all():
            raise InvalidData("Missing station label")
    return frame.set_index(SID).sort_values("station_complex")


def service_hours(day, live):
    start = pd.Timestamp(day, tz=NY if live else None)
    return pd.date_range(start, start + pd.DateOffset(days=1), freq="h", inclusive="left")


def read_day(path, day, live):
    hours = service_hours(day, live)
    frame = pd.read_parquet(path, filters=[(TS, ">=", hours[0]), (TS, "<", hours[-1] + timedelta(hours=1))])
    if frame.empty:
        raise NoRecords("No rows for service date")
    require(frame, (SID, TS, "prediction"))
    if (
        not frame[TS].isin(hours).all()
        or frame.duplicated([SID, TS]).any()
        or not pd.api.types.is_integer_dtype(frame[SID])
        or frame[SID].isna().any()
    ):
        raise InvalidData("Invalid or duplicate station hours")
    # Exclude unrecognised columns from both the station view and its CSV.
    columns = [TS, SID, "prediction", "ridership"]
    if live:
        columns = [
            TS,
            *FIELDS,
            SID,
            "borough",
            "year",
            "month",
            "hour",
            "weekday",
            "public_holiday",
            "prediction",
            "forecast",
            "holiday_name",
            "retrieved_at",
        ]
    return frame.loc[:, [field for field in columns if field in frame]].sort_values(TS)


@st.cache_data(show_spinner=False, max_entries=6)
def batch(day, revision, ids):
    frame = read_day(ROOT / "network_forecast.parquet", day, True)
    require(frame, ["forecast", "retrieved_at"])
    if (
        len(frame) != len(ids) * len(service_hours(day, True))
        or not frame[SID].isin(ids).all()
        or not np.isfinite(frame[["prediction", "forecast"]].to_numpy()).all()
        or not frame.forecast.eq(frame.prediction.clip(lower=0)).all()
    ):
        raise InvalidData("Invalid network forecast coverage or values")
    if frame.retrieved_at.dt.tz is None or frame.retrieved_at.isna().any():
        raise InvalidData("Missing retrieval time")
    frame["retrieved_at"] = frame.retrieved_at.dt.tz_convert(NY)
    if frame.retrieved_at.max() > datetime.now(NY) + timedelta(minutes=5):
        raise InvalidData("Future retrieval time")
    # Optional weather readings shouldn't invalidate an otherwise usable prediction.
    for field in FIELDS:
        values = pd.to_numeric(frame.get(field, pd.Series(index=frame.index, dtype=float)), errors="coerce")
        frame[field] = values.where(np.isfinite(values))
    for field in ("precipitation", "snowfall", "wind_speed_10m"):
        frame[field] = frame[field].where(frame[field] >= 0)
    frame["relative_humidity_2m"] = frame.relative_humidity_2m.where(
        frame.relative_humidity_2m.between(0, 100)
    )
    if "holiday_name" not in frame:
        frame["holiday_name"] = ""
    return frame


@st.cache_data(show_spinner=False, max_entries=6)
def history(day, revision, ids):
    frame = read_day(ROOT / "predictions.parquet", day, False)
    if not frame[SID].isin(ids).all():
        raise InvalidData("Unknown historical station")
    for field in ("prediction", "ridership"):
        series = pd.to_numeric(frame.get(field, pd.Series(index=frame.index, dtype=float)), errors="coerce")
        frame[field] = series.where(np.isfinite(series))
    frame["ridership"] = frame.ridership.where(frame.ridership >= 0)
    # Complete the time axis with gaps, never zeroes, even for a missing station.
    expected = pd.MultiIndex.from_product([ids, service_hours(day, False)], names=[SID, TS])
    frame = frame.set_index([SID, TS]).reindex(expected).reset_index()
    frame["forecast"] = frame.prediction.clip(lower=0)
    frame["hour"] = frame[TS].dt.hour
    return frame


def day_data(state, day, live, stations, context):
    name, filename, reader = (
        ("batch", "network_forecast.parquet", batch) if live else ("history", "predictions.parquet", history)
    )
    ids = tuple(stations.index)
    path = ROOT / filename
    # A newly published file should be read immediately, including after an empty day.
    try:
        revision = version(path)
    except OSError:
        revision = None
    if state.get("_revision_" + name) != revision:
        state.pop("_failed_" + name, None)
        state["_revision_" + name] = revision
    result = recover(state, name, (day, ids), context, lambda: reader(day, revision or version(path), ids))
    if live and result.data is not None:
        retrieved = result.data.retrieved_at.min()
        if result.stale_at or datetime.now(NY) - retrieved > BATCH_AGE:
            result.stale_at = retrieved
    return result


@st.cache_resource(show_spinner=False)
def artifacts(revision):
    return load_model()


@st.cache_data(ttl=1800, max_entries=128, show_spinner=False)
def weather(lat, lon, today, _context):
    return fetch(lat, lon, _context)


def on_demand(state, row, context):
    """Only a validated prediction is eligible for a stale station fallback."""
    station, day = context.station, context.day
    today = datetime.now(NY).date()
    key = (station, day, context.period, context.mode, row.borough, row.latitude, row.longitude)
    args = (row.latitude, row.longitude, today)

    def get_weather():
        data, when = weather(*args, context)
        try:
            return parse(data, day), when
        except Exception:
            weather.clear(*args, context)
            raise

    # Never use the previous station or a different date as a weather fallback.
    source = recover(state, "weather", key, context, get_weather, max_age=timedelta(0))
    if source.issue:
        return previous_prediction(state, key, source.issue)
    inputs, updated = source.data

    def model_input():
        revision = model_revision()
        return artifacts(revision), revision

    loaded = recover(state, "model", key, context, model_input, max_age=timedelta(0))
    if loaded.issue:
        return previous_prediction(state, key, loaded.issue)
    model, revision = loaded.data

    def station_prediction():
        frame, holiday = predict(inputs, station, row.borough, model)
        if (
            not frame[SID].eq(station).all()
            or not pd.DatetimeIndex(frame[TS]).equals(service_hours(day, True))
            or not np.isfinite(frame.forecast).all()
        ):
            raise InvalidData("Invalid station forecast output")
        return frame, holiday

    prediction = recover(
        state, "forecast", (key, revision, updated), context, station_prediction, max_age=timedelta(0)
    )
    if prediction.issue:
        return previous_prediction(state, key, prediction.issue)
    frame, holiday = prediction.data
    result = (frame, holiday, updated)
    state["_last_prediction"] = (key, revision, result)
    return Result(result, stale_at=updated if datetime.now(NY) - updated > LIVE_AGE else None)


def model_revision():
    return version(ROOT / "preprocessor.joblib"), version(ROOT / "best_model.ubj")


def previous_prediction(state, key, issue):
    saved = state.get("_last_prediction")
    if saved and saved[0] == key:
        try:
            revision = model_revision()
        except OSError:
            return Result(issue=issue)
        when = saved[2][2]
        if revision == saved[1] and timedelta(0) <= datetime.now(NY) - when <= timedelta(hours=3):
            return Result(saved[2], issue, when)
    return Result(issue=issue)
