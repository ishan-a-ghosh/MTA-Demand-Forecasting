"""Display helpers for the Subway Pulse dashboard. All inputs are read-only."""

import re
from base64 import b64encode
from bisect import bisect_right
from html import escape
from math import asinh, atan, degrees, log2, radians, sinh, tan
from pathlib import Path

import plotly.graph_objects as go
import pydeck as pdk

ASSETS = Path(__file__).parent / "assets"
FONT = '"Helvetica Neue", Helvetica, Arial, sans-serif'
# Fixed breaks keep the same shade comparable across dates and map hours.
# Most stations have far fewer riders than the busiest transfer complexes.
DAILY_BREAKS = (2500, 5000, 10000, 20000, 40000)
HOURLY_BREAKS = (25, 100, 250, 500, 1000)
# One palette per mode for the page, map, legend and Plotly. The route
# bullets below are service identifiers and never switch palettes.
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
        "demand": ("#94C5F7", "#60A3EC", "#3983DE", "#175CCA", "#0039A6", "#001D59"),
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
        "bar": "#487DD1",
        "peak": "#AED5FF",
        "axis": "#B8B8B8",
        "grid": "#383838",
        "station": "#669EFF",
        "rim": "#161616",
        "sign": "#EDEDED",
        "letter": "#171717",
        "demand": ("#3769B4", "#427FDB", "#5898F4", "#7AB4FF", "#A6D2FF", "#D5EBFF"),
    },
}
BLUE = THEMES["light"]["blue"]
DEMAND_COLORS = THEMES["light"]["demand"]


def rgb(color):
    return list(bytes.fromhex(color[1:]))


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


def stylesheet(initial="light"):
    css = (ASSETS / "dashboard.css").read_text(encoding="utf-8")

    # The first render already has the browser's scheme, even before the
    # theme button mounts. Subsequent changes use the data attribute.
    def variables(mode):
        tokens = "".join(f"--{key}:{value};" for key, value in THEMES[mode].items() if key != "demand")
        action = "sun" if mode == "dark" else "moon"
        return tokens + f"--theme-icon:icon({action});"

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


def network_summary(amounts, count, period, mode="light"):
    colors = THEMES[mode]["demand"]
    if amounts is None:
        return (
            f'<div class="network-summary unavailable"><b>{count} stations</b>'
            "No network forecast for this date. Select a station for an on-demand forecast.</div>"
        )
    hourly = period != "All day"
    scope = f" at {clock_hour(int(period[:2]))}" if hourly else ""
    breaks = HOURLY_BREAKS if hourly else DAILY_BREAKS
    scale = []
    for i, (value, color) in enumerate(zip((0, *breaks), colors)):
        label = f"{value / 1000:g}k" if value >= 1000 else str(value)
        if i == len(breaks):
            label += "+"
        title = f"{value:,}–{breaks[i] - 1:,}" if i < len(breaks) else f"{value:,} or more"
        scale.append(f'<span style="border-color:{color}" title="{title}">{label}</span>')
    return (
        f'<div class="network-summary"><strong>{amounts.sum():,.0f}</strong>'
        f"<span>Predicted riders{scope} · {count} stations</span></div>"
        f'<div class="map-legend"><b>Riders per station</b><div>{"".join(scale)}</div></div>'
    )


def map_view(points, width, height):
    """Fit the station bounds in Web Mercator, leaving room for map overlays."""
    top = 80 if width < 680 else 40
    # Reserve space below Coney Island when the legend reaches the network.
    bottom = 88 if width < 900 or width < height * 1.25 else 40
    left = points.longitude.min()
    right = points.longitude.max()
    south = degrees(asinh(tan(radians(points.latitude.min()))))
    north = degrees(asinh(tan(radians(points.latitude.max()))))
    scale = min(max(1, width - 48) / (right - left), max(1, height - top - bottom) / (north - south))
    center = (south + north) / 2 + (top - bottom) / (2 * scale)
    return pdk.ViewState(
        latitude=degrees(atan(sinh(radians(center)))),
        longitude=(left + right) / 2,
        zoom=log2(scale * 360 / 512),
    )


