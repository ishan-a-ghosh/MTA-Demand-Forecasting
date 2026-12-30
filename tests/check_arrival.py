"""Exercise the actual arrival script with deterministic DOM and map milestones.

Run with Playwright and Chromium. No Streamlit server or network is needed.
The companion check_theme_motion.py exercises the integrated application.
"""
import json
import shutil
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "streamlit"))
from presentation import arrival, stylesheet

DASHBOARD = """
<div class="st-key-masthead"><span class="brand"></span></div>
<div class="station-title"></div><div class="readings"></div>
<div class="st-key-station_footer"><button data-testid="stDownloadButton"></button></div>
<div class="st-key-station_chart"><svg class="barlayer"><g class="point"><path/></g></svg></div>
<div class="pulse-map" data-basemap="style"><svg class="pulse-stops"><circle class="ring" cx="8"/></svg></div>
"""
PROBE = """
<script>
window.events = [];
window.start = performance.now();
const marker = new MutationObserver(() => {
  const s = document.getElementById('pulse-arrival');
  if (s && s.hasAttribute('aria-valuenow')) {
    const value = +s.getAttribute('aria-valuenow');
    if (!events.length || events.at(-1).value !== value)
      events.push({time: performance.now()-start, value, quick: s.classList.contains('quick-stop')});
    const result = document.querySelector('#quick-result');
    if (value === 6 && result) document.querySelector('.stApp').append(result.content);
  }
});
marker.observe(document.body, {subtree:true, childList:true, attributeFilter:['aria-valuenow']});
window.motion = [];
document.addEventListener('transitionend', e => {
  if (e.target.closest('#pulse-arrival')) motion.push(e.target.getAttribute('class'));
});
</script>
"""


def check(browser, width, theme):
    mobile = width < 800
    opposite = "light" if theme == "dark" else "dark"
    page = browser.new_page(
        viewport={"width": width, "height": 844 if mobile else 900},
        color_scheme=theme, has_touch=mobile, is_mobile=mobile,
    )
    page.set_default_timeout(6000)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    screen = page.locator("#pulse-arrival")
    script = arrival()

    def load(route):
        case = route.request.url.split("/")[-1]
        complete = DASHBOARD.replace('="style"', '="ready"')
        setup = "<div class='stApp'>" + (complete if case == "cached" else "") + "</div>"
        if case == "fast":
            # Use the page clock so the Playwright round trip cannot delay this handoff.
            setup += ("<script>setTimeout(() => document.querySelector('.stApp').innerHTML = "
                      + json.dumps(complete) + ", 90)</script>")
        if case == "quick":
            setup += '<template id="quick-result">' + complete + "</template>"
        if case == "override":
            setup += f"<script>localStorage.setItem('subway-pulse:theme', '{opposite}')</script>"
        route.fulfill(content_type="text/html", body=(
            '<!DOCTYPE html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            + stylesheet(theme) + "<body>" + setup + PROBE + script + "</body>"
        ))

    page.route("http://arrival.test/**", load)

    def ready():
        screen.wait_for(state="detached")
        assert not page.locator(".stApp").evaluate("app => app.inert")

    def populate():
        page.locator(".stApp").evaluate("(node, markup) => node.innerHTML = markup", DASHBOARD)

    def milestone(value):
        page.locator(f'#pulse-arrival[aria-valuenow="{value}"]').wait_for(state="attached")

    for case in ("cached", "fast"):
        page.goto("http://arrival.test/" + case)
        ready()
        assert not page.evaluate("events.length"), (case, page.evaluate("events"))

    page.goto("http://arrival.test/slow")
    milestone(6)
    assert page.evaluate("events[0].time") >= 295
    assert page.locator("html").get_attribute("data-pulse") == theme
    populate()
    milestone(72)
    page.wait_for_timeout(800)
    train = page.locator(".r160")
    svg = page.locator("#pulse-arrival svg")
    size = svg.bounding_box()
    assert abs(size["width"] - width * (0.85 if mobile else 0.4)) < 1
    assert abs(size["x"] * 2 + size["width"] - width) < 1
    message = page.locator(".arrival-status").inner_text()
    assert message == "Loading subway map…", message
    stopped = train.bounding_box()
    assert abs((stopped["x"] - size["x"]) / size["width"] + 0.28) < 0.025
    page.wait_for_timeout(240)
    assert train.bounding_box() == stopped
    surface = page.locator(".pulse-map")
    surface.evaluate("el => el.dataset.tiles = 0.5")
    milestone(82)
    surface.evaluate("el => el.dataset.tiles = 1")
    milestone(92)
    assert not page.locator(".doors-open").count()
    surface.evaluate("el => el.dataset.basemap = 'ready'")
    ready()
    assert page.evaluate("events.at(-1).value") == 100
    assert page.evaluate("motion.filter(c => c === 'door-left').length") == 8
    assert page.evaluate("motion.filter(c => c === 'door-right').length") == 8
    # A rerender of this element must not remount the screen.
    page.add_script_tag(content=script.removeprefix("<script>").removesuffix("</script>"))
    assert not screen.count()

    # A result that arrives just after the reveal should take the short exit.
    page.goto("http://arrival.test/quick")
    ready()
    assert page.evaluate("events.at(-1).quick && events.at(-1).value === 100")

    for case in ("forecast-failure", "map-failure"):
        page.goto("http://arrival.test/" + case)
        milestone(6)
        if case == "map-failure":
            populate()
            surface.evaluate("el => el.dataset.basemap = 'failed'")
        else:
            page.locator(".stApp").evaluate("el => el.innerHTML = '<div data-testid=stAlert>Retry forecast</div>'")
        ready()
        assert page.evaluate("events.at(-1).value") < 100

    page.emulate_media(reduced_motion="reduce")
    page.goto("http://arrival.test/override")
    milestone(6)
    assert page.locator("html").get_attribute("data-pulse") == opposite
    populate()
    milestone(72)
    assert train.evaluate("t => getComputedStyle(t).transitionDuration") == "0s"
    surface.evaluate("el => el.dataset.basemap = 'ready'")
    ready()
    assert not page.evaluate("motion.length")
    assert not errors, errors
    print(width, theme, "passed slow, fast, quick exit, cached, failed, rerender, override and reduced motion")
    page.close()


if __name__ == "__main__":
    with sync_playwright() as runtime:
        browser = runtime.chromium.launch(executable_path=shutil.which("chromium"))
        for width in (1440, 390):
            for mode in ("light", "dark"):
                check(browser, width, mode)
        browser.close()
