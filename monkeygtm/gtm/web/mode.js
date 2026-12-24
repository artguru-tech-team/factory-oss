// Light or dark before the first paint: the owner's pick (the sidebar switch), else Windows' setting.
// A plain script file (not a module, not inline): it runs before the page draws, and the server's CSP blocks inline scripts.
(function () {
  var d = document.documentElement, m = null;
  try { m = localStorage.getItem("gtm.mode"); } catch (e) {}
  if (m !== "light" && m !== "dark") m = window.matchMedia && window.matchMedia("(prefers-color-scheme: light)").matches ? "light" : "dark";
  d.dataset.theme = "monkey"; d.dataset.mode = m;
})();
