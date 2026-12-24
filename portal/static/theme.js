// Set the palette before the first stylesheet paints.
(() => {
    const key = "texgroup.theme";
    const system = window.matchMedia("(prefers-color-scheme: dark)");
    let mode = "auto";
    function display(value) {
        mode = value === "light" || value === "dark" ? value : "auto";
        document.documentElement.dataset.theme = mode === "auto" ? (system.matches ? "dark" : "light") : mode;
        for (const control of document.querySelectorAll(".theme-select")) control.value = mode;
    }
    try { display(localStorage.getItem(key)); } catch { display("auto"); }
    system.addEventListener("change", () => display(mode));
    window.addEventListener("storage", event => {
        if (event.key === key) display(event.newValue);
    });
    window.portalTheme = {
        get mode() { return mode; },
        set(value) {
            display(value);
            try { localStorage.setItem(key, mode); } catch { /* Session-only preference. */ }
        }
    };
})();
