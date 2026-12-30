import os
import sys
from pathlib import Path

import pandas as pd
import requests
from dotenv import load_dotenv
from sqlalchemy import create_engine, text

# Share the dashboard's failure policy without importing Streamlit.
sys.path.insert(0, str(Path(__file__).resolve().parent / "streamlit"))
from resilience import InvalidData, request_json, retry_read, run_job

engine = None

TEST_MODE = False

url_20_24 = "https://data.ny.gov/resource/wujg-7c2s.json"
url_25 = "https://data.ny.gov/resource/5wq4-mkjj.json"

session = requests.Session()

sources = [
    (url_20_24, "2023-01-01", "2025-01-01"),
    (url_25, "2025-01-01", "2026-10-01")
]

if TEST_MODE:
    sources = [
        (
            url,
            start,
            (pd.Timestamp(start) + pd.Timedelta(days=7)).isoformat()
        )
        for url, start, end in sources
    ]

station_cols = [
    "station_complex_id",
    "station_complex",
    "borough",
    "latitude",
    "longitude"
]

suffix = "_test" if TEST_MODE else ""

station_table = "station_lookup" + suffix
ridership_table = "subway_ridership" + suffix


# Create tables without deleting existing data
def create_tables():

    with engine.begin() as conn:

        conn.execute(text(f"""
            CREATE TABLE IF NOT EXISTS {station_table} (
                station_complex_id INTEGER PRIMARY KEY,
                station_complex TEXT,
                borough TEXT,
                latitude DOUBLE PRECISION,
                longitude DOUBLE PRECISION
            )
        """))

        conn.execute(text(f"""
            CREATE TABLE IF NOT EXISTS {ridership_table} (
                "index" INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                transit_timestamp TIMESTAMP NOT NULL,
                station_complex_id INTEGER NOT NULL
                    REFERENCES {station_table}(station_complex_id),
                ridership INTEGER NOT NULL
            )
        """))


# Extract data from API in batches
def extract(url, params):

    offset = 0
    limit = 50000

    while True:

        params["$limit"] = limit
        params["$offset"] = offset

        data = request_json(session, url, params, timeout=(8, 60), component="ridership_source")
        if not isinstance(data, list) or any(not isinstance(row, dict) for row in data):
            raise InvalidData("Invalid station records")

        if not data:
            break

        yield pd.DataFrame(data)

        offset += len(data)


# Divide extraction into weekly periods
def date_ranges(start, end):

    start = pd.Timestamp(start)
    end = pd.Timestamp(end)

    while start < end:

        period_end = min(
            start + pd.Timedelta(days=7), end
        )

        yield start.isoformat(), period_end.isoformat()

        start = period_end


def create_station_lookup():

    checkpoint_table = "station_checkpoint" + suffix

    # Create checkpoint table if it does not exist
    with engine.begin() as conn:
        conn.execute(text(f"""
            CREATE TABLE IF NOT EXISTS {checkpoint_table} (
                source TEXT PRIMARY KEY,
                completed_through TIMESTAMP NOT NULL
            )
        """))

    for url, start, end in sources:

        # Retrieve most recent completed extraction date
        with engine.connect() as conn:
            latest = conn.execute(
                text(f"""
                    SELECT completed_through
                    FROM {checkpoint_table}
                    WHERE source = :source
                """),
                {"source": url}
            ).scalar()

        # Determine starting date
        if latest is not None:
            start = max(pd.Timestamp(start), pd.Timestamp(latest))

        print(f"Resuming station extraction from {start}", flush=True)

        for start_date, end_date in date_ranges(start, end):

            params = {
                "$select": ", ".join(station_cols)
                    + ", max(transit_timestamp) AS last_seen",
                "$group": ", ".join(station_cols),
                "$order": ", ".join(station_cols),
                "$where": (
                    "transit_mode = 'subway' "
                    f"AND transit_timestamp >= '{start_date}' "
                    f"AND transit_timestamp < '{end_date}'"
                )
            }

            print(
                f"Extracting stations: {start_date} to {end_date}",
                flush=True
            )

            # Extract station metadata
            batches = list(extract(url, params))

            if batches:

                # Combine batches and remove duplicate stations
                stations = pd.concat(batches, ignore_index=True)

                stations = (
                    stations
                    .sort_values("last_seen")
                    .drop_duplicates(
                        subset="station_complex_id",
                        keep="last"
                    )
                )

                stations = stations[station_cols].copy()

                # Transform data types
                stations["station_complex_id"] = pd.to_numeric(
                    stations["station_complex_id"]
                ).astype(int)

                for col in ["latitude", "longitude"]:
                    stations[col] = pd.to_numeric(
                        stations[col],
                        errors="coerce"
                    )

                stations = stations.astype(object).where(
                    pd.notna(stations), None
                )

                records = stations.to_dict("records")

            else:
                records = []

            # Load stations and save checkpoint together
            with engine.begin() as conn:

                if records:
                    conn.execute(
                        text(f"""
                            INSERT INTO {station_table} (
                                station_complex_id,
                                station_complex,
                                borough,
                                latitude,
                                longitude
                            )
                            VALUES (
                                :station_complex_id,
                                :station_complex,
                                :borough,
                                :latitude,
                                :longitude
                            )
                            ON CONFLICT (station_complex_id)
                            DO NOTHING
                        """),
                        records
                    )

                # Save latest completed extraction date
                conn.execute(
                    text(f"""
                        INSERT INTO {checkpoint_table} (
                            source,
                            completed_through
                        )
                        VALUES (:source, :completed_through)

                        ON CONFLICT (source)
                        DO UPDATE SET
                            completed_through =
                                EXCLUDED.completed_through
                    """),
                    {
                        "source": url,
                        "completed_through": pd.Timestamp(
                            end_date
                        ).to_pydatetime()
                    }
                )

            print(f"Checkpoint saved: {end_date}", flush=True)

    with engine.connect() as conn:
        station_count = conn.execute(
            text(f"SELECT COUNT(*) FROM {station_table}")
        ).scalar()

    print(f"Station lookup complete: {station_count} unique stations")

