// Errors in the page itself go to the tab Problems (routes/problem_routes.py). A plain script and loaded first, so it also
// hears it when one of the modules does not start.

(() => {
  const MOST = 10;
  const told = new Set();

  function tell(text, place, detail) {
    if (!text || told.size >= MOST || told.has(text + place)) return;
    told.add(text + place);
    fetch('/api/problems/page', {
      method: 'POST', credentials: 'same-origin', keepalive: true, headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text: text.slice(0, 2000), place: place.slice(0, 500), detail: detail.slice(0, 8000) }),
    }).catch(() => {});
  }

  window.addEventListener('error', event => {
    // The browser says this about its own work, and an extension is not ours.
    if (!event.message || event.message.startsWith('ResizeObserver') || !event.filename?.startsWith(window.location.origin)) return;
    tell(event.message, `${new URL(event.filename).pathname}:${event.lineno}`, event.error?.stack || '');
  });
  window.addEventListener('unhandledrejection', ({ reason }) => {
    const isOwn = reason instanceof Error && reason.stack?.includes(window.location.origin);
    // A request that was cut off by leaving the page or losing the network is no error of the page.
    if (!isOwn || reason.name === 'AbortError' || /failed to fetch|networkerror|load failed/i.test(reason.message)) return;
    tell(`${reason.name}: ${reason.message}`, window.location.pathname, reason.stack);
  });
})();
