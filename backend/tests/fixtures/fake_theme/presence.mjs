export function mountPresence(container, context) {
  const indicator = document.createElement("span");
  indicator.setAttribute("data-fake-presence", "1");
  indicator.setAttribute("data-presence-state", context.state);
  indicator.setAttribute("data-reduced-motion", String(Boolean(context.reducedMotion)));
  indicator.textContent = `SLOT:${context.state.toUpperCase()}`;
  indicator.style.display = "grid";
  indicator.style.placeItems = "center";
  indicator.style.width = "100%";
  indicator.style.height = "100%";
  indicator.style.borderRadius = "24px";
  indicator.style.background = "#00e5ff";
  indicator.style.color = "#111111";
  indicator.style.border = "3px solid #d4007a";
  indicator.style.fontWeight = "700";
  indicator.style.fontSize = "11px";
  container.replaceChildren(indicator);

  return {
    update(next) {
      indicator.setAttribute("data-presence-state", next.state);
      indicator.setAttribute("data-reduced-motion", String(Boolean(next.reducedMotion)));
      indicator.textContent = `SLOT:${next.state.toUpperCase()}`;
    },
    unmount() {
      container.replaceChildren();
    },
  };
}
