"""Run from any working directory. Publish only complete network forecasts."""
from datetime import datetime, timedelta
from time import sleep
import numpy as np
import pandas as pd
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from forecast import FIELDS, NY, ROOT, load_model, parse, predict

SID = "station_complex_id"
TS = "transit_timestamp"
OUTPUT = ROOT / "network_forecast.parquet"
BATCH = 25


def weather_group(session, group):
    coords = {k: ",".join(f"{x:.5f}" for x in group[k])
              for k in ("latitude", "longitude")}
    params = dict(**coords, hourly=",".join(FIELDS), timezone=str(NY),
                  timeformat="unixtime", forecast_days=4, temperature_unit="celsius",
                  wind_speed_unit="kmh", precipitation_unit="mm")
    r = session.get("https://api.open-meteo.com/v1/forecast", params=params,
                    timeout=(10, 60))
    r.raise_for_status()
    data = r.json()
    if isinstance(data, dict):
        data = [data]
    if len(data) != len(group):
        raise ValueError("Incomplete Open-Meteo response")
    for i, (station, response) in enumerate(zip(group.itertuples(), data)):
        if (response.get("location_id", i) != i or
                abs(response["latitude"] - station.latitude) > .25 or
                abs(response["longitude"] - station.longitude) > .25):
            raise ValueError(f"Weather location mismatch at {station.station_complex_id}")
    return data


def validate(frame, stations, days):
    hours = pd.date_range(days[0], days[-1]+timedelta(days=1), freq="h",
                          tz=NY, inclusive="left")
    expected = pd.MultiIndex.from_product([stations[SID], hours], names=[SID, TS])
    actual = pd.MultiIndex.from_frame(frame[[SID, TS]])
    if not actual.is_unique or len(actual) != len(expected) or len(expected.difference(actual)):
        raise ValueError("Missing, duplicate or unexpected station-hours")
    if not np.isfinite(frame[FIELDS + ["prediction", "forecast"]]).all().all():
        raise ValueError("Nonfinite model inputs or predictions")


def main():
    stations = pd.read_parquet(ROOT / "stations.parquet")
    if len(stations) != 426 or not stations[SID].is_unique or stations.isna().any().any():
        raise ValueError("Check station inventory before publishing")
    today = datetime.now(NY).date()
    days = [today + timedelta(days=i) for i in range(3)]
    artifacts = load_model()
    frames = []
    with requests.Session() as session:
        retries = Retry(total=4, backoff_factor=2, status_forcelist=[429,500,502,503,504])
        session.mount("https://", HTTPAdapter(max_retries=retries))
        for start in range(0, len(stations), BATCH):
            group = stations.iloc[start:start+BATCH]
            responses = weather_group(session, group)
            retrieved = datetime.now(NY)
            for station, data in zip(group.itertuples(), responses):
                for day in days:
                    w = parse(data, day)
                    a, holiday = predict(w, station.station_complex_id, station.borough, artifacts)
                    a["holiday_name"] = holiday or ""
                    a["retrieved_at"] = retrieved
                    frames.append(a)
            print(f"Processed {start+len(group)} stations", flush=True)
            sleep(1)
    result = pd.concat(frames, ignore_index=True)
    tmp = OUTPUT.with_suffix(".tmp")
    try:
        result.to_parquet(tmp, index=False, compression="zstd")
        validate(pd.read_parquet(tmp), stations, days)
        if datetime.now(NY).date() != today:
            raise RuntimeError("Date changed during run. Rerun for the new day.")
        tmp.replace(OUTPUT)
    finally:
        tmp.unlink(missing_ok=True)
    print(f"Published {len(result):,} station-hours for {days[0]} through {days[-1]}")


if __name__ == "__main__":
    main()
