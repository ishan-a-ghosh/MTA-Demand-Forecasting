// Only fixed issue codes can cross the Streamlit bridge. Never relay a URL,
// exception string, browser stack, DOM content or the user's download.
(() => {
  if (window.pulseRecovery) return;
  const messages = {
    map: "The subway map is temporarily unavailable.",
    tiles: "Basemap incomplete.",
    chart: "The hourly chart is temporarily unavailable.",
    csv: "Unable to download station data.",
    module: "Part of the dashboard couldn’t load.",
    app: "Something went wrong. Please try again."
  };
  const sent = new Set(), pending = new Set();
  let bridge;
  function attach(callback) {
    bridge = callback;
    if (bridge && pending.size) {
      const issues = [...pending];
      pending.clear();
      bridge(issues);
    }
  }
  function notify(code) {
    document.dispatchEvent(new Event("pulse-interrupted"));
    if (Object.hasOwn(messages, code) && !sent.has(code)) {
      sent.add(code);
      if (bridge) bridge([code]);
      else pending.add(code);
    }
  }
  function notice(code, parent, retry) {
    const box = document.createElement("div");
    box.className = code === "tiles" ? "basemap-notice" : "pulse-failure";
    box.setAttribute("role", code === "tiles" ? "status" : "alert");
    box.textContent = messages[code] || messages.app;
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = retry ? (code === "csv" ? "Retry download" : "Retry map") : "Reload";
    button.onclick = () => {
      box.remove();
      if (retry) retry();
      else location.reload();
    };
    box.append(button);
    if (parent) parent.append(box);
    notify(code);
    return box;
  }
  function fallback(code) {
    if (!document.querySelector("body > .pulse-failure")) notice(code, document.body);
  }
  window.pulseRecovery = {notice, notify, attach};
  function download(button) {
    if (!button.isConnected) return;
    try {
      const bytes = Uint8Array.from(atob(button.dataset.csv), c => c.charCodeAt(0));
      const url = URL.createObjectURL(new Blob([bytes], {type: "text/csv;charset=utf-8"}));
      const link = document.createElement("a");
      link.download = button.dataset.file;
      link.href = url;
      document.body.append(link);
      try { link.click(); } finally {
        link.remove();
        setTimeout(() => URL.revokeObjectURL(url), 30000);
      }
    } catch {
      const footer = button.closest(".st-key-station_footer") || button.parentElement;
      if (!footer.querySelector(".pulse-failure")) notice("csv", footer, () => download(button));
    }
  }
  document.addEventListener("click", event => {
    const toggle = event.target.closest?.("#pulse-theme");
    if (toggle && !document.querySelector("[data-theme-control=active]")) {
      const root = document.documentElement;
      const mode = root.dataset.pulse === "dark" ? "light" : "dark";
      root.dataset.pulse = mode;
      toggle.title = mode === "dark" ? "Switch to light mode" : "Switch to dark mode";
      toggle.setAttribute("aria-label", toggle.title);
      try { localStorage.setItem("subway-pulse:theme", mode); } catch { /* Private browsing. */ }
    }
    const button = event.target.closest?.("button.station-csv");
    if (button && !button.disabled) download(button);
  });
  window.addEventListener("vite:preloadError", event => {
    // Vite rethrows this error into the nearest React boundary. Sanitise
    // the original error: cancelling it resolves the module to undefined.
    const error = event.payload;
    if (error instanceof Error) {
      error.name = "Unavailable";
      error.message = messages.module;
      error.stack = "";
    }
    notify("module");
  });
  window.addEventListener("unhandledrejection", event => {
    event.preventDefault();
    fallback("app");
  });
  window.addEventListener("error", event => {
    if (event instanceof ErrorEvent) {
      event.preventDefault();
      fallback("app");
    }
  });

  // React's own error boundary handles dynamic imports before window.onerror
  // can see them. Replace its diagnostic content before the next paint.
  const selector = '[data-testid="stException"],[data-testid="stDownloadButtonError"],[data-testid="stAlertContentError"]';
  function recover(node) {
    node = node.closest('[data-testid="stException"],[data-testid="stAlertContainer"]') || node;
    if (!node.isConnected || node.querySelector(".pulse-failure")) return;
    const code = node.closest(".st-key-map_stage") ? "map" :
      node.closest(".st-key-station_chart") ? "chart" :
      node.closest(".st-key-station_footer") ? "csv" : "module";
    node.className = "pulse-recovered";
    node.removeAttribute("role");
    node.replaceChildren(notice(code));
  }
  new MutationObserver(records => {
    for (const record of records) {
      for (const node of record.addedNodes) {
        if (node.nodeType !== Node.ELEMENT_NODE) continue;
        if (node.matches(selector)) recover(node);
        else node.querySelectorAll(selector).forEach(recover);
      }
    }
  }).observe(document.body, {subtree: true, childList: true});
  document.querySelectorAll(selector).forEach(recover);
})();
