import time
from datetime import datetime, timedelta
from html import escape
from pathlib import Path

from presentation import (
    arrival,
    clock_hour,
    network_map,
    network_summary,
    ridership_chart,
    station_sign,
    statistics,
    stylesheet,
    timestamp,
    weather_readings,
)

import streamlit as st

root=Path(__file__).parent
sid="station_complex_id"
ts="transit_timestamp"
st.set_page_config(page_title="Subway Pulse | NYC", page_icon=str(root / "assets" / "pulse.svg"), layout="wide")
initial_mode = st.context.theme.type or "light"
st.html(stylesheet(initial_mode))

# Send the self-contained arrival scene before importing the forecasting stack.
# Keep the same element slot on reruns so the dashboard's widget positions stay stable.
boot = st.empty()
if "_arrival_sent" not in st.session_state:
    boot.html(arrival(), unsafe_allow_javascript=True)
    st.session_state["_arrival_sent"] = True

import pandas as pd
from forecast import NY, fetch, load_model, parse, predict
from requests import RequestException
from xgboost.core import XGBoostError

assets = root / "assets"
# Streamlit serves the pinned renderer locally, including its worker, without a CDN script.
display_options = st.components.v2.component(
    "subway_display",
    js=(assets / "vendor/maplibre-gl.js").read_text(encoding="utf-8")
    + "\n"
    + (assets / "network.js").read_text(encoding="utf-8"),
    css="/* MapLibre controls */\n" + (assets / "vendor/maplibre-gl.css").read_text(encoding="utf-8"),
    isolate_styles=False,
)


@st.cache_data
def load_day(day):
    t=pd.Timestamp(day)
    d=pd.read_parquet(root/'predictions.parquet',filters=[(ts,">=",t),(ts,"<",t+pd.Timedelta(days=1))])
    d['forecast']=d.prediction.clip(lower=0)
    d['hour']=d[ts].dt.hour
    stations=pd.read_parquet(root/'stations.parquet').set_index(sid)
    return d,stations.join(d.groupby(sid).forecast.sum().rename('total'),how='inner').sort_values('station_complex')

def clicked():
    pick = st.session_state.network.get("pick")
    if pick is not None:
        st.session_state.station = int(pick)


@st.cache_resource
def artifacts():
    return load_model()

@st.cache_data(ttl=1800,max_entries=128,show_spinner=False)
def weather(lat,lon,today):
    return fetch(lat,lon)

@st.cache_data(max_entries=6, show_spinner=False)
def network_day(day, version):
    start = pd.Timestamp(day, tz=NY)
    end = start + pd.DateOffset(days=1)
    frame = pd.read_parquet(
        root / "network_forecast.parquet",
        filters=[(ts, ">=", start), (ts, "<", end)],
    )
    if frame.empty:
        return None
    return frame.sort_values(ts)


@st.fragment(run_every="60s")
def auto_refresh():
    now = datetime.now(NY)

    if "last_refresh" not in st.session_state:
        st.session_state.last_refresh = time.time()

    if "last_day" not in st.session_state:
        st.session_state.last_day = now.date()

    # Automatically roll over at midnight in New York
    if now.date() != st.session_state.last_day:
        st.session_state.last_day = now.date()
        st.session_state.last_refresh = time.time()
        st.session_state.future = now.date() + timedelta(days=1)
        st.rerun()

    # Refresh weather and predictions every 30 minutes
    if time.time() - st.session_state.last_refresh >= 1800:
        st.session_state.last_refresh = time.time()
        st.rerun()


@st.dialog("Hourly ridership and weather", width="large")
def hourly_table(records, station_name, day):
    st.caption(f"{station_name} · {day:%b %d, %Y}")
    table = records[
        ["forecast", "temperature_2m", "relative_humidity_2m", "precipitation", "snowfall", "wind_speed_10m"]
    ].round(1)
    table.columns = ["Riders", "Temp (°C)", "Humidity (%)", "Precipitation (mm)", "Snow (cm)", "Wind (km/h)"]
    table.insert(0, "Time", records[ts].dt.strftime("%I %p %Z").str.lstrip("0"))
    st.dataframe(table, hide_index=True, width="stretch")


