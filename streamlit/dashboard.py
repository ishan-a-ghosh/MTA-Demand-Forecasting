"""Render independent dashboard sections from validated service-day data."""

import time
from datetime import datetime, timedelta
from html import escape

import pandas as pd
from presentation import (
    clock_hour,
    comparison,
    csv_button,
    network_map,
    network_summary,
    ridership_chart,
    station_sign,
    statistics,
    timestamp,
    weather_readings,
)
from resilience import Context, InvalidData, Issue, boundary, report
from sources import (
    NY,
    ROOT,
    SID,
    TS,
    Result,
    day_data,
    inventory,
    on_demand,
    recover,
    version,
)

import streamlit as st


def retry(component):
    st.session_state.pop("_failed_" + component, None)


def notice(key, message, severity="info", action=None, callback=None):
    role = "alert" if severity == "block" else "status"
    with st.container(key="recovery_" + key, horizontal=True, vertical_alignment="center", gap=None):
        st.html(f'<div role="{role}" class="service-note {severity}">{escape(message)}</div>')
        if action:
            st.button(action, key="retry_" + key, on_click=callback or retry, args=() if callback else (key,))


def interrupted(issue):
    with st.container(key="interruption"):
        notice(issue.component, issue.message, "block", "Try again" if issue.can_retry else None)


def handle_pick():
    with boundary("station", st.session_state.get("_diagnostics", Context())) as outcome:
        choice = st.session_state.network.get("pick")
        if choice is not None:
            if type(choice) is not int or choice not in st.session_state.get("_ids", ()):
                raise InvalidData("Invalid map station")
            st.session_state.station = choice
    if outcome.issue:
        st.session_state["_invalid_pick"] = True


def handle_browser_issue():
    codes = st.session_state.get("network", {}).get("fault")
    # Drops arbitrary strings and limits the diagnostic surface to six fixed codes.
    if isinstance(codes, list):
        for code in codes[:6]:
            if isinstance(code, str) and code in {"map", "tiles", "chart", "csv", "module", "app"}:
                report(
                    "browser_" + code,
                    InvalidData("Browser component failed"),
                    st.session_state.get("_diagnostics", Context()),
                )


def map_component():
    assets = ROOT / "assets"
    return st.components.v2.component(
        "subway_display",
        js=(assets / "vendor/maplibre-gl.js").read_text(encoding="utf-8")
        + "\n"
        + (assets / "network.js").read_text(encoding="utf-8"),
        css="/* MapLibre controls */\n" + (assets / "vendor/maplibre-gl.css").read_text(encoding="utf-8"),
        isolate_styles=False,
    )


@st.fragment(run_every="60s")
def auto_refresh():
    with boundary("refresh", st.session_state.get("_diagnostics", Context())) as outcome:
        now = datetime.now(NY)
        state = st.session_state
        state.setdefault("last_refresh", time.time())
        state.setdefault("last_day", now.date())
        if now.date() != state.last_day:
            state.last_day = now.date()
            state.last_refresh = time.time()
            state.future = now.date() + timedelta(days=1)
            st.rerun()
        if time.time() - state.last_refresh >= 1800:
            state.last_refresh = time.time()
            st.rerun()
    if outcome.issue:
        issue = outcome.issue
        notice("refresh", issue.message, "warn", "Refresh")


@st.dialog("Hourly ridership and weather", width="large")
def hourly_table(records, station_name, context):
    with boundary("table", context) as outcome:
        st.caption(f"{station_name} · {context.day:%b %d, %Y}")
        table = records[
            [
                "forecast",
                "temperature_2m",
                "relative_humidity_2m",
                "precipitation",
                "snowfall",
                "wind_speed_10m",
            ]
        ].round(1)
        table.columns = [
            "Riders",
            "Temp (°C)",
            "Humidity (%)",
            "Precipitation (mm)",
            "Snow (cm)",
            "Wind (km/h)",
        ]
        table.insert(0, "Time", records[TS].dt.strftime("%I %p %Z").str.lstrip("0"))
        st.dataframe(table, hide_index=True, width="stretch", placeholder="—")
    if outcome.issue:
        notice("table", outcome.issue.message, "block")


