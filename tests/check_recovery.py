"""Run with Playwright and Chromium from the repository root.

Uses an isolated, loopback-only app with synthetic provider failures. No production
flags, external map service, database credentials or user weather requests.
"""

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "streamlit"
SECRET = "test-token-do-not-render"
FIXTURE = """
import sys, runpy
from unittest.mock import patch
from contextlib import ExitStack
import streamlit as st
sys.path.insert(0, {directory!r})
import sources, dashboard, requests
from datetime import datetime

# Anchor to the bundled three-day snapshot, even when it is no longer current.
class Clock(datetime):
    @classmethod
    def now(cls, tz=None):
        table = sources.pd.read_parquet(sources.ROOT / "network_forecast.parquet", columns=["retrieved_at"])
        return table.retrieved_at.max().to_pydatetime().astimezone(tz)


def fail(*args, **kwargs):
    raise requests.Timeout("https://invalid.example/api?token={secret} /srv/private")

case = st.query_params.get("test", "")
with ExitStack() as stack:
    stack.enter_context(patch.object(dashboard, "datetime", Clock))
    stack.enter_context(patch.object(sources, "datetime", Clock))
    stack.enter_context(patch.object(sources, "fetch", fail))
    if case == "csv":
        stack.enter_context(patch.object(dashboard, "csv_button", fail))
    if case == "chart":
        stack.enter_context(patch.object(dashboard, "ridership_chart", fail))
    if case == "history":
        stack.enter_context(patch.object(sources, "history", fail))
    if case == "startup":
        stack.enter_context(patch.object(dashboard, "render", fail))
    runpy.run_path({app!r})
"""

STYLE = '{"version":8,"sources":{},"layers":[{"id":"background","type":"background"}]}'


def check(browser, url, width, scheme, case):
    mobile = width < 800
    page = browser.new_page(
        viewport={"width": width, "height": 844 if mobile else 900},
        is_mobile=mobile,
        has_touch=mobile,
        color_scheme=scheme,
    )
    page.set_default_timeout(45000)
    errors, tiles = [], []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    requests = []

    def style(route):
        requests.append(route.request.url)
        if case == "tiles":
            config = json.loads(STYLE)
            config["sources"]["test"] = {
                "type": "vector",
                "tiles": ["https://tiles.basemaps.cartocdn.com/test/{z}/{x}/{y}.pbf"],
                "maxzoom": 0,
            }
            config["layers"].append(
                {"id": "water", "type": "fill", "source": "test", "source-layer": "water"}
            )
            route.fulfill(
                content_type="application/json",
                body=json.dumps(config),
                headers={"Access-Control-Allow-Origin": "*"},
            )
        elif case == "retry" and len(requests) < 4:
            route.fulfill(status=503, body=SECRET, headers={"Access-Control-Allow-Origin": "*"})
        else:
            route.fulfill(
                content_type="application/json", body=STYLE, headers={"Access-Control-Allow-Origin": "*"}
            )

    def missing_tile(route):
        tiles.append(route.request.url)
        route.fulfill(status=403, body=SECRET, headers={"Access-Control-Allow-Origin": "*"})

    page.route("**/gl/*-gl-style/style.json", style)
    page.route("**/test/**/*.pbf", missing_tile)
    if case == "module":
        page.route("**/PlotlyChart.*.js", lambda route: route.abort())
    page.goto(url + "?test=" + case, wait_until="domcontentloaded")
    if case == "startup":
        page.get_by_text("Subway Pulse couldn’t finish loading.").wait_for()
    else:
        page.locator(".readings").wait_for()
    page.locator("#pulse-arrival").wait_for(state="detached")
    if case == "tiles":
        page.get_by_role("button", name="Retry map").wait_for(timeout=15000)
        assert tiles and len(set(tiles)) == len(tiles), tiles
        assert page.locator(".pulse-stops .stop").count() > 400
        assert page.locator(".barlayer .point").count() == 24
    if case == "retry":
        page.get_by_role("button", name="Retry map").wait_for()
        assert len(requests) == 3, len(requests)
        page.get_by_role("button", name="Retry map").click()
        page.locator(".pulse-map[data-basemap=ready]").wait_for()
    if case in ("weather", "retry"):
        before = page.locator(".readings").inner_text()
        page.get_by_text("Use live weather", exact=True).first.click()
        page.locator(".service-note.warn").filter(has_text="Showing the daily forecast").wait_for()
        assert page.locator(".readings").inner_text() == before
        assert page.locator(".barlayer .point").count() == 24
        page.get_by_role("button", name="Retry forecast").click()
        page.locator(".service-note.warn").filter(has_text="Live weather").wait_for()
        with page.expect_download() as event:
            page.get_by_role("button", name="Download CSV").click()
        assert len(event.value.path().read_text().splitlines()) == 25
        page.get_by_role("button", name="Hourly data").click()
        page.locator('[data-testid="stDataFrame"]').wait_for()
        page.keyboard.press("Escape")
    if case == "csv":
        page.get_by_text("Unable to download station data.").wait_for()
        page.locator(".barlayer .point").first.wait_for()
        assert page.get_by_role("button", name="Download CSV", exact=True).is_disabled()
    if case == "chart":
        page.get_by_text("The hourly chart is temporarily unavailable.").wait_for()
        page.locator(".station-csv").wait_for()
    if case == "module":
        page.locator(".st-key-station_chart .pulse-failure").wait_for(timeout=5000)
        page.locator(".station-csv").wait_for()
    if case == "history":
        page.get_by_text("Historical performance", exact=True).first.click()
        page.locator(".service-note.block").filter(has_text="Historical").wait_for()
        assert page.locator(".readings").inner_text().count("—") == 3
        assert page.locator(".comparison").inner_text().count("—") == 2
        assert page.locator(".pulse-stops .stop").count() > 400
    if os.environ.get("CAPTURE") and case in ("weather", "retry", "history", "csv", "module"):
        page.wait_for_timeout(400)
        page.locator(".st-key-station_panel").screenshot(
            path=os.path.join(os.environ["CAPTURE"], f"{case}-{width}.png")
        )
    body = page.locator("body").inner_text()
    assert not any(
        t in body
        for t in [
            SECRET,
            "Traceback",
            "https://",
            "/srv/",
            "TypeError",
            "Exception",
            "Failed to fetch",
            "Importing a module",
            "NaN",
        ]
    ), body[:900]
    assert not errors, errors
    print(width, scheme, case, "passed", flush=True)
    page.close()