with st.container(key="masthead", horizontal=True, vertical_alignment="center", gap=None):
    st.html('<h1 class="brand">Subway Pulse</h1>', width="content")
    live = (
        st.radio(
            "View",
            ["Live forecast", "Historical performance"],
            horizontal=True,
            label_visibility="collapsed",
            key="views",
        )
        == "Live forecast"
    )
    st.html('<span class="timezone"><span>New York time</span></span>', width="content")
    if live:
        auto_refresh()
        today = datetime.now(NY).date()
        date = st.date_input(
            "Forecast date · New York",
            today + timedelta(days=1),
            min_value=today,
            max_value=today + timedelta(days=15),
            format="MM/DD/YYYY",
            key="future",
            label_visibility="collapsed",
            width=152,
        )
    else:
        date = st.date_input(
            "Service date",
            pd.Timestamp("2026-09-16").date(),
            min_value=pd.Timestamp("2026-07-01").date(),
            max_value=pd.Timestamp("2026-09-30").date(),
            format="MM/DD/YYYY",
            label_visibility="collapsed",
            width=152,
        )
    st.html(
        '<button id="pulse-theme" type="button" aria-label="Switch color theme" '
        'title="Switch color theme"><span class="pulse-symbol" aria-hidden="true"></span></button>',
        width="content",
    )
if date is None:
    st.stop()
network = None
fresh = False
if live:
    s = pd.read_parquet(root / "stations.parquet").set_index(sid).sort_values("station_complex")
    snapshot = root / "network_forecast.parquet"
    try:
        network = network_day(date, snapshot.stat().st_mtime_ns)
    except (OSError, ValueError, KeyError):
        network = None
    if network is not None:
        hours = pd.date_range(date, date + timedelta(days=1), tz=NY, freq="h", inclusive="left")
        if (
            len(network) != len(s) * len(hours)
            or network.duplicated([sid, ts]).any()
            or not network[sid].isin(s.index).all()
            or not network[ts].isin(hours).all()
        ):
            network = None
    if network is not None:
        s["total"] = network.groupby(sid).forecast.sum()
else:
    d, s = load_day(date)
if st.session_state.get("station") not in s.index:
    st.session_state.station = 611 if 611 in s.index else int(s.total.idxmax())
selected = st.session_state.station
if not live:
    a = d[d[sid] == selected].sort_values("hour")
row = s.loc[selected]
with st.container(key="panels", gap=None):
    left, right = st.columns([3, 1], gap=None)

with left, st.container(key="map_panel", gap=None):
    stage = st.container(key="map_stage", gap=None)
    period = "All day"
    if not live:
        with st.container(key="timeline", horizontal=True, vertical_alignment="center", gap=None):
            st.html('<b class="time-label">Map time</b>', width="content")
            with st.container(key="time_scale", gap=None):
                period = st.select_slider(
                    "Map time (New York)",
                    options=["All day"] + [f"{h:02}:00" for h in range(24)],
                    format_func=lambda v: v if v == "All day" else clock_hour(int(v[:2])),
                    label_visibility="collapsed", key="period",
                )
                st.html(
                    '<div class="time-ticks" aria-hidden="true">'
                    + "".join(
                        f'<span style="left:{(hour + 1) * 100 / 24}%">{clock_hour(hour)}</span>'
                        for hour in (0, 6, 12, 18, 23)
                    )
                    + "</div>"
                )
    if period == "All day":
        amounts = s.get("total")
    else:
        amounts = d[d.hour == int(period[:2])].set_index(sid).forecast


@st.fragment
def graphics(chart=None, records=None, peak_row=None):
    """Only a viewport resize or a station pick needs a Python update."""
    if st.session_state.station != selected:
        # A map pick also changes the station information and CSV outside this fragment.
        st.rerun()
    with st.container(key="graphics", gap=None):
        network_view = display_options(
            data={**network_map(s, amounts, selected, period), "initial": initial_mode},
            key="network",
            height="stretch",
            on_height_change=lambda: None,
            on_pick_change=clicked,
        )
        peak_style = ""
        if chart is not None:
            peak_index = records.index.get_loc(peak_row.name) + 1
            peak_style = (
                "<style>.st-key-station_chart .js-plotly-plot .bars "
                f".point:nth-child({peak_index}) path {{fill: var(--peak) !important;}}</style>"
            )
        st.html(peak_style + network_summary(amounts, period))
    if chart is not None:
        height = network_view.height or 736
        fig = ridership_chart(records, live, period, peak_row, height, initial_mode)
        chart.plotly_chart(fig, theme=None, config={"displayModeBar": False}, key="hourly_plot")