def header():
    today = datetime.now(NY).date()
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
            low, high = today, today + timedelta(days=15)
            default = today + timedelta(days=1)
        else:
            low, high = pd.Timestamp("2026-07-01").date(), pd.Timestamp("2026-09-30").date()
            default = pd.Timestamp("2026-09-16").date()
        key = "future" if live else "service_day"
        invalid = key in st.session_state and not valid_day(st.session_state[key], low, high)
        if invalid:
            del st.session_state[key]
        day = st.date_input(
            "Forecast date · New York" if live else "Service date",
            default,
            min_value=low,
            max_value=high,
            format="MM/DD/YYYY",
            key=key,
            label_visibility="collapsed",
            width=152,
        )
        st.html(
            '<button id="pulse-theme" type="button" aria-label="Switch color theme" '
            'title="Switch color theme"><span class="pulse-symbol" aria-hidden="true"></span></button>',
            width="content",
        )
    return live, day if not invalid and valid_day(day, low, high) else None


def valid_day(value, low, high):
    return type(value) is type(low) and low <= value <= high


def station_picker(stations, selected):
    row = stations.loc[selected]
    name, routes = station_sign(row.station_complex)
    st.html(f'<span class="borough">{escape(row.borough)}</span>')
    with st.container(key="picker", gap=None):
        st.html(f'<h2 class="station-title">{name}</h2>')
        st.selectbox(
            "Find a station",
            list(stations.index),
            format_func=lambda i: stations.at[i, "station_complex"],
            key="station",
            label_visibility="collapsed",
        )
    st.html(f'<div class="routes" aria-label="Subway routes">{routes}</div>')
    if st.session_state.pop("_invalid_pick", False):
        notice("station", Issue("station", "invalid_input").message, "warn")


def timeline():
    options = ["All day"] + [f"{h:02}:00" for h in range(24)]
    if st.session_state.get("period", "All day") not in options:
        st.session_state.pop("period")
    with st.container(key="timeline", horizontal=True, vertical_alignment="center", gap=None):
        st.html('<b class="time-label">Map time</b>', width="content")
        with st.container(key="time_scale", gap=None):
            period = st.select_slider(
                "Map time (New York)",
                options=options,
                format_func=lambda v: v if v == "All day" else clock_hour(int(v[:2])),
                label_visibility="collapsed",
                key="period",
            )
            st.html(
                '<div class="time-ticks" aria-hidden="true">'
                + "".join(
                    f'<span style="left:{(hour + 1) * 100 / 24}%">{clock_hour(hour)}</span>'
                    for hour in (0, 6, 12, 18, 23)
                )
                + "</div>"
            )
    return period


def chart_style(records, peak):
    if peak is None:
        return ""
    index = records.index.get_loc(peak.name) + 1
    return (
        "<style>.st-key-station_chart .js-plotly-plot .bars "
        f".point:nth-child({index}) path {{fill: var(--peak) !important;}}</style>"
    )


@st.fragment
def graphics(stations, amounts, context, initial_mode, chart, records, peak):
    if st.session_state.station != context.station:
        st.rerun()
    live = context.mode != "history"
    height = 736
    with st.container(key="graphics", gap=None):
        with boundary("map", context) as outcome:
            component = map_component()
            view = component(
                data={
                    **network_map(stations, amounts, context.station, context.period, live),
                    "initial": initial_mode,
                },
                key="network",
                height="stretch",
                on_height_change=lambda: None,
                on_pick_change=handle_pick,
                on_fault_change=handle_browser_issue,
            )
            if type(view.height) in (float, int) and 200 <= view.height <= 5000:
                height = view.height
            st.html(chart_style(records, peak) + network_summary(amounts, context.period, live))
        if outcome.issue:
            notice("map", outcome.issue.message, "block", "Retry map")
    if records is None or records.forecast.count() == 0 and (live or not records.ridership.count()):
        return
    with boundary("chart", context) as outcome:
        figure = ridership_chart(records, live, context.period, peak, height, initial_mode)
        chart.plotly_chart(figure, theme=None, config={"displayModeBar": False}, key="hourly_plot")
    if outcome.issue:
        with chart.container():
            notice("chart", outcome.issue.message, "block", "Retry chart")


