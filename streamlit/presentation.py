"""Display helpers for the Subway Pulse dashboard. All inputs are read-only."""

import json
import re
from base64 import b64encode
from bisect import bisect_right
from html import escape, unescape
from pathlib import Path

ASSETS = Path(__file__).parent / "assets"
FONT = '"Helvetica Neue", Helvetica, Arial, sans-serif'
# Fixed breaks keep the same shade comparable across dates and map hours.
# Most stations have far fewer riders than the busiest transfer complexes.
DAILY_BREAKS = (2500, 5000, 10000, 20000, 40000)
HOURLY_BREAKS = (25, 100, 250, 500, 1000)
# Both scales run from low to high. The busiest stops contrast most with the basemap.
DEMAND_COLORS = {
    "light": ("#94C5F7", "#60A3EC", "#3983DE", "#175CCA", "#0039A6", "#001D59"),
    "dark": ("#254575", "#345E98", "#407DBD", "#509CE5", "#76B8F8", "#BFDEFF"),
}
THEMES = {
    "light": {
        "canvas": "#FFFFFF",
        "panel": "#FFFFFF",
        "surface": "#F3F4F5",
        "ink": "#171B21",
        "secondary": "#424952",
        "muted": "#5C646E",
        "blue": "#0039A6",
        "gray": "#A7A9AC",
        "control": "#828993",
        "rule": "#DDE0E4",
        "divider": "#CDD2D8",
        "outline": "#CCD1D6",
        "hour": "rgba(23,27,33,0.08)",
        "bar": "#6396DC",
        "peak": "#0039A6",
        "axis": "#535B65",
        "grid": "#E1E4E8",
        "station": "#225EBC",
        "rim": "#FFFFFF",
        "sign": "#171B21",
        "letter": "#FFFFFF",
    },
    "dark": {
        "canvas": "#171717",
        "panel": "#202020",
        "surface": "#292929",
        "ink": "#EDEDED",
        "secondary": "#C6C6C6",
        "muted": "#ABABAB",
        "blue": "#669EFF",
        "gray": "#808080",
        "control": "#828282",
        "rule": "#383838",
        "divider": "#494949",
        "outline": "#4A4A4A",
        "hour": "rgba(237,237,237,0.10)",
        "bar": DEMAND_COLORS["dark"][2],
        "peak": DEMAND_COLORS["dark"][-1],
        "axis": "#B8B8B8",
        "grid": "#383838",
        "station": "#669EFF",
        "rim": "#161616",
        "low-demand-rim": "#A1BADA",
        "sign": "#EDEDED",
        "letter": "#171717",
    },
}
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


def arrival():
    """Only static, repository-owned assets belong in this trusted script."""
    script = (ASSETS / "arrival.js").read_text(encoding="utf-8")
    scene = (ASSETS / "r160.svg").read_text(encoding="utf-8")
    # Encode the XML as a JS string literal, separate from the surrounding HTML.
    literal = json.dumps(scene).replace("<", r"\u003c")
    return "<script>" + script.replace("__R160__", literal) + "</script>"


def stylesheet(initial="light"):
    css = (ASSETS / "dashboard.css").read_text(encoding="utf-8")

    # The first render already has the browser's scheme, even before the
    # theme button mounts. Subsequent changes use the data attribute.
    def variables(mode):
        tokens = "".join(f"--{key}:{value};" for key, value in THEMES[mode].items())
        shades = "".join(f"--demand-{i}:{color};" for i, color in enumerate(DEMAND_COLORS[mode]))
        return tokens + shades + f"--night:{int(mode == 'dark')};"

    css = (
        "".join(f':root[data-pulse="{mode}"]{{color-scheme:{mode};{variables(mode)}}}' for mode in THEMES)
        + f":root:not([data-pulse]){{color-scheme:{initial};{variables(initial)}}}"
        + css
    )
    # Embed the roundel and the monochrome icon masks in the stylesheet.
    for name in ("pulse", "moon", "sun", "cloud-rain", "thermometer", "wind", "download"):
        svg = (ASSETS / f"{name}.svg").read_text(encoding="utf-8")
        svg = svg.replace('stroke-width="2"', 'stroke-width="1.5"')
        data = b64encode(svg.encode()).decode()
        css = css.replace(f"icon({name})", f'url("data:image/svg+xml;base64,{data}")')
    return f"<style>{css}</style>"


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
        ink = "#171B21" if line in "NQRWBDFMGL" else "#fff"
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
    return (
        '<dl class="readings">'
        f'<div class="daily"><dt>Predicted daily riders</dt><dd>{total:,.0f}</dd></div>'
        f"<div><dt>Peak hour</dt><dd>{clock_hour(peak.transit_timestamp.hour)}</dd></div>"
        f"<div><dt>Peak riders</dt><dd>{peak.forecast:,.0f}</dd></div></dl>"
    )


def weather_readings(peak):
    return (
        '<div class="weather">'
        f'<span title="Temperature">{icon("thermometer")}{peak.temperature_2m:.1f} °C</span>'
        f'<span title="Precipitation">{icon("cloud-rain")}{peak.precipitation:.1f} mm</span>'
        f'<span title="Wind speed">{icon("wind")}{peak.wind_speed_10m:.0f} km/h</span></div>'
    )


