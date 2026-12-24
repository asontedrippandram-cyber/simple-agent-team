// Apply the saved appearance before the first paint. Changing it never reloads a view.
(() => {
  "use strict";
  const root = document.documentElement;
  const system = window.matchMedia("(prefers-color-scheme: dark)");
  const options = { skin: ["swifts", "warm"], theme: ["auto", "light", "dark"] };
  const current = {};

  function render() {
    root.dataset.skin = current.skin;
    root.dataset.theme = current.theme === "auto" ? (system.matches ? "dark" : "light") : current.theme;
    for (const input of document.querySelectorAll("#appearance input")) {
      input.checked = current[input.name] === input.value;
    }
  }

  function readPreferences() {
    for (const [name, choices] of Object.entries(options)) {
      let saved;
      try { saved = localStorage.getItem("duet-" + name); } catch (_) {}
      current[name] = choices.includes(saved) ? saved : choices[0];
    }
    render();
  }

  readPreferences();
  document.addEventListener("DOMContentLoaded", () => {
    render();
    document.getElementById("appearance").addEventListener("change", ({ target }) => {
      current[target.name] = target.value;
      render();
      try { localStorage.setItem("duet-" + target.name, target.value); } catch (_) {}
    });
  });
  system.addEventListener("change", () => {
    if (current.theme === "auto") render();
  });
  window.addEventListener("storage", (event) => {
    if (event.key === null || event.key === "duet-skin" || event.key === "duet-theme") readPreferences();
  });
})();