def daily_station(day, station):
    records = day.loc[day[SID] == station].copy().reset_index(drop=True)
    holiday = records.pop("holiday_name").iloc[0]
    updated = records.pop("retrieved_at").min()
    return records, holiday if isinstance(holiday, str) else "", updated


def selected_records(live, selected, row, source, context, fresh):
    if not live:
        if source.data is None:
            return None, None, None, False, None
        records = source.data.loc[source.data[SID] == selected].sort_values("hour")
        return records, None, None, False, None
    if source.data is not None and not fresh:
        return (*daily_station(source.data, selected), False, None)
    requested = on_demand(st.session_state, row, context)
    if requested.issue and source.data is not None:
        return (*daily_station(source.data, selected), False, requested)
    return (*(requested.data or (None, None, None)), True, requested)


def data_notices(source, requested, context, on_request):
    live = context.mode != "history"
    if source.stale_at and not (requested and requested.issue and not on_request):
        label = "Network forecast" if live else "Historical data"
        when = (
            source.data.loc[source.data[SID] == context.station, "retrieved_at"].min()
            if live
            else source.stale_at
        )
        notice(
            "batch" if live else "history",
            f"{label} may be stale. Retrieved {timestamp(when)}.",
            "warn",
            "Refresh",
        )
    elif source.issue and not source.stale_at:
        issue = source.issue
        station_only = live and requested and requested.data is not None and not requested.issue
        if live and issue.category == "empty":
            if station_only:
                notice("batch", "Showing an on-demand station forecast using live weather.")
        else:
            text = issue.message
            if station_only:
                text += " Showing an on-demand station forecast."
            notice(
                issue.component,
                text,
                "warn" if live else "block",
                ("Retry network" if live else "Retry history") if issue.can_retry else None,
            )
    if not requested:
        return
    issue = requested.issue
    if issue:
        text = issue.message
        if not on_request and source.data is not None:
            when = source.data.loc[source.data[SID] == context.station, "retrieved_at"].min()
            if source.stale_at:
                text += f" Showing a stale daily forecast retrieved {timestamp(when)}."
            else:
                text += f" Showing the daily forecast retrieved {timestamp(when)}."
        elif requested.stale_at:
            text += f" Showing a stale forecast retrieved {timestamp(requested.stale_at)}."

        def retry_forecast():
            retry("weather")
            retry("forecast")
            retry("model")

        notice(
            "forecast",
            text,
            "block" if requested.data is None and on_request else "warn",
            "Retry forecast" if issue.can_retry else None,
            retry_forecast,
        )
    elif requested.stale_at:
        notice("forecast", f"Forecast may be stale. Retrieved {timestamp(requested.stale_at)}.", "warn")


def footer(records, row, context, live):
    with st.container(key="station_footer", horizontal=True, vertical_alignment="center", gap=None):
        if live and st.button("Hourly data", key="hourly_data", disabled=records is None, width="stretch"):
            hourly_table(records, row.station_complex, context)
        with boundary("csv", context) as outcome:
            if records is None:
                st.button("Download CSV", disabled=True, width="stretch")
            else:
                st.html(csv_button(records, row.station_complex, context.station, context.day))
        if outcome.issue:
            st.button("Download CSV", disabled=True, width="stretch")
    if outcome.issue:
        notice("csv", outcome.issue.message, "block", "Retry download")


def model_notes(live, updated, on_request):
    with st.expander("About the model and data"):
        if live:
            if updated is not None:
                retrieval = "on demand " if on_request else ""
                st.caption(f"Weather data retrieved {retrieval}{timestamp(updated)}.")
            st.write(
                "XGBoost estimates hourly entries using station, borough, local calendar, U.S. federal holidays and station-coordinate weather forecasts. Daily forecasts cover the entire network. On-demand weather is cached for 30 minutes. Today includes estimates for elapsed hours. Daylight saving dates can contain 23 or 25 hours."
            )
            st.write(
                "Training used borough weather through June 2026. These estimates use forecast weather and do not account for service disruptions, special events or new ridership trends. Historical accuracy may differ. Negative estimates are set to zero for display."
            )
        else:
            st.write(
                "These are historical predictions for July–September 2026 using recorded weather, holiday status, station, borough and calendar features. The model was refit on data through June 2026. Times use the source’s New York clock."
            )
            st.write(
                "Daily totals sum hourly predictions after flooring negative values at zero. Missing observations appear as gaps and are excluded from error calculations. The CSV includes both raw predictions and adjusted forecasts. Map time updates station tooltips and highlights the hour on the daily chart."
            )


