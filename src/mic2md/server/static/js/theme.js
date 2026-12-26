// Light, dark or auto (as the computer). Not a module: it runs before the page is drawn, or a dark
// page would flash white. The choice is kept in this browser.
{
  const KEY = "mic2md-theme";
  const THEMES = ["light", "dark"];
  let chosen = null;

  const apply = (theme) => {
    chosen = THEMES.includes(theme) ? theme : null;
    if (chosen) document.documentElement.dataset.theme = chosen;
    else delete document.documentElement.dataset.theme;
  };
  try {
    apply(localStorage.getItem(KEY));
  } catch {
    // no storage: as the computer
  }

  globalThis.theme = {
    /** "light", "dark" or null for auto. */
    get: () => chosen,
    set(theme) {
      apply(theme);
      try {
        if (chosen) localStorage.setItem(KEY, chosen);
        else localStorage.removeItem(KEY);
      } catch {
        // the choice then lasts until the page is closed
      }
    },
  };
  addEventListener("storage", (event) => {
    if (event.key !== KEY && event.key !== null) return;
    apply(event.newValue); // chosen in another tab
    dispatchEvent(new Event("mic2md:theme"));
  });
}