# Retrieve most recent timestamp and existing stations
def get_resume_point(start, end):

    with engine.connect() as conn:

        latest = conn.execute(
            text(f"""
                SELECT MAX(transit_timestamp)
                FROM {ridership_table}
                WHERE transit_timestamp >= :start
                AND transit_timestamp < :end
            """),
            {
                "start": pd.Timestamp(start).to_pydatetime(),
                "end": pd.Timestamp(end).to_pydatetime()
            }
        ).scalar()

        # Start from beginning if no existing observations
        if latest is None:
            return pd.Timestamp(start), set()

        # Retrieve stations already loaded at latest timestamp
        existing_ids = set(
            conn.execute(
                text(f"""
                    SELECT station_complex_id
                    FROM {ridership_table}
                    WHERE transit_timestamp = :latest
                """),
                {"latest": latest}
            ).scalars()
        )

    return pd.Timestamp(latest), existing_ids


# Remove duplicate observations in Python
def remove_duplicates(df, latest, existing_ids):

    # Remove duplicates within incoming batch
    df = df.drop_duplicates(
        subset=["station_complex_id", "transit_timestamp"]
    )

    # Remove observations already stored in Neon
    duplicates = (
        (df["transit_timestamp"] == latest)
        & (df["station_complex_id"].isin(existing_ids))
    )

    return df.loc[~duplicates].copy()


# Extract and load aggregated ridership
def run_etl():

    total = 0

    for url, start, end in sources:

        # Determine where previous extraction ended
        latest, existing_ids = get_resume_point(start, end)

        print(f"Resuming extraction from {latest}")
        print(f"Existing stations at checkpoint: {len(existing_ids)}")

        for start_date, end_date in date_ranges(latest, end):

            params = {
                "$select": (
                    "transit_timestamp, "
                    "station_complex_id, "
                    "sum(ridership) AS ridership"
                ),
                "$group": (
                    "transit_timestamp, station_complex_id"
                ),
                "$order": (
                    "transit_timestamp ASC, station_complex_id ASC"
                ),
                "$where": (
                    "transit_mode = 'subway' "
                    f"AND transit_timestamp >= '{start_date}' "
                    f"AND transit_timestamp < '{end_date}'"
                )
            }

            print(
                f"Extracting ridership: {start_date} to {end_date}",
                flush=True
            )

            for df in extract(url, params):

                # Transform data types
                df["transit_timestamp"] = pd.to_datetime(
                    df["transit_timestamp"]
                )

                df["station_complex_id"] = pd.to_numeric(
                    df["station_complex_id"]
                ).astype(int)

                df["ridership"] = pd.to_numeric(
                    df["ridership"]
                ).astype(int)

                # Remove previously loaded observations
                original_count = len(df)

                df = remove_duplicates(
                    df,
                    latest,
                    existing_ids
                )

                print(
                    f"Removed {original_count - len(df):,} duplicates"
                )

                if df.empty:
                    continue

                # Load and commit batch independently
                with engine.begin() as conn:

                    df.to_sql(
                        ridership_table,
                        conn,
                        if_exists="append",
                        index=False,
                        chunksize=1000,
                        method="multi"
                    )

                # Update known station IDs at checkpoint
                existing_ids.update(
                    df.loc[
                        df["transit_timestamp"] == latest,
                        "station_complex_id"
                    ]
                )

                total += len(df)

                print(f"Loaded {total:,} new ridership observations")

    print("ETL pipeline complete")


def main():
    global engine
    try:
        load_dotenv()
        url = os.environ["DATABASE_URL"]
        options = {"connect_timeout": 8} if url.startswith("postgresql") else {}
        engine = create_engine(url, pool_pre_ping=True, hide_parameters=True, connect_args=options)
        # Only the initial connection is retried. Never replay a partially committed batch.
        retry_read(engine.connect, "database").close()
        create_tables()
        create_station_lookup()
        run_etl()
        ridership = pd.read_sql_query("SELECT * FROM subway_ridership", engine)
        ridership.to_parquet("ridership.parquet", index=False)
        print("Ridership data saved to ridership.parquet")
        stations = pd.read_sql_query("SELECT * FROM station_lookup", engine)
        stations.to_parquet("stations.parquet", index=False)
        print("Station data saved to stations.parquet")
    finally:
        if engine is not None:
            engine.dispose()
        session.close()


if __name__ == "__main__":
    run_job("database", main)
