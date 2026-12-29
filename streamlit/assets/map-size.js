// Send the available map area to the camera only when layout changes.
// Browsing the map or switching stations never triggers a new fit.
export default function ({ parentElement, setStateValue, data }) {
  const map = parentElement.closest(".st-key-map_stage");
  if (!map) return;
  let timer;
  const observer = new ResizeObserver(([entry]) => {
    clearTimeout(timer);
    const { width, height } = entry.contentRect;
    const size = [Math.round(width), Math.round(height)];
    if (width < 200 || height < 200 || size.toString() === data.toString()) return;
    timer = setTimeout(() => setStateValue("size", size), 160);
  });
  observer.observe(map);
  return () => {
    clearTimeout(timer);
    observer.disconnect();
  };
}
