"""Display helpers for the Subway Pulse dashboard. All inputs are read-only."""

import re
from base64 import b64encode
from functools import lru_cache
from html import escape
from pathlib import Path

import plotly.graph_objects as go

ASSETS = Path(__file__).parent / "assets"
BLUE = "#0055c8"
ORANGE = "#c35212"
FONT = 'Inter, "Helvetica Neue", Arial, sans-serif'
ROUTE_COLORS = {
    line: color
    for lines, color in (
        ("123", "#d42430"),
        ("456", "#007747"),
        ("7", "#a6269f"),
        ("ACE", "#004ea2"),
        ("BDFM", "#ff681f"),
        ("G", "#79ba41"),
        ("JZ", "#855431"),
        ("L", "#a7a9ac"),
        ("NQRW", "#ffce23"),
        ("S", "#626973"),
        (["SIR"], "#194f90"),
    )
    for line in lines
}
ROUTE_LIST = re.compile(r" \(([A-Z0-9]+(?:,[A-Z0-9]+)*)\)")


@lru_cache(maxsize=1)
def stylesheet():
    font = b64encode((ASSETS / "inter-latin.woff2").read_bytes()).decode()
    css = (ASSETS / "dashboard.css").read_text(encoding="utf-8")
    # Use CSS masks so the icons follow the text palette in Streamlit's HTML renderer.
    for name in ("clock", "cloud-rain", "thermometer", "wind", "map-pin", "download"):
        svg = (ASSETS / f"{name}.svg").read_text(encoding="utf-8")
        svg = svg.replace('stroke-width="2"', 'stroke-width="1.5"')
        data = b64encode(svg.encode()).decode()
        css = css.replace(f"icon({name})", f'url("data:image/svg+xml;base64,{data}")')
    return f"<style>{css.replace('INTER_WOFF2', font)}</style>"


def icon(name):
    return f'<span class="symbol sym-{name}" aria-hidden="true"></span>'


def station_sign(station):
    """Keep transfer names and streets such as (110 St) separate from route lists."""
    lines = []

    def collect(match):
        group = match[1].split(",")
        if not all(line in ROUTE_COLORS for line in group):
            return match[0]
        lines.extend(group)
        return ""

    name = ROUTE_LIST.sub(collect, station).replace("/", " / ").replace("-", "–")
    bullets = []
    for line in dict.fromkeys(lines):
        ink = "#151b26" if line in "NQRWBDFMGL" else "#fff"
        size = " small-type" if len(line) > 1 else ""
        bullets.append(
            f'<span class="roundel{size}" style="background:{ROUTE_COLORS[line]};color:{ink}">{line}</span>'
        )
    return escape(name), "".join(bullets)


def clock_hour(hour):
    return f"{hour % 12 or 12} {'PM' if hour >= 12 else 'AM'}"


def timestamp(value):
    return value.strftime("%b %d, %I:%M %p %Z").replace(", 0", ", ")


def statistics(total, peak):
    items = [
        ("Daily prediction", f"{total:,.0f}"),
        ("Peak hour", clock_hour(peak.transit_timestamp.hour)),
        ("Peak riders", f"{peak.forecast:,.0f}"),
    ]
    return (
        '<dl class="readings">'
        + "".join(f"<div><dt>{label}</dt><dd>{value}</dd></div>" for label, value in items)
        + "</dl>"
    )


def weather_readings(peak):
    return (
        '<div class="weather"><span>Peak weather</span>'
        f'<span title="Temperature">{icon("thermometer")}{peak.temperature_2m:.1f} °C</span>'
        f'<span title="Precipitation">{icon("cloud-rain")}{peak.precipitation:.1f} mm</span>'
        f'<span title="Wind speed">{icon("wind")}{peak.wind_speed_10m:.0f} km/h</span></div>'
    )


