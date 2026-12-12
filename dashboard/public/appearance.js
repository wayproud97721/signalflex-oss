// Resolve the stored preference before styles or React render.
(() => {
  const system = matchMedia("(prefers-color-scheme: dark)");
  const root = document.documentElement;
  const key = "signalflex.appearance";
  const normalize = (value) => ["dark", "light"].includes(value) ? value : "system";
  let preference = "system";
  try {
    preference = normalize(localStorage.getItem(key));
  } catch {}
  function update() {
    root.dataset.theme =
      preference === "system"
        ? system.matches
          ? "dark"
          : "light"
        : preference;
    root.dataset.appearance = preference;
    root.style.colorScheme = root.dataset.theme;
    window.dispatchEvent(new Event("appearancechange"));
  }
  window.setSignalFlexAppearance = (value) => {
    preference = normalize(value);
    try {
      localStorage.setItem(key, preference);
    } catch {}
    update();
  };
  window.addEventListener("storage", (event) => {
    if (event.key !== key && event.key !== null) return;
    preference = normalize(event.newValue);
    update();
  });
  system.addEventListener("change", update);
  update();
})();