def render(initial_mode):
    live, day = header()
    if day is None:
        interrupted(Issue("date", "invalid_input"))
        return
    state = st.session_state
    mode = "batch" if live else "history"
    context = Context(state.get("station"), day, mode=mode)
    state["_diagnostics"] = context
    station_source = recover(
        state, "stations", "inventory", context, lambda: inventory(version(ROOT / "stations.parquet"))
    )
    if station_source.data is None:
        interrupted(station_source.issue)
        return
    stations = station_source.data
    state["_ids"] = tuple(stations.index)
    if state.get("station") not in stations.index:
        if "station" in state:
            state["_invalid_pick"] = True
        state.station = 611 if 611 in stations.index else int(stations.index[0])
    selected = int(state.station)
    row = stations.loc[selected]
    context = Context(selected, day, mode=mode)
    state["_diagnostics"] = context
    with st.container(key="panels", gap=None):
        left, right = st.columns([3, 1], gap=None)
    with left, st.container(key="map_panel", gap=None):
        stage = st.container(key="map_stage", gap=None)
        period = "All day" if live else timeline()
        context = Context(selected, day, period, mode)
        state["_diagnostics"] = context
        source = day_data(state, day, live, stations, context)
        amounts = None
        if source.data is not None:
            if period == "All day":
                hours = source.data[TS].nunique()
                amounts = source.data.groupby(SID).forecast.sum(min_count=hours)
            else:
                slot = source.data.loc[source.data.hour == int(period[:2])]
                amounts = slot.set_index(SID).forecast

    with right, st.container(key="station_panel", gap=None):
        station_picker(stations, selected)
        if station_source.stale_at:
            notice(
                "stations",
                f"Station list may be stale. Retrieved {timestamp(station_source.stale_at)}.",
                "warn",
                "Retry stations",
            )
        area = st.container(key="station_chart", gap=None)
        fresh = False
        if live:
            with st.container(key="weather_bar", horizontal=True, vertical_alignment="center", gap=None):
                st.html("<h3>Peak weather</h3>", width="content")
                if source.data is not None:
                    fresh = st.toggle(
                        "Use live weather",
                        key="fresh_weather",
                        help="Refresh the selected station with live weather. The map keeps its daily totals. "
                        "Station weather is cached for up to 30 minutes.",
                    )
            if fresh or source.data is None:
                mode = "live"
        context = Context(selected, day, period, mode)
        state["_diagnostics"] = context
        with boundary("forecast" if live else "history", context) as outcome:
            records, holiday, updated, on_request, requested = selected_records(
                live, selected, row, source, context, fresh
            )
        if outcome.issue:
            records, holiday, updated = None, None, None
            on_request = True
            requested = Result(issue=outcome.issue)

        complete = records is not None and records.forecast.notna().all()
        peak = records.loc[records.forecast.idxmax()] if complete else None
        with area:
            if holiday:
                st.text(holiday)
            data_notices(source, requested, context, on_request)
            if records is not None and not complete:
                notice("partial", "Some hourly predictions are unavailable.", "warn")
            st.html(statistics(records.forecast.sum() if complete else None, peak))
            st.html('<h3 class="chart-title">Hourly ridership</h3>')
            plot = st.empty()
            if records is None or not records.forecast.count() and (live or not records.ridership.count()):
                plot.html('<div class="empty-chart" aria-label="No hourly values">—</div>')
        with stage:
            graphics(stations, amounts, context, initial_mode, plot, records, peak)
        if live:
            st.html(weather_readings(peak))
            if updated is not None:
                st.html(
                    '<div class="source">Weather data from <a href="https://open-meteo.com/" '
                    'target="_blank" rel="noopener noreferrer">Open-Meteo</a></div>'
                )
        else:
            st.html(comparison(records))
            if records is not None and not records.ridership.count():
                notice("observations", "No recorded ridership for this date.", "info")
        footer(records, row, context, live)
        model_notes(live, updated, on_request)