def ridership_chart(data, live, period, peak):
    # Keep repeated local hours distinct when the clocks change in New York.
    x = list(range(len(data))) if live else data.hour.tolist()
    stamps = data.transit_timestamp
    labels = [clock_hour(t.hour) for t in stamps]
    times = [f"{hour} {t.tzname()}" if live else hour for hour, t in zip(labels, stamps)]
    peak_pos = data.index.get_loc(peak.name)
    peak_x = x[peak_pos]
    top = max(1, peak.forecast)
    if not live and data.ridership.notna().any():
        top = max(top, data.ridership.max())

    fig = go.Figure()
    if live:
        info = list(zip(times, data.temperature_2m, data.precipitation))
        hover = "%{customdata[0]} · %{y:,.0f} riders<br>%{customdata[1]:.1f} °C · %{customdata[2]:.1f} mm<extra></extra>"
    else:
        info = times
        hover = "%{y:,.0f} riders<extra>%{fullData.name}</extra>"

    fig.add_scatter(
        x=x,
        y=data.forecast,
        name="Predicted",
        mode="lines",
        line={"color": BLUE, "width": 2.8},
        fill="tozeroy",
        fillcolor="rgba(0,85,200,.08)",
        fillgradient={
            "type": "vertical",
            "colorscale": [[0, "rgba(0,85,200,.015)"], [1, "rgba(0,85,200,.16)"]],
        },
        customdata=info,
        hovertemplate=hover,
    )
    if not live:
        fig.add_scatter(
            x=x,
            y=data.ridership,
            name="Observed",
            mode="lines+markers",
            marker_size=4,
            line={"color": ORANGE, "width": 2, "dash": "dot"},
            connectgaps=False,
            hovertemplate=hover,
        )
    if period != "All day":
        fig.add_vline(x=int(period[:2]), line_color="#596373", line_width=1.5, line_dash="dash")

    fig.add_shape(
        type="line",
        x0=peak_x,
        x1=peak_x,
        y0=0,
        y1=peak.forecast,
        line={"color": "#7ea6de", "width": 1, "dash": "dot"},
        layer="below",
    )
    fig.add_scatter(
        x=[peak_x],
        y=[peak.forecast],
        mode="markers",
        cliponaxis=False,
        marker={"size": 11, "color": BLUE, "line": {"width": 2, "color": "white"}},
        hoverinfo="skip",
        showlegend=False,
    )
    # Keep the label above both series and inside the chart at either end of the day.
    fig.add_annotation(
        x=peak_x,
        y=max(peak.forecast, data.ridership.iloc[peak_pos] if not live else 0),
        text=f"Peak · {times[peak_pos] if len(data) == 25 else labels[peak_pos]}",
        showarrow=False,
        yanchor="bottom",
        yshift=10,
        xanchor="left" if peak_x < 5 else "right" if peak_x > 18 else "center",
        font={"size": 12, "color": BLUE, "weight": 600},
    )
    ticks = [i for i, t in enumerate(stamps) if t.hour % 4 == 0]
    fig.update_layout(
        height=264 if live else 284,
        margin={"t": 4, "l": 0, "r": 12, "b": 0},
        font={"family": FONT, "size": 12, "color": "#586476"},
        hoverlabel={"font_family": FONT},
        hovermode="closest" if live else "x unified",
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        showlegend=not live,
        legend={"orientation": "h", "x": 1, "xanchor": "right", "y": 1.02, "yanchor": "bottom"},
        xaxis={
            "tickvals": [x[i] for i in ticks],
            "ticktext": [labels[i] for i in ticks],
            "tickangle": 0,
            "ticklabelstandoff": 8,
            "showgrid": False,
            "showline": False,
            "zeroline": False,
            "range": [x[0], x[-1]],
            "automargin": True,
            "hoverformat": ".0f",
        },
        yaxis={
            "range": [0, top * 1.24],
            "gridcolor": "#e6eaf0",
            "zerolinecolor": "#d9dfe7",
            "tickformat": ",.0f",
            "ticklabelstandoff": 8,
            "nticks": 5,
            "automargin": True,
        },
    )
    return fig
