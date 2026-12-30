"""Browser regression check. Start Streamlit, then run this script with Playwright and Chromium."""

import os
import shutil
import sys

from playwright.sync_api import sync_playwright


def check_colors(page, mode):
    expected = {
        "light": ["94C5F7", "60A3EC", "3983DE", "175CCA", "0039A6", "001D59"],
        "dark": ["254575", "345E98", "407DBD", "509CE5", "76B8F8", "BFDEFF"],
    }
    scale = [f"rgb{tuple(bytes.fromhex(color))}" for color in expected[mode]]
    result = page.evaluate("""() => {
        const swatches = [...document.querySelectorAll('.map-legend span')];
        const legend = swatches.map(span => getComputedStyle(span, '::before').backgroundColor);
        const stops = [...document.querySelectorAll('.pulse-stops .stop')];
        const inner = document.querySelector('.ring.inner');
        const matches = [...stops, inner].every(dot => getComputedStyle(dot).fill === legend[dot.point.band]);
        const visible = new Set();
        for (const dot of stops) {
            if (visible.has(dot.point.band)) continue;
            const r = dot.getBoundingClientRect();
            if (document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2) === dot)
                visible.add(dot.point.band);
        }
        const bars = [...document.querySelectorAll('.barlayer .point path')].map(p => getComputedStyle(p).fill);
        return {legend, matches, visible: [...visible].sort(), bars};
    }""")
    assert result["legend"] == scale, result
    assert result["matches"], "A marker or the selected station disagrees with the legend"
    assert result["visible"] == list(range(6)), result["visible"]
    bar, peak = ("rgb(99, 150, 220)", scale[4]) if mode == "light" else (scale[2], scale[5])
    assert set(result["bars"]) == {bar, peak} and result["bars"].count(peak) == 1, result


def check(browser, url, width, base):
    mobile = width < 800
    other = "dark" if base == "light" else "light"
    target = "dark-matter" if other == "dark" else "positron"
    page = browser.new_page(
        viewport={"width": width, "height": 844 if mobile else 900},
        has_touch=mobile,
        is_mobile=mobile,
        color_scheme=base,
        ignore_https_errors=os.getenv("PLAYWRIGHT_IGNORE_HTTPS_ERRORS") == "1",
    )
    page.set_default_timeout(60000)
    errors, tile_requests, held = [], [], []
    page.on("pageerror", lambda err: errors.append(str(err)))
    page.on("request", lambda req: tile_requests.append(req.url) if "cartocdn" in req.url else None)
    # Stall only the incoming style. The original map must remain fully visible.
    page.route(f"**/gl/{target}-gl-style/style.json", lambda route: held.append(route))
    page.goto(url, wait_until="domcontentloaded")
    page.locator(".pulse-stops .stop").first.wait_for()
    if page.locator(".network-summary.unavailable").count():
        page.get_by_text("Historical performance", exact=True).first.click()
        page.locator(".comparison").wait_for()
    page.locator(".map-legend").wait_for()
    page.locator(".js-plotly-plot .bars").wait_for()
    page.wait_for_function("() => document.querySelector('.maplibregl-ctrl-attrib a') !== null")
    toggle = page.locator("#pulse-theme")
    page.evaluate("""() => {
        const nodes = [...document.querySelectorAll('.stop, .maplibregl-canvas, .js-plotly-plot, .station-title')];
        window.capture = () => {
            const rect = selector => document.querySelector(selector).getBoundingClientRect().toJSON();
            return [nodes.every(node => node.isConnected), rect('.ring'), rect('.js-plotly-plot'),
                    document.querySelector('.readings').textContent, document.querySelector('.station-title').textContent,
                    document.querySelector('.map-legend').textContent, rect('.stop').width];
        };
        window.fades = [];
        document.addEventListener('animationend', event => {
            if (['pulse-blend','symbol-in','symbol-out'].includes(event.animationName))
                fades.push([event.animationName,event.elapsedTime]);
        });
    }""")
    # Make sure the initial size observation has finished before checking geometry.
    for _ in range(200):
        if held:
            break
        page.wait_for_timeout(100)
    assert held, "The second style was never requested"
    # The inactive basemap must not hold up the first arrival.
    page.locator("#pulse-arrival").wait_for(state="detached")
    assert page.locator(".pulse-map").get_attribute("data-basemap") == "ready"
    original = page.evaluate("capture()")
    assert original[0]
    check_colors(page, base)
    toggle.click()
    page.wait_for_timeout(350)
    assert page.locator("html").get_attribute("data-pulse") == base
    assert page.locator(".pulse-frame").evaluate("el => getComputedStyle(el).opacity") == "0"
    held[0].continue_()

    def settled(mode):
        page.wait_for_function(
            """mode => document.documentElement.dataset.pulse === mode
               && !document.documentElement.classList.contains('pulse-fade')""",
            arg=mode,
        )
        assert page.evaluate("capture()") == original
        check_colors(page, mode)
        assert page.locator(".pulse-map").count() == 1
        assert not page.locator("#pulse-arrival").count()
        assert page.locator(".pulse-frame").evaluate("el => getComputedStyle(el).opacity") == (
            "0" if mode == base else "1"
        )

    settled(other)
    initial_requests = len(tile_requests)
    toggle.click()
    settled(base)
    fades = page.evaluate("fades")
    for name in ("pulse-blend", "symbol-in", "symbol-out"):
        assert [duration for key, duration in fades if key == name] == [0.28, 0.28], fades
    page.emulate_media(reduced_motion="reduce")
    toggle.press("Enter")
    settled(other)
    assert page.evaluate("fades") == fades
    assert len(tile_requests) == initial_requests

    # A zoom changes the camera only. Every band still needs a visible, hittable marker.
    page.locator(".maplibregl-ctrl-zoom-in").first.click()
    page.mouse.move(1, 1)
    page.wait_for_timeout(1000)
    zoomed = page.evaluate("capture()")
    assert zoomed[1] != original[1] and zoomed[2:] == original[2:]
    original = zoomed
    check_colors(page, other)
    toggle.click()
    settled(base)
    assert not errors, errors
    print(f"{width}px passed both directions, all six bands at two zooms, delayed map readiness and reduced motion.")
    page.close()


if __name__ == "__main__":
    endpoint = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8501"
    with sync_playwright() as runtime:
        chrome = runtime.chromium.launch(
            executable_path=shutil.which("chromium"), args=["--enable-unsafe-swiftshader"]
        )
        check(chrome, endpoint, 1440, "light")
        check(chrome, endpoint, 390, "dark")
        chrome.close()
