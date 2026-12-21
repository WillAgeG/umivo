// The one-time address token, kept for this origin only. Cookies are host-scoped, not port-scoped, so another
// service on this machine would receive one; the token must never become ambient. The page strips it from the
// address and sends it in an Authorization header. URLs a browser loads itself (images, PDFs, EventSource, the UI
// bootstrap) get a short-lived path-scoped ticket, never the session token.
(() => {
  "use strict";
  const KEY = "umivoAuthToken";
  const params = new URLSearchParams(location.search);
  const given = params.get("token");
  const stored = () => {
    try { return localStorage.getItem(KEY) || sessionStorage.getItem(KEY) || ""; } catch { return ""; }
  };
  if (given) {
    try { localStorage.setItem(KEY, given); } catch { /* storage refused: keep it in memory */ }
    try { sessionStorage.setItem(KEY, given); } catch { /* storage refused: keep it in memory */ }
    params.delete("token");
    const query = params.toString();
    history.replaceState(null, "", location.pathname + (query ? `?${query}` : "") + location.hash);
  }
  const token = given || stored();
  const cloud = Boolean(document.querySelector('meta[name="umivo-cloud"]'));
  const preloaded = Boolean(document.querySelector('meta[name="umivo-bootstrap-ready"]'));
  window.umivoCloud = cloud;
  window.umivoAuthHeaders = () => (token ? { Authorization: `Bearer ${token}` } : {});
  // In cloud mode the server pre-injects a deferred bootstrap script with a scoped ticket (zero blocking XHR).
  // In local desktop/CLI mode, keep one local loopback ticket request before deferred state.js runs.
  if (!preloaded && (token || cloud)) {
    try {
      const request = new XMLHttpRequest();
      request.open("GET", "/api/ticket?scope=" + encodeURIComponent("/api/workbench/bootstrap.js"), false);
      if (token) request.setRequestHeader("Authorization", `Bearer ${token}`);
      request.send();
      const ticket = request.status === 200 ? (JSON.parse(request.responseText || "{}").ticket || "") : "";
      if (ticket) {
        document.write(`<script src="/api/workbench/bootstrap.js?ticket=${encodeURIComponent(ticket)}"><\/script>`);
      }
    } catch { /* the page still works without recovered UI state */ }
  }
})();