def network_summary(amounts, period):
    if amounts is None:
        return (
            '<div class="network-summary unavailable"><b>No network forecast for this date.</b>'
            "Select a station for an on-demand forecast.</div>"
        )
    hourly = period != "All day"
    scope = f" at {clock_hour(int(period[:2]))}" if hourly else ""
    breaks = HOURLY_BREAKS if hourly else DAILY_BREAKS
    scale = []
    for i, value in enumerate((0, *breaks)):
        label = f"{value / 1000:g}k" if value >= 1000 else str(value)
        if i == len(breaks):
            label += "+"
        title = f"{value:,}–{breaks[i] - 1:,}" if i < len(breaks) else f"{value:,} or more"
        scale.append(f'<span style="--swatch:var(--demand-{i})" title="{title}">{label}</span>')
    return (
        f'<div class="network-summary"><strong>{amounts.sum():,.0f}</strong>'
        f"<span>Predicted riders{scope}</span></div>"
        f'<div class="map-legend"><b>Riders per station</b><div>{"".join(scale)}</div></div>'
    )


def network_map(stations, amounts, selected, period):
    """Send geometry and demand bands once for both basemaps."""
    points = stations[["station_complex", "borough", "latitude", "longitude"]].reset_index()
    breaks = HOURLY_BREAKS if period != "All day" else DAILY_BREAKS
    if amounts is None:
        points["label"] = "Select for forecast"
        points["band"] = -1
    else:
        values = amounts.reindex(stations.index).round().astype(int)
        points["label"] = [f"{v:,} predicted riders" for v in values]
        points["band"] = [bisect_right(breaks, v) for v in values]

    title, _ = station_sign(stations.at[selected, "station_complex"])
    return {
        "points": points.to_dict("records"),
        "selected": int(selected),
        "sign": unescape(title.split(" / ")[0]),
    }


def ridership_chart(data, live, period, peak, map_height=800, mode="light"):
    import plotly.graph_objects as go

    palette = THEMES[mode]
    # Use elapsed slots rather than wall-clock time for 23- and 25-hour days.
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
        hover = "%{customdata}<br>Predicted · %{y:,.0f}<extra></extra>"
    fig.add_bar(
        x=x,
        y=data.forecast,
        name="Predicted",
        width=0.74,
        marker={
            "color": [palette["peak"] if slot == peak_x else palette["bar"] for slot in x],
            "line_width": 0,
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
            marker={"size": 4, "color": palette["ink"]},
            line={"color": palette["ink"], "width": 1.6},
            connectgaps=False,
            customdata=times,
            hovertemplate="%{customdata}<br>Observed · %{y:,.0f}<extra></extra>",
        )
    if period != "All day":
        slot = int(period[:2])
        fig.add_vrect(
            x0=slot - 0.5,
            x1=slot + 0.5,
            line_width=1,
            line_color=palette["ink"],
            fillcolor=palette["hour"],
            layer="below",
        )
    # Position relative to the plot ceiling so nearby observations never obscure the label.
    fig.add_annotation(
        x=peak_x,
        y=top * 1.04,
        yanchor="bottom",
        showarrow=False,
        text=f"<b>{times[peak_pos] if len(data) == 25 else labels[peak_pos]}</b>",
        xanchor="left" if peak_x < 3 else "right" if peak_x > 20 else "center",
        font={"size": 12, "color": palette["peak"]},
        bgcolor=palette["canvas"],
        borderpad=1,
    )
    ticks = [i for i, t in enumerate(stamps) if t.hour % 6 == 0]
    fig.update_layout(
        height=min(300, max(180, round(map_height * 0.25))) + (0 if live else 24),
        margin={"t": 4, "l": 0, "r": 4, "b": 0},
        font={"family": FONT, "size": 12, "color": palette["axis"]},
        hoverlabel={
            "font_family": FONT,
            "bgcolor": palette["panel"],
            "font_color": palette["ink"],
            "bordercolor": palette["control"],
        },
        uirevision=f"{stamps.iloc[0]}-{data.station_complex_id.iloc[0] if 'station_complex_id' in data else ''}",
        hovermode="x",
        paper_bgcolor=palette["canvas"],
        plot_bgcolor=palette["canvas"],
        showlegend=not live,
        legend={"orientation": "h", "x": 0, "y": -0.21, "yanchor": "top", "font_size": 12},
        xaxis={
            "tickvals": [x[i] for i in ticks],
            "ticktext": [labels[i] for i in ticks],
            "tickangle": 0,
            "ticklabelstandoff": 6,
            "showgrid": False,
            "showline": False,
            "zeroline": False,
            "range": [x[0] - 0.65, x[-1] + 0.65],
            "automargin": True,
            "hoverformat": ".0f",
            "showspikes": False,
        },
        yaxis={
            "range": [0, top * 1.21],
            "gridcolor": palette["grid"],
            "zerolinecolor": palette["gray"],
            "tickformat": ",.0f",
            "ticklabelstandoff": 4,
            "nticks": 5,
            "automargin": True,
        },
    )
    return fig