def network_map(stations, amounts, selected, period, size, mode="light"):
    palette = THEMES[mode]
    ramp = [rgb(color) for color in palette["demand"]]
    width, height = size
    points = stations[["station_complex", "borough", "latitude", "longitude"]].reset_index()
    breaks = HOURLY_BREAKS if period != "All day" else DAILY_BREAKS
    if amounts is None:
        points["label"] = "Select for forecast"
        points["shade"] = [rgb(palette["station"])] * len(points)
    else:
        # Align by station ID, even when the hourly data are in a different order.
        values = amounts.reindex(stations.index).round().astype(int)
        points["label"] = [f"{v:,} predicted riders" for v in values]
        points["shade"] = [ramp[bisect_right(breaks, v)] for v in values]
    p = points[points.station_complex_id == selected].copy()
    pos = ["longitude", "latitude"]
    px = pdk.types.String("pixels")
    # A new selection supersedes the last pick. Retire its layer ID to keep
    # Streamlit's selection opacity from fading the network's quantitative colors.
    stops = pdk.Layer(
        "ScatterplotLayer",
        id=f"stops-{selected}",
        data=points,
        get_position=pos,
        get_radius=4 if width < 680 else 5,
        radius_units=px,
        get_fill_color="shade",
        pickable=True,
        auto_highlight=True,
        highlight_color=[*rgb(palette["ink"]), 215],
        stroked=True,
        get_line_color=rgb(palette["rim"]),
        get_line_width=1,
        line_width_units=px,
    )
    rings = [
        pdk.Layer(
            "ScatterplotLayer",
            id=f"selection-{radius}",
            data=p,
            get_position=pos,
            get_radius=radius,
            radius_units=px,
            get_fill_color=color,
            stroked=True,
            get_line_color=rgb(palette["rim"]),
            get_line_width=2,
            line_width_units=px,
            pickable=False,
        )
        for radius, color in ((11, rgb(palette["sign"])), (7, "shade"))
    ]
    # Keep the sign on the side with the most room. The sidebar has the full
    # transfer name and line list, so the map can use the first entrance name.
    title, _ = station_sign(p.station_complex.iloc[0])
    view = map_view(points, width, height)
    compact = width < 680
    lon = p.longitude.iloc[0]
    x = width / 2 + (lon - view.longitude) * 512 * 2**view.zoom / 360
    west = lon < view.longitude
    short_name = title.split(" / ")[0]
    # Place the sign outside the dense Manhattan corridor. If it would clip
    # at a narrow edge, the ring and the full station heading still identify it.
    room = x if west else width - x
    p["sign"] = short_name
    sign = pdk.Layer(
        "TextLayer",
        id="name",
        data=p,
        get_position=pos,
        get_text="sign",
        get_text_anchor=pdk.types.String("end" if west else "start"),
        get_pixel_offset=[-24 if west else 24, 0],
        get_size=12 if compact else 13,
        font_family=pdk.types.String("Arial"),
        font_weight=600,
        get_color=rgb(palette["letter"]),
        background=True,
        get_background_color=rgb(palette["sign"]),
        background_padding=[8, 5],
        pickable=False,
        character_set=pdk.types.String("auto"),
    )
    layers = [stops, *rings]
    if room >= 36 + len(short_name) * (6.5 if compact else 7):
        layers.append(sign)
    return pdk.Deck(
        layers=layers,
        map_style=mode,
        map_provider="carto",
        initial_view_state=view,
        tooltip={
            "text": "{station_complex}\n{borough} · {label}",
            "style": {
                "fontFamily": FONT,
                "backgroundColor": palette["sign"],
                "color": palette["letter"],
                "fontSize": "13px",
                "padding": "8px 12px",
                "borderRadius": "2px",
            },
        },
    )


def ridership_chart(data, live, period, peak, map_height=800, mode="light"):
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
