// Theme switching stays in the browser. Only resize, selection and fixed
// failure codes are sent back to Streamlit.
const preference = "subway-pulse:theme";
const system = matchMedia("(prefers-color-scheme: dark)");
const reduced = matchMedia("(prefers-reduced-motion: reduce)");
const root = document.documentElement;
let override;

// Streamlit draws the native date picker, dropdowns and canvas data grid.
// Delegate to its own theme selector so those widgets also pick up the
// corresponding theme.light / theme.dark config and startup preference.
function selectNativeTheme(mode, toggle) {
  const menu = document.querySelector('[data-testid="stMainMenuButton"]');
  if (!menu) return;
  const target = mode === "dark" ? "Dark" : "Light";
  const observer = new MutationObserver(() => {
    const choice = document.querySelector('[data-testid="stMainMenuItem-theme-' + target + '"]');
    if (!choice) return;
    observer.disconnect();
    choice.click();
    requestAnimationFrame(() => {
      if (document.querySelector('[data-testid="stThemeSwitcher"]')) menu.click();
      toggle.focus({preventScroll: true});
    });
  });
  observer.observe(document.body, {childList: true, subtree: true});
  menu.click();
  setTimeout(() => observer.disconnect(), 1200);
}

// Both styles use the same CARTO vector tiles, glyphs and circle sprite.
// Share in-flight responses and a bounded set of recent viewport resources.
// Each renderer transfers its own ArrayBuffer to a worker.
// Limit the entire fetch, including reads of a stalled response body. A bad
// style or a 4xx other than a transient status must not trigger a retry loop.
async function resource(url, type) {
  for (let attempt = 0; attempt < 3; attempt++) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 4500);
    let transient = true;
    let delay = 350 * 2 ** attempt;
    try {
      const response = await fetch(url, {signal: controller.signal});
      if (!response.ok) {
        const wait = Number(response.headers.get("Retry-After") || 0);
        transient = [408,425,429,500,502,503,504].includes(response.status) && wait <= 3;
        delay = Math.max(delay, wait * 1000);
        throw new Error("Map unavailable");
      }
      const data = await response[type]();
      if (type === "json" && (data?.version !== 8 || !Array.isArray(data.layers) || !data.layers.length || !data.sources)) {
        transient = false;
        throw new Error("Missing map layers");
      }
      return data;
    } catch (error) {
      if (!transient || attempt === 2 || error instanceof SyntaxError) throw error;
    } finally {
      clearTimeout(timer);
    }
    await new Promise(resolve => setTimeout(resolve, delay));
  }
}

const resources = new Map();
maplibregl.addProtocol("pulse", async ({url}) => {
  const address = url.slice("pulse://".length);
  if (!resources.has(address)) {
    const request = resource(address, "arrayBuffer").catch(error => {
      resources.delete(address);
      throw error;
    });
    if (resources.size >= 128) resources.delete(resources.keys().next().value);
    resources.set(address, request);
  }
  return {data: (await resources.get(address)).slice(0)};
});
function shareTile(url) {
  return {url: url.startsWith("https://tiles.basemaps.cartocdn.com/") ? "pulse://" + url : url};
}

const styles = new Map();

function carto(mode) {
  if (!styles.has(mode)) {
    const name = mode === "dark" ? "dark-matter" : "positron";
    const url = "https://basemaps.cartocdn.com/gl/" + name + "-gl-style/style.json";
    styles.set(mode, resource(url, "json").catch(error => {
      styles.delete(mode);
      throw error;
    }));
  }
  return styles.get(mode);
}

// Count the active style's first viewport only. Freeze the denominator as the
// first tile returns. Repaints, prefetches and the alternate map earn no credit.
function trackViewport(map, surface) {
  const pending = new Set();
  let total = 0;
  function requested(event) {
    if (!total && event.coord) pending.add(event.coord.key);
  }
  function received(event) {
    if (!event.coord || !pending.has(event.coord.key) || event.tile?.state !== "loaded") return;
    total ||= pending.size;
    pending.delete(event.coord.key);
    surface.dataset.tiles = (total - pending.size) / total;
  }
  map.on("sourcedataloading", requested);
  map.on("sourcedata", received);
  return () => {
    map.off("sourcedataloading", requested);
    map.off("sourcedata", received);
  };
}

