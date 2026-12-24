// The links work without JS. Tell other tabs to clear the old user's view
// only after the server has confirmed the browser has no portal cookie.
if (typeof BroadcastChannel === "function") {
    const tabs = new BroadcastChannel("texgroup-portal");
    tabs.postMessage(null);
    tabs.close();
}
