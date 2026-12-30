// Only this display component and its Streamlit fragment receive appearance
// changes. Neither a forecast nor a request for weather is part of that path.
const preference = "subway-pulse:theme";
const system = matchMedia("(prefers-color-scheme: dark)");
const root = document.documentElement;
let override;
try {
  const saved = localStorage.getItem(preference);
  if (saved === "light" || saved === "dark") override = saved;
} catch { /* Storage may be disabled inside an embedded preview. */ }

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

// Mapbox keeps the old canvas visible until the new CARTO style arrives.
// Hide just that base layer during the swap. Station layers and camera stay put.
function changeBasemap(map, mode) {
  if (!window.PerformanceObserver?.supportedEntryTypes?.includes("resource")) return;
  const style = mode === "dark" ? "dark-matter" : "positron";
  const since = performance.now() - 250;
  map.dataset.loadingStyle = style;
  const reveal = () => {
    observer.disconnect();
    clearTimeout(fallback);
    if (map.dataset.loadingStyle === style) delete map.dataset.loadingStyle;
  };
  const observer = new PerformanceObserver(entries => {
    if (entries.getEntries().some(entry =>
      entry.responseEnd >= since && entry.name.endsWith("/" + style + "-gl-style/style.json")
    )) {
      observer.disconnect();
      requestAnimationFrame(() => requestAnimationFrame(reveal));
    }
  });
  // Some browsers suppress cross-origin timing entries. Never strand the map.
  const fallback = setTimeout(reveal, 2500);
  observer.observe({ type: "resource", buffered: true });
}

export default function ({ parentElement, setStateValue, data }) {
  const map = parentElement.closest(".st-key-map_stage");
  const toggle = document.getElementById("pulse-theme");
  if (!map || !toggle) return;
  const desired = () => override || (system.matches ? "dark" : "light");
  const sync = () => {
    if (desired() !== data.scheme) setStateValue("scheme", desired());
  };

  // Commit the chrome with the corresponding map and chart, never earlier.
  const previous = root.dataset.pulse;
  root.dataset.pulse = data.scheme;
  const action = data.scheme === "dark" ? "Switch to light mode" : "Switch to dark mode";
  toggle.title = action;
  toggle.setAttribute("aria-label", action);
  if (previous && previous !== data.scheme) {
    changeBasemap(map, data.scheme);
    if (override) selectNativeTheme(data.scheme, toggle);
  }

  function switchMode() {
    override = data.scheme === "dark" ? "light" : "dark";
    try { localStorage.setItem(preference, override); } catch { /* Keep in memory. */ }
    sync();
  }
  toggle.addEventListener("click", switchMode);
  system.addEventListener("change", sync);
  sync();

  let timer;
  const observer = new ResizeObserver(([entry]) => {
    clearTimeout(timer);
    const { width, height } = entry.contentRect;
    const size = [Math.round(width), Math.round(height)];
    if (width < 200 || height < 200 || size.toString() === data.size.toString()) return;
    timer = setTimeout(() => setStateValue("size", size), 160);
  });
  observer.observe(map);
  return () => {
    clearTimeout(timer);
    observer.disconnect();
    toggle.removeEventListener("click", switchMode);
    system.removeEventListener("change", sync);
  };
}