with right, st.container(key="station_panel", gap=None):
    name, routes = station_sign(row.station_complex)
    st.html(f'<span class="borough">{escape(row.borough)}</span>')
    with st.container(key="picker", gap=None):
        st.html(f'<h2 class="station-title">{name}</h2>')
        st.selectbox(
            "Find a station",
            list(s.index),
            format_func=lambda i: s.at[i, "station_complex"],
            key="station",
            label_visibility="collapsed",
        )
    st.html(f'<div class="routes" aria-label="Subway routes">{routes}</div>')
    chart_area = st.container(key="station_chart", gap=None)
    if live:
        with st.container(key="weather_bar", horizontal=True, vertical_alignment="center", gap=None):
            st.html('<h3>Peak weather</h3>', width="content")
            if network is not None:
                fresh = st.toggle(
                    "Use live weather",
                    key="fresh_weather",
                    help="Refresh the selected station with live weather. The map keeps its daily totals. "
                    "Station weather is cached for up to 30 minutes.",
                )
        if network is not None and not fresh:
            a = network.loc[network[sid] == selected].copy().reset_index(drop=True)
            holiday = a.pop("holiday_name").iloc[0]
            updated = a.pop("retrieved_at").iloc[0]
        else:
            try:
                with st.spinner("Loading weather and predicting ridership…"):
                    data, updated = weather(row.latitude, row.longitude, today)
                    w = parse(data, date)
                    a, holiday = predict(w, selected, row.borough, artifacts())
            except (
                RequestException,
                ValueError,
                KeyError,
                TypeError,
                FileNotFoundError,
                XGBoostError,
            ) as error:
                with stage:
                    graphics()
                st.error("Forecast unavailable. Check the connection and model files or try a closer date.")
                st.caption(str(error))
                if st.button("Retry forecast"):
                    weather.clear(row.latitude, row.longitude, today)
                    st.rerun()
                st.stop()
        if holiday:
            chart_area.caption(holiday)
    peak = a.loc[a.forecast.idxmax()]
    chart_area.html(statistics(a.forecast.sum(), peak))
    chart_area.html('<h3 class="chart-title">Hourly ridership</h3>')
    plot = chart_area.empty()
    with stage:
        graphics(plot, a, peak)
    if live:
        st.html(weather_readings(peak))
        st.html(
            '<div class="source">Weather data from <a href="https://open-meteo.com/" '
            'target="_blank" rel="noopener noreferrer">Open-Meteo</a></div>'
        )
    else:
        n = a.ridership.count()
        mae = (a.forecast - a.ridership).abs().mean()
        if n:
            observed_label = "Observed riders" if n == len(a) else "Observed riders (partial)"
            st.html(
                '<div class="comparison"><h3>Forecast accuracy</h3><dl>'
                f'<div><dt>{observed_label}</dt><dd>{a.ridership.sum():,.0f}</dd></div>'
                f'<div><dt>Mean absolute error</dt><dd>{mae:,.1f} riders/hour</dd></div></dl></div>'
            )
        else:
            st.caption("No recorded ridership for this date. Only model predictions are available.")
    with st.container(key="station_footer", horizontal=True, vertical_alignment="center", gap=None):
        if live and st.button("Hourly data", key="hourly_data", width="stretch"):
            hourly_table(a, row.station_complex, date)
        st.download_button(
            "Download CSV",
            a.assign(station=row.station_complex).to_csv(index=False),
            f"station-{selected}-{date}.csv",
            "text/csv",
            width="stretch",
        )
    with st.expander('About the model and data'):
        if live:
            retrieval = "on demand " if network is None or fresh else ""
            st.caption(f"Weather data retrieved {retrieval}{timestamp(updated)}.")
            st.write('XGBoost estimates hourly entries using station, borough, local calendar, U.S. federal holidays and station-coordinate weather forecasts. Daily forecasts cover the entire network. On-demand weather is cached for 30 minutes. Today includes estimates for elapsed hours. Daylight saving dates can contain 23 or 25 hours.')
            st.write('Training used borough weather through June 2026. These estimates use forecast weather and do not account for service disruptions, special events or new ridership trends. Historical accuracy may differ. Negative estimates are set to zero for display.')
        else:
            st.write('These are historical predictions for July–September 2026 using recorded weather, holiday status, station, borough and calendar features. The model was refit on data through June 2026. Times use the source’s New York clock.')
            st.write('Daily totals sum hourly predictions after flooring negative values at zero. Missing observations appear as gaps and are excluded from error calculations. The CSV includes both raw predictions and adjusted forecasts. Map time updates station tooltips and highlights the hour on the daily chart.')
