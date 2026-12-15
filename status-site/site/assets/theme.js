// Runs before first paint: apply the stored theme. No stored theme: the system setting.
try {
  var t = localStorage.getItem("fastz-theme");
  if (t === "light" || t === "dark") document.documentElement.dataset.theme = t;
} catch (e) { /* storage blocked: system setting */ }
