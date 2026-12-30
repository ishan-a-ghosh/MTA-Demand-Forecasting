// Runs in the dashboard document, before the map bundle or forecast is needed.
(() => {
  const root = document.documentElement;
  if (root.hasAttribute("data-pulse-started")) return;
  root.setAttribute("data-pulse-started", "");
  let theme;
  try { theme = localStorage.getItem("subway-pulse:theme"); } catch { /* Private browsing. */ }
  root.dataset.pulse = ["light", "dark"].includes(theme) ? theme :
    (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light");

  const reduced = matchMedia("(prefers-reduced-motion: reduce)");
  const screen = document.createElement("div");
  screen.id = "pulse-arrival";
  document.body.append(screen);
  const app = document.querySelector(".stApp");
  if (app) app.inert = true;

  let shown, train, status, progress = 0, ended = false, mapDeadline;
  const show = setTimeout(() => {
    // No SVG construction, movement or minimum display time on a fast load.
    shown = performance.now();
    screen.setAttribute("role", "progressbar");
    const scene = document.createElement("div");
    scene.className = "arrival-scene";
    const wordmark = document.createElement("div");
    wordmark.className = "arrival-wordmark";
    wordmark.textContent = "Subway Pulse";
    status = document.createElement("div");
    status.className = "arrival-status";
    scene.append(wordmark);
    scene.insertAdjacentHTML("beforeend", __R160__);
    scene.append(status);
    screen.append(scene);
    train = screen.querySelector(".r160");
    train.getBoundingClientRect(); // Commit the starting position beyond the clipping edge.
    move();
  }, 300);

  function move() {
    if (!train) return;
    const message = !document.querySelector(".brand") ? "Preparing Subway Pulse…" :
      !document.querySelector(".readings") ? "Loading station forecasts…" :
      !document.querySelector(".pulse-map[data-basemap='ready']") ? "Loading subway map…" :
      progress < 100 ? "Preparing station details…" : "";
    if (status.textContent !== message) status.textContent = message;
    screen.setAttribute("aria-label", message || "Subway Pulse ready");
    screen.setAttribute("aria-valuenow", progress);
    train.style.transform = "translateX(" + (progress - 100) + "%)";
  }

  // Read the browser's actual CSS transitions. No guessed animation completion timers.
  function settled(element) {
    return Promise.allSettled(element.getAnimations().map(animation => animation.finished));
  }

  function remove() {
    screen.remove();
    if (app) app.inert = false;
  }

  async function finish(success) {
    if (ended) return;
    ended = true;
    observer.disconnect();
    document.removeEventListener("pulse-interrupted", interrupted);
    clearTimeout(show);
    clearTimeout(mapDeadline);
    clearTimeout(deadline);
    try {
      if (!train || reduced.matches || document.hidden) return;
      const quick = performance.now() - shown < 500;
      if (success) {
        screen.classList.add(quick ? "quick-stop" : "arriving");
        move();
        await settled(train);
        screen.classList.add("doors-open");
        await settled(screen.querySelector(".door-left"));
      }
      screen.classList.add("depart");
      await settled(screen);
    } finally {
      remove();
    }
  }

  // Each weight is earned by a completed operation. The active map publishes
  // its own progress; the optional second theme is never on the critical path.
  const milestones = [
    [6, "#pulse-arrival"],                           // Initial HTML, theme and train delivered
    [4, ".st-key-masthead .brand"],                  // Python imports finished
    [16, ".station-title"],                          // Stations and network snapshot resolved
    [14, ".readings"],                               // Selected station forecast computed
    [5, ".st-key-station_footer :is(.station-csv,[data-testid=stDownloadButton])"],
    [12, ".st-key-station_chart .barlayer .point path"],
    [8, ".pulse-stops .ring[cx]"],
  ];
  function inspect() {
    const map = document.querySelector(".pulse-map");
    if (map?.dataset.basemap === "failed" || document.querySelector(
      '.service-note.block,.pulse-failure,.empty-chart,' +
      '[data-testid="stException"], [data-testid="stAlert"], [data-testid="stError"]'
    )) return finish(false);
    const completed = milestones.reduce((n, [points, selector]) =>
      n + (document.querySelector(selector) ? points : 0), 0);
    // The final eight points require the active map's first fully painted frame.
    const mapPoints = map?.dataset.basemap === "ready" ? 35 :
      map?.dataset.basemap === "style" ? 7 + Math.floor(20 * Number(map.dataset.tiles || 0)) : 0;
    const next = completed + mapPoints;
    if (next <= progress) return;
    // A slow map can keep earning credit, but a stalled one must release the UI.
    if (document.querySelector(".readings")) {
      clearTimeout(mapDeadline);
      mapDeadline = setTimeout(() => finish(false), 15000);
    }
    progress = next;
    if (progress === 100) return finish(true);
    move();
  }
  const observer = new MutationObserver(inspect);
  observer.observe(document.body, {childList: true, subtree: true, attributeFilter: ["data-basemap", "data-tiles"]});
  // A network timeout, disconnected session or missing script must never trap the user.
  const interrupted = () => finish(false);
  document.addEventListener("pulse-interrupted", interrupted);
  const deadline = setTimeout(() => finish(false), 45000);
  inspect();
})();
