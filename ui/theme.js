"use strict";
// Resolve the saved palette before the first paint, including on a WebView reload.
const gcxTheme = (() => {
  const system = matchMedia("(prefers-color-scheme: dark)");
  const choices = ["graphite", "cloud", "midnight", "pine", "paper", "system"];
  const valid = value => choices.includes(value) ? value : "graphite";
  let choice = valid(localStorage.getItem("gcxTheme"));
  function apply(notify) {
    document.documentElement.dataset.theme = choice === "system"
      ? (system.matches ? "graphite" : "cloud") : choice;
    if (notify) window.dispatchEvent(new Event("gcx-theme-change"));
  }
  apply(false);
  system.addEventListener("change", () => { if (choice === "system") apply(true); });
  window.addEventListener("storage", e => {
    if (e.key === "gcxTheme" || e.key === null) {
      choice = valid(e.newValue);
      apply(true);
    }
  });
  return {
    choices,
    get choice() { return choice; },
    get frame() { return getComputedStyle(document.documentElement).getPropertyValue("--bg").trim(); },
    get trayColors() {
      const css = getComputedStyle(document.documentElement);
      return ["panel","fg","sub","link","danger","border","active"]
        .map(name => css.getPropertyValue("--"+name).trim()).join(" ");
    },
    select(value) {
      choice = valid(value);
      localStorage.setItem("gcxTheme", choice);
      apply(true);
    }
  };
})();
