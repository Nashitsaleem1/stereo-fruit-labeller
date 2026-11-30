// Loaded in <head> so the saved light/dark choice applies before the page is drawn (no white flash).
(function () {
  var t = null;
  try { t = localStorage.getItem("lt-theme"); } catch (e) { /* private window: follow the system setting */ }
  if (t === "light" || t === "dark") document.documentElement.setAttribute("data-theme", t);
})();