function mount(stage, initial) {
  const surface = document.createElement("div");
  surface.className = "pulse-map";
  stage.prepend(surface);
  const mode = () => override || (system.matches ? "dark" : "light");
  try {
    const saved = localStorage.getItem(preference);
    if (saved === "light" || saved === "dark") override = saved;
  } catch { /* Retain an in-memory override. */ }
  let current = mode() || initial, base;
  root.dataset.pulse = current;
  const map = new maplibregl.Map({
    container: surface,
    style: {version: 8, sources: {}, layers: []},
    center: [-73.96, 40.74], zoom: 10, fadeDuration: 0,
    attributionControl: false, trackResize: false, transformRequest: shareTile,
  });
  map.addControl(new maplibregl.FullscreenControl({container: stage}));
  map.addControl(new maplibregl.NavigationControl({showCompass: false}));
  map.addControl(new maplibregl.AttributionControl({compact: stage.clientWidth < 640}));
  const frame = map.getCanvasContainer();
  const cover = document.createElement("div");
  cover.setAttribute("aria-hidden", "true");
  cover.inert = true;
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.classList.add("pulse-stops");
  svg.setAttribute("aria-label", "Subway stations");
  const sign = document.createElement("span");
  sign.className = "pulse-sign";
  const tip = document.createElement("div");
  tip.className = "deck-tooltip";
  tip.hidden = true;
  frame.append(cover, svg, sign, tip);
  let points = [], dots = [], selected, rings, send, report, fitted = false;
  let alternate, alternateFailed = false, ready = false, disposed = false, warming = false, changing = false;
  let revision = 0, painted = -1;

  // Markers are a permanent overlay, independent of any GL style lifetime.
  function shade(band) {
    return band < 0 ? "var(--station)" : "var(--demand-" + band + ")";
  }
  function circle(point, kind, parent) {
    const dot = document.createElementNS(svg.namespaceURI, "circle");
    dot.setAttribute("class", kind);
    dot.point = point;
    parent.append(dot);
    return dot;
  }
  function drawStations() {
    // Draw busy stops last so they stay visible in dense clusters on either map.
    svg.replaceChildren();
    const groups = new Map();
    for (const band of [...new Set(points.map(p => p.band))].sort((a, b) => a - b)) {
      const group = document.createElementNS(svg.namespaceURI, "g");
      group.style.fill = shade(band);
      if (band === 0 || band === 1) group.classList.add("low-demand");
      groups.set(band, group);
      svg.append(group);
    }
    dots = points.map(p => circle(p, "stop", groups.get(p.band)));
    rings = [circle(selected, "ring outer", svg), circle(selected, "ring inner", svg)];
    rings[1].style.fill = shade(selected.band);
  }
  function position() {
    const width = stage.clientWidth;
    const small = width < 680;
    for (const dot of dots) {
      const p = dot.point;
      const {x, y} = map.project([p.longitude, p.latitude]);
      dot.setAttribute("cx", x);
      dot.setAttribute("cy", y);
      if (p === selected) {
        for (const ring of rings) {
          ring.setAttribute("cx", x);
          ring.setAttribute("cy", y);
        }
        const left = x < width / 2;
        const fits = (left ? x : width - x) >= 36 + sign.textContent.length * (small ? 6.5 : 7);
        sign.hidden = !fits;
        sign.style.transform = "translate(" + Math.round(x + (left ? -24 : 24)) + "px," +
          Math.round(y) + "px) translate(" + (left ? "-100%" : "0") + ",-50%)";
      }
    }
  }
  map.on("move", () => {
    tip.hidden = true;
    position();
    revision++;
    if (current !== base) align();
  });
  map.on("moveend", () => { if (current === base) align(); });
  map.on("click", event => {
    const station = event.originalEvent.target.point;
    if (station && station !== selected) send("pick", station.station_complex_id);
  });
  svg.addEventListener("pointermove", event => {
    const p = event.target.point;
    if (!p || event.pointerType === "touch" || event.buttons) return;
    const bounds = frame.getBoundingClientRect();
    const x = event.clientX - bounds.left, y = event.clientY - bounds.top;
    tip.textContent = p.station_complex + "\n" + p.borough + " · " + p.label;
    tip.hidden = false;
    tip.style.left = Math.max(0, Math.min(x + 12, bounds.width - tip.offsetWidth)) + "px";
    tip.style.top = Math.max(0, Math.min(y + 10, bounds.height - tip.offsetHeight)) + "px";
  });
  svg.addEventListener("pointerout", () => { tip.hidden = true; });

  function fit() {
    const width = stage.clientWidth, height = stage.clientHeight;
    if (!points.length || width < 200 || height < 200) return;
    const bounds = new maplibregl.LngLatBounds();
    points.forEach(p => bounds.extend([p.longitude, p.latitude]));
    const padding = {
      left: 24, right: 24, top: width < 680 ? 80 : 40,
      bottom: width < 900 || width < height * 1.25 ? 88 : 40,
    };
    map.jumpTo(map.cameraForBounds(bounds, {padding}));
    fitted = true;
  }
  let resizeTimer, lastHeight;
  const resize = new ResizeObserver(() => {
    map.resize();
    if (!fitted) fit();
    position();
    align();
    clearTimeout(resizeTimer);
    const h = stage.clientHeight;
    if (h >= 200 && lastHeight !== h) {
      resizeTimer = setTimeout(() => { lastHeight = h; report("height", h); }, 160);
    }
  });
  resize.observe(stage);

  function label() {
    const toggle = document.getElementById("pulse-theme");
    if (!toggle) return;
    toggle.title = current === "dark" ? "Switch to light mode" : "Switch to dark mode";
    toggle.setAttribute("aria-label", toggle.title);
    return toggle;
  }

  // The primary map owns all interaction, markers and controls. The second
  // surface is paint only. Its camera follows navigation, never a theme click.
  function camera() {
    return {center: map.getCenter(), zoom: map.getZoom(), bearing: map.getBearing(), pitch: map.getPitch()};
  }
  function align() {
    if (!alternate || painted === revision) return;
    alternate.resize();
    alternate.jumpTo(camera());
  }

  async function prepare() {
    if (warming || alternate || alternateFailed || disposed || !ready) return;
    warming = true;
    try {
      const style = await carto(base === "light" ? "dark" : "light");
      if (disposed) return;
      alternate = new maplibregl.Map({
        container: cover, ...camera(),
        style: {...style, sprite: map.getStyle().sprite},
        interactive: false, attributionControl: false, trackResize: false,
        fadeDuration: 0, transformRequest: shareTile,
      });
      alternate.on("error", failedAlternate);
      alternate.on("idle", () => {
        if (map.isMoving() || !alternate.areTilesLoaded()) return;
        painted = revision;
        sync();
      });
    } catch {
      failedAlternate();
    } finally {
      warming = false;
    }
  }
  function failedAlternate() {
    if (disposed || alternateFailed) return;
    alternateFailed = true;
    if (mode() !== base) mapUnavailable();
  }

  async function sync() {
    const next = mode();
    if (disposed || changing || current === next) return;
    // Keep the dashboard and station overlay usable even if CARTO is offline.
    if (surface.dataset.basemap !== "failed") {
      if (!ready) return;
      if (alternateFailed) return mapUnavailable();
      if (!alternate) return void prepare();
      if (map.isMoving() || painted !== revision || !map.loaded()) return;
    }

    changing = true;
    const paint = () => {
      current = next;
      root.dataset.pulse = current;
      label();
    };
    try {
      if (reduced.matches) {
        paint();
      } else if (document.startViewTransition) {
        // Snapshot only after both cameras have painted the same viewport.
        // The compositor blends the finished views without relayout or replot.
        root.classList.add("pulse-fade");
        const transition = document.startViewTransition(paint);
        await transition.finished;
      } else {
        paint();
        await Promise.allSettled(cover.getAnimations().map(animation => animation.finished));
      }
    } catch {
      paint();
    } finally {
      root.classList.remove("pulse-fade");
      changing = false;
      if (!disposed && current !== mode()) {
        sync(); // A later click takes precedence.
      } else if (!disposed && override) {
        // Refresh Streamlit's native controls outside the animation frames.
        const button = label();
        if (button) selectNativeTheme(current, button);
      }
    }
  }
  const stopTracking = trackViewport(map, surface);
  function mapUnavailable() {
    if (disposed || surface.dataset.basemap === "failed") return;
    stopTracking();
    ready = false;
    surface.dataset.basemap = "failed";
    window.pulseRecovery.notice("tiles", surface, () => {
      alternate?.remove();
      alternate = undefined;
      alternateFailed = false;
      painted = -1;
      loadBasemap();
    });
    if (mode() !== current) sync();
  }
  function onMapError(event) {
    if (event.tile || event.sourceId || !map.getStyle()?.layers.length) mapUnavailable();
  }
  map.on("error", onMapError);
  map.on("idle", () => {
    if (!ready && surface.dataset.basemap !== "style") return;
    if (!map.getStyle()?.layers.length || !map.areTilesLoaded()) return;
    if (!ready) {
      stopTracking();
      surface.dataset.basemap = "ready";
    }
    // At phone widths, expanded credits would start underneath the legend.
    if (!ready && stage.clientWidth < 540) {
      surface.querySelector(".maplibregl-compact-show .maplibregl-ctrl-attrib-button")?.click();
    }
    ready = true;
    if (!alternate) prepare();
    sync();
  });
  // Retry just the background, retaining the map camera, markers and forecast.
  function loadBasemap() {
    base = current;
    cover.className = "pulse-frame " + (base === "dark" ? "light" : "dark");
    surface.dataset.basemap = "loading";
    carto(base).then(style => {
      if (disposed) return;
      surface.dataset.basemap = "style";
      map.setStyle(style, {diff: false});
    }).catch(mapUnavailable);
  }
  loadBasemap();
  function switchMode(event) {
    if (!event.target.closest("#pulse-theme")) return;
    override = mode() === "dark" ? "light" : "dark";
    try { localStorage.setItem(preference, override); } catch { /* In-memory fallback. */ }
    sync();
  }
  surface.dataset.themeControl = "active";
  document.addEventListener("click", switchMode);
  system.addEventListener("change", sync);
  sync();

  return {
    update({data, setTriggerValue, setStateValue}) {
      send = setTriggerValue;
      window.pulseRecovery.attach(codes => send("fault", codes));
      report = setStateValue;
      label();
      // Streamlit can re-run the component when its native widgets adopt
      // the new theme. Do not replace SVG nodes mid-interpolation.
      if (fitted && selected.station_complex_id === data.selected &&
          points.length === data.points.length &&
          data.points.every((p, i) => p.station_complex_id === points[i].station_complex_id &&
            p.label === points[i].label && p.band === points[i].band)) return;
      points = data.points;
      selected = points.find(p => p.station_complex_id === data.selected);
      sign.textContent = data.sign;
      drawStations();
      if (!fitted) fit();
      position();
    },
    destroy() {
      disposed = true;
      resize.disconnect();
      clearTimeout(resizeTimer);
      document.removeEventListener("click", switchMode);
      window.pulseRecovery.attach(null);
      system.removeEventListener("change", sync);
      alternate?.remove();
      map.remove();
      surface.remove();
    }
  };
}

export default function render(component) {
  const stage = component.parentElement.closest(".st-key-map_stage");
  if (!stage) return;
  // Streamlit calls cleanup before updating component data as well as on
  // unmount. Retain the map across those updates and release it on removal.
  try {
    if (stage.querySelector(":scope > .pulse-failure")) return;
    stage.pulseMap ??= mount(stage, component.data.initial);
    stage.pulseMap.update(component);
  } catch {
    stage.pulseMap?.destroy();
    stage.pulseMap = null;
    stage.querySelector(".pulse-map")?.remove();
    if (!stage.querySelector(".pulse-failure")) {
      window.pulseRecovery.notice("map", stage);
      component.setTriggerValue("fault", ["map"]);
    }
    return;
  }
  return () => queueMicrotask(() => {
    if (!stage.isConnected) stage.pulseMap?.destroy();
  });
}