def run():
    with tempfile.TemporaryDirectory() as directory:
        script = Path(directory) / "fault_app.py"
        script.write_text(FIXTURE.format(directory=str(APP), app=str(APP / "app.py"), secret=SECRET))
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        url = f"http://127.0.0.1:{port}/"
        python = os.environ.get("STREAMLIT_PYTHON", str(ROOT / ".venv/bin/python"))
        log = Path(directory) / "server.log"
        with log.open("w") as output:
            process = subprocess.Popen(
                [
                    python,
                    "-m",
                    "streamlit",
                    "run",
                    str(script),
                    f"--server.port={port}",
                    "--server.address=127.0.0.1",
                    "--server.headless=true",
                    "--browser.gatherUsageStats=false",
                ],
                cwd=ROOT,
                stdout=output,
                stderr=output,
            )
        try:
            for _ in range(80):
                try:
                    urllib.request.urlopen(url + "_stcore/health", timeout=1).close()
                    break
                except OSError:
                    time.sleep(0.25)
            with sync_playwright() as tools:
                browser = tools.chromium.launch(
                    executable_path=shutil.which("chromium"), args=["--enable-unsafe-swiftshader"]
                )
                for case, width, scheme in (
                    ("retry", 1440, "light"),
                    ("weather", 390, "dark"),
                    ("history", 390, "light"),
                    ("csv", 1440, "dark"),
                    ("chart", 390, "dark"),
                    ("startup", 1440, "light"),
                    ("module", 390, "light"),
                    ("tiles", 390, "dark"),
                ):
                    if not sys.argv[1:] or case in sys.argv[1:]:
                        check(browser, url, width, scheme, case)
                browser.close()
        finally:
            process.terminate()
            process.wait(timeout=15)
            lines = log.read_text()
            assert SECRET not in lines, "Sensitive data found in server logs"
            print("Private diagnostic events", lines.count("subway_pulse {"), flush=True)


if __name__ == "__main__":
    run()
