// The page of `umivo web` and of the desktop app. No dependencies: it talks to server.py with fetch and one
// EventSource per open session, and draws what control.py reports. md.js turns text into markup.
"use strict";

const $ = (id) => document.getElementById(id);
const el = (tag, cls, text) => {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text !== undefined) node.textContent = text;
  return node;
};
const ICONS = {
  toolkit: "M3 8h18v12H3zM8 8V4h8v4M3 13h18M10 12v3h4v-3",
  menu: "M4 7h16M4 12h16M4 17h16", more: "M5 12h.01M12 12h.01M19 12h.01", send: "M12 19V5M5 12l7-7 7 7",
  moreVertical: "M12 5h.01M12 12h.01M12 19h.01", overview: "M5 4h14v16H5zM8 8h8M8 12h8M8 16h5",
  stop: "M8.5 8.5h7v7h-7z", close: "M6 6l12 12M18 6L6 18", check: "M5 12.5l4.5 4.5L19 7.5",
  plus: "M12 5v14M5 12h14", minus: "M5 12h14", download: "M12 4v11M7.5 11.5L12 16l4.5-4.5M5 19.5h14",
  search: "M17.5 11a6.5 6.5 0 1 1-13 0 6.5 6.5 0 0 1 13 0zM20 20l-4.4-4.4",
  chev: "M9 6l6 6-6 6", down: "M7 10l5 5 5-5", up: "M7 14l5-5 5 5", back: "M15 6l-6 6 6 6",
  external: "M14 4h6v6M20 4l-9 9M18 14v6H4V6h6",
  phone: "M8.5 3h7A1.5 1.5 0 0 1 17 4.5v15a1.5 1.5 0 0 1-1.5 1.5h-7A1.5 1.5 0 0 1 7 19.5v-15A1.5 1.5 0 0 1 8.5 3z"
    + "M11 18h2",
  monitor: "M4 5h16v11H4zM9 20h6M12 16v4",
  sun: "M12 16a4 4 0 1 0 0-8 4 4 0 0 0 0 8zM12 2.5v2M12 19.5v2M4.6 4.6L6 6M18 18l1.4 1.4M2.5 12h2M19.5 12h2"
    + "M4.6 19.4L6 18M18 6l1.4-1.4",
  moon: "M20 14.5A8 8 0 0 1 9.5 4a8 8 0 1 0 10.5 10.5z",
  globe: "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18zM3.5 9h17M3.5 15h17M12 3c2.4 2.5 3.6 5.5 3.6 9s-1.2 6.5-3.6 9"
    + "c-2.4-2.5-3.6-5.5-3.6-9S9.6 5.5 12 3z",
  trash: "M4 7h16M10 11v6M14 11v6M6 7l1 13h10l1-13M9 7V4h6v3",
  pencil: "M4 20l4.5-1 10-10a2.1 2.1 0 0 0-3-3l-10 10L4 20zM14 7l3 3",
  copy: "M9 9h10v10H9zM5 15V5h10",
  rewind: "M4.5 9.5A8 8 0 1 1 6 16.5M4 4.5v5h5",
  branch: "M6 4v10M6 20a2.5 2.5 0 1 0 0-5 2.5 2.5 0 0 0 0 5zM18 9.5a2.5 2.5 0 1 0 0-5 2.5 2.5 0 0 0 0 5zM18 9.5c0 5-6 4-11 7",
  pin: "M9 4h6M10 4v5.5L7 13h10l-3-3.5V4M12 13v7",
  side: "M4 5h16v14H4zM9.5 5v14",
  file: "M7 3h7l4 4v14H7zM14 3v4h4",
  folder: "M3 7V5h6l2 2h10v13H3z", folderOpen: "M3 20V5h6l2 2h8v3M3 20l3-10h15l-3 10z",
  "folder-plus": "M3 7V5h6l2 2h10v13H3zM12 10.5v4M10 12.5h4", refresh: "M20 5v5h-5M20 10a8 8 0 1 0-1 7",
  terminal: "M3 5h18v14H3zM6 9l3 3-3 3M12 15h5",
  play: "M8 5.5v13l10.5-6.5z", panel: "M4 5h16v14H4zM14.5 5v14", code: "M8.5 7.5L4 12l4.5 4.5M15.5 7.5L20 12l-4.5 4.5",
  gitbranch: "M6.5 3.5v10.5M6.5 20.5a2.5 2.5 0 1 0 0-5 2.5 2.5 0 0 0 0 5zM17.5 8.5a2.5 2.5 0 1 0 0-5 2.5 2.5 0 0 0 0 5z"
    + "M17.5 8.5a8.5 8.5 0 0 1-8.6 8.4",
  gear: "M10.2 5.3L10.6 2.9h2.8l.4 2.4L15.5 6l1.9-1.4 2 2L18 8.5l.7 1.7 2.4.4v2.8l-2.4.4-.7 1.7 1.4 1.9-2 2L15.5 18"
    + "l-1.7.7-.4 2.4h-2.8l-.4-2.4L8.5 18l-1.9 1.4-2-2L6 15.5l-.7-1.7-2.4-.4v-2.8l2.4-.4.7-1.7-1.4-1.9 2-2L8.5 6z"
    + "M15 12a3 3 0 1 1-6 0 3 3 0 0 1 6 0z",
  star: "M12 3.8l2.5 5.1 5.6.8-4.05 3.95.95 5.6L12 16.6l-5 2.65.95-5.6L3.9 9.7l5.6-.8z",
  git: "M12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6zM3 12h6M15 12h6",
  inbox: "M4 13h4.5l1.5 2.5h4l1.5-2.5H20M4 13l2.5-8h11L20 13v6H4z",
  activity: "M3 12h4l3-7 4 14 3-7h4",
  prompt: "M5 7.5l4.5 4.5L5 16.5M12 17h7", columns: "M4 5h16v14H4zM12 5v14",
  wrap: "M4 6h16M4 12h12.5a3 3 0 0 1 0 6H13M15 16l-2 2 2 2M4 18h5",
  checkCircle: "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18zM8.5 12.5l2.5 2.5 4.5-5",
  compose: "M12 5H6a2 2 0 0 0-2 2v11a2 2 0 0 0 2 2h11a2 2 0 0 0 2-2v-6M18.5 3.5a2.1 2.1 0 0 1 3 3L12 16l-4 1 1-4 9.5-9.5z",
};
const icon = (name) => {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("class", "i");
  svg.setAttribute("aria-hidden", "true");
  const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
  path.setAttribute("d", ICONS[name]);
  if (name === "more" || name === "moreVertical") path.setAttribute("stroke-width", "2.6");
  svg.append(path);
  return svg;
};
const iconBtn = (name, label, action, cls = "icon", title = label) => {
  const b = el("button", cls);
  b.type = "button";
  if (title) b.title = title;
  if (label) b.setAttribute("aria-label", label);
  b.append(icon(name));
  if (action) b.addEventListener("click", action);
  return b;
};
const svgSpan = (markup) => {
  const w = el("span");
  w.innerHTML = markup;
  return w.firstChild;
};
// Activity's trace, and the logo's colours it takes while something works: drawn twice over its width, mirrored,
// and slid along by that much so the loop has no seam
const activityGlyph = () => {
  const ns = "http://www.w3.org/2000/svg", svg = icon("activity");
  const node = (name, attrs) => {
    const n = document.createElementNS(ns, name);
    for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v);
    return n;
  };
  const grad = node("linearGradient", { id: "activity-flow", gradientUnits: "userSpaceOnUse", spreadMethod: "reflect",
                                        x1: "3", y1: "0", x2: "21", y2: "0" });
  const colors = ["#ffc42e", "#ff8a2a", "#ff4a4a", "#ff4d8d", "#d43dd0", "#7a4dff", "#3a78ff", "#22c3f3"];
  colors.forEach((c, n) => grad.append(node("stop", { offset: String(n / (colors.length - 1)), "stop-color": c })));
  if (!matchMedia("(prefers-reduced-motion: reduce)").matches) {
    grad.append(node("animateTransform", { attributeName: "gradientTransform", type: "translate", from: "0 0",
                                           to: "36 0", dur: "4s", repeatCount: "indefinite" }));
  }
  const defs = node("defs", {});
  defs.append(grad);
  svg.prepend(defs);
  return svg;
};
const desktop = window.umivoDesktop || null;
const MOD = /Mac|iPhone|iPad/.test(navigator.platform) ? "⌘" : "Ctrl+";
const view = {
  cwd: undefined, overview: null, session: null, state: null, stream: null, text: null, tool: null, tools: [],
  group: null, pendingRender: false, paced: new Set(), waiting: [], images: [], turnStart: 0,
  workDescription: "", filter: "",
  editing: null, popupItems: [], popupAt: 0, popupPick: null, drawer: null,
  userMessages: new Set(), sending: false, diag: [], sent: [], files: [], commands: [], projectsShown: 0,
  busyIds: null, changes: null, retry: null, retryTimer: null, callNodes: new Set(), assetTicket: "",
  assetTimer: null,
};
// What only this browser needs to remember (which projects are folded): gone in a private window, and that is fine.
const recall = (key, fallback) => {
  try { return JSON.parse(localStorage.getItem(key)) ?? fallback; } catch { return fallback; }
};
const keep = (key, value) => { try { localStorage.setItem(key, JSON.stringify(value)); } catch { /* not kept */ } };
view.folded = new Set(recall("folded", []));
view.sectionsFolded = new Set(recall("sectionsFolded", []));   // Pinned, Conversations or Projects, folded
view.shown = new Map();                               // sessions listed for a project, once more were asked for
view.next = recall("next", null);                     // the model and effort picked before there is a session

// One fetch's answer, as api() and the group fetches both read one: a 401/403 is the page outliving its server
// (STALE), anything else not-ok raises the server's message. The group fetches share this so they cannot show
// "The request failed." where api() would say the page is stale. Not named "answer": tests assign that global.
const readResponse = async (response) => {
  const data = await response.json().catch(() => ({ error: `The server answered ${response.status}.` }));
  if (window.umivoCloud && response.status === 401) {
    window.location.replace("/");
    throw Object.assign(new Error("Требуется вход в аккаунт Umivo."), { code: "unauthenticated" });
  }
  if (response.status === 401 || response.status === 403) throw Object.assign(new Error(STALE), { code: "stale" });
  if (!response.ok) {
    throw Object.assign(new Error(data.error || "The request failed."), data, { httpStatus: response.status });
  }
  return data;
};

async function api(path, body) {
  const headers = { ...window.umivoAuthHeaders() };
  if (body !== undefined) headers["Content-Type"] = "application/json";
  const options = body === undefined ? { headers } : { method: "POST", headers, body: JSON.stringify(body) };
  let response;
  try {
    response = await fetch(path, options);
  } catch {                                           // the browser's "Failed to fetch" says nothing to act on
    throw Object.assign(new Error(GONE), { code: "gone" });
  }
  return readResponse(response);
}
const GONE = "Umivo's local server cannot be reached. Restart the app or check if the service is running. What you typed is kept.";
const STALE = "This page is from a server that has since restarted. Open the address `umivo web` printed "
  + "(running it again prints it); what you typed is kept.";
const at = (path) => `/api/sessions/${view.session}/${path}`;
const withTicket = (path, ticket) => `${path}${path.includes("?") ? "&" : "?"}ticket=${encodeURIComponent(ticket)}`;
const authURL = (path) => {
  if (!view.assetTicket) throw new Error("This conversation has no asset ticket; reopen it.");
  return withTicket(path, view.assetTicket);
};
const scheduleAssetTicket = (id, expiresIn) => {
  clearTimeout(view.assetTimer);
  view.assetTimer = null;
  if (!(Number(expiresIn) > 0)) return;
  view.assetTimer = setTimeout(() => { if (view.session === id) void refreshAssetTicket(id); },
                               Math.max(250, Number(expiresIn) * 500));
};
// The ticket the page holds is given more time, not replaced: the URLs already built with it (an image not loaded
// yet, the event stream when it reconnects) carry it, and a new one would leave them refused once the old ran out.
const refreshAssetTicket = async (id) => {
  const held = view.assetTicket, load = sessionLoad;
  const current = () => view.session === id && load === sessionLoad;
  try {
    const scope = encodeURIComponent(`/api/sessions/${id}/`);
    const data = await api(`/api/ticket?scope=${scope}&held=${encodeURIComponent(held)}`);
    if (!current()) return;
    view.assetTicket = data.ticket;
    scheduleAssetTicket(id, data.expires_in);
    // It had run out all the same (the computer slept past it): what the page built with it is refused now, so
    // the session is loaded again, as it is after a lost connection.
    if (data.ticket !== held) guard(openSession)(id);
  } catch {
    if (current()) view.assetTimer = setTimeout(() => { void refreshAssetTicket(id); }, 30000);
  }
};
const exportSession = async (id, format = "") => {
  try {
    const blob = await fetchBlob(`/api/sessions/${id}/export${format ? `?format=${format}` : ""}`);
    saveBlob(blob, `umivo-${id}.${format || "html"}`);
  } catch (err) {
    notice(err.message);
  }
};
const downloadFile = async (sid, path, name) => {
  try {
    saveBlob(await fetchBlob(`/api/sessions/${sid}/download?path=${encodeURIComponent(path)}`), name);
  } catch (err) {
    notice(err.message);
  }
};
const downloadPicture = async (entry) => {
  if (!entry) return;
  if (entry.path && entry.sid) {
    await downloadFile(entry.sid, entry.path, entry.filename || baseName(entry.path));
    return;
  }
  const url = String(entry.url || "");
  if (!url) return;
  const withExt = (rawName, mime) => {
    const base = String(rawName || "image").trim() || "image";
    if (/\.[a-z0-9]{2,5}$/i.test(base)) return base;
    const ext = String(mime || "png").split("/").pop().replace("jpeg", "jpg").replace(/[^a-z0-9]/gi, "") || "png";
    return `${base}.${ext}`;
  };
  if (url.startsWith("data:") || url.startsWith("blob:")) {
    const mime = url.startsWith("data:") ? (url.slice(5).split(/[;,]/, 1)[0] || "image/png") : "image/png";
    triggerDownload(url, withExt(entry.filename || entry.title, mime));
    return;
  }
  try {
    const sameOrigin = url.startsWith("/") || url.startsWith(`${location.origin}/`);
    const response = await fetch(url, sameOrigin ? { headers: window.umivoAuthHeaders() } : undefined);
    if (!response.ok) throw new Error(`The server answered ${response.status}.`);
    const blob = await response.blob();
    saveBlob(blob, withExt(entry.filename || entry.title, blob.type));
  } catch {
    toast("Could not save this image.");
  }
};
const fetchBlob = async (path) => {
  let response;
  try {
    response = await fetch(path, { headers: window.umivoAuthHeaders() });
  } catch {
    throw Object.assign(new Error(GONE), { code: "gone" });
  }
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    throw Object.assign(new Error(data.error || `The server answered ${response.status}.`), data,
                          { httpStatus: response.status });
  }
  return response.blob();
};
const triggerDownload = (url, name) => {
  const a = el("a");
  a.href = url;
  a.download = name;
  document.body.append(a);
  a.click();
  a.remove();
};
const saveBlob = (blob, name) => {
  const url = URL.createObjectURL(blob);
  triggerDownload(url, name);
  setTimeout(() => URL.revokeObjectURL(url), 60000);
};
const locationBody = () => view.cwd === null ? { project: null } : { cwd: view.cwd };
const withCwd = (path) => view.cwd === undefined ? path
  : `${path}${path.includes("?") ? "&" : "?"}${view.cwd === null ? "no_project=1"
    : `cwd=${encodeURIComponent(view.cwd)}`}`;
// The other saved connections' model lists are fetched with fetch rather than api(): the panel's group requests
// must not be mistaken for the default list's (an upstream picker test holds every /api/models request it sees).
// Errors surface as the server's message, shown inline in the connection's group.
const fetchConnectionModels = async (id, refresh = false) => {
  let response;
  try {
    const suffix = refresh ? "&refresh=1" : "";
    response = await fetch(withCwd(`/api/models?connection=${encodeURIComponent(id)}${suffix}`),
                           { headers: window.umivoAuthHeaders() });
  } catch {
    throw Object.assign(new Error(GONE), { code: "gone" });
  }
  return readResponse(response);
};

// ---- small things -------------------------------------------------------------------------------------------------
const cap = (text) => text.charAt(0).toUpperCase() + text.slice(1);

// A popover shares the browser's top layer with modal dialogs; z-index alone cannot put a notice above them.
const toastHost = $("toasts");
let toastObserver = null;
function placeToasts() {
  const host = toastHost;
  const parent = host.childElementCount
    ? [...document.querySelectorAll("dialog[open]")].at(-1) || document.body : document.body;
  const popover = typeof host.showPopover === "function";
  if (popover) host.setAttribute("popover", "manual");
  if (host.parentElement !== parent || !host.childElementCount) {
    if (popover && host.matches(":popover-open")) host.hidePopover();
    if (host.parentElement !== parent) parent.append(host);
  }
  // Keeping the host inside the active dialog also keeps Undo buttons out of the modal's inert subtree.
  if (popover && host.childElementCount && !host.matches(":popover-open")) host.showPopover();
}

// *mark* "done": a finished session's notice, led by the same check as its notification
function toast(text, action = null, mark = null) {
  const host = toastHost, node = el("div", "toast");
  if (mark === "done") {
    const badge = el("span", "toast-mark");
    badge.setAttribute("aria-hidden", "true");
    badge.append(icon("check"));
    node.append(badge);
  }
  node.append(el("span", "toast-message", cap(text)));
  let timer;
  const pause = () => clearTimeout(timer);
  const leave = () => {
    if (!node.isConnected) return;
    node.classList.add("out");
    setTimeout(() => node.remove(), 200);
  };
  const arm = () => { pause(); timer = setTimeout(leave, action ? 6000 : 3000); };
  node.addEventListener("pointerenter", pause);
  node.addEventListener("pointerleave", arm);
  node.addEventListener("focusin", pause);
  node.addEventListener("focusout", (event) => { if (!node.contains(event.relatedTarget)) arm(); });
  if (action) {
    const button = el("button", "", action[0]);
    button.type = "button";
    button.addEventListener("click", () => { pause(); node.remove(); action[1](); });
    node.append(button);
  }
  if (!toastObserver) {
    toastObserver = new MutationObserver((records) => {
      let dirty = false;
      for (const r of records) {
        if (r.target === host || r.target instanceof HTMLDialogElement) { dirty = true; continue; }
        for (const n of r.addedNodes) {
          if (n instanceof HTMLDialogElement) {
            toastObserver.observe(n, { attributes: true, attributeFilter: ["open"] });
            dirty = true;
          }
        }
        if (!dirty) {
          for (const n of r.removedNodes) if (n instanceof HTMLDialogElement) { dirty = true; break; }
        }
      }
      if (dirty) placeToasts();
    });
    toastObserver.observe(document.body, { childList: true });
    toastObserver.observe(host, { childList: true });
    for (const child of document.body.children) {
      if (child instanceof HTMLDialogElement) toastObserver.observe(child, { attributes: true, attributeFilter: ["open"] });
    }
  }
  host.append(node);
  placeToasts();
  arm();
  return node;
}

// For a screen reader: said once, politely (the conversation itself is not a live region, or every word of a
// streaming reply would be read out as it comes).
function announce(text) {
  const box = $("announce");
  box.textContent = "";
  setTimeout(() => { box.textContent = text; }, 50);
}

function recordDiag(where, detail) {
  view.diag.push({ at: new Date().toISOString(), where, detail: String(detail || "").slice(0, 500) });
  if (view.diag.length > 30) view.diag.shift();
}

function notice(text, { copyDiag = false } = {}) {
  const box = $("notice");
  box.replaceChildren();
  if (!text) { box.hidden = true; return; }
  box.append(el("span", "", text));
  const close = el("button", "icon close", "✕");
  close.type = "button";
  close.setAttribute("aria-label", "Dismiss");
  close.addEventListener("click", () => { notice(""); input.focus(); });
  if (copyDiag && view.diag.length) {
    const btn = el("button", "btn", "Copy diagnostics");
    btn.type = "button";
    btn.style.marginLeft = "10px";
    btn.addEventListener("click", () => {
      const payload = { version: view.overview?.version, platform: desktop?.platform || "web",
                        session: view.session, errors: view.diag };
      copy(JSON.stringify(payload, null, 2), "diagnostics copied");
    });
    box.append(btn);
  }
  box.append(close);
  box.hidden = false;
}

const guard = (fn, scoped = false) => async (...args) => {
  const load = sessionLoad;
  try {
    return await fn(...args);
  } catch (err) {
    recordDiag("ui", err?.stack || err?.message || err);
    if (!scoped || load === sessionLoad) {
      notice(err?.message || "Something went wrong.", { copyDiag: !(err && err.code) });
    }
    return undefined;
  }
};

window.addEventListener("error", (event) => {
  recordDiag("error", event.error?.stack || event.message);
  notice(`Unexpected interface error: ${event.message || "unknown"}`, { copyDiag: true });
});
// A site icon that does not load (offline, blocked, no icon) becomes the local globe, now and in later renders.
document.addEventListener("error", (event) => {
  const img = event.target;
  if (!(img instanceof HTMLImageElement) || !img.classList.contains("web-favicon")) return;
  faviconFailed.add(img.dataset.host);
  img.outerHTML = glyph("globe", "i web-icon");
}, true);
window.addEventListener("unhandledrejection", (event) => {
  const msg = event.reason?.message || String(event.reason || "unhandled promise rejection");
  recordDiag("rejection", event.reason?.stack || msg);
  notice(`Unexpected error: ${msg}`, { copyDiag: true });
});

async function copy(text, said = "copied", button = null) {
  try {
    await navigator.clipboard.writeText(text);
    if (button) {
      if (!button._copyOriginal) button._copyOriginal = [button.innerHTML, button.title,
                                                        button.getAttribute("aria-label")];
      clearTimeout(button._copyTimer);
      button.replaceChildren(icon("check"));
      button.classList.add("copied");
      button.title = "Copied";
      button.setAttribute("aria-label", "Copied");
      button._copyTimer = setTimeout(() => {
        const [html, title, label] = button._copyOriginal;
        button.innerHTML = html;
        button.title = title;
        if (label === null) button.removeAttribute("aria-label"); else button.setAttribute("aria-label", label);
        button.classList.remove("copied");
        button._copyOriginal = null;
      }, 1600);
      announce(said);
    } else toast(said);
  } catch {
    toast("could not reach the clipboard");
  }
}

const tokens = (n) => n >= 1e6 ? `${(n / 1e6).toFixed(1)}M` : n >= 1000 ? `${(n / 1000).toFixed(n >= 1e5 ? 0 : 1)}K`
  : String(n || 0);
const isWinPath = (p) => /^(?:[a-zA-Z]:(?:[\\/]|$)|\\\\)/.test(String(p || ""));
const pathSep = (p) => isWinPath(p) ? "\\" : "/";
const joinPath = (base, ...parts) => {
  const win = isWinPath(base), sep = win ? "\\" : "/";
  const head = String(base || "").replace(win ? /[\\/]+$/ : /\/+$/, "");
  const tail = parts.flatMap((p) => String(p || "").split(win ? /[\\/]/ : "/").filter(Boolean));
  if (!tail.length) return /^[a-zA-Z]:$/.test(head) ? head + sep : head || sep;
  return head ? `${head}${sep}${tail.join(sep)}` : `${sep}${tail.join(sep)}`;
};
const normPath = (p) => {
  const s = String(p || "");
  if (isWinPath(s)) return s.replace(/\\/g, "/").replace(/\/+$/, "").toLowerCase();
  return s.replace(/\/+$/, "") || (s.startsWith("/") ? "/" : "");
};
const pathInside = (p, root) => {
  const a = normPath(p), b = normPath(root);
  return Boolean(b) && (b === "/" ? a.startsWith("/") : a === b || a.startsWith(b + "/"));
};
const short = (path) => {
  if (path === null) return "No project";
  const sandbox = view.overview?.sandbox_root;
  if (sandbox && pathInside(path, sandbox)) {
    const trimmed = sandbox.replace(/\/+$/, "");
    const rel = path.slice(trimmed.length).replace(/^\/+/, "");
    return rel ? `Облако / ${rel}` : "Облако / workspace";
  }
  const cloudMatch = /^\/srv\/umivo\/(?:workspaces|umivo|freehand)\/users\/[^/]+\/(.+)$/.exec(String(path));
  if (cloudMatch) return `Облако / ${cloudMatch[1]}`;
  const home = view.overview?.home;
  if (!home || !pathInside(path, home)) return path;
  const trimmed = home.replace(isWinPath(home) ? /[\\/]+$/ : /\/+$/, "");
  return "~" + path.slice(trimmed.length);
};
const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;

function duration(s) {
  s = Math.round(s);
  return s >= 3600 ? `${Math.floor(s / 3600)}h ${Math.floor((s % 3600) / 60)}m`
    : s >= 60 ? `${Math.floor(s / 60)}m ${s % 60}s` : `${s}s`;
}

const when = (ts) => {
  const s = Math.max(Date.now() / 1000 - ts, 0);
  return s < 90 ? "now" : s < 3600 ? `${Math.round(s / 60)}m` : s < 86400 ? `${Math.round(s / 3600)}h`
    : s < 7 * 86400 ? `${Math.round(s / 86400)}d`
      : new Date(ts * 1000).toLocaleDateString(document.documentElement.lang || undefined, { month: "short", day: "numeric" });
};
const baseName = (path) => {
  const s = String(path || "");
  return s.split(isWinPath(s) ? /[\\/]/ : "/").filter(Boolean).pop() || "/";
};
// "none" is thinking off; a model that only turns thinking on or off is offered ["none", "high"]: off and on.
const effortName = (effort, offered) => (effort === "none" ? "Off"
  : effort === "high" && offered?.length === 2 && offered[0] === "none" ? "On"
  : ({ xhigh: "Extra high" })[effort] || cap(effort));
// The levels in order, as the server has them (session.fit_effort): the nearest offered one, a higher one on a tie,
// and thinking is never turned off in place of a level.
const LEVELS = ["none", "low", "medium", "high", "xhigh", "max"];
function fitEffort(effort, offered) {
  if (!offered?.length || offered.includes(effort)) return effort;
  const at = LEVELS.includes(effort) ? LEVELS.indexOf(effort) : LEVELS.indexOf("high");
  const on = offered.filter((e) => e !== "none"), choices = on.length ? on : offered;
  const far = (e) => Math.abs(LEVELS.indexOf(e) - at);
  return choices.reduce((best, e) => (far(e) < far(best) || (far(e) === far(best)
    && LEVELS.indexOf(e) > LEVELS.indexOf(best)) ? e : best));
}

function syncThemeColor() {
  const meta = document.querySelector('meta[name="theme-color"]');
  if (!meta) return;
  const t = document.documentElement.dataset.theme;
  const dark = t ? t === "dark" : matchMedia("(prefers-color-scheme: dark)").matches;
  meta.content = dark ? "#0f0f11" : "#ffffff";
}

function applyTheme(theme = "dark") {
  if (theme === "light" || theme === "dark") document.documentElement.dataset.theme = theme;
  else delete document.documentElement.dataset.theme;
  syncThemeColor();
}

// A small menu next to what was clicked. Rows are [label, action, cls, setupOrShortcut], "-" for a rule, or a heading.
function closeMenus() {
  document.querySelectorAll(".pop").forEach((p) => { if (p._cleanup) p._cleanup(); p.remove(); });
  document.querySelectorAll(".pop-scrim").forEach((s) => s.remove());
  document.querySelectorAll("[data-menu].open").forEach((b) => b.classList.remove("open"));
  view.menuFrom?.setAttribute("aria-expanded", "false");
  view.menuFrom = null;
}

function sameMenu(anchor) {
  return view.menuFrom === anchor
    || Boolean(anchor.dataset.menu && anchor.dataset.menu === view.menuFrom?.dataset.menu);
}

function toggleMenuClosed(anchor) {
  if (!document.querySelector(".pop") || !sameMenu(anchor)) return false;
  leaveMenu();
  return true;
}

// Esc out of a menu: back to the button that opened it (or the one drawn in its place since), else the input.
function leaveMenu() {
  const from = view.menuFrom;
  closeMenus();
  const again = from && !from.isConnected && from.dataset.menu
    ? document.querySelector(`[data-menu="${CSS.escape(from.dataset.menu)}"]`) : from;
  // a row's button shows only while the row is hovered or focused: shown for the focus to land, then kept by it
  if (again && again.isConnected) again.classList.add("open");
  if (again && again.isConnected && again.offsetParent !== null) again.focus(); else input.focus();
  if (again) again.classList.remove("open");
}

function watchMenu(pop, anchor, reposition = null) {
  let menuWidth = innerWidth;
  const away = (event) => {
    if (event.target.closest?.(".pop-scrim")) return;
    const trigger = event.target.closest?.("[data-menu]");
    if (pop.contains(event.target) || anchor?.contains(event.target) || (trigger && sameMenu(trigger))) return;
    closeMenus();
  };
  const resized = () => {
    // Preserve a touch model picker when the mobile keyboard only shrinks the visible height. A width change
    // moves its anchor to a different responsive layout, so close the panel and let the person reopen it.
    if (reposition && innerWidth === menuWidth && anchor?.isConnected && !anchor.hidden) return reposition();
    if (pop.contains(document.activeElement)) leaveMenu(); else closeMenus();
  };
  pop._cleanup = () => {
    document.removeEventListener("pointerdown", away, true);
    document.removeEventListener("focusin", away);
    removeEventListener("resize", resized);
    if (reposition) {
      window.visualViewport?.removeEventListener("resize", resized);
      window.visualViewport?.removeEventListener("scroll", resized);
    }
  };
  document.addEventListener("pointerdown", away, true);
  document.addEventListener("focusin", away);
  addEventListener("resize", resized);
  if (reposition) {
    window.visualViewport?.addEventListener("resize", resized);
    window.visualViewport?.addEventListener("scroll", resized);
  }
}

// A menu grows out of its control: from the side it opened on, at the control's middle.
function growFrom(pop, box, left, below) {
  const x = Math.min(Math.max(box.left + box.width / 2 - left, 0), pop.offsetWidth);
  pop.style.transformOrigin = `${Math.round(x)}px ${below ? "top" : "bottom"}`;
}

function popMenu(anchor, rows, cls = "", initialOrPoint = null) {
  const point = initialOrPoint && typeof initialOrPoint !== "function" ? initialOrPoint : null;
  const initialItem = typeof initialOrPoint === "function" ? initialOrPoint : null;
  if (!point && toggleMenuClosed(anchor)) return;
  closeMenus();
  view.menuFrom = anchor;
  anchor.setAttribute("aria-expanded", "true");
  if (anchor.dataset.menu) anchor.classList.add("open");      // its row's button stays in sight while it is open
  const pop = el("div", `pop ${cls}`.trim());
  for (const row of rows) {
    if (row === "-") { pop.append(el("hr")); continue; }
    if (typeof row === "string") { pop.append(el("div", "sub", row)); continue; }
    const [label, action, cls, extra] = row;
    const button = el("button", cls || "");
    button.append(label);
    if (typeof extra === "string" && extra) button.append(el("kbd", "", extra));
    button.type = "button";
    button.addEventListener("click", () => {
      if (point) leaveMenu(); else closeMenus();
      action();
    });
    if (typeof extra === "function") extra(button);
    pop.append(button);
  }
  pop.tabIndex = -1;
  pop.setAttribute("role", "menu");
  pop.querySelectorAll("button").forEach((b) => b.setAttribute("role", "menuitem"));
  let prefix = "", typedAt = 0;
  pop.addEventListener("keydown", (event) => {
    if (composing(event) || event.ctrlKey || event.metaKey || event.altKey) return;
    // Let the browser move from the trigger to its next/previous control after dismissing the menu.
    if (event.key === "Tab") { leaveMenu(); return; }
    const items = [...pop.querySelectorAll('button:not(:disabled)')];
    const at = items.indexOf(document.activeElement);
    if (event.key.length === 1 && event.key.trim()) {
      event.preventDefault();
      const letter = event.key.toLocaleLowerCase(), now = Date.now();
      prefix = now - typedAt < 700 ? prefix + letter : letter;
      typedAt = now;
      if ([...prefix].every((c) => c === letter)) prefix = letter;
      [...items.slice(at + 1), ...items.slice(0, at + 1)].find((b) =>
        (b.querySelector(".menu-label") || b).textContent.trim().toLocaleLowerCase().startsWith(prefix))?.focus();
    } else if (["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key)) {
      event.preventDefault();
      const next = event.key === "Home" ? 0 : event.key === "End" ? items.length - 1
        : (at + (event.key === "ArrowDown" ? 1 : items.length - 1)
           + (at < 0 && event.key === "ArrowUp" ? 1 : 0)) % items.length;
      items[next]?.focus();
    }
  });
  // A context menu must live inside its modal; the rest of the page is inert.
  const parent = point && anchor.closest("dialog");
  (parent || document.body).append(pop);
  watchMenu(pop, point ? null : anchor);
  if (point) {
    setTimeout(() => { if (pop.isConnected) pop.focus({ preventScroll: true }); });
    pop.style.left = `${Math.max(8, Math.min(point.clientX, innerWidth - pop.offsetWidth - 8))}px`;
    pop.style.top = `${Math.max(8, Math.min(point.clientY, innerHeight - pop.offsetHeight - 8))}px`;
    pop.style.transformOrigin = "top left";
    return pop;
  }
  const box = anchor.getBoundingClientRect();
  const left = Math.min(Math.max(box.right - pop.offsetWidth, 8), innerWidth - pop.offsetWidth - 8);
  const below = box.bottom + 6 + pop.offsetHeight < innerHeight;
  pop.style.left = `${left}px`;
  pop.style.top = `${below ? box.bottom + 6 : Math.max(box.top - pop.offsetHeight - 6, 8)}px`;
  growFrom(pop, box, left, below);
  const item = initialItem?.(pop);
  if (item) item.focus();
  else setTimeout(() => { if (pop.isConnected) pop.focus({ preventScroll: true }); });
  return pop;
}

// ---- dialogs ------------------------------------------------------------------------------------------------------
const dialog = $("dialog");
let dialogResolve = null;
// A dismissal is a click on the backdrop, not a drag that happens to end there.
function dismissOnOutside(box, done) {
  let down = null;
  const outside = (event) => {
    if (!box.open || [...document.querySelectorAll("dialog[open]")].at(-1) !== box) return false;
    if (box.classList.contains("picture")) {
      return !event.target.closest("img,button,a,input,select,textarea,.picture-controls,.pop");
    }
    if (event.target !== box) return false;
    const r = box.getBoundingClientRect();
    return event.clientX < r.left || event.clientX > r.right || event.clientY < r.top || event.clientY > r.bottom;
  };
  const start = (event) => {
    down = event.button === 0 && outside(event) ? { id: event.pointerId, x: event.clientX, y: event.clientY } : null;
  };
  const finish = (event) => {
    const dismiss = down && down.id === event.pointerId && outside(event)
      && Math.hypot(event.clientX - down.x, event.clientY - down.y) < 6;
    down = null;
    if (dismiss) { event.preventDefault(); event.stopPropagation(); done(null); }
  };
  const cancel = () => { down = null; };
  box.addEventListener("pointerdown", start);
  box.addEventListener("pointerup", finish);
  box.addEventListener("pointercancel", cancel);
  return () => {
    box.removeEventListener("pointerdown", start);
    box.removeEventListener("pointerup", finish);
    box.removeEventListener("pointercancel", cancel);
  };
}

function openDialog(build, cls = "") {
  if (document.querySelector(".pop")) leaveMenu();
  // Settings stays open under a question it asks (remove this? which name?): that one gets a dialog of its own,
  // on top, and the settings page is there as it was when it is answered.
  if (dialog.open && dialog.classList.contains("settings") && !cls.includes("settings")) {
    return stackedDialog(build, cls);
  }
  if (dialog.open) {                                  // never throw InvalidStateError on nested/repeated open
    const prev = dialogResolve;
    dialogResolve = null;
    dialog.close();
    if (prev) prev(null);
  }
  return new Promise((resolve) => {
    dialog.className = cls;
    dialog.onkeydown = null;
    dialog.removeAttribute("aria-label");
    dialog.removeAttribute("aria-labelledby");
    dialog.replaceChildren();
    let settled = false, cleanOutside = () => {};
    const done = (value) => {
      if (settled) return;
      settled = true;
      cleanOutside();
      dialog.removeEventListener("close", closed);
      if (dialogResolve === done) dialogResolve = null;
      document.querySelectorAll("dialog.stacked[open]").forEach(box => box.close());
      if (dialog.open) dialog.close();
      resolve(value);
      setTimeout(() => {                              // back to the message, unless what was chosen moved it
        if (!dialog.open && (!document.activeElement || document.activeElement === document.body)) input.focus();
      });
    };
    // Native menu commands and callers can close the element without using this dialog's buttons.
    const closed = () => { if (!dialog.open) done(null); };
    dialog.addEventListener("close", closed);
    dialogResolve = done;
    build(dialog, done);
    dialog.oncancel = cancelling(dialog, done);
    cleanOutside = dismissOnOutside(dialog, done);
    dialog.showModal();
    dialog.focus();                                   // not its first button: nothing is chosen until the person does
  });
}

function cancelling(box, done) {
  return (event) => {
    event.preventDefault();
    const field = document.activeElement;
    // a key half pasted into a field: Esc leaves the field, a second Esc the dialog
    if (field && box.contains(field) && field.tagName === "INPUT" && field.value
        && ["text", "password", "search", "email", "url", "tel", "number"].includes(field.type)) {
      field.blur(); return;
    }
    done(null);
  };
}

function stackedDialog(build, cls) {
  document.querySelector("dialog.stacked")?.close();
  const box = el("dialog", `${cls} stacked`.trim());
  box.tabIndex = -1;
  document.body.append(box);
  return new Promise((resolve) => {
    let settled = false, cleanOutside = () => {};
    const done = (value) => {
      if (settled) return;
      settled = true;
      cleanOutside();
      if (box.open) box.close();
      box.remove();
      resolve(value);
    };
    box.addEventListener("close", () => done(null));
    build(box, done);
    box.oncancel = cancelling(box, done);
    cleanOutside = dismissOnOutside(box, done);
    box.showModal();
    box.focus();
  });
}

function choose(title, text, options) {
  return openDialog((box, done) => {
    box.append(el("h2", "", title));
    if (text) box.append(typeof text === "string" ? el("p", "", text) : text);
    const list = el("div", "choices");
    for (const option of options) {
      const button = el("button", option.current ? "current" : "", option.label);
      button.type = "button";
      if (option.detail) button.append(el("small", "", option.detail));
      button.addEventListener("click", () => done(option.value));
      list.append(button);
    }
    box.append(list);
  });
}

function askText(title, text, value = "", { secret = false, action = "OK" } = {}) {
  return openDialog((box, done) => {
    const form = el("form");
    const input = el("input");
    input.type = secret ? "password" : "text";
    input.value = value;
    input.autocomplete = "off";
    input.spellcheck = false;
    const row = el("div", "row");
    const cancel = el("button", "btn", "Cancel"), ok = el("button", "btn ink", action);
    cancel.type = "button";
    cancel.addEventListener("click", () => done(null));
    row.append(cancel, ok);
    form.append(el("h2", "", title), el("p", "", text), input, row);
    form.addEventListener("submit", (event) => { event.preventDefault(); done(input.value.trim() || null); });
    box.append(form);
    setTimeout(() => input.select());
  });
}

function confirmDialog(title, text, action, { danger = false, extra = null } = {}) {
  return openDialog((box, done) => {
    box.append(el("h2", "", title), el("p", "", text));
    if (extra) box.append(extra);
    const row = el("div", "row");
    const cancel = el("button", "btn", "Cancel"), ok = el("button", danger ? "btn danger" : "btn ink", action);
    cancel.addEventListener("click", () => done(false));
    ok.addEventListener("click", () => done(true));
    row.append(cancel, ok);
    box.append(row);
  });
}

// ---- the conversation ---------------------------------------------------------------------------------------------
const log = $("log");
// Following the newest lines until the person scrolls up, by any amount; back at the bottom, following again.
const fromBottom = () => log.scrollHeight - log.scrollTop - log.clientHeight;
const nearBottom = () => view.stuck !== false;
let latestUnseen = false;
const syncLatest = (atBottom = false) => {
  const b = $("latest");
  if (!b) return;
  b.hidden = !view.session || (atBottom ? true : (nearBottom() && fromBottom() < 140));
  const unseen = Boolean(view.unseenContent);
  if (unseen !== latestUnseen) {
    latestUnseen = unseen;
    b.textContent = unseen ? "New content · Back to latest ↓" : "Back to latest ↓";
  }
};
let lastScrollTop = 0;                                // where the page last put it, or the person did
const toBottom = () => {
  view.stuck = true;
  view.unseenContent = false;
  log.scrollTop = log.scrollHeight;
  lastScrollTop = log.scrollTop;
  syncLatest(true);
};
function followScroll() {
  if (log.scrollTop < lastScrollTop - 1) view.stuck = fromBottom() < 8;      // up: let go, unless at the bottom
  else if (fromBottom() < 24) { view.stuck = true; view.unseenContent = false; }
  lastScrollTop = log.scrollTop;
  syncLatest();
}

function add(node, where) {
  if (!node.dataset.seq) node.dataset.seq = String(view.seq = (view.seq || 0) + 1);   // the order things came in
  const stick = nearBottom();
  const parent = where || log;
  // while the model works its line stays last, at the foot of the turn: what comes in goes in above it
  const line = parent === log && log.lastElementChild?.matches(".turn.live") ? log.lastElementChild : null;
  if (line && line !== node) log.insertBefore(node, line); else parent.appendChild(node);
  if (!view.replaying) { if (stick) toBottom(); else syncLatest(); }
  return node;
}

// A first line as a title, as the server makes one (session.clip_title): ended at a word, with an ellipsis, instead
// of cut in the middle of one until the server's comes.
function clipTitle(text, limit = 80) {
  const line = String(text || "").trim().split("\n")[0];
  if (line.length <= limit) return line;
  const cut = line.slice(0, limit - 1), space = cut.lastIndexOf(" ");
  return (space > limit / 2 ? cut.slice(0, space) : cut).replace(/[\s,.;:!?-]+$/, "") + "…";
}

const calm = () => matchMedia("(prefers-reduced-motion: reduce)").matches;

// what just came in settles into place, once; history read back is simply there
function freshly(node) {
  node.classList.add("fresh");
  setTimeout(() => node.classList.remove("fresh"), 450);
}

function scheduleRender() {
  if (view.pendingRender) return;
  view.pendingRender = true;
  requestAnimationFrame(() => {
    view.pendingRender = false;
    const stick = nearBottom();
    if (stick) toBottom(); else syncLatest();
  });
}

/* Streamed model text renders on the next animation frame as chunks arrive (natural streaming, no artificial
   character-rate holdback). Frames are coalesced at display refresh (or ~20 fps past 6 KB to avoid O(N²) Markdown
   reparses), paused while the user selects text inside the block, and flushed at 4 Hz while a tab is hidden. */
let pacer = 0, hiddenFlushTimer = 0;

function paced(node, draw, end) {
  const p = { node, draw, end, raw: "", drawn: 0, renderedAt: 0, closed: false };
  view.paced.add(p);
  return p;
}

function scheduleHiddenFlush() {
  if (!hiddenFlushTimer) {
    hiddenFlushTimer = setTimeout(() => { hiddenFlushTimer = 0; flushPaced(); }, 250);
  }
}

function feed(p, delta) {
  p.closed = false;
  view.paced.add(p);
  p.raw += delta;
  // Browsers suspend rAF in hidden tabs; coalesce background renders at 4 Hz instead of per-token O(N²) reparses.
  if (document.hidden) { scheduleHiddenFlush(); return; }
  pace();
}

// *now*: shown in full at once, as when a reply is stopped
function closePaced(p, now = false) {
  p.closed = true;
  if (now || view.replaying || calm() || document.hidden) {
    if (hiddenFlushTimer) { clearTimeout(hiddenFlushTimer); hiddenFlushTimer = 0; }
    const hidden = document.hidden && !view.replaying, stick = hidden && nearBottom();
    view.paced.delete(p);
    p.drawn = p.raw.length;
    p.end();
    if (hidden) { if (stick) toBottom(); else syncLatest(); }     // no frame will run to keep the log at its end
  } else pace();
}

// Browsers suspend requestAnimationFrame while a tab is hidden; draw what arrived without waiting for a frame.
function flushPaced() {
  if (hiddenFlushTimer) { clearTimeout(hiddenFlushTimer); hiddenFlushTimer = 0; }
  if (!view.paced.size) return;
  const stick = nearBottom();
  for (const p of [...view.paced]) {
    if (!p.node.isConnected) { view.paced.delete(p); continue; }
    if (p.closed) { view.paced.delete(p); p.drawn = p.raw.length; p.end(); }
    else if (p.raw.length !== p.drawn) { p.drawn = p.raw.length; p.draw(p.raw); }
  }
  if (stick) toBottom(); else syncLatest();
  if (!view.paced.size && pacer) {
    cancelAnimationFrame(pacer);
    pacer = 0;
  }
}

function pace() {
  if (!pacer) pacer = requestAnimationFrame(paceFrame);
}

function paceFrame(now) {
  pacer = 0;
  const stick = nearBottom();
  const picked = getSelection();
  let more = false, drew = false;
  for (const p of [...view.paced]) {
    if (!p.node.isConnected) { view.paced.delete(p); continue; }
    const pending = p.raw.length !== p.drawn;
    if (!picked.isCollapsed && p.node.contains(picked.anchorNode)) { more ||= pending || p.closed; continue; }
    if (p.closed) {
      view.paced.delete(p);
      p.drawn = p.raw.length;
      p.renderedAt = now;
      p.end();
      drew = true;
      continue;
    }
    if (pending) {
      const skip = view.replaying || calm() || document.hidden || p.node.closest("details:not([open])");
      // Long streaming replies (>6 KB) render at ~20 fps instead of 60 fps to avoid O(N²) Markdown stalls.
      if (!skip && p.raw.length >= 6000 && p.renderedAt && (now - p.renderedAt) < 50) {
        more = true;
        continue;
      }
      p.drawn = p.raw.length;
      p.renderedAt = now;
      p.draw(p.raw);
      drew = true;
    }
  }
  if (drew) { if (stick) toBottom(); else syncLatest(); }
  if (more) pace();
}

function closeBlocks(now = false) {
  if (view.text) {
    view.text.node.dataset.raw = view.text.raw;       // its copy button has it all while the rest flows in
    closePaced(view.text, now);
  }
  view.text = null;
}

// Group related commands for the work thread, without another disclosure row between the turn and its steps.
function group() {
  if (!view.group) {
    const box = el("details", "work live");
    box.open = true;
    box.append(el("summary"));
    view.group = add(box);
  }
  return view.group;
}

function endGroup() {
  const box = view.group;
  view.group = null;
  if (!box) return;
  box.classList.remove("live");
  const plain = !box.classList.contains("cmds") || box.classList.contains("mine");
  box.classList.toggle("plain", plain);
  if (plain) box.open = true;                         // else it stays as the person left it
}

function step(kind, cls) {
  const box = el("details", `step ${cls || ""}`);
  box.dataset.kind = kind;
  return add(box, group());
}

function toolDescription(args) {
  const text = typeof args?.description === "string" ? args.description.replace(/\s+/g, " ").trim().slice(0, 120) : "";
  const label = window.umivoTranslate?.(text) || text;
  if (text === "Run command" && typeof args?.command === "string") {
    // Keep arguments, environment variables and heredocs in the expandable details.
    const program = /^\s*(bash|cat|git|grep|head|ls|node|npm|pytest|python3?|rg|sed|tail|uv|cargo|go)(?=\s|$)/.exec(args.command);
    return program ? label + " · " + program[1] : label;
  }
  if (typeof args?.path === "string" && ["Read file", "Write file", "Edit file"].includes(text)) {
    const file = args.path.split(/[\\/]/).pop().slice(0, 80);
    return file ? label + " · " + file : label;
  }
  return label;
}

function liveDescription() {
  return toolDescription(view.tool?.args) || view.workDescription;
}

function liveLabel() {
  return view.state?.stopping ? "Stopping…" : liveDescription() || "Working";
}

function addTool(name, args) {
  const box = step("tool", "running");
  const run = box.parentNode;
  if (!run.classList.contains("cmds")) {
    run.classList.add("cmds");
    run.open = true;
  }
  const summary = el("summary");
  const description = (name === "bash" || name === "generate_image" || name === "browser" || name === "web_search" || name === "file_edit") ? toolDescription(args) : "";
  const cmd = el("span", description ? "cmd description" : "cmd");
  if (description) cmd.textContent = description;
  else if (name === "bash") cmd.append(icon("prompt"), String(args.command ?? ""));
  else if (name === "generate_image") cmd.textContent = String(args.prompt ?? "Generating image…").slice(0, 120);
  else if (name === "web_search") cmd.textContent = String(args.query ?? "Searching web…").slice(0, 120);
  else if (name === "file_edit") {
    const act = String(args.action ?? "edit");
    const target = String(args.path ?? "").slice(0, 100);
    cmd.textContent = target ? `${act} · ${target}` : `file_edit ${act}`;
  }
  else if (name === "browser") {
    const act = String(args.action ?? "browser");
    const target = act === "batch" && Array.isArray(args.actions)
      ? `${args.actions.length} steps`
      : String(args.url ?? args.selector ?? (args.ref != null ? `[${args.ref}]` : "") ?? "").slice(0, 100);
    cmd.textContent = target ? `browser ${act} · ${target}` : `browser ${act}`;
  }
  else cmd.textContent = `${name} ${JSON.stringify(args)}`;
  const status = el("span", "status", "running");
  summary.append(cmd, status);
  box.append(summary);
  if (description) {
    box.dataset.description = description;
    summary.title = description;
    // Keep the executed source separate from its human-facing title, never replace or abbreviate it.
    const rawText = name === "generate_image"
      ? String(args.prompt ?? "")
      : name === "web_search"
        ? String(args.query ?? "")
      : name === "file_edit"
        ? `${String(args.action ?? "edit")} ${String(args.path ?? "")}`.trim()
      : name === "browser"
        ? JSON.stringify(Object.fromEntries(Object.entries(args).filter(([k]) => k !== "description")), null, 2)
        : String(args.command ?? "");
    const source = el("pre", "raw-command", rawText);
    source.tabIndex = 0;
    source.setAttribute("aria-label", name === "generate_image" ? "Image prompt" : name === "web_search" ? "Search query" : name === "file_edit" ? "File action" : name === "browser" ? "Browser action" : "Bash command");
    box.append(source);
  }
  const output = el("pre", "tool-output");
  output.tabIndex = 0;
  output.setAttribute("aria-label", "Command output");
  box.append(output);
  box.open = !description;
  return { box, output, status, args, command: String(args.command ?? name), started: Date.now(), live: "" };
}

function endTool(tool, data) {
  tool.box.classList.remove("running");
  const stopped = data.status === "stopped";
  tool.box.classList.toggle("stopped", stopped);
  tool.box.classList.toggle("failed", data.ok === false && !stopped);
  tool.status.textContent = data.status || "";
  tool.output.textContent = data.output || (data.done === false ? "" : "(no output)");
  tool.box.open = data.ok === false;
}

// A turn that is over keeps its answer in sight. Its commands and context edits fold into one line above the
// answer, which opens on a click. A message the person sent while
// the model worked stays in sight too, so the turn folds in a stretch on each side of it.
const WORK = ".work.cmds:not(.mine), .ctx.own, .ctx.live, .note.viewed, .note.logline";

// *live*: the turn is still going. Its work (commands, context edits) folds into the Working line as it
// comes; what the model says on the way stays in sight above that line, and what it writes after its last command
// below it (it may be the answer). Once the turn is over, everything before the answer folds, in the order it came.
// Notes and questions for the person stay out of the fold.
const seqOf = (n) => Number(n.dataset.seq || Number.MAX_SAFE_INTEGER);

function workBody() {
  const body = el("div", "body");
  body.tabIndex = 0;
  body.setAttribute("role", "region");
  body.setAttribute("aria-label", "Work details");
  return body;
}

function foldRun(nodes, took, live = false) {
  let box = nodes.find((n) => n.matches(".turn.live")) || null;
  const all = [...(box ? box.lastChild.children : []), ...nodes.filter((n) => n !== box)]
    .sort((a, b) => seqOf(a) - seqOf(b));
  const lastOf = (selector) => all.reduce((at, node, i) => (node.matches(selector) ? i : at), -1);
  const work = lastOf(WORK);
  const answer = lastOf(".say:not(.think)");
  const inside = live ? all.filter((n) => n.matches(WORK))
    : work < 0 ? [] : all.slice(0, answer > work ? answer : work + 1)
      .filter((n) => !n.matches(".note:not(.viewed):not(.logline)"));
  if (!live && !inside.length) { box?.remove(); return; }   // a reply and nothing else
  if (!box) {
    box = el("details", "turn");
    box.append(el("summary"), workBody());
  }
  // While the model works, its line stays at the foot of the turn, and what the model says goes in above it as it
  // comes (add). The line used to move below each thing said once a command followed it: a sentence came in under
  // "Working" and a moment later jumped above it. Once the turn is over the line heads it, over its answer.
  const first = nodes.find((n) => n !== box);
  if (live) { if (!box.isConnected || box.nextElementSibling) log.append(box); }
  else if (first && first !== box) first.before(box);
  if (inside.some((node, i) => box.lastChild.children[i] !== node)) box.lastChild.append(...inside);
  // The turn is the only group disclosure; its steps remain individually inspectable.
  for (const run of box.lastChild.children) if (run.matches(".work.cmds")) run.open = true;
  box.classList.toggle("live", live);
  const head = box.firstChild;
  const label = el("span", live ? "shimmer" : "", live ? liveLabel()
    : took >= 1 ? `Worked for ${duration(took)}` : "Worked");
  if (live) {
    label.dataset.label = liveLabel();
    label.classList.toggle("model-status", Boolean(liveDescription() && !view.state?.stopping));
  }
  head.replaceChildren(label);
  const failed = box.querySelectorAll('[data-kind="tool"].failed').length;
  const stopped = box.querySelectorAll('[data-kind="tool"].stopped').length;
  // Failed checks are steps along the way: keep the aggregate quiet until the turn is over.
  if (failed && !live) head.append(el("span", "n", `${failed} failed`));
  if (stopped) head.append(el("span", "n", `${stopped} stopped`));
  if (live) head.append(el("span", "took", view.turnStart ? duration((Date.now() - view.turnStart) / 1000) : ""));
  if (live) drawRetry();
}

// While the model works: the stretch since the person's latest message folds as it grows.
function foldLive() {
  if (view.replaying) return;
  const nodes = [];
  for (let n = log.lastElementChild; n && !n.matches(".you"); n = n.previousElementSibling) {
    if (n.matches(".turn:not(.live)")) return;
    nodes.unshift(n);
  }
  const stick = nearBottom();
  foldRun(nodes, 0, true);
  if (stick) toBottom();
}

// The line a turn's work folds into, there from the moment the model starts: it says the model is working and for
// how long, so nothing else needs to.
function ensureLive() {
  if (view.replaying) return;
  for (let n = log.lastElementChild; n && !n.matches(".you"); n = n.previousElementSibling) {
    if (n.matches(".turn")) return;                   // there already, or the turn is over
  }
  const box = el("details", "turn live");
  box.append(el("summary"), workBody());
  log.appendChild(box);
  foldRun([box], 0, true);
}

// Keep diagnostics outside the folded work so an outage never looks like silent thinking.
function drawRetry() {
  clearTimeout(view.retryTimer);
  const heads = log.querySelectorAll(".turn.live > summary");
  const head = heads[heads.length - 1];
  head?.querySelector(".retry")?.remove();
  let box = log.querySelector(".retry-status");
  if (!view.retry) { box?.remove(); return; }
  const r = view.retry;
  const left = Math.max(0, Math.ceil((r.until - Date.now()) / 1000));
  const label = r.waiting_for_network ? "Waiting for network" : r.layer === "request" ? "Retrying request"
    : r.layer === "empty" ? "Retrying empty reply" : "Reconnecting";
  const count = r.max_retries == null ? "" : ` ${r.attempt}/${r.max_retries}`;
  if (head) head.append(el("span", "retry", label + count));
  if (!box) {
    box = el("div", "retry-status");
    const title = el("div", "retry-title");
    const label = el("span", "retry-label");
    label.setAttribute("role", "status");
    title.append(label, el("span", "retry-count"), el("span", "retry-countdown"));
    const stopButton = el("button", "link", "Stop");
    stopButton.type = "button";
    stopButton.addEventListener("click", () => stop());
    title.append(stopButton);
    box.append(title, el("div", "diagnostic"));
    add(box);
  }
  const name = box.querySelector(".retry-label");
  if (name.textContent !== label) name.textContent = label;
  box.querySelector(".retry-count").textContent = count;
  box.querySelector(".retry-countdown").textContent = left ? `Retrying in ${left}s` : "Retrying now";
  const reason = r.status ? `HTTP ${r.status}` : r.reason || "";
  box.querySelector(".diagnostic").textContent = reason + (r.detail && r.detail !== reason ? `: ${r.detail}` : "");
  if (left) view.retryTimer = setTimeout(() => { if (view.retry === r) drawRetry(); }, 1000);
}

function rollbackCall() {
  // Nodes may already be closed and moved into a folded turn; retain their identities until the call succeeds.
  for (const node of view.callNodes || []) { clearTimeout(node._renderTimer); node.remove(); }
  view.callNodes = new Set();
  if (view.text) view.text.node.remove();
  view.text = null;
}

function retryState(ev) {
  view.retry = { ...ev, attempt: ev.attempt || 1,
    until: ev.retry_at ? ev.retry_at * 1000 : Date.now() + (ev.wait_s || 0) * 1000 };
  ensureLive();
  drawRetry();
}

function transportNotice(ev) {
  if (!log.querySelector(".transport-warning")) {
    const note = el("div", "note transport-warning");
    note.append(el("span", "", ev.message), el("div", "diagnostic", ev.detail || ""));
    add(note);
  }
}



// A turn that ends settles instead of jumping: what the model said on the way folds into the turn's line, and what
// stays in sight (the answer, a note under it) glides up to where it now is. Positions are taken before the change
// and after it, and each is moved from the old to the new (the FLIP way).
function settle(change) {
  if (view.replaying || document.hidden || calm()) {
    change();
    return;
  }
  const kept = [...log.children].slice(-12).filter((n) => !n.matches(".you"));
  const before = new Map(kept.map((n) => [n, n.getBoundingClientRect().top]));
  change();
  for (const [node, top] of before) {
    if (node.parentNode !== log) continue;            // folded away into the turn's line
    const dy = top - node.getBoundingClientRect().top;
    if (Math.abs(dy) < 1) continue;
    // the turn's line goes from the foot of the turn to its head: it fades in there, instead of sliding up past the
    // answer; what stays in sight moves to its place
    if (node.matches(".turn")) node.animate([{ opacity: 0 }, { opacity: 1 }], { duration: 260, easing: "ease-out" });
    else node.animate([{ transform: `translateY(${dy}px)` }, { transform: "none" }],
                      { duration: 340, easing: "cubic-bezier(.2, .8, .2, 1)" });
  }
}

// *end*: when the turn's last event happened.
function foldTurn(end = view.clock) {
  const stick = nearBottom();
  const anchor = view.replaying ? null : log.lastElementChild;
  const top = anchor ? anchor.getBoundingClientRect().top : 0;
  const finished = end;
  let nodes = [];
  let last = null;                                    // the nodes after the turn's last message from the person
  let start = null;                                   // the message that started the turn
  for (let n = log.lastElementChild; n && !n.matches(".turn:not(.live)"); n = n.previousElementSibling) {
    if (!n.matches(".you")) { nodes.unshift(n); continue; }
    last = last || nodes;
    foldRun(nodes, (end - Number(n.dataset.at)) / 1000);
    if (!n.matches(".queued")) { start = n; break; }
    end = Number(n.dataset.at);
    nodes = [];
  }
  // the turn's answer is what it said last, if nothing came after it (not folded away with the work)
  const answer = start && last && [...last].reverse().find((x) => x.parentNode === log && x.matches(".say:not(.think)"));
  if (answer && !answer.querySelector(".foot")) {
    answerFoot(answer, Number(start.dataset.n), finished);
    // what the turn changed is part of its answer: above the answer's copy and time, not under them
    const changed = answer.nextElementSibling;
    if (changed?.matches(".note") && changed.querySelector(":scope > .chip.files")) {
      changed.classList.add("changed");
      answer.querySelector(":scope > .foot").before(changed);
    }
  }
  if (stick && !view.replaying) toBottom();           // else what the person is reading stays where it is
  else if (anchor) log.scrollTop += anchor.getBoundingClientRect().top - top;
}

function setWorking(on) {
  if (on) view.turnStart = view.turnStart || Date.now();
  else view.turnStart = 0;
  tick();
}

function tick() {
  const titles = log.querySelectorAll(".turn.live > summary > .shimmer");
  const title = titles[titles.length - 1];
  const nextLabel = liveLabel();
  if (title && title.dataset.label !== nextLabel) {
    title.dataset.label = nextLabel;
    title.classList.toggle("model-status", Boolean(liveDescription() && !view.state?.stopping));
    if (title.textContent !== nextLabel) title.textContent = nextLabel;
  }
  if (view.turnStart) {
    const boxes = log.querySelectorAll(".turn.live > summary > .took");
    const took = boxes[boxes.length - 1];
    const nextTook = duration((Date.now() - view.turnStart) / 1000);
    if (took && took.textContent !== nextTook) took.textContent = nextTook;
  }
  for (const activeTool of view.tools) {
    const nextStatus = `running · ${duration((Date.now() - activeTool.started) / 1000)}`;
    if (activeTool.status.textContent !== nextStatus) activeTool.status.textContent = nextStatus;
  }
}
setInterval(() => { if (!document.hidden && (view.turnStart || view.tool || atWork(view.state))) tick(); }, 1000);

const ENDINGS = {
  interrupted: "Stopped",
  stopped_refusal: "The provider's safety classifier stopped this response; nothing from it was kept.",
  context_full: "The conversation no longer fits the model's context window.",
  stopped_usage_limit: "Usage limit reached.",
  stopped_max_turns: "Stopped at the limit of model calls for one turn.",
  stopped_max_cost: "Stopped at this session's cost limit.",
};

function filesChip(ev) {
  const added = ev.files.reduce((n, f) => n + (f.added || 0), 0);
  const deleted = ev.files.reduce((n, f) => n + (f.deleted || 0), 0);
  const chip = el("button", "chip files");
  chip.type = "button";
  chip.append(icon("pencil"), el("span", "", plural(ev.files.length, "file") + " changed"),
              el("span", "plus", `+${added}`), el("span", "minus", `−${deleted}`));
  chip.addEventListener("click", () => showChanges(ev.commit, ev.to));
  return chip;
}

// Recognize the standalone references already stored in conversations, so old messages and other windows
// render identically without changing the model transcript. Prose, commands and code blocks stay verbatim.
function messageFile(token) {
  let path = token;
  if (token.startsWith('"')) {
    try { path = JSON.parse(token); } catch { return null; }
  } else if (/[\s"'`|<>;$]/.test(token)) return null;
  if (typeof path !== "string" || /[\x00-\x1f\x7f]/.test(path)
    || !/^(?:\/(?!\/)|[a-z]:[\\/]|\\\\[^\\]+\\[^\\]+\\)/i.test(path)) return null;
  const name = path.startsWith("/") ? path.split("/").pop() : path.split(/[\\/]/).pop();
  if (!name || !/\.[a-z0-9]{1,12}$/i.test(name)) return null;
  return { name, path };
}
function splitMessageFiles(text) {
  const chunks = String(text || "").split(/(\r?\n[ \t]*\r?\n)/), files = [];
  let fence = null;
  for (let i = 0; i < chunks.length; i += 2) {
    const block = chunks[i], inCode = Boolean(fence);
    for (const line of block.split(/\r?\n/)) {
      const m = line.match(/^ {0,3}(`{3,}|~{3,})(.*)$/);
      if (!m) continue;
      if (!fence) fence = m[1];
      else if (m[1][0] === fence[0] && m[1].length >= fence.length && !m[2].trim()) fence = null;
    }
    if (inCode || fence || /^(?: {4}|\t)/m.test(block)) continue;
    const source = block.trim(), tokens = [];
    // Sticky matching requires whitespace between complete tokens, without touching spaces inside JSON quotes.
    const token = /(?:"(?:[^"\\]|\\.)*"|[^\s"]+)(?:\s+|$)/gy;
    let match, end = 0;
    while ((match = token.exec(source))) { tokens.push(match[0].trim()); end = token.lastIndex; }
    if (!tokens.length || end !== source.length) continue;
    const refs = tokens.map(messageFile);
    if (refs.some((f) => !f)) continue;
    files.push(...refs);
    chunks[i] = "";
    if (i) chunks[i - 1] = "";
    else if (i + 1 < chunks.length) chunks[i + 1] = "";
  }
  return { text: files.length ? chunks.join("").trim() : String(text || ""), files };
}
function sentFileList(files, remove) {
  const list = el("div", "sent-files");
  list.setAttribute("role", "group");
  list.setAttribute("aria-label", "Attached files");
  for (const [i, file] of files.entries()) {
    const pill = el(remove ? "span" : "button", "sent-file");
    if (!remove) { pill.type = "button"; pill.dataset.file = file.path; }
    pill.title = file.path;
    const type = el("span", "sent-file-type");
    type.innerHTML = fileIcon(file.name);
    pill.append(type, el("span", "sent-file-name file-name", file.name));
    if (remove) {
      const button = el("button", "icon sent-file-remove");
      button.type = "button";
      button.title = "Remove";
      button.setAttribute("aria-label", `Remove ${file.name}`);
      button.append(icon("close"));
      button.addEventListener("click", () => remove(i));
      pill.append(button);
    }
    list.append(pill);
  }
  return list;
}
function userNode(ev) {
  const node = el("div", "you" + (ev.queued ? " queued" : ""));
  if (ev.queued) node.append(el("span", "tag", "Sent while the model worked"));
  const message = splitMessageFiles(ev.text);
  if (message.files.length) {
    node.classList.add("has-files");
    node.append(sentFileList(message.files));
  }
  if (message.text) node.append(el("span", "text", message.text));
  if (ev.pics && ev.pics.length) {
    const pics = el("div", "pics");
    for (const url of ev.pics) { const img = el("img"); img.src = url; img.alt = "attached image"; pics.append(img); }
    pics.addEventListener("click", viewPicture);
    node.append(pics);
  } else if (ev.pictures && ev.pictures.length && view.session) {
    const pics = el("div", "pics");
    for (const name of ev.pictures) {
      const img = el("img");
      img.src = authURL(`/api/sessions/${view.session}/images/${name}`);
      img.alt = "attached image";
      img.loading = "lazy";
      pics.append(img);
    }
    pics.addEventListener("click", viewPicture);
    node.append(pics);
  } else if (ev.images) {
    node.append(el("span", "tag", cap(plural(ev.images, "image")) + " attached"));
  }
  // under the message, when the pointer is over it: copy it, or rewind to before it
  const actions = el("div", "acts");
  actions.append(iconBtn("copy", "Copy", (e) => copy(ev.text, "message copied", e.currentTarget), "act"));
  if (ev.n !== undefined) {
    node.dataset.n = ev.n;
    actions.append(iconBtn("rewind", "Go back to before this message", () => rewind(ev.n, ev.text), "act back"));
  }
  node.append(actions);
  return node;
}

// Keep the session with the click: opening a menu or waiting for the OS must not follow a later session switch.
async function fileAction(sid, path, action) {
  try {
    await api(`/api/sessions/${sid}/file-action`, { path, action,
      ...(action === "editor" ? { editor: recall("umivo.editor", "code") } : {}) });
  }
  catch (err) { toast(err.message); }
}

async function fileMenu(anchor, sid, path, extra = []) {
  try {
    const info = await api(`/api/sessions/${sid}/file-info?path=${encodeURIComponent(path)}`);
    if (view.session !== sid || !anchor.isConnected) return;
    const localOnly = !info.ssh && !info.cloud; // in SSH and cloud web workspaces local OS app actions are unavailable
    popMenu(anchor, [
      info.name,
      [isImagePath(info.name) || anchor.matches("img.md-img") ? "Preview image" : "Preview in sidebar", () => {
        if (anchor.matches("img.md-img")) viewPicture({ target: anchor });
        else previewFile(sid, path, Number(anchor.dataset.line));
      }],
      ...(localOnly && info.can_browse ? [["Open in browser", () => fileAction(sid, path, "browser")]] : []),
      ...(localOnly && info.can_edit ? [["Open in editor", () => fileAction(sid, path, "editor")]] : []),
      ...(localOnly && info.can_open ? [["Open with default app", () => fileAction(sid, path, "open")]] : []),
      ...(localOnly && info.can_preview ? [["Open in Preview", () => fileAction(sid, path, "preview")]] : []),
      ...(localOnly && info.reveal_label ? [[info.reveal_label, () => fileAction(sid, path, "reveal")]] : []),
      ...extra,
      "-",
      ["Download", () => { void downloadFile(sid, path, info.name); }],
      ["Copy path", () => copy(info.path, "file path copied")],
    ]);
  } catch (err) { toast(err.message); }
}

function fileClick(event) {
  const target = event.target.closest("[data-file], img.md-img[data-path]");
  if (!target) return;
  event.preventDefault();
  if (!view.session) { toast("Open a session to use this file."); return; }
  const sid = view.session, path = target.dataset.file || target.dataset.path;
  if (event.type === "contextmenu" || target.classList.contains("file-more")) void fileMenu(target, sid, path);
  else if (target.matches("img.md-img")) viewPicture({ target });
  else previewFile(sid, path, Number(target.dataset.line));
}

// Every image entry point shares the same fitted, zoomable viewer; documents keep their side-panel tabs.
const isImagePath = (path) => /\.(png|jpe?g|gif|webp)$/i.test(path);
// Pictures shown together are stepped through together: one message's attachments, the composer's, one reply's.
const PICTURES = ".pics > img, .image-preview > img, img.md-img[src]";
function viewPicture(event) {
  const source = event.target.closest(".image-preview")?.querySelector("img")
    || (event.target.tagName === "IMG" ? event.target : null);
  if (!source) return;
  let shown = [...(source.closest(".pics, #thumbs, .say")?.querySelectorAll(PICTURES) || [])];
  if (!shown.includes(source)) shown = [source];
  showPictures(shown.map((img) => ({
    url: img.currentSrc || img.src,
    title: img.alt,
    path: img.dataset.path || "",
    sid: img.dataset.path ? view.session : "",
    filename: img.dataset.path ? baseName(img.dataset.path) : (img.alt || ""),
  })), shown.indexOf(source));
}

async function copyPicture(img) {
  try {
    // Use the decoded image, not its scaled or cropped viewport. ClipboardItem accepts PNG across browsers.
    const canvas = el("canvas");
    canvas.width = img.naturalWidth;
    canvas.height = img.naturalHeight;
    canvas.getContext("2d").drawImage(img, 0, 0);
    const png = new Promise((resolve) => canvas.toBlob(resolve, "image/png"));
    await navigator.clipboard.write([new ClipboardItem({ "image/png": png })]);
    toast("Image copied");
  } catch { toast("Could not reach the clipboard"); }
}

const showPicture = (url, title, path = "") => showPictures([{
  url,
  title,
  path,
  sid: path ? view.session : "",
  filename: path ? baseName(path) : (title || ""),
}], 0);
function showPictures(pictures, at) {
  let cleanup = () => {};
  const sid = view.session;
  return openDialog((box, done) => {
    box.setAttribute("aria-label", "Image preview");
    const header = el("div", "picture-header");
    const heading = el("div", "picture-title");
    const name = el("span", "picture-name file-name");
    const count = el("span", "picture-count");
    heading.append(name);
    const controls = el("div", "picture-controls");
    const button = (cls, text, label, action) => {
      const b = el("button", `picture-control ${cls}`, text);
      b.type = "button";
      b.title = label;
      b.setAttribute("aria-label", label);
      b.addEventListener("click", action);
      return b;
    };
    const less = button("icon picture-zoom-out", "", "Zoom out", () => zoom(scale / 1.25));
    less.append(icon("minus"));
    const more = button("icon picture-zoom-in", "", "Zoom in", () => zoom(scale * 1.25));
    more.append(icon("plus"));
    const percent = el("span", "picture-scale", "—");
    percent.setAttribute("aria-label", "Zoom level");
    const sep = el("span", "picture-sep");
    sep.setAttribute("aria-hidden", "true");
    const copyImage = button("icon picture-copy", "", "Copy image", () => { void copyPicture(img); });
    copyImage.append(icon("copy"));
    const save = button("icon picture-download picture-save", "", "Download image", () => {
      void downloadPicture(pictures[at]);
    });
    save.append(icon("download"));
    const close = button("icon picture-close", "", "Close", () => done(null));
    close.append(icon("close"));
    controls.append(less, percent, more, sep, copyImage, save, close);
    header.append(heading, controls);
    const stage = el("div", "picture-stage");
    stage.title = "Scroll to zoom · Drag to pan · Double-click to fit";
    box.append(header, stage);
    const step = (cls, glyph, label, by) => {
      const b = button(`icon picture-step ${cls}`, "", label, () => show(at + by));
      b.append(icon(glyph));
      return b;
    };
    const earlier = step("picture-previous", "back", "Previous image", -1);
    const later = step("picture-next", "chev", "Next image", 1);
    if (pictures.length > 1) { heading.append(count); box.append(earlier, later); }

    let img = null;
    let scale = 1, x = 0, y = 0, fitted = true, loaded = false, alive = true, pinched = false, swipe = null;
    const pointers = new Map();
    // The picture follows the finger toward a neighbour; past either end there is none, so it only gives a little.
    const pull = () => !swipe ? 0 : pictures[at - Math.sign(swipe.dx)] ? swipe.dx : swipe.dx / 3;
    const fitScale = () => Math.min(1, stage.clientWidth / img.naturalWidth, stage.clientHeight / img.naturalHeight);
    const minScale = () => Math.min(.05, fitScale());
    const clamp = (n, low, high) => Math.min(high, Math.max(low, n));
    const paint = () => {
      for (const b of [less, more, copyImage, save]) b.disabled = !loaded;
      if (!loaded || !alive || !stage.clientWidth || !stage.clientHeight) return;
      if (fitted) scale = fitScale();
      const width = img.naturalWidth * scale, height = img.naturalHeight * scale;
      const maxX = Math.max(0, (width - stage.clientWidth) / 2);
      const maxY = Math.max(0, (height - stage.clientHeight) / 2);
      x = clamp(x, -maxX, maxX); y = clamp(y, -maxY, maxY);
      img.style.maxWidth = img.style.maxHeight = "none";
      img.style.width = `${width}px`;
      img.style.height = `${height}px`;
      img.style.transform = `translate(${x + pull()}px, ${y}px)`;
      stage.classList.toggle("pannable", maxX > 0 || maxY > 0);
      percent.textContent = `${Math.max(1, Math.round(scale * 100))}%`;
      less.disabled = scale <= minScale();
      more.disabled = scale >= 8;
    };
    // Keep the image point under the pointer fixed, including a moving two-finger pinch centre.
    const zoom = (next, cx, cy, dx = 0, dy = 0) => {
      if (!loaded) return;
      const r = stage.getBoundingClientRect();
      const px = cx === undefined ? 0 : cx - r.left - r.width / 2;
      const py = cy === undefined ? 0 : cy - r.top - r.height / 2;
      next = clamp(next, minScale(), 8);
      x = px - (px - x) * next / scale + dx;
      y = py - (py - y) * next / scale + dy;
      scale = next; fitted = false;
      paint();
    };
    stage.addEventListener("wheel", (event) => {
      event.preventDefault();
      const unit = event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? stage.clientHeight : 1;
      const delta = clamp(event.deltaY * unit, -300, 300);
      zoom(scale * Math.exp(-delta * (event.ctrlKey ? .01 : .002)), event.clientX, event.clientY);
    }, { passive: false });
    stage.addEventListener("dblclick", (event) => {
      if (event.target !== img && !stage.classList.contains("pannable")) return;
      event.preventDefault();
      if (fitted) zoom(Math.max(1, scale * 2), event.clientX, event.clientY);
      else { fitted = true; x = y = 0; paint(); }
    });
    const gesture = () => {
      const [a, b = a] = [...pointers.values()];
      return { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2, distance: Math.hypot(a.x - b.x, a.y - b.y) };
    };
    stage.addEventListener("pointerdown", (event) => {
      const touch = event.pointerType === "touch", pannable = stage.classList.contains("pannable");
      // A finger can still swipe past a picture that is loading or failed to; a mouse has the keys and buttons.
      if (event.button !== 0 || (touch ? !loaded && pictures.length < 2 : !pannable)) return;
      pointers.set(event.pointerId, { x: event.clientX, y: event.clientY });
      // One finger on a picture that fits has nothing to pan, so it steps instead. A second finger makes it a pinch.
      const swiping = touch && pointers.size === 1 && pictures.length > 1 && !pannable;
      if (swipe && !swiping) { swipe = null; paint(); }
      if (swiping) swipe = { x: event.clientX, y: event.clientY, dx: 0, dy: 0 };
      stage.setPointerCapture(event.pointerId);
      stage.classList.add("dragging");
      if (pointers.size > 1) { pinched = true; event.stopPropagation(); }
    });
    stage.addEventListener("pointermove", (event) => {
      if (!pointers.has(event.pointerId)) return;
      const before = gesture();
      pointers.set(event.pointerId, { x: event.clientX, y: event.clientY });
      const after = gesture(), dx = after.x - before.x, dy = after.y - before.y;
      if (pointers.size > 1 && before.distance > 0) {
        zoom(scale * after.distance / before.distance, before.x, before.y, dx, dy);
      } else if (swipe) {
        swipe.dx = event.clientX - swipe.x; swipe.dy = event.clientY - swipe.y;
        paint();
      } else { x += dx; y += dy; paint(); }
    });
    const release = (event) => {
      if (!pointers.delete(event.pointerId)) return;
      if (pinched) event.stopPropagation();
      if (!pointers.size) { stage.classList.remove("dragging"); pinched = false; }
      const swiped = swipe;
      swipe = null;
      if (!swiped) return;
      // A swipe is a deliberate sideways stroke that ends on the screen; a cancelled or short one springs back.
      const by = event.type === "pointerup" && Math.abs(swiped.dx) >= 48 && Math.abs(swiped.dx) > Math.abs(swiped.dy)
        ? -Math.sign(swiped.dx) : 0;
      if (by && pictures[at + by]) show(at + by);
      else paint();
    };
    for (const type of ["pointerup", "pointercancel", "lostpointercapture"]) stage.addEventListener(type, release);
    // Browsers already offer an image menu. Electron leaves the right-click to the page.
    if (desktop) stage.addEventListener("contextmenu", async (event) => {
      if (!loaded || event.target !== img) return;
      event.preventDefault();
      const picture = img, current = pictures[at], { path } = current;
      const curSid = current.sid || sid;
      const rows = [
        ["Copy image", () => { void copyPicture(picture); }, "", `${MOD}C`],
        ["Save image as…", () => { void downloadPicture(current); }, "", `${MOD}S`],
      ];
      if (curSid && path) {
        try {
          const info = await api(`/api/sessions/${curSid}/file-info?path=${encodeURIComponent(path)}`);
          rows.push("-");
          if (info.can_preview) rows.push(["Open in Preview", () => fileAction(curSid, path, "preview")]);
          else if (info.can_open) rows.push(["Open with default app", () => fileAction(curSid, path, "open")]);
          rows.push([info.reveal_label, () => fileAction(curSid, path, "reveal")],
                    ["Copy path", () => copy(info.path, "file path copied")]);
        } catch { /* The displayed pixels are still copyable if the file is gone. */ }
      }
      if (alive && img === picture) {
        picture.tabIndex = -1;
        popMenu(picture, rows, "picture-menu", event);
      }
    });
    const show = (next) => {
      if (next < 0 || next >= pictures.length) return;
      if (box.querySelector(".picture-menu")) closeMenus();
      at = next;
      const { url, title } = pictures[at], held = document.activeElement;
      name.textContent = name.title = title;
      count.textContent = `${at + 1} / ${pictures.length}`;
      earlier.disabled = at === 0;
      later.disabled = at === pictures.length - 1;
      // A disabled button swallows the keys pressed on it, so focus moves to the one that still steps.
      if (held === earlier && earlier.disabled) later.focus();
      if (held === later && later.disabled) earlier.focus();
      loaded = false; fitted = true; scale = 1; x = y = 0; swipe = null;
      pointers.clear();
      stage.classList.remove("pannable", "dragging");
      percent.textContent = "—";
      const picture = img = el("img");
      picture.alt = title;
      picture.draggable = false;
      // A picture stepped past must not answer for the one now shown.
      picture.addEventListener("load", () => {
        if (!alive || img !== picture) return;
        loaded = true; paint();
      }, { once: true });
      picture.addEventListener("error", () => {
        if (alive && img === picture) stage.replaceChildren(el("p", "picture-error", "Could not load this image."));
      }, { once: true });
      stage.replaceChildren(picture);
      paint();
      picture.src = url;
    };
    box.onkeydown = (event) => {
      if (composing(event) || event.altKey || event.defaultPrevented) return;
      if (event.ctrlKey || event.metaKey) {
        const key = event.key.toLowerCase();
        if (!event.shiftKey && (key === "c" || key === "s")) {
          event.preventDefault(); event.stopPropagation();
          if (box.querySelector(".picture-menu")) leaveMenu();
          if (loaded && !event.repeat) (key === "c" ? copyImage : save).click();
        }
        return;
      }
      if (box.querySelector(".picture-menu")) {
        if (event.key === "Escape") { event.preventDefault(); leaveMenu(); }
        return;
      }
      const sideways = event.key === "ArrowLeft" ? -1 : event.key === "ArrowRight" ? 1 : 0;
      // Left and right pan a picture larger than the window; one that fits has nowhere to go but its neighbours,
      // and those stay reachable past a picture that is still loading or failed to.
      if (sideways && pictures.length > 1 && !stage.classList.contains("pannable")) show(at + sideways);
      else if (!loaded) return;
      else if (["+", "="].includes(event.key)) zoom(scale * 1.25);
      else if (event.key === "-") zoom(scale / 1.25);
      else if (event.key === "0") { fitted = true; x = y = 0; paint(); }
      else if (event.key === "1") zoom(1);
      else if (event.key.startsWith("Arrow") && stage.classList.contains("pannable")) {
        x += event.key === "ArrowLeft" ? 40 : event.key === "ArrowRight" ? -40 : 0;
        y += event.key === "ArrowUp" ? 40 : event.key === "ArrowDown" ? -40 : 0;
        paint();
      } else return;
      event.preventDefault(); event.stopPropagation();
    };
    const resize = new ResizeObserver(paint);
    resize.observe(stage);
    cleanup = () => {
      alive = false; resize.disconnect(); pointers.clear();
      if (box.querySelector(".picture-menu")) closeMenus();
    };
    show(at);
  }, "picture").finally(() => cleanup());
}

function bindReplyImages(node) {
  for (const img of node.querySelectorAll("img.md-img:not([src])")) {
    if (!view.session) { img.replaceWith(img.alt || img.dataset.path); continue; }
    const sid = view.session, path = img.dataset.path;
    const wrap = el("span", "md-img-wrap");
    const dl = iconBtn("download", "Download", (event) => {
      event.preventDefault();
      event.stopPropagation();
      void downloadFile(sid, path, baseName(path));
    }, "md-img-download");
    img.parentNode?.insertBefore(wrap, img);
    wrap.append(img, dl);
    img.loading = "lazy";
    img.title = path;
    img.tabIndex = 0;
    img.setAttribute("role", "button");
    img.setAttribute("aria-label", `Preview ${img.alt || baseName(path)}`);
    img.addEventListener("keydown", (event) => {
      if (event.key === "Enter" || event.key === " ") { event.preventDefault(); img.click(); }
    });
    img.addEventListener("load", () => { wrap.classList.add("is-loaded"); }, { once: true });
    img.addEventListener("error", () => {
      const fallback = el("code", "md-img-error", path);
      fallback.dataset.path = path;
      fallback.dataset.alt = img.alt;
      wrap.replaceWith(fallback);
    }, { once: true });
    img.src = authURL(`/api/sessions/${sid}/file?path=${encodeURIComponent(path)}`);
    if (img.complete && img.naturalWidth) wrap.classList.add("is-loaded");
  }
}

function fillSay(node, text) {
  renderMarkdown(node, text);
  node.dataset.raw = text;
  node.querySelector(":scope > .copy-all")?.remove();
  node.prepend(iconBtn("copy", "Copy reply", (e) => copy(text, "reply copied", e.currentTarget), "copy-all act"));
  return node;
}
const sayNode = (text, cls = "say") => fillSay(el("div", cls), text);

function clockTime(ms) {
  const d = new Date(ms);
  const options = { hour: "2-digit", minute: "2-digit" };
  return d.toDateString() === new Date().toDateString() ? d.toLocaleTimeString(document.documentElement.lang || undefined, options)
    : d.toLocaleString(document.documentElement.lang || undefined, { month: "short", day: "numeric", ...options });
}

// Under a turn's answer: copy it, branch the conversation from here into a new chat, and when the turn ended.
function answerFoot(node, n, ended) {
  node.classList.add("final");
  const foot = el("div", "foot");
  foot.append(iconBtn("copy", "Copy", (e) => copy(node.dataset.raw || "", "reply copied", e.currentTarget), "act"));
  if (Number.isInteger(n) && n >= 0) foot.append(iconBtn("branch", "Branch in new chat", () => branch(n), "act"));
  if (ended > 0) {
    const time = el("time", "", clockTime(ended));
    time.dateTime = new Date(ended).toISOString();
    time.title = new Date(ended).toLocaleString(document.documentElement.lang || undefined);
    foot.append(time);
  }
  node.append(foot);
}

function contextLine(what, note, cls = "") {
  const live = cls === "live";
  const line = el("div", `ctx ${cls}`);
  const words = el("span", "what");
  words.append(el("span", live ? "shimmer" : "", what));
  if (note) words.append(el("span", "n", note));
  line.append(words);
  return line;
}

// Whether the model works on this session: here, or in another Umivo process (the terminal, another window).
const atWork = (state) => Boolean(state && (state.busy || state.elsewhere));

const FOLDS_LIVE = new Set(["model_call", "tool_start", "tool_end", "context_edit"]);

const CALL_THROUGH = new Set(["reasoning", "text", "tool_start", "assistant", "context_edit", "turn_end", "interrupt",
  "retry_end", "transport_fallback"]);

function show(ev) {
  if (ev.type === "user") {
    // History and a live echo can name the same message; identical text in another turn is still a new one.
    const key = !ev.queued && Number.isSafeInteger(ev.n) ? `turn:${ev.n}`
      : Number.isSafeInteger(ev.seq) ? `event:${ev.seq}` : null;
    if (key !== null) {
      if (view.userMessages.has(key)) return;
      view.userMessages.add(key);
    }
  }
  if (!view.replaying && !view.unseenContent && !nearBottom() && (ev.delta || ev.text || ev.type.startsWith("tool_"))
      && ["text", "assistant", "user", "tool_start", "tool_end", "tool_output", "reasoning"].includes(ev.type)) {
    view.unseenContent = true;
    syncLatest();
  }
  if (view.retry && CALL_THROUGH.has(ev.type)) { view.retry = null; drawRetry(); }
  showEvent(ev);
  const busy = atWork(view.state);
  if ((ev.type === "user" || ev.type === "model_call") && (busy || ev.type === "model_call")) ensureLive();
  if (FOLDS_LIVE.has(ev.type) && busy) foldLive();
}

function showEvent(ev) {
  if (view.editing && !["tool_output", "tool_end", "context_edit"].includes(ev.type)) {
    view.editing.remove();                            // the command did not edit the context after all
    view.editing = null;
  }
  const before = view.clock;                        // when the turn before a message from the person ended
  // when this happened: now, or, for a session read back from its journal, when the journal says
  if (ev.at) view.clock = ev.at * 1000; else if (!view.replaying) view.clock = Date.now();
  switch (ev.type) {
    case "deleted":                                   // in another tab or window
      if (view.deleting === view.session) break;
      toast("this session was deleted (moved to Umivo's trash folder)");
      clearSession();
      loadOverview().catch(() => {});
      break;
    case "suggestion":
      if (!view.replaying) window.umivoSuggestions?.display(ev);
      break;
    case "hello":
    case "idle":
      setState(ev.state);
      if (!ev.state?.retry) { view.retry = null; drawRetry(); }
      if (ev.state?.retry && atWork(ev.state)) retryState(ev.state.retry);
      if (ev.state?.transport_notice && atWork(ev.state)) transportNotice(ev.state.transport_notice);
      if (ev.type === "idle") {
        loadOverview().catch(() => {});
        refreshChanged();
        if (serviceLimits.name) drawService(serviceLimits.name, true, true);
      }
      if (ev.problem) notice(ev.problem);           // a model chosen mid-turn that could not be set
      break;
    case "user": {
      log.querySelector(".welcome")?.remove();
      const optNode = !ev.queued && !view.replaying && view.optimistic?.node?.isConnected ? view.optimistic.node : null;
      if (!optNode) {
        closeBlocks();
        endGroup();
      }
      if (!view.replaying) removeWaiting(ev);
      if (view.sentPics && !ev.queued && !ev.pics) { ev = { ...ev, pics: view.sentPics }; view.sentPics = null; }
      if (!ev.queued) {
        if (!optNode) foldTurn(before);
        view.workDescription = "";
      }
      if (!ev.queued && !view.replaying) {
        log.querySelector(".plan-approve-card:not(.is-settled):not([aria-busy=true])")?.remove();
      }
      if (!ev.queued && !view.replaying && view.state && !view.state.busy) {   // sent from another tab
        view.turnStart = Date.now();
        setState({ ...view.state, busy: true, stopping: false });
      }
      if (!ev.queued) {                               // the one "Try again" sends, and only the newest failure has it
        view.asked = { n: ev.n, text: ev.text };
        log.querySelectorAll(".again").forEach((b) => b.remove());
        if (!view.replaying) setChanges(null);        // a new message: nothing has changed since it yet
      }
      view.sent.push(ev.text);
      const mine = userNode(ev);
      mine.dataset.at = view.clock;
      if (optNode) {
        optNode.replaceWith(mine);
        view.optimistic = null;
      } else {
        add(mine);
        if (!view.replaying) {                          // just sent: it settles into place; history is simply there
          mine.classList.add("fresh");
          setTimeout(() => mine.classList.remove("fresh"), 400);
        }
      }
      if (view.state && !view.state.title && !$("title").isContentEditable) {
        $("title").textContent = clipTitle(ev.text);
      }
      if (!view.replaying) toBottom();
      break;
    }
    case "returned": {
      if (view.replaying) break;
      restoreUserMessage(ev.texts.join("\n\n"));
      view.images.push(...(ev.images || []).map((image) => ({
        ...image, url: image.url || `data:image/png;base64,${image.data}`,
      })));
      drawThumbs();
      for (const text of ev.texts) {
        const i = view.waiting.findIndex((n) => n.dataset.text === text);
        if (i !== -1) view.waiting.splice(i, 1)[0].remove();
      }
      syncOutbox();
      notice("Queued messages were not sent; they are back in the input.");
      break;
    }
    case "queue_changed":
      if (!view.replaying) setState(ev.state);
      break;
    case "unqueued":
      if (ev.state) setState(ev.state); else removeWaiting(ev);
      break;
    case "shared":
      closeBlocks();
      endGroup();
      add(el("div", "note", "Shared with the model: " + (ev.text.split("\n")[1] || ev.text.split("\n")[0])));
      break;
    case "title":                                     // named after its first exchange
      if (document.activeElement !== $("title")) setState({ ...view.state, title: ev.title, title_pending: false });
      loadOverview().catch(() => {});
      break;
    case "keepalive":
      if (view.state && ev.keepalive) {
        view.state.keepalive = { ...ev.keepalive, _receivedAt: Date.now() };
        syncKeepAliveHeartbeat();
      }
      break;
    case "shell_start":
      if (view.replaying) break;
      view.shelling = ev.command;
      notice(`Running ${ev.command.split("\n")[0].slice(0, 80)} in your shell · Esc stops it`);
      break;
    case "shell": {
      if (view.shelling) { view.shelling = null; notice(""); }
      closeBlocks();
      const tool = addTool("bash", { command: ev.command });
      tool.box.classList.add("shell");
      endTool(tool, { ok: ev.rc === 0, status: ev.rc === 0 ? "you ran this" : `you ran this · exit ${ev.rc}`,
                      output: ev.output });
      tool.box.open = true;
      tool.box.append(el("div", "shared", ev.shared ? "The model sees this with your next message"
        : "Not shared with the model"));
      view.group.classList.add("mine");               // the person's own command: no summary line over it
      endGroup();
      if (!view.replaying) toBottom();
      break;
    }
    case "model_call":
      view.callNodes = new Set();
      view.retry = null;
      drawRetry();
      // the message is on disk by now (the request is being made), so the sidebar can list and order it
      if (view.relist) { view.relist = false; loadOverview().catch(() => {}); }
      closeBlocks();
      tick();
      break;
    case "text":
      if (!view.text) {
        endGroup();
        const node = add(el("div", "say"));
        view.text = paced(node, (raw) => renderMarkdown(node, raw), () => fillSay(node, node.dataset.raw));
        view.callNodes?.add(node);
        if (!view.replaying) freshly(node);           // it comes in softly, then grows as it is written
        tick();
      }
      feed(view.text, ev.delta);
      break;
    case "assistant":
      closeBlocks();
      endGroup();
      add(historyReply(ev));
      break;
    case "reasoning":
    case "thought":
      // Work is described by tool titles; keep reasoning in session data, not in the conversation UI.
      break;
    case "block_end":
      // Providers can split one reply across text items, even inside a Markdown fence.
      // Finish the pacing, but let the next text item resume the same Markdown source and node.
      if (view.text) {
        view.text.node.dataset.raw = view.text.raw;
        closePaced(view.text);
      }
      break;
    case "tool_start":
      view.callNodes = new Set();
      closeBlocks();
      const startedTool = addTool(ev.name, ev.args);
      startedTool.name = ev.name;
      view.tools.push(startedTool);
      view.tool = view.tools[0];
      // Fast commands finish before the next status tick; keep their purpose through the following model call.
      view.workDescription = toolDescription(ev.args) || view.workDescription;
      tick();
      // The model edits its context with a command like any other, and the edit is only known once the command
      // has ended. A command that names the transcript is the best sign of one under way; if it was only a look,
      // the line goes away again.
      if (/transcript\.json/.test(startedTool.command)) {
        endGroup();
        view.editing = add(contextLine("The model is editing its context", "", "live"));
      }
      break;
    case "tool_output":
      if (view.tool) {
        const output = view.tool.output;
        const follow = output.scrollHeight - output.clientHeight - output.scrollTop < 24;
        view.tool.live = (view.tool.live + ev.delta).slice(-6000);
        output.textContent = view.tool.live;
        if (follow) output.scrollTop = output.scrollHeight;
      }
      break;
    case "tool_end": {
      const idx = ev.name ? view.tools.findIndex((t) => t.name === ev.name) : 0;
      const doneTool = idx >= 0 ? view.tools.splice(idx, 1)[0] : view.tools.shift() || view.tool;
      if (doneTool) endTool(doneTool, ev);
      view.tool = view.tools[0] || null;
      tick();
      if (!view.replaying) refreshChangedSoon();      // workspace overview follows files changed by commands
      break;
    }
    case "tool":
      closeBlocks();
      view.workDescription = toolDescription(ev.args) || view.workDescription;
      endTool(addTool(ev.name, ev.args), ev);
      break;
    case "compaction_start":
      closeBlocks();
      add(el("div", "note", "Compacting context…"));
      break;
    case "compaction":
      closeBlocks();
      endGroup();
      add(el("div", "note", ev.note));
      if (ev.state) setState(ev.state);
      break;
    case "context_edit": {
      closeBlocks();
      endGroup();
      if (ev.viewed) {
        add(el("div", "note viewed", `The model looked at ${ev.note}`));
      } else {
        const line = ev.you ? contextLine("You edited the context", ev.note)
          : contextLine("The model edited its context", ev.note, "own");
        if (view.editing) {                           // in its place, and in its place in the order of things
          line.dataset.seq = view.editing.dataset.seq;
          view.editing.replaceWith(line);
        } else add(line);
      }
      if (view.editing) view.editing.remove();
      view.editing = null;
      if (ev.state) setState(ev.state);
      break;
    }
    case "finish":
      closeBlocks();
      endGroup();
      if (ev.summary.trim()) add(sayNode(ev.summary, "say finish"));
      break;
    case "changes":
      closeBlocks();
      endGroup();
      add(el("div", "note")).append(filesChip(ev));
      if (!view.replaying) refreshChanged();
      break;
    case "external": {                                // another Umivo process works on this session
      if (view.replaying) break;
      const top = log.scrollTop, stick = nearBottom();
      drawHistory(ev.history, atWork(ev.state));
      setState(ev.state);
      if (!stick) { view.stuck = false; log.scrollTop = top; syncLatest(); }   // where the person was reading
      // "send it once that turn is done": it is done, and the note would stay to say otherwise
      if (!ev.state.elsewhere && $("notice").textContent.includes("another Umivo window or terminal")) notice("");
      refreshChanged();
      loadOverview().catch(() => {});
      if (ev.done) {
        announce("The model is done.");
        ended(view.session, view.state && view.state.title, "The model is done.");
      }
      break;
    }
    case "flags":                                     // pinned or archived in another tab
      setState(ev.state);
      break;
    case "interrupt":
      closeBlocks();
      endGroup();
      add(el("div", "receipt", "Stopped"));
      break;
    case "stopping":
      setStopping(true);
      break;
    case "retry":
      rollbackCall();
      retryState(ev);
      tick();
      break;
    case "retry_end":
      break;
    case "transport_fallback":
      rollbackCall();
      transportNotice(ev);
      tick();
      break;
    case "approval_request":
      if (!view.replaying) {
        renderApprovalCard(ev);
        tick();
        ended(view.session, view.state && view.state.title, "Требуется подтверждение команды");
      }
      break;
    case "state":
      if (ev.state && !view.replaying) setState(ev.state);
      break;
    case "approval_resolved":
      settleApprovalCard(ev.id, ev.decision);
      break;
    case "turn_end": {
      if (ev.state && !view.replaying) setState(ev.state);
      if (["error", "stopped_usage_limit", "stopped_refusal", "context_full"].includes(ev.status)) rollbackCall();
      view.callNodes = new Set();
      const cut = ev.status === "interrupted" && view.text && !view.replaying ? view.text.node : null;
      closeBlocks(Boolean(cut));                      // stopped: what it had is there at once, not still flowing
      if (cut) {                                      // what it had written stays in the conversation, for it too
        cut.classList.add("cut");
        cut.after(el("div", "note", ev.kept ? "Stopped mid-reply: the model has what it wrote so far."
          : "Stopped mid-reply: the model does not keep this part, and it is gone on a reload."));
      }
      for (const activeTool of view.tools) endTool(activeTool, { ok: false, status: "stopped", output: activeTool.live });
      view.tools = [];
      view.tool = null;
      endGroup();
      const good = ev.status === "replied" || ev.status === "done";
      if (!Array.isArray(view.state?.queued_messages)) {
        view.waiting = view.waiting.filter((note) => {
          if (good && note.dataset.mode === "queue") return true;
          note.remove();
          return false;
        });
      }
      syncOutbox();
      settle(foldTurn);
      view.workDescription = "";
      const text = good ? "" : ev.summary || ENDINGS[ev.status] || "The turn failed.";
      if (text) {
        const receipt = add(withLinks(el("div", "receipt " + (ev.status === "interrupted" ? "" : "err")), text));
        if (ev.status === "error" && view.asked) {      // as ChatGPT has it: the same message once more
          const again = el("button", "link again", "Try again");
          again.type = "button";
          again.title = "Rewind the conversation to before your last message and send it again";
          const { n, text: asked } = view.asked;
          again.addEventListener("click", () => tryAgain(n, asked));
          receipt.append(again);
        } else if (ev.status === "stopped_usage_limit") {
          const entry = readCachedLimits();
          const uItem = entry?.items?.find((r) => r.service === "Umivo" || r.id === "umivo");
          const summaryStr = String(ev.summary || "");
          const isChatGptLimit = /chatgpt\.com|ChatGPT plan/i.test(summaryStr);
          const isUmivoSummary = !isChatGptLimit && /Лимит Umivo исчерпан|лимит .*?исчерпан/i.test(summaryStr);
          const activeService = view.state?.service || serviceLimits.name || "";
          const isUmivo = !isChatGptLimit && (isUmivoQuotaService(activeService) || isUmivoSummary);
          if (isUmivo) {
            const qd = uItem?.quota_double;
            const isFree = uItem?.plan_code === "free";
            const cta = el("a", "link quota-double-link");
            cta.target = "_blank";
            cta.rel = "noopener noreferrer";
            cta.addEventListener("click", () => { limitsRefreshOnReturn = true; });
            if (qd?.eligible) {
              const mult = Number(qd.next_multiplier || 2);
              const price = formatRubKopeks(qd.price_kopeks);
              cta.href = resolveUmivoDoubleUrl(uItem, false);
              cta.textContent = `${umivoDoubleActionLabel(mult)}${price ? ` — ${price}` : ""} →`;
              cta.title = formatUmivoDoubleSchedule(qd);
            } else if (isFree) {
              const plusPrice = formatRubKopeks(uItem?.upgrade_price_kopeks || 49000);
              cta.href = resolveUmivoDoubleUrl(uItem, true);
              cta.textContent = `${trUi(`Перейти на Plus — ${plusPrice}`, `Upgrade to Plus — ${plusPrice}`, `升级到 Plus — ${plusPrice}`)} →`;
            } else {
              cta.href = resolveUmivoDoubleUrl(uItem, false);
              cta.textContent = `${umivoDoubleActionLabel(2)} →`;
            }
            receipt.append(cta);
          }
        }
      }
      if (ev.not_sent && ev.not_sent.length) {
        const back = !view.replaying && ev.give_back && ev.give_back.length;
        add(el("div", "note", "Not sent: " + ev.not_sent.join(" / ") + (back ? " · back in the input" : "")));
        if (back) {
          restoreUserMessage(ev.give_back.join("\n\n"));
          view.images.push(...(ev.returned_images || []));
          drawThumbs();
        }
      }
      if (!view.replaying) {
        if (good && ev.plan_mode && view.session) {
          renderPlanApproveCard();
        }
        announce(good ? "The model is done." : text);
        ended(view.session, view.state && view.state.title, good ? "The model is done." : text);
      }
      break;
    }
    default:
      break;
  }
}

// A turn ended in session *id*: while the person is elsewhere the Dock (or taskbar) says so, and with notifications
// on, the system does; a click on it brings the window up on that session.
function ended(id, title, body) {
  const away = document.hidden || !document.hasFocus();
  if (away && desktop && desktop.attention) desktop.attention();
  if (view.notify !== "system") return;
  if (!away) {                                        // in sight: only one the person is not looking at is said
    if (id !== view.session) {
      toast(`“${title || "a session"}” is done`, ["Open", () => guard(openSession)(id)], "done");
    }
    return;
  }
  if (desktop && desktop.notify) {                    // the app's own card (desktop/notice.js), in the page's look
    desktop.notify(title || "Umivo", body, id, { ok: body === "The model is done.",
      dark: getComputedStyle(document.documentElement).colorScheme === "dark", lang: document.documentElement.lang });
    return;
  }
  if (!window.Notification || Notification.permission !== "granted") return;
  try {
    const note = new Notification(title || "Umivo", { body, tag: `umivo-${id}` });
    note.onclick = () => {
      window.focus();
      if (desktop && desktop.focus) desktop.focus();
      note.close();
      if (id && id !== view.session) guard(openSession)(id);
    };
  } catch { /* a browser that only shows them from a service worker */ }
}

// An error often names the page that fixes it (credits, keys, status): its links can be followed.
function withLinks(node, text) {
  for (const [i, part] of text.split(/(https?:\/\/[^\s<>"']+[^\s<>"'.,;:!?)])/).entries()) {
    if (i % 2 === 0) { if (part) node.append(part); continue; }
    const a = el("a", "", part);
    a.href = part;
    a.target = "_blank";
    a.rel = "noopener noreferrer";
    node.append(a);
  }
  return node;
}

// Keep the turn anchors for the timeline, rewind and keyboard navigation. Only
// materialize old Markdown (including code, images and toolbars) near the viewport.
view.olderReplies = typeof IntersectionObserver === "undefined" ? null : new IntersectionObserver(entries => {
  if (!entries.some(e => e.isIntersecting)) return;
  const edge = log.getBoundingClientRect().top;
  const anchor = [...log.children].find(n => n.getBoundingClientRect().bottom > edge);
  const top = anchor?.getBoundingClientRect().top;
  const pinned = fromBottom() < 8;
  for (const e of entries) if (e.isIntersecting && e.target.isConnected) expandReply(e.target);
  if (pinned) toBottom();
  else if (anchor) {
    // Force layout before reading scrollTop so native scroll anchoring runs first.
    const shift = anchor.getBoundingClientRect().top - top;
    log.scrollTop += shift;
  }
}, {root: log, rootMargin: "800px 0px"});

function expandReply(node) {
  if (!node.hasAttribute("data-deferred")) return;
  view.olderReplies.unobserve(node);
  node.removeAttribute("data-deferred");
  node.style.minHeight = "";
  fillSay(node, node.dataset.raw);
}

function historyReply(ev) {
  const cls = ev.cut ? "say cut" : "say";
  if (!view.deferReplies) return sayNode(ev.text, cls);
  const node = el("div", cls);
  node.dataset.raw = ev.text;
  node.dataset.deferred = "";
  node.style.minHeight = Math.min(1200, 48 + 24 * (ev.text.split("\n").length + Math.floor(ev.text.length / 90))) + "px";
  view.olderReplies.observe(node);
  return node;
}

function drawHistory(history, busy = false) {
  view.olderReplies?.disconnect();
  clearTimeout(view.retryTimer);
  view.retry = null;
  view.callNodes = new Set();
  view.text = view.tool = view.group = view.editing = null;
  view.tools = [];
  view.workDescription = "";
  view.paced = new Set();
  view.waiting = [];
  syncOutbox();
  view.userMessages = new Set();
  view.sent = [];
  view.asked = null;
  view.clock = 0;
  setWorking(false);
  log.replaceChildren();
  if (!history.length) { log.append(welcome()); toBottom(); return; }
  // Opened mid-turn: all trailing unfinished tool calls (including parallel batches) are still running.
  let split = history.length;
  if (busy) {
    while (split > 0 && history[split - 1].type === "tool" && !history[split - 1].done) split--;
  }
  const runningTools = busy ? history.slice(split) : [];
  view.replaying = true;
  let recent = 0, turns = 0;
  if (view.olderReplies) {
    for (let i = split - 1; i >= 0; --i) {
      if (history[i].type === "user" && !history[i].queued && ++turns === 30) { recent = i; break; }
    }
  }
  try {
    for (let i = 0; i < split; ++i) {
      view.deferReplies = i < recent;
      show(history[i]);
    }
  } finally { view.deferReplies = false; }
  closeBlocks();
  if (runningTools.length) {
    view.tools = runningTools.map((ev) => {
      const activeTool = addTool(ev.name, ev.args);
      activeTool.name = ev.name;
      return activeTool;
    });
    view.tool = view.tools[0];
  }
  if (!busy) { endGroup(); foldTurn(); }
  view.replaying = false;
  if (busy) { ensureLive(); foldLive(); }             // opened while the model works
  if (busy) view.clock = Date.now();
  toBottom();
  log.classList.add("arriving");
  clearTimeout(view.arriving);
  view.arriving = setTimeout(() => log.classList.remove("arriving"), 260);
}

// Toolbars and images have state of their own: keep focus, loaded pixels and pending requests as tokens arrive.
function renderMarkdown(node, text) {
  const selected = view.replaying ? null : getSelection();
  if (selected && !selected.isCollapsed && node.contains(selected.anchorNode)) {
    clearTimeout(node._renderTimer);
    node._renderTimer = setTimeout(() => { if (node.isConnected) renderMarkdown(node, text); }, 200);
    return;
  }
  clearTimeout(node._renderTimer);
  const html = markdown(text);
  // The parser identifies complete blocks before its mutable tail. Reuse their
  // actual nodes only while that exact HTML prefix is still present.
  const stable = !view.replaying && typeof mdCache !== "undefined" && mdCache.fullHtml === html ? mdCache.html : "";
  const prev = node._mdPrefix;
  const reuse = prev && prev.end.parentNode === node && (stable === prev.html || stable.startsWith(prev.html + "\n"));
  const from = reuse ? prev.html.length : 0;
  const template = document.createElement("template");
  template.innerHTML = html.slice(from);
  // Moving a live image into a template's inert document restarts its load, even if its src is unchanged.
  const content = document.adoptNode(template.content);
  const focus = view.replaying ? null : node.contains(document.activeElement) ? document.activeElement : null;
  const suffix = selector => {
    if (!reuse) return [...node.querySelectorAll(selector)];
    const matches = [];
    for (let n = prev.end.nextElementSibling; n; n = n.nextElementSibling) {
      if (n.matches(selector)) matches.push(n);
      matches.push(...n.querySelectorAll(selector));
    }
    return matches;
  };
  const old = suffix(".code");
  const scrolls = old.length ? old.map((block) => block.querySelector("pre").scrollLeft) : null;
  const nextCodes = content.querySelectorAll(".code");
  if (old.length) {
    nextCodes.forEach((block, i) => {
      const previous = old[i];
      const next = block.querySelector("code");
      const nextHtml = next.innerHTML;
      const nextLang = block.querySelector(".code-bar > span").textContent;
      if (!previous) { block._codeHtml = nextHtml; block._langLabel = nextLang; return; }
      if (previous._codeHtml !== nextHtml) {
        previous.querySelector("code").innerHTML = nextHtml;
        previous._codeHtml = nextHtml;
      }
      if (previous._langLabel !== nextLang) {
        previous.querySelector(".code-bar > span").textContent = nextLang;
        previous._langLabel = nextLang;
      }
      block.replaceWith(previous);
    });
  } else {
    nextCodes.forEach((block) => {
      block._codeHtml = block.querySelector("code").innerHTML;
      block._langLabel = block.querySelector(".code-bar > span").textContent;
    });
  }
  const existingImgs = suffix("img.md-img, code.md-img-error");
  if (existingImgs.length) {
    const incomingImgs = content.querySelectorAll("img.md-img");
    if (incomingImgs.length) {
      const images = new Map();
      const imageKey = (img) => JSON.stringify([img.dataset.path, img.alt ?? img.dataset.alt]);
      for (const img of existingImgs) {
        const key = imageKey(img), matches = images.get(key) || [];
        matches.push(img);
        images.set(key, matches);
      }
      incomingImgs.forEach((img) => {
        // Each occurrence owns a node, including failed loads so each token cannot start another failing request.
        const previous = images.get(imageKey(img))?.shift();
        if (previous) img.replaceWith(previous.closest(".md-img-wrap") || previous);
      });
    }
  }
  const foot = node.querySelector(":scope > .foot"), copyButton = node.querySelector(":scope > .copy-all");
  const changed = node.querySelector(":scope > .note.changed");   // folded in by foldTurn while it still flowed
  // Locate the last stable block in the new fragment before moving its children.
  let end = reuse ? prev.end : null;
  if (stable.length > from) {
    const tail = document.createElement("template");
    tail.innerHTML = html.slice(stable.length);
    end = content.children[content.childElementCount - tail.content.childElementCount - 1];
  }
  if (reuse) {
    while (node.lastChild !== prev.end) node.lastChild.remove();
    node.append(content);
  } else node.replaceChildren(content);
  node._mdPrefix = stable && end ? {html: stable, end} : null;
  if (scrolls) old.forEach((block, i) => { if (scrolls[i]) block.querySelector("pre").scrollLeft = scrolls[i]; });
  if (copyButton) node.prepend(copyButton);
  if (changed) node.append(changed);
  if (foot) node.append(foot);
  if (focus?.isConnected) focus.focus({ preventScroll: true });
  bindReplyImages(node);
}

// Keep a character at the same screen height when wrapping changes, not merely the old scrollTop in pixels.
function readingPosition() {
  if (nearBottom()) return { bottom: true };
  const bounds = log.getBoundingClientRect();
  const x = Math.min(bounds.right - 28, bounds.left + Math.max(50, bounds.width * .4));
  const y = bounds.top + 32;
  const range = document.caretRangeFromPoint?.(x, y);
  if (range && log.contains(range.startContainer) && range.startContainer.nodeType === Node.TEXT_NODE) {
    const count = range.startContainer.length;
    if (count) {
      const at = Math.min(range.startOffset, count - 1);
      range.setStart(range.startContainer, at);
      range.setEnd(range.startContainer, at + 1);
      return { range, top: range.getBoundingClientRect().top };
    }
  }
  const kids = log.children;
  let lo = 0, hi = kids.length;
  while (lo < hi) {
    const mid = (lo + hi) >>> 1;
    if (kids[mid].getBoundingClientRect().bottom > bounds.top + 4) hi = mid;
    else lo = mid + 1;
  }
  const element = kids[lo];
  return element ? { element, top: element.getBoundingClientRect().top } : null;
}
function restoreReading(position) {
  if (!position) return;
  if (position.bottom) { if (nearBottom()) toBottom(); return; }
  const target = position.range || position.element;
  const connected = position.range ? log.contains(position.range.startContainer) : position.element.isConnected;
  if (!connected) return;
  const rect = target.getBoundingClientRect();
  if (!rect.height) return;                           // its fold was intentionally closed
  log.scrollTop += rect.top - position.top;
  lastScrollTop = log.scrollTop;
}

let drawerRequest = 0;
const fileTabs = [];
let activeFile = null, fileTabSequence = 0;
const savePreviewScroll = () => {
  if (activeFile?.panel && !activeFile.panelLoading && !activeFile.panel.hidden) {
    activeFile.scroll = activeFile.panel.scrollTop;
  }
};
function refreshFile(tab) {
  if (tab.sid !== view.session) return;
  if (activeFile === tab) savePreviewScroll();
  tab.panel?.remove();
  tab.panel = null;
  delete tab.data;
  delete tab.error;
  tab.requested = false;
  tab.loading = true;
  previewFile(tab.sid, tab.path);
}
const previewIcon = (name, label, action) => iconBtn(name, label, action);
function previewFile(sid, path, line = 0) {
  if (sid !== view.session) return;
  if (isImagePath(path)) {
    void showPicture(authURL(`/api/sessions/${sid}/file?path=${encodeURIComponent(path)}`), baseName(path), path);
    return;
  }
  drawerRequest++;
  let tab = fileTabs.find((t) => t.sid === sid && t.path === path);
  if (!tab) {
    tab = { sid, path, loading: true, source: false, scroll: 0, id: ++fileTabSequence };
    fileTabs.push(tab);
    if (fileTabs.length > 12) fileTabs.shift().panel?.remove();
  }
  if (Number.isSafeInteger(line) && line > 0) tab.pendingLine = line;
  if (activeFile === tab && view.drawer === "files" && tab.panel?.isConnected && !tab.loading && !tab.pendingLine) {
    return;
  }
  if (view.drawer === "files") savePreviewScroll();
  activeFile = tab;
  drawFilePreview();
  if (tab.data || tab.error || tab.requested) return;
  tab.requested = true;
  const reqSeq = (tab.reqSeq = (tab.reqSeq || 0) + 1);
  api(`/api/sessions/${sid}/file-preview?path=${encodeURIComponent(path)}`).then((data) => {
    if (tab.reqSeq !== reqSeq) return;
    tab.data = tab.info = data;
  }).catch((err) => {
    if (tab.reqSeq !== reqSeq) return;
    tab.error = err.message; tab.info = err.file;
  }).finally(() => {
    if (tab.reqSeq !== reqSeq) return;
    tab.loading = false;
    if (view.session === sid && view.drawer === "files" && activeFile === tab) drawFilePreview();
  });
}
function drawFilePreview() {
  const tab = activeFile;
  if (!tab || tab.sid !== view.session) return;
  // A document-looking symlink can resolve to an image; the server's classification takes precedence.
  if (tab.data?.kind === "image") {
    fileTabs.splice(fileTabs.indexOf(tab), 1);
    tab.panel?.remove();
    activeFile = fileTabs.filter((t) => t.sid === tab.sid).at(-1) || null;
    if (activeFile) drawFilePreview(); else closeDrawer();
    const { path, name } = tab.data;
    void showPicture(authURL(`/api/sessions/${tab.sid}/file?path=${encodeURIComponent(path)}`), name, path);
    return;
  }
  const focusTabs = $("drawer-tools").contains(document.activeElement);
  const previewKey = `${tab.sid}:${tab.path}`;
  if (view.drawer === "files" && $("drawer-body").dataset.previewKey === previewKey) {
    savePreviewScroll();
  }
  const tabs = el("div", "file-tabs");
  tabs.setAttribute("role", "tablist");
  tabs.setAttribute("aria-label", "Previewed files");
  const available = fileTabs.filter((t) => t.sid === tab.sid);
  available.forEach((t, i) => {
    const item = el("span", "file-tab" + (t === tab ? " current" : ""));
    const select = el("button", "tab-name");
    select.innerHTML = fileIcon(t.path);
    select.append(el("span", "file-name", baseName(t.path)));
    select.type = "button";
    select.title = t.path;
    select.setAttribute("role", "tab");
    select.id = `file-tab-${t.id}`;
    select.setAttribute("aria-controls", `file-preview-panel-${t.id}`);
    select.setAttribute("aria-selected", String(t === tab));
    select.tabIndex = t === tab ? 0 : -1;
    select.addEventListener("click", () => previewFile(t.sid, t.path));
    select.addEventListener("contextmenu", (event) => {
      event.preventDefault(); void fileMenu(select, t.sid, t.path);
    });
    select.addEventListener("keydown", (event) => {
      if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
      event.preventDefault();
      const n = event.key === "Home" ? 0 : event.key === "End" ? available.length - 1
        : (i + (event.key === "ArrowLeft" ? available.length - 1 : 1)) % available.length;
      previewFile(available[n].sid, available[n].path);
      $("drawer-tools").querySelector('[role="tab"][aria-selected="true"]')?.focus();
    });
    const close = el("button", "icon", "×");
    close.type = "button";
    close.setAttribute("aria-label", `Close ${baseName(t.path)}`);
    close.addEventListener("click", () => {
      savePreviewScroll();
      fileTabs.splice(fileTabs.indexOf(t), 1);
      t.panel?.remove();
      if (t === activeFile) activeFile = available[i + 1] || available[i - 1] || null;
      if (activeFile) {
        drawFilePreview();
        $("drawer-tools").querySelector('[role="tab"][aria-selected="true"]')?.focus();
      } else closeDrawer();
    });
    item.append(select, close);
    tabs.append(item);
  });
  const toolbar = el("div", "preview-toolbar");
  const files = previewIcon("folder", "Browse files", () => window.umivoWorkbench?.open("files"));
  const breadcrumb = el("div", "preview-breadcrumb");
  const fullPath = tab.info?.path || tab.path;
  breadcrumb.title = fullPath;
  const parent = baseName(fullPath.replaceAll("\\", "/").split("/").slice(0, -1).join("/"));
  if (parent && parent !== "/") breadcrumb.append(el("span", "preview-parent file-name", parent),
    el("span", "preview-separator", "›"));
  const filename = el("span", "preview-filename file-name", baseName(tab.path));
  breadcrumb.append(filename);
  breadcrumb.addEventListener("contextmenu", (event) => {
    event.preventDefault(); void fileMenu(breadcrumb, tab.sid, tab.path);
  });
  const tools = el("div", "preview-tools");
  const PREVIEW_ZOOMS = [0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1, 1.15, 1.3, 1.5, 1.75, 2, 2.5];
  const computePagesFitZoom = () => {
    const first = tab.panel?.querySelector(".office-page-sheet");
    const baseW = Number(first?.dataset.baseW || 0);
    const availW = (tab.panel?.clientWidth || $("drawer")?.clientWidth || 640) - 40;
    if (!baseW || availW <= 120) return 1;
    const raw = Math.min(1, Math.max(0.4, availW / baseW));
    return Math.round(raw * 20) / 20;
  };
  let syncZoomUi = () => {};
  const applyPreviewZoom = (preserveCenter = false) => {
    const z = tab.zoom || 1;
    if (tab.data?.kind === "pages") {
      const panel = tab.panel;
      if (!panel) return;
      const cx = preserveCenter && panel.scrollWidth > 0 ? (panel.scrollLeft + panel.clientWidth / 2) / panel.scrollWidth : null;
      const cy = preserveCenter && panel.scrollHeight > 0 ? (panel.scrollTop + panel.clientHeight / 2) / panel.scrollHeight : null;
      for (const sheet of panel.querySelectorAll(".office-page-sheet")) {
        const baseW = Number(sheet.dataset.baseW || 794);
        sheet.style.width = `${Math.round(baseW * z)}px`;
      }
      if (cx !== null && cy !== null) {
        panel.scrollLeft = Math.max(0, cx * panel.scrollWidth - panel.clientWidth / 2);
        panel.scrollTop = Math.max(0, cy * panel.scrollHeight - panel.clientHeight / 2);
      }
      return;
    }
    const target = tab.panel?.querySelector(".preview-markdown, .preview-source, .data-table, .preview-html, .preview-pdf");
    if (target) target.style.zoom = z === 1 ? "" : String(z);
  };
  const refresh = previewIcon("refresh", "Refresh", () => refreshFile(tab));
  refresh.disabled = tab.loading;
  const more = previewIcon("more", "File actions", () => {
    const extra = tab.data?.kind === "pdf" ? ["-", [tab.pdfControls ? "Hide PDF controls" : "Show PDF controls", () => {
      tab.pdfControls = !tab.pdfControls;
      tab.panel?.remove();
      tab.panel = null;
      drawFilePreview();
    }]] : [];
    void fileMenu(more, tab.sid, tab.path, extra);
  });
  more.setAttribute("aria-haspopup", "menu");
  const downloadTool = previewIcon("download", "Download", () => {
    void downloadFile(tab.sid, tab.path, tab.info?.name || baseName(tab.path));
  });
  downloadTool.disabled = tab.loading;
  if (!tab.error && !tab.loading && tab.data) {
    const zoomGroup = el("div", "preview-zoom");
    const curZoom = () => tab.zoom || 1;
    const zoomLabel = el("button", "preview-zoom-val", `${Math.round(curZoom() * 100)}%`);
    zoomLabel.type = "button";
    zoomLabel.title = "Reset zoom";
    zoomLabel.setAttribute("aria-label", "Reset zoom");
    const stepZoom = (dir) => {
      const z = curZoom();
      let idx;
      if (dir > 0) {
        idx = PREVIEW_ZOOMS.findIndex((v) => v > z + 0.01);
        if (idx < 0) idx = PREVIEW_ZOOMS.length - 1;
      } else {
        idx = PREVIEW_ZOOMS.length - 1;
        while (idx > 0 && PREVIEW_ZOOMS[idx] >= z - 0.01) idx--;
      }
      tab.zoom = PREVIEW_ZOOMS[idx];
      syncZoomUi();
      applyPreviewZoom(true);
    };
    const zoomOut = previewIcon("minus", "Zoom out", () => stepZoom(-1));
    zoomOut.classList.add("preview-zoom-out");
    const zoomIn = previewIcon("plus", "Zoom in", () => stepZoom(1));
    zoomIn.classList.add("preview-zoom-in");
    syncZoomUi = () => {
      const z = curZoom();
      zoomLabel.textContent = `${Math.round(z * 100)}%`;
      zoomOut.disabled = z <= PREVIEW_ZOOMS[0] + 0.001;
      zoomIn.disabled = z >= PREVIEW_ZOOMS[PREVIEW_ZOOMS.length - 1] - 0.001;
    };
    tab._syncZoomUi = syncZoomUi;
    tab._applyZoom = applyPreviewZoom;
    zoomLabel.addEventListener("click", () => {
      if (tab.data?.kind === "pages") {
        const fit = computePagesFitZoom();
        tab.fitZoom = fit;
        tab.zoom = Math.abs(curZoom() - fit) < 0.03 ? 1 : fit;
      } else {
        tab.zoom = 1;
      }
      syncZoomUi();
      applyPreviewZoom(true);
    });
    syncZoomUi();
    const sep = el("span", "preview-tools-sep");
    sep.setAttribute("aria-hidden", "true");
    zoomGroup.append(zoomOut, zoomLabel, zoomIn);
    tools.append(zoomGroup, sep);
  }
  if (tab.info?.can_browse) {                    // the server reports false for a remote/cloud file
    tools.append(previewIcon("external", "Open in browser", () => fileAction(tab.sid, tab.path, "browser")));
  }
  tools.append(downloadTool, refresh, more);
  toolbar.append(files, breadcrumb, tools);
  if (tab.pendingLine && !tab.source && ["html", "text"].includes(tab.data?.kind)) {
    tab.source = true;
    tab.panel?.remove();
    tab.panel = null;
  }
  if (!tab.panel || tab.panelLoading !== tab.loading) {
    tab.panelLoading = tab.loading;
    tab.panel?.remove();
    const panel = tab.panel = el("div", "file-preview");
    panel.id = `file-preview-panel-${tab.id}`;
    panel.setAttribute("aria-labelledby", `file-tab-${tab.id}`);
    panel.setAttribute("role", "tabpanel");
    panel.tabIndex = 0;
    panel.setAttribute("aria-label", baseName(tab.path));
    panel.setAttribute("aria-busy", String(tab.loading));
    if (tab.loading) panel.append(el("p", "lede", "Loading file…"));
    else if (tab.error) {
      const empty = el("div", "preview-unavailable");
      const type = el("span", "preview-file-icon");
      type.innerHTML = fileIcon(tab.path);
      empty.append(type, el("h3", "", "Preview unavailable"), el("p", "preview-error", tab.error));
      const actions = el("div", "preview-fallback-actions");
      if (tab.info?.can_open || tab.info?.can_browse) {   // the server reports false for a remote file
        const open = el("button", "btn", tab.info.can_browse ? "Open in browser" : "Open with default app");
        open.type = "button";
        open.addEventListener("click", () => fileAction(tab.sid, tab.path, tab.info.can_browse ? "browser" : "open"));
        actions.append(open);
      }
      if (tab.info) {
        const primary = !tab.info.can_open && !tab.info.can_browse;
        const download = el("button", primary ? "btn ink" : "btn", "Download");
        download.type = "button";
        download.addEventListener("click", () => { void downloadFile(tab.sid, tab.path, tab.info.name); });
        actions.append(download);
      }
      empty.append(actions);
      panel.append(empty);
    } else if (tab.data.kind === "html" && tab.data.preview_url && !tab.source) {
      // in an SSH workspace the server sends no live preview URL: HTML is source only there
      const frame = el("iframe", "preview-html");
      frame.title = tab.data.name;
      frame.setAttribute("sandbox", "allow-scripts");
      frame.referrerPolicy = "no-referrer";
      frame.src = tab.data.preview_url;
      panel.classList.add("html-document");
      panel.append(frame);
    } else if (tab.data.kind === "pdf") {
      const frame = el("iframe", "preview-pdf");
      frame.title = tab.data.name;
      // Keep Chromium's native, selectable PDF renderer; its navigation chrome is opt-in, not another nested app.
      frame.src = authURL(`/api/sessions/${tab.sid}/pdf?path=${encodeURIComponent(tab.path)}`)
        + `#toolbar=${tab.pdfControls ? 1 : 0}&navpanes=0&pagemode=none&view=FitH`;
      panel.classList.add("pdf-document");
      panel.append(frame);
    } else if (tab.data.kind === "pages") {
      panel.classList.add("pages-document");
      const stack = el("div", "office-pages");
      const dpi = tab.data.dpi || 150;
      const pages = tab.data.pages || [];
      for (const p of pages) {
        const sheet = el("figure", "office-page-sheet");
        const baseW = Math.max(320, Math.round((p.w || 1240) * (96 / dpi)));
        sheet.dataset.baseW = String(baseW);
        sheet.style.width = `${baseW}px`;
        if (p.w && p.h) sheet.style.aspectRatio = `${p.w} / ${p.h}`;
        const img = el("img");
        img.src = authURL(`/api/sessions/${tab.sid}/office-page/${tab.data.render_key}/${p.n}`);
        img.alt = `Page ${p.n}`;
        img.loading = p.n <= 2 ? "eager" : "lazy";
        img.draggable = false;
        sheet.append(img);
        stack.append(sheet);
        if (pages.length > 1) {
          stack.append(el("div", "office-page-num", `${p.n} / ${tab.data.total_pages || pages.length}`));
        }
      }
      if (tab.data.cut) {
        stack.append(el("p", "office-page-note", "Download the file to view the full document."));
      }
      panel.append(stack);
      panel.addEventListener("wheel", (event) => {
        if (!event.ctrlKey && !event.metaKey) return;
        event.preventDefault();
        const factor = Math.exp(-Math.max(-200, Math.min(200, event.deltaY)) * 0.004);
        tab.zoom = Math.max(PREVIEW_ZOOMS[0], Math.min(PREVIEW_ZOOMS[PREVIEW_ZOOMS.length - 1], (tab.zoom || 1) * factor));
        tab._syncZoomUi?.();
        tab._applyZoom?.(true);
      }, { passive: false });
    } else if (tab.data.kind === "office") {
      const body = el("div", "say preview-markdown");
      body.innerHTML = markdown(tab.data.markdown || "");
      const meta = [fileSize(tab.data.size)];
      if (tab.data.slides) meta.push(`${tab.data.slides} slides`);
      if (tab.data.images) meta.push(`${tab.data.images} img`);
      panel.append(el("p", "lede", `Read only · ${meta.join(" · ")}`), body);
      if (tab.data.cut) panel.append(el("p", "lede", "Download the file to view the full document."));
    } else if (tab.data.kind === "csv") {
      const table = el("table", "data-table");
      for (const [i, row] of tab.data.rows.entries()) {
        const tr = el("tr");
        tr.append(el("th", "", i + 1), ...row.map((cell) => el(i === 0 ? "th" : "td", "", cell)));
        table.append(tr);
      }
      panel.append(el("p", "lede", "Read only · first 1,000 rows / 100 columns"), table);
      if (tab.data.cut) panel.append(el("p", "lede", "More rows available in the downloaded file."));
    } else {
      const md = /\.(md|markdown)$/i.test(tab.data.name);
      const body = el("div", md && !tab.source ? "say preview-markdown" : "preview-source");
      if (md && !tab.source) {
        body.innerHTML = markdown(tab.data.text);
        bindReplyImages(body);
      } else body.innerHTML = codeBlock(tab.data.text, tab.data.name.split(".").pop());
      panel.append(el("p", "lede", `Read only · ${fileSize(tab.data.size)}`), body);
    }
  }
  if ((tab.data?.kind === "html" && tab.data.preview_url)
    || (tab.data?.kind === "text" && /\.(md|markdown)$/i.test(tab.data.name))) {
    const mode = el("button", "preview-mode", tab.source ? "Rendered" : "Source");
    mode.type = "button";
    const language = tab.data.kind === "html" ? "HTML" : "Markdown";
    mode.setAttribute("aria-label", tab.source ? `Show rendered ${language}` : `Show ${language} source`);
    mode.addEventListener("click", () => {
      savePreviewScroll();
      tab.source = !tab.source;
      tab.panel?.remove();
      tab.panel = null;
      drawFilePreview();
    });
    tools.prepend(mode);
  }
  // Inactive documents stay mounted: detaching a PDF iframe loses its page, selection and zoom.
  const host = $("drawer-body").querySelector(".preview-content") || el("div", "preview-content");
  for (const t of fileTabs) {
    if (!t.panel || t.sid !== tab.sid) { t.panel?.remove(); continue; }
    if (t.panel.parentNode !== host) host.append(t.panel);
    t.panel.hidden = t !== tab;
  }
  openDrawer("files", "File preview", [tabs], [toolbar, host]);
  if (tab.data?.kind === "pages" && tab.zoom === undefined) {
    const initFit = () => {
      if (tab.zoom !== undefined) return;
      tab.fitZoom = computePagesFitZoom();
      tab.zoom = tab.fitZoom;
      syncZoomUi();
      applyPreviewZoom(false);
    };
    if (tab.panel?.clientWidth > 120) initFit();
    else requestAnimationFrame(initFit);
  } else {
    applyPreviewZoom(false);
  }
  tab.panel.scrollTop = tab.scroll;
  if (tab.pendingLine && !tab.loading) {
    const code = tab.panel.querySelector(".preview-source pre code");
    if (code) revealSourceLine(code, tab.pendingLine);
    delete tab.pendingLine;
  }
  $("drawer-body").dataset.previewKey = previewKey;
  const selectedTab = tabs.querySelector('[aria-selected="true"]');
  if (focusTabs) selectedTab?.focus({ preventScroll: true });
  selectedTab?.scrollIntoView({ block: "nearest", inline: "nearest" });
}

// Syntax highlighting can split one source line across several text nodes, or span multiple lines.
function revealSourceLine(code, line) {
  const previous = code.querySelector(".source-position");
  if (previous) {
    const parent = previous.parentNode;
    previous.remove();
    parent.normalize();  // Rejoin the text node split by insertNode before placing the next marker.
  }
  const walk = document.createTreeWalker(code, NodeFilter.SHOW_TEXT);
  let remaining = line - 1;
  for (let node; (node = walk.nextNode());) {
    const text = node.data;
    let offset = 0;
    while (remaining > 0) {
      const newline = text.indexOf("\n", offset);
      if (newline < 0) break;
      remaining--;
      offset = newline + 1;
    }
    if (remaining) continue;
    const marker = el("span", "source-position");
    marker.title = `L${line}`;
    const range = document.createRange();
    range.setStart(node, offset);
    range.insertNode(marker);
    marker.scrollIntoView({ block: "center", inline: "nearest" });
    return;
  }
}

// The line a search found, cut so the match is in view however long the line, and the match marked. *before* is
// how much leads up to the match: less in the narrow sidebar than in Go anywhere.
function hitLine(line, q, before = 24) {
  let at = q ? line.toLowerCase().indexOf(q) : -1;
  if (at > before) { line = "…" + line.slice(at - before); at = before + 1; }
  const node = el("span", "line");
  if (at < 0) { node.textContent = line; return node; }
  node.append(line.slice(0, at), el("mark", "", line.slice(at, at + q.length)), line.slice(at + q.length));
  return node;
}

function commandPalette() {
  closeMenus();
  const trUi = (value) => window.umivoTranslate?.(value) || value;
  openDialog((box, done) => {
    box.setAttribute("aria-label", trUi("Quick switcher"));
    const head = el("div", "palette-head");
    head.append(
      el("h2", "", trUi("Go anywhere")),
      iconBtn("close", trUi("Close"), () => done(null), "icon palette-close", `${trUi("Close")} (Esc)`),
    );
    box.append(head);
    const search = el("input", "palette-search");
    search.type = "search";
    search.placeholder = "Search sessions, projects and actions…";
    search.setAttribute("aria-label", search.placeholder);
    search.setAttribute("role", "combobox");
    search.setAttribute("aria-expanded", "true");
    search.setAttribute("aria-autocomplete", "list");
    search.setAttribute("aria-controls", "palette-results");
    search.autocomplete = "off";
    const results = el("div", "palette-results");
    results.id = "palette-results";
    results.setAttribute("role", "listbox");
    results.setAttribute("aria-label", "Quick switcher results");
    const status = el("p", "lede");
    status.setAttribute("role", "status");
    let choices = [], at = 0, generation = 0, timer;
    let pressing = false, redraw = false, pendingFound = null;
    results.addEventListener("pointerdown", () => { pressing = true; });
    const release = () => {
      pressing = false;
      // Preserve the pressed row until its click fires, even if a search finishes between down and up.
      setTimeout(() => {
        if (redraw && box.open && search.isConnected) draw(pendingFound);
        redraw = false; pendingFound = null;
      });
    };
    box.addEventListener("pointerup", release);
    box.addEventListener("pointercancel", release);
    box.addEventListener("close", () => {
      box.removeEventListener("pointerup", release);
      box.removeEventListener("pointercancel", release);
    }, { once: true });
    const run = (item) => { done(null); item.run(); };
    const mark = () => {
      results.querySelectorAll('[role="option"]').forEach((row, i) => {
        row.classList.toggle("on", i === at);
        row.setAttribute("aria-selected", String(i === at));
        if (i === at) {
          search.setAttribute("aria-activedescendant", row.id);
          row.scrollIntoView({ block: "nearest" });
        }
      });
      if (!choices.length) search.removeAttribute("aria-activedescendant");
    };
    const draw = (found = null) => {
      if (pressing) { redraw = true; pendingFound = found; return; }
      const q = search.value.trim().toLowerCase();
      const matches = (text) => text.toLowerCase().includes(q);
      const projects = view.overview?.projects || [];
      const sessions = found ? found.hits : sessionGroups(view.overview).flatMap((p) => p.sessions || [])
        .sort((a, b) => (b.updated || 0) - (a.updated || 0));
      const groups = [
        ["Sessions", sessions.filter((s) => found || matches(s.title || "")).slice(0, 40).map((s) => ({
          label: s.title || "(no title)", detail: s.project || "No project", line: found ? s.line : "",
          run: () => guard(openSession)(s.id),
        }))],
        ["Projects", (found ? found.projects : projects.filter((p) => matches(p.name))).filter((p) => !p.missing)
          .slice(0, 20).map((p) => ({ label: p.name, detail: short(p.path), run: () => guard(openFolder)(p.path) }))],
        ["Actions", [
          ...(matches("Filter sessions") || matches(trUi("Filter sessions")) ? [{
            label: trUi("Filter sessions"), detail: trUi("Search in the sidebar"), run: filterSessions,
          }] : []),
          ...(view.overview?.no_project?.archived && (matches("Archived conversations") || matches(trUi("Archived conversations")))
            ? [{ label: trUi("Archived conversations"), detail: String(view.overview.no_project.archived),
              run: () => showArchived(view.overview.no_project) }] : []),
          ...(matches("New conversation Start without a project") || matches(trUi("New conversation")) ? [{
            label: trUi("New conversation"), detail: trUi("Start without a project"), run: () => newConversation(),
          }] : []),
          ...(window.umivoWorkbench?.actions() || []).filter((a) => matches(a.label + " " + a.detail)),
          ...COMMANDS.filter(([name, desc]) => matches(name + " " + desc)).map(([name, detail]) => ({
            label: name, detail, hint: name === "/new" ? `${MOD}N` : "", run: () => runCommand(name),
          })),
        ]],
      ];
      choices = [];
      results.replaceChildren();
      for (const [title, items] of groups) {
        if (!items.length) continue;
        results.append(el("h3", "model-heading", title));
        for (const item of items) {
          const i = choices.length;
          choices.push(item);
          const button = el("button", "palette-option");
          button.type = "button";
          button.tabIndex = -1;
          button.id = `palette-option-${i}`;
          button.setAttribute("role", "option");
          // a row's own shortcut is always shown; the Enter mark only on the row Enter would open
          const name = el("span", "name", item.label);
          // found in the conversation, not the title: the line it is in tells two sessions with like titles apart
          const main = item.line ? el("span", "main") : name;
          if (item.line) { button.classList.add("hit"); main.append(name, hitLine(item.line, q)); }
          button.append(main, el("small", "", item.detail), el("kbd", item.hint ? "" : "enter", item.hint || "↵"));
          button.addEventListener("click", () => run(item));
          button.addEventListener("pointermove", () => { if (at !== i) { at = i; mark(); } });
          results.append(button);
        }
      }
      at = 0;
      status.textContent = choices.length ? "↑ ↓ to choose · Enter to open · Esc to close" : "No matches";
      mark();
    };
    search.addEventListener("input", () => {
      const mine = ++generation, q = search.value.trim();
      clearTimeout(timer);
      draw();
      if (!q) return;
      status.textContent = "Searching conversations…";
      timer = setTimeout(async () => {
        try {
          const found = await api(withCwd(`/api/search?q=${encodeURIComponent(q)}`));
          if (mine === generation && box.open && search.isConnected) draw(found);
        } catch (err) { if (mine === generation && search.isConnected) status.textContent = err.message; }
      }, 160);
    });
    search.addEventListener("keydown", (event) => {
      if (event.isComposing) return;
      if (["ArrowDown", "ArrowUp"].includes(event.key)) {
        event.preventDefault();
        at = (at + (event.key === "ArrowDown" ? 1 : choices.length - 1)) % Math.max(1, choices.length);
        mark();
      } else if (event.key === "Enter") { event.preventDefault(); if (choices[at]) run(choices[at]); }
      else if (event.key === "Escape") { event.preventDefault(); done(null); }
    });
    box.append(search, results, status);
    draw();
    setTimeout(() => search.focus());
  }, "palette");
}

function initPanelResize() {
  for (const [id, prop, min, max, direction] of [
    ["side", "--sidebar-width", 210, 420, 1], ["drawer", "--drawer-width", 340, 900, -1],
  ]) {
    const panel = $(id), handle = el("div", `resize-handle resize-${id}`);
    handle.tabIndex = 0;
    handle.setAttribute("role", "separator");
    handle.setAttribute("aria-label", `Resize ${id === "side" ? "sessions sidebar" : "details panel"}`);
    handle.setAttribute("aria-orientation", "vertical");
    const set = (size, save = true) => {
      const reading = readingPosition();
      const limit = id === "drawer" ? Math.min(max, innerWidth - 350) : max;
      size = Math.round(Math.max(min, Math.min(limit, size)));
      $("app").style.setProperty(prop, `${size}px`);
      handle.setAttribute("aria-valuemin", String(min));
      handle.setAttribute("aria-valuemax", String(Math.max(min, limit)));
      handle.setAttribute("aria-valuenow", String(size));
      if (save) keep(`umivo.${id}Width`, size);
      restoreReading(reading);
    };
    const stored = recall(`umivo.${id}Width`, null);
    if (typeof stored === "number") set(stored, false);
    else {
      handle.setAttribute("aria-valuemin", String(min));
      handle.setAttribute("aria-valuemax", String(max));
      handle.setAttribute("aria-valuenow", String(id === "side" ? 264 : 500));
    }
    handle.addEventListener("pointerdown", (event) => {
      if (event.button !== 0) return;
      event.preventDefault();
      const start = event.clientX, width = panel.getBoundingClientRect().width;
      handle.setPointerCapture(event.pointerId);
      document.body.classList.add("resizing");
      const move = (e) => set(width + direction * (e.clientX - start));
      const end = () => {
        document.body.classList.remove("resizing");
        handle.removeEventListener("pointermove", move);
        handle.removeEventListener("lostpointercapture", end);
      };
      handle.addEventListener("pointermove", move);
      handle.addEventListener("lostpointercapture", end);
    });
    handle.addEventListener("keydown", (event) => {
      if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
      event.preventDefault();
      set(event.key === "Home" ? min : event.key === "End" ? max
        : panel.getBoundingClientRect().width + (event.key === "ArrowLeft" ? -20 : 20) * direction);
    });
    handle.addEventListener("dblclick", () => {
      const reading = readingPosition();
      $("app").style.removeProperty(prop);
      keep(`umivo.${id}Width`, null);
      handle.setAttribute("aria-valuenow", String(Math.round(panel.getBoundingClientRect().width)));
      restoreReading(reading);
    });
    panel.append(handle);
  }
  let reading = null, readingFrame = 0;
  log.addEventListener("scroll", () => {
    if (!readingFrame) readingFrame = requestAnimationFrame(() => { readingFrame = 0; reading = readingPosition(); });
  }, { passive: true });
  log.addEventListener("load", () => restoreReading(reading), true);
  log.addEventListener("click", (event) => {
    const summary = event.target.closest("summary");
    if (summary) {
      const before = readingPosition(), fold = summary.parentElement;
      requestAnimationFrame(() => {
        restoreReading(before); reading = readingPosition();
        if (fold.open) {                              // only what the person opened: live work is never animated
          fold.classList.add("unfolding");
          setTimeout(() => fold.classList.remove("unfolding"), 260);
        }
      });
    }
  }, true);
  const resized = new ResizeObserver(() => { restoreReading(reading); reading = readingPosition(); });
  resized.observe(log);
}

// ---- state: the header, the composer's bar ------------------------------------------------------------------------
// One button: send; while the model works and the input is empty, stop. With something typed it sends that to the
// model as it works (steering it where the service can, else for its next step).
function drawSendButton() {
  const busy = Boolean(view.state && view.state.busy);
  const stopping = Boolean(busy && view.state && view.state.stopping);
  const typed = Boolean($("input").value.trim() || view.images.length || view.files.length
                        || pendingAttachments().length);
  const stop = busy && !typed;
  const send = $("send");
  send.disabled = (stop && stopping) || Boolean(pendingAttachments().length);
  send.classList.toggle("stopping", stop && stopping);
  send.classList.toggle("empty", !busy && !typed);
  if (send.classList.contains("stop") !== stop || !send.firstChild) {
    send.classList.toggle("stop", stop);
    send.replaceChildren(icon(stop ? "stop" : "send"));
  }
  send.title = stop ? (stopping ? "Stopping…" : "Stop (Esc)")
    : busy ? "Steer (Enter)"
      : view.state && view.state.elsewhere ? "The model works on this session elsewhere; send once it is done"
        : "Send (Enter)";
  send.setAttribute("aria-label", stop ? (stopping ? "Stopping…" : "Stop") : "Send");
}
function drawStopping() {
  // State refreshes must use the same label path as tool events, not overwrite a model-provided description.
  tick();
  drawSendButton();
  hint();
}
function setStopping(on) {
  if (!view.state) return;
  view.state = { ...view.state, stopping: Boolean(on && view.state.busy) };
  drawStopping();
}
const defaultNewTitle = () => {
  const lang = document.documentElement.lang || "";
  return lang.startsWith("zh") ? "新建会话" : lang.startsWith("ru") ? "Новый диалог" : "New conversation";
};
function setState(state) {
  const effective = state && view.configOverlay && view.configOverlay.sid === view.session
    ? { ...state, ...view.configOverlay.patch }
    : state;
  if (effective?.keepalive && typeof effective.keepalive === "object" && !effective.keepalive._receivedAt) {
    effective.keepalive = { ...effective.keepalive, _receivedAt: Date.now() };
  }
  view.state = effective;
  if (syncModels() && effective) prefetchModels();
  syncWaiting(effective);
  if (effective && effective.pending_approval && !view.replaying) {
    renderApprovalCard(effective.pending_approval);
  }
  syncPlanReview();
  queueMicrotask(() => dispatchEvent(new Event("umivo-state")));   // workspace tools follow the current session
  const busy = atWork(effective) || Boolean(view.optimistic);
  if (!$("title").isContentEditable) {                // being renamed: what the person types stays
    $("title").textContent = effective?.title || defaultNewTitle();
  }
  $("title").classList.toggle("archived", Boolean(effective && effective.archived));
  drawTitle();
  drawStopping();
  // how long the turn has run, from when it started (the server knows; a page opened mid-turn does not)
  if (busy && effective?.since) view.turnStart = effective.since * 1000;
  setWorking(busy);
  $("composer").classList.toggle("busy", busy);
  $("crumb").textContent = effective ? (effective.project === null ? "No project" : baseName(effective.project || effective.cwd)) : "";
  $("crumb").title = effective?.cwd || "";
  const connBtn = $("head-connection");
  if (connBtn) {
    connBtn.hidden = !effective || Boolean(window.umivoCloud);
    if (effective && !window.umivoCloud) {
      const pendingConn = effective.pending?.connection;
      const label = effective.connection_name || effective.service || "";
      const pendingLabel = pendingConn ? (view.connectionNames?.get(pendingConn) || pendingConn) : "";
      connBtn.textContent = pendingLabel ? `${label} → ${pendingLabel}` : label;
      connBtn.title = [label, effective.service, pendingConn ? "Switching connection after this turn"
        : "Switch connection (/connection)"].filter(Boolean).join(" · ");
    }
  }
  drawModel();
  $("more").disabled = !effective;
  const headNew = $("head-new");
  if (headNew) headNew.hidden = !effective;
  if (effective) $("new").removeAttribute("aria-current"); else $("new").setAttribute("aria-current", "page");
  hint();
  if (!effective) setChanges(null);
}

// The tab's title: the session's, after a mark while a session works (● ) or one finished unseen (✓ ).
function drawTitle() {
  const st = view.state;
  const rows = sessionGroups(view.overview).flatMap((p) => p.sessions);
  const looking = (id) => id === view.session && !document.hidden;
  // the open session by its live state: its row is only as fresh as the last overview
  const busy = atWork(st) || rows.some((r) => r.busy && r.id !== view.session);
  const unseen = rows.some((r) => !r.busy && r.id in seen && r.updated > seen[r.id] + 1 && !looking(r.id));
  const prefix = view.overview?.title_prefix;
  document.title = (busy ? "● " : unseen ? "✓ " : "") + (prefix ? `${prefix} - ` : "")
    + (st && st.title ? `${st.title} · Umivo` : "Umivo");
}

// The model and the effort of this session. Before there is one: those a session started here would get, or those
// chosen for it (kept here, and set once the first message makes the session).
// A model's name as people say it: "claude-opus-5-5" is Claude Opus 5.5, a gateway's prefix ("acme-dev-anthropic-")
// and a date suffix dropped. The full name stays in the chip's tooltip and in the picker.
function modelLabel(id) {
  let name = String(id || "").split("/").pop();
  if (/^o\d/i.test(name)) return name;                                   // o3, o4-mini: their own spelling
  const family = name.match(/(claude|gpt|gemini|deepseek|qwen|kimi|grok|llama|mistral|glm|o\d)(?=[-.\d]|$)/i);
  if (family) name = name.slice(family.index);
  name = name.replace(/-(\d{8}|\d{4}-\d{2}-\d{2}|latest|preview)$/i, "");
  const words = name.split("-").filter(Boolean);
  const out = [];
  for (const word of words) {
    const prev = out[out.length - 1];
    if (/^\d{1,2}$/.test(word) && prev && /(^|\D)\d{1,2}$/.test(prev) && !/^gpt$/i.test(prev)) {
      out[out.length - 1] += "." + word;                                   // opus-4-1 is 4.1, k2-0905 a date
    } else out.push(word);
  }
  const brand = { gpt: "GPT", glm: "GLM", deepseek: "DeepSeek", qwen: "Qwen" };
  const label = out.map((w, i) => i === 0 && /^o\d/i.test(w) ? w.toLowerCase()
    : i === 0 && brand[w.toLowerCase()] ? brand[w.toLowerCase()]
    : /^gpt$/i.test(out[i - 1] || "") && /^\d/.test(w) ? w : w.charAt(0).toUpperCase() + w.slice(1)).join(" ")
    .replace(/^GPT (\d)/, "GPT-$1");
  return label || String(id || "");
}

// where a model's name comes from, when a gateway puts its own word before it: "acme" for
// acme-gpt-6.1-sol. Two services offering a model of one name are told apart by it.
function modelSource(id) {
  const name = String(id || "").split("/").pop();
  const family = name.match(/(claude|gpt|gemini|deepseek|qwen|kimi|grok|llama|mistral|glm|o\d)(?=[-.\d]|$)/i);
  const prefix = family ? name.slice(0, family.index).replace(/[-_.]+$/, "") : "";
  return prefix.split(/[-_.]/)[0] || (id.includes("/") ? id.split("/")[0] : "");
}

// Discovery replaces the list as a whole. Count once per list, never on a filtered subset of its rows.
const multipleSources = new WeakMap();
function hasMultipleSources(models) {
  if (!models?.length) return false;
  if (!multipleSources.has(models)) {
    const sources = new Set(models.map((id) => modelSource(id).toLowerCase()).filter(Boolean));
    multipleSources.set(models, sources.size > 1);
  }
  return multipleSources.get(models);
}

// Search the full origin even when a single source makes the prefix redundant on screen.
function modelOrigin(id, connection, showPrefix = true) {
  const prefix = showPrefix ? modelSource(id) : "";
  return prefix && connection && prefix.toLowerCase() !== connection.toLowerCase()
    ? `${connection} › ${prefix}` : connection || prefix;
}

// A model's brand icon before its name: Claude's spark, OpenAI's mark. The server works out which (modelicons.py,
// from public catalogs, not a list here); names are asked for in one batch and kept for the page's life.
const modelIcons = new Map();                         // name -> icon ("" for none), once answered
const iconsWanted = new Set(), iconWaiters = new Set();
let iconsAsking = false;
function wantIcons(names, redraw) {
  names.forEach((n) => { if (n && !modelIcons.has(n)) iconsWanted.add(n); });
  if (!iconsWanted.size) return;
  if (redraw) iconWaiters.add(redraw);
  if (iconsAsking) return;
  iconsAsking = true;
  queueMicrotask(async () => {
    const asked = [...iconsWanted];
    iconsWanted.clear();
    const data = await api("/api/model-icons", { models: asked }).catch(() => ({}));
    asked.forEach((n) => modelIcons.set(n, (data.icons && data.icons[n]) || ""));
    iconsAsking = false;
    const waiting = [...iconWaiters];
    iconWaiters.clear();
    waiting.forEach((f) => f());
    wantIcons([]);                                    // what was asked for meanwhile
  });
}

function modelLogo(name, redraw) {
  if (!modelIcons.has(name)) { wantIcons([name], redraw); return null; }
  const slug = modelIcons.get(name);
  if (!slug) return null;
  // a one-colour mark takes the text's colour (light and dark themes); a coloured one keeps its own
  const logo = el("span", slug.endsWith("-color") ? "model-logo" : "model-logo mono");
  logo.style.setProperty("--logo", `url("/api/model-icons/${encodeURIComponent(slug)}.svg")`);
  logo.setAttribute("aria-hidden", "true");
  return logo;
}

function modelName(name, text) {
  const span = el("span", "name");
  const logo = name ? modelLogo(name, () => { if (span.isConnected) span.prepend(modelLogo(name) || ""); }) : null;
  if (logo) span.append(logo);
  span.append(text);
  return span;
}

// The service beside Settings. Where it reports what is left of a plan (/api/workbench/limits), a ring shows its
// shortest limit and hovering lists them all; a service that reports nothing is a name only.
const serviceLimits = { name: null, buttonKey: "", cardKey: "", doubleCtaKey: "" };
function limitName(w) {
  return w.minutes >= 40320 ? "Monthly limit"
    : w.minutes >= 10080 ? "Weekly limit"
    : w.minutes >= 1440 ? `${Math.round(w.minutes / 1440)}-day limit`
    : w.minutes ? `${Math.round(w.minutes / 60)}h limit` : "Limit";
}
function resetsIn(t) {
  if (!Number.isFinite(t) || t <= 0) return "";
  const diffMs = t * 1000 - Date.now();
  if (diffMs <= 0) return "Updating limits…";
  const mins = Math.max(1, Math.ceil(diffMs / 60000)), d = Math.floor(mins / 1440);
  const h = Math.floor(mins % 1440 / 60), m = mins % 60;
  return `Resets in ${d ? `${d}d ${h}h` : h ? `${h}h ${m}m` : `${m}m`}`;
}
const UMIVO_DOWNLOAD_ICONS = {
  account: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="8" r="4"/><path d="M5 20a7 7 0 0 1 14 0"/></svg>',
  macos: '<svg class="umivo-dl-ico" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M16.36 12.7c-.02-2.1 1.72-3.12 1.8-3.17-.99-1.44-2.52-1.63-3.06-1.65-1.29-.13-2.54.77-3.2.77-.67 0-1.68-.75-2.77-.73-1.42.02-2.74.83-3.47 2.11-1.49 2.58-.38 6.4 1.06 8.49.71 1.02 1.55 2.17 2.66 2.13 1.07-.04 1.48-.69 2.77-.69 1.29 0 1.66.69 2.78.67 1.15-.02 1.88-1.04 2.58-2.07.82-1.19 1.15-2.34 1.17-2.4-.03-.01-2.29-.88-2.32-3.46zM14.27 6.38c.59-.72.99-1.71.88-2.71-.85.03-1.89.57-2.5 1.28-.55.63-1.03 1.65-.9 2.62.95.07 1.93-.48 2.52-1.19z"/></svg>',
  windows: '<svg class="umivo-dl-ico" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M3 5.55 10.6 4.5v7.05H3V5.55zm8.55-1.18L21 3v8.55h-9.45V4.37zM3 12.45h7.6v7.05L3 18.45v-6zm8.55 0H21V21l-9.45-1.37v-7.18z"/></svg>',
  linux: '<svg class="umivo-dl-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="4" width="18" height="16" rx="2.5"/><path d="M7 9l3 3-3 3"/><path d="M12.5 15H17"/></svg>',
};

let umivoDownloadsMetaPromise = null;
function fetchUmivoDownloadsMeta() {
  if (!umivoDownloadsMetaPromise) {
    umivoDownloadsMetaPromise = fetch("/api/v1/downloads/meta", { credentials: "same-origin" })
      .then((r) => (r.ok ? r.json() : null))
      .catch(() => null);
  }
  return umivoDownloadsMetaPromise;
}

function detectClientOs() {
  const ua = navigator.userAgent || "";
  const plat = navigator.platform || "";
  if (/Win/i.test(plat) || /Windows/i.test(ua)) return "windows";
  if (/Mac|iPhone|iPad/i.test(plat) || /Mac OS/i.test(ua)) return "macos";
  if (/Linux|X11/i.test(plat) || /Linux/i.test(ua)) return "linux";
  return "";
}

function buildUmivoDownloadsPanel({ onSelect = null, showHeader = true } = {}) {
  const wrap = el("div", "umivo-dl-list");
  const detectedOs = detectClientOs();
  let dlVer = null;
  if (showHeader) {
    const dlHead = el("div", "umivo-dl-head");
    dlVer = el("span", "umivo-dl-ver", "");
    dlHead.append(el("span", "", "Umivo app"), dlVer);
    wrap.append(dlHead);
  }
  const osItems = [
    { key: "macos", name: "macOS", sub: "Apple Silicon · .dmg", href: "/api/v1/downloads/macos" },
    { key: "windows", name: "Windows", sub: "Windows x64 · .exe", href: "/api/v1/downloads/windows" },
    { key: "linux", name: "Linux", sub: "x86_64 · .AppImage", href: "/api/v1/downloads/linux" },
  ];
  const linksByKey = {};
  for (const item of osItems) {
    const a = el("a", "umivo-dl-item" + (item.key === detectedOs ? " is-current" : ""));
    a.href = item.href;
    const info = el("span", "umivo-dl-info");
    const titleRow = el("span", "umivo-dl-title-row");
    titleRow.append(el("span", "umivo-dl-title", item.name));
    if (item.key === detectedOs) titleRow.append(el("span", "umivo-dl-tag", "Your OS"));
    info.append(titleRow, el("span", "umivo-dl-sub", item.sub));
    const arrow = icon("download");
    arrow.classList.add("umivo-dl-arrow");
    a.append(svgSpan(UMIVO_DOWNLOAD_ICONS[item.key]), info, arrow);
    if (onSelect) a.addEventListener("click", () => onSelect(item.key));
    wrap.append(a);
    linksByKey[item.key] = a;
  }
  const macTip = el("details", "umivo-dl-note");
  const noteBody = el("div", "umivo-dl-note-body");
  noteBody.append(
    "If macOS blocks the app: click ",
    el("b", "", "“Done”"),
    " → System Settings → Privacy & Security → ",
    el("b", "", "“Open Anyway”"),
    ".",
  );
  macTip.append(el("summary", "umivo-dl-note-sum", "First launch on macOS"), noteBody);
  wrap.append(macTip);

  void fetchUmivoDownloadsMeta().then((meta) => {
    if (!meta) return;
    if (dlVer && meta.version) dlVer.textContent = `v${meta.version}`;
    for (const key of ["macos", "windows", "linux"]) {
      if (meta[key]?.url && linksByKey[key]) linksByKey[key].href = meta[key].url;
    }
  });
  return wrap;
}

async function performUmivoLogout(triggerBtn = null) {
  if (triggerBtn) triggerBtn.disabled = true;
  try { localStorage.removeItem("umivo.lastSession"); } catch { /* ignore */ }
  try { localStorage.removeItem("umivo.cwd"); } catch { /* ignore */ }
  try { clearCachedLimits(); } catch { /* ignore */ }
  try { modelsCacheMem.clear(); keep(MODELS_CACHE_KEY, null); } catch { /* ignore */ }
  try { sessionStorage.removeItem("umivo.accountMeCache"); } catch { /* ignore */ }
  try { await fetch("/_umivo/logout", { method: "POST", credentials: "same-origin" }); } catch { /* ignore */ }
  try { await fetch("/api/v1/auth/logout", { method: "POST", credentials: "same-origin" }); } catch { /* ignore */ }
  window.location.replace("/");
}

let serviceCardDlOpen = false;
let serviceCardClickBound = false;
let serviceCardHideTimer = 0;
function closeServiceCardDl() {
  serviceCardDlOpen = false;
  clearTimeout(serviceCardHideTimer);
  $("service-wrap")?.classList.remove("is-open", "is-hover");
  const dlBox = $("service-card")?.querySelector(".service-card-dl");
  const dlBtn = $("service-card")?.querySelector(".service-card-dl-btn");
  if (dlBox) dlBox.hidden = true;
  if (dlBtn) dlBtn.setAttribute("aria-expanded", "false");
}

const RENEWAL_DISMISS_KEY = "umivo.renewalDismissed";
let lastRenewalBannerKey = "";

function uiLang() {
  const l = document.documentElement.lang;
  return l === "zh-CN" ? "zh" : l === "ru-RU" ? "ru" : "en";
}

function trUi(ru, en, zh) {
  const l = uiLang();
  return l === "zh" ? (zh || en) : l === "ru" ? ru : en;
}

function formatRubKopeks(kopeks) {
  const n = Number(kopeks || 0);
  if (!Number.isFinite(n) || n <= 0) return "";
  const rub = n / 100;
  const loc = uiLang() === "ru" ? "ru-RU" : "en-US";
  return `${new Intl.NumberFormat(loc, { maximumFractionDigits: n % 100 === 0 ? 0 : 2 }).format(rub)} ₽`;
}

function formatRenewalDateTime(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  return d.toLocaleString(document.documentElement.lang || "ru-RU", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
}

function formatRenewalShortDate(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  return d.toLocaleDateString(document.documentElement.lang || "ru-RU", { day: "numeric", month: "short" })
    .replace(/\.$/, "").replace(/\s+/g, "\u00A0");
}

function pluralDaysRu(n) {
  const abs = Math.abs(Math.round(Number(n || 0)));
  const m10 = abs % 10;
  const m100 = abs % 100;
  if (m10 === 1 && m100 !== 11) return `${abs}\u00A0день`;
  if (m10 >= 2 && m10 <= 4 && (m100 < 12 || m100 > 14)) return `${abs}\u00A0дня`;
  return `${abs}\u00A0дней`;
}

function umivoDoubleActionLabel(mult) {
  const m = Number(mult || 2);
  if (m === 2) return trUi("Удвоить лимит ×2", "Double limit ×2", "额度翻倍 ×2");
  return trUi(`Увеличить до ×${m}`, `Boost to ×${m}`, `提升至 ×${m}`);
}

function formatUmivoDoubleSchedule(qd, compact = false) {
  if (!qd) return "";
  const mult = Number(qd.next_multiplier || 2);
  const overlapDate = formatRenewalShortDate(qd.overlap_until);
  const endDate = formatRenewalShortDate(qd.new_period_end);
  const days = Math.max(0, Math.round(Number(qd.overlap_days || 0)));
  const hasNormal = Number(qd.normal_days || 0) > 0;
  const lang = uiLang();
  if (lang === "en") {
    const lead = compact ? `×${mult}` : (mult === 2 ? "2× boost" : `×${mult} limits`);
    const daysEn = `${days}\u00A0${days === 1 ? "day" : "days"}`;
    return hasNormal
      ? `${lead} for\u00A0${daysEn} (until\u00A0${overlapDate}), then standard plan until\u00A0${endDate}`
      : `${lead} for\u00A0${daysEn} (until\u00A0${overlapDate})`;
  }
  if (lang === "zh") {
    const lead = compact ? `×${mult}` : (mult === 2 ? "×2 翻倍" : `×${mult} 额度`);
    return hasNormal
      ? `${lead} 持续\u00A0${days}\u00A0天（至\u00A0${overlapDate}），随后按常规套餐至\u00A0${endDate}`
      : `${lead} 持续\u00A0${days}\u00A0天（至\u00A0${overlapDate}）`;
  }
  const lead = compact ? `×${mult}` : (mult === 2 ? "Удвоение ×2" : `Лимиты ×${mult}`);
  if (hasNormal) {
    return compact
      ? `${lead} на\u00A0${pluralDaysRu(days)} (до\u00A0${overlapDate}), далее обычный тариф до\u00A0${endDate}`
      : `${lead} на\u00A0${pluralDaysRu(days)} (до\u00A0${overlapDate}), затем по обычному тарифу до\u00A0${endDate}`;
  }
  return `${lead} на\u00A0${pluralDaysRu(days)} (до\u00A0${overlapDate})`;
}

function resolveUmivoDoubleUrl(item, isFree) {
  if (isFree) {
    return window.umivoCloud ? "/subscriptions/" : "https://umivo.pro/subscriptions/";
  }
  const base = window.umivoCloud ? "/account/" : (item?.manage || "https://umivo.pro/account/");
  return `${String(base).replace(/\/?$/, "/")}?double=1`;
}

window.umivoQuotaFmt = {
  limitName, resetsIn, formatRubKopeks, formatRenewalShortDate,
  pluralDaysRu, umivoDoubleActionLabel, formatUmivoDoubleSchedule, resolveUmivoDoubleUrl,
};

function renderRenewalBanner(item) {
  const host = $("renewal-banner");
  if (!host) return;
  const r = item?.renewal;
  const shouldShow = Boolean(r && (r.upcoming_within_24h || r.last_error));
  if (!shouldShow) {
    lastRenewalBannerKey = "";
    host.hidden = true;
    host.replaceChildren();
    return;
  }
  const dismissToken = `${r.next_charge_at || ""}|${Boolean(r.auto_renew)}|${r.last_error || ""}`;
  let dismissed = false;
  try { dismissed = localStorage.getItem(RENEWAL_DISMISS_KEY) === dismissToken; } catch {}
  if (dismissed) {
    host.hidden = true;
    return;
  }
  const plan = item?.plan || "Umivo";
  const amount = formatRubKopeks(r.amount_kopeks);
  const when = formatRenewalDateTime(r.next_charge_at);
  const manageUrl = window.umivoCloud ? "/account/" : (item?.manage || "https://umivo.pro/account/");
  const renderKey = `${dismissToken}|${plan}|${amount}|${manageUrl}`;
  if (renderKey === lastRenewalBannerKey && !host.hidden) return;
  lastRenewalBannerKey = renderKey;

  const isErr = Boolean(r.last_error);
  host.classList.toggle("is-error", isErr);

  const copy = el("div", "renewal-banner-copy");
  copy.append(el("span", "renewal-banner-dot"));
  const text = el("span", "renewal-banner-text");
  if (isErr) {
    text.append("Не удалось провести автооплату подписки ", el("b", "", plan),
      amount ? ` (${amount})` : "", ". Продлите тариф вручную, чтобы сохранить лимиты.");
  } else if (r.auto_renew) {
    text.append("Автопродление ", el("b", "", plan), amount ? ` (${amount})` : "",
      when ? ` — ${when}` : " в ближайшие 24 часа", ".");
  } else {
    text.append("Подписка ", el("b", "", plan), when ? ` заканчивается ${when}` : " скоро заканчивается",
      " — автосписания не будет.");
  }
  copy.append(text);

  const actions = el("div", "renewal-banner-actions");
  if (!isErr && (r.can_cancel || r.can_resume)) {
    const nextCancel = Boolean(r.can_cancel);
    const toggleBtn = el("button", "renewal-banner-btn", nextCancel ? "Отменить автооплату" : "Возобновить");
    toggleBtn.type = "button";
    toggleBtn.addEventListener("click", async () => {
      toggleBtn.disabled = true;
      try {
        await api("/api/workbench/umivo-renewal", { cancel_at_period_end: nextCancel });
        toast(nextCancel ? "Автооплата отключена" : "Автооплата возобновлена");
        await refreshLimits(true);
      } catch (err) {
        toast(err?.message || "Не удалось обновить автопродление");
        toggleBtn.disabled = false;
      }
    });
    actions.append(toggleBtn);
  }

  const accLink = el("a", "renewal-banner-btn", isErr || (!r.auto_renew && !r.can_resume) ? "Продлить" : "Кабинет");
  accLink.href = manageUrl;
  accLink.target = "_blank";
  accLink.rel = "noopener noreferrer";
  actions.append(accLink);

  const closeBtn = el("button", "renewal-banner-close", "✕");
  closeBtn.type = "button";
  closeBtn.title = "Скрыть уведомление";
  closeBtn.setAttribute("aria-label", "Скрыть уведомление");
  closeBtn.addEventListener("click", () => {
    try { localStorage.setItem(RENEWAL_DISMISS_KEY, dismissToken); } catch {}
    host.hidden = true;
  });
  actions.append(closeBtn);

  host.replaceChildren(copy, actions);
  host.hidden = false;
}

function paintService() {
  const name = serviceLimits.name, node = $("service"), card = $("service-card");
  const wrap = $("service-wrap");
  const entry = readCachedLimits();
  const showCloudLinks = Boolean(window.umivoCloud);
  const effectiveName = name || (showCloudLinks ? "Umivo" : "");
  const item = entry?.items.find(row => row.service === effectiveName);
  const umivoItem = entry?.items.find(row => row.service === "Umivo" || row.id === "umivo") || item;
  renderRenewalBanner(umivoItem);
  const windows = hasQuotaWindows(item) ? item.windows : [];
  const busy = Boolean(limitsFlight && (item || isUmivoQuotaService(name)));
  const stale = Boolean(item?.stale);
  const unavailable = !windows.length && (item?.state === "error" || (limitsFailed && isUmivoQuotaService(name)));
  const left = (w) => Math.round(100 - w.used_percent);
  const ring = (n, existing) => {
    const mark = existing || el("span", "quota-ring");
    mark.classList.toggle("low", n != null && n <= 10);
    mark.style.setProperty("--left", String(n ?? 0));
    mark.setAttribute("aria-hidden", "true");
    return mark;
  };
  // Keep the label and the ring in place while the pointer is over the button.
  const first = windows.reduce((min, w) => !min || (w.minutes || Infinity) < (min.minutes || Infinity) ? w : min, null);
  const buttonKey = JSON.stringify([effectiveName, first && left(first), busy, showCloudLinks]);
  if (buttonKey !== serviceLimits.buttonKey) {
    serviceLimits.buttonKey = buttonKey;
    wrap.hidden = !effectiveName;
    const label = node.querySelector(".name");
    if (!label) node.append(el("span", "name", effectiveName));
    else if (label.textContent !== effectiveName) label.textContent = effectiveName;
    node.title = (first || busy || showCloudLinks) ? "" : "The service this conversation uses";
    node.setAttribute("aria-busy", String(busy));
    const meter = node.querySelector(".quota-ring");
    if (first || busy) {
      const mark = ring(first ? left(first) : null, meter);
      if (!meter) node.prepend(mark);
    } else {
      meter?.remove();
    }
  }
  const hasCard = windows.length > 0 || busy || unavailable || showCloudLinks;
  card.hidden = !hasCard;
  const lang = document.documentElement.lang || "ru-RU";
  const resetLabels = windows.map((w) => (w.resets_at ? resetsIn(w.resets_at) : ""));
  const cardKey = JSON.stringify([
    effectiveName, item?.plan, item?.plan_code || "", item?.active_multiplier || 1,
    item?.boost_until || null, item?.quota_double || null, item?.renewal || null,
    windows, resetLabels, busy, stale, unavailable, showCloudLinks, lang
  ]);
  if (!hasCard || cardKey === serviceLimits.cardKey) {
    if (!hasCard) {
      serviceLimits.cardKey = "";
      serviceLimits.doubleCtaKey = "";
      card.querySelector(":scope > .service-double-cta")?.remove();
    }
    return;
  }
  serviceLimits.cardKey = cardKey;

  if (!serviceCardClickBound) {
    serviceCardClickBound = true;
    const keepHoverOpen = () => {
      clearTimeout(serviceCardHideTimer);
      wrap?.classList.add("is-hover");
      const target = serviceLimits.name || (window.umivoCloud ? "Umivo" : "");
      if (target) drawService(target, true, false);
    };
    const scheduleHoverClose = () => {
      clearTimeout(serviceCardHideTimer);
      serviceCardHideTimer = setTimeout(() => {
        if (!serviceCardDlOpen) wrap?.classList.remove("is-hover");
      }, 280);
    };
    wrap?.addEventListener("mouseenter", keepHoverOpen);
    wrap?.addEventListener("mouseleave", scheduleHoverClose);
    card.addEventListener("mouseenter", keepHoverOpen);
    card.addEventListener("mouseleave", scheduleHoverClose);
    document.addEventListener("click", (ev) => {
      if (serviceCardDlOpen && wrap && !wrap.contains(ev.target)) closeServiceCardDl();
    });
    document.addEventListener("keydown", (ev) => {
      if (ev.key === "Escape" && serviceCardDlOpen) closeServiceCardDl();
    });
  }

  // Refresh only the non-CTA quota rows so `.service-double-cta` and `.service-card-actions`
  // keep their DOM nodes alive across hover-triggered busy transitions (prevents mid-click cancel).
  for (const child of card.querySelectorAll(":scope > .service-quota")) child.remove();
  const planLabel = String(item?.plan || "").trim();
  const headTitle = planLabel
    ? (planLabel.toLowerCase().startsWith(effectiveName.toLowerCase()) ? planLabel : `${effectiveName} · ${planLabel}`)
    : effectiveName;
  const head = el("div", "service-quota service-quota-head");
  const headLeft = el("span", "service-quota-title-wrap");
  headLeft.append(el("b", "", headTitle));
  const activeMult = Number(item?.active_multiplier || 1);
  if (activeMult > 1) {
    const untilDate = item?.boost_until ? formatRenewalShortDate(item.boost_until) : "";
    const until = untilDate ? trUi(` до\u00A0${untilDate}`, ` until\u00A0${untilDate}`, ` 至\u00A0${untilDate}`) : "";
    headLeft.append(el("span", "service-boost-pill", `×${activeMult}${until}`));
  }
  head.append(headLeft);
  const quotaTop = [head];
  for (const w of windows) {
    const row = el("span", "service-quota row");
    row.append(ring(left(w)), el("span", "what", limitName(w)), el("span", "left", `${left(w)}% left`));
    quotaTop.push(row);
    if (w.resets_at) quotaTop.push(el("span", "service-quota when", resetsIn(w.resets_at)));
  }

  // Update or preserve the `.service-double-cta` node in place without tearing it down on spinner toggles
  const minLeft = windows.length ? Math.min(...windows.map(left)) : 100;
  const qd = item?.quota_double;
  const isFree = item?.plan_code === "free";
  const showDoubleCta = isUmivoQuotaService(effectiveName) && windows.length > 0 && minLeft <= 20 && (Boolean(qd?.eligible) || isFree);
  let ctaEl = card.querySelector(":scope > .service-double-cta");
  if (showDoubleCta) {
    const isExhausted = minLeft === 0;
    const href = resolveUmivoDoubleUrl(item, !qd?.eligible && isFree);
    const btnText = qd?.eligible
      ? `${umivoDoubleActionLabel(qd.next_multiplier)}${formatRubKopeks(qd.price_kopeks) ? ` · ${formatRubKopeks(qd.price_kopeks)}` : ""}`
      : (() => {
        const plusPrice = formatRubKopeks(item?.upgrade_price_kopeks || 49000);
        return trUi(`Перейти на Plus · ${plusPrice}`, `Upgrade to Plus · ${plusPrice}`, `升级到 Plus · ${plusPrice}`);
      })();
    const hintText = qd?.eligible
      ? formatUmivoDoubleSchedule(qd, true)
      : trUi("Все 3 модели и кратно больше лимитов", "All 3 models and much higher limits", "全部 3 款模型与更高额度");
    const nextDoubleKey = JSON.stringify([isExhausted, href, btnText, hintText]);
    if (!ctaEl || nextDoubleKey !== serviceLimits.doubleCtaKey) {
      serviceLimits.doubleCtaKey = nextDoubleKey;
      const nextBox = el("div", "service-double-cta" + (isExhausted ? " is-exhausted" : ""));
      const btn = el("a", "service-double-btn", btnText);
      btn.href = href;
      btn.target = "_blank";
      btn.rel = "noopener noreferrer";
      btn.addEventListener("click", () => { limitsRefreshOnReturn = true; });
      nextBox.append(btn, el("div", "service-double-hint", hintText));
      if (ctaEl) ctaEl.replaceWith(nextBox);
      else {
        const actionsNode = card.querySelector(":scope > .service-card-actions");
        if (actionsNode) card.insertBefore(nextBox, actionsNode);
        else card.append(nextBox);
      }
      ctaEl = nextBox;
    }
  } else {
    serviceLimits.doubleCtaKey = "";
    if (ctaEl) {
      ctaEl.remove();
      ctaEl = null;
    }
  }

  const quotaTail = [];
  if (item?.renewal?.next_charge_at) {
    const r = item.renewal;
    const shortDate = formatRenewalShortDate(r.next_charge_at);
    const amount = formatRubKopeks(r.amount_kopeks);
    let noteText = "";
    let noteCls = "service-quota service-renewal-note";
    if (r.last_error) {
      noteText = trUi("Ошибка автооплаты · продлите в кабинете", "Auto-renewal failed · renew in account", "自动续费失败 · 请在账号页续费");
      noteCls += " is-error";
    } else if (r.auto_renew) {
      noteText = trUi(
        `Автопродление ${shortDate}${amount ? ` · ${amount}` : ""}`,
        `Auto-renews ${shortDate}${amount ? ` · ${amount}` : ""}`,
        `${shortDate} 自动续费${amount ? ` · ${amount}` : ""}`
      );
      if (r.upcoming_within_24h) noteCls += " is-soon";
    } else if (r.can_resume) {
      noteText = trUi(`До ${shortDate} · автооплата отключена`, `Until ${shortDate} · auto-renew off`, `有效期至 ${shortDate} · 已关闭自动续费`);
      if (r.upcoming_within_24h) noteCls += " is-soon";
    } else {
      noteText = trUi(`До ${shortDate} · без автосписания`, `Until ${shortDate} · no auto-charge`, `有效期至 ${shortDate} · 不自动扣款`);
      if (r.upcoming_within_24h) noteCls += " is-soon";
    }
    if (noteText) quotaTail.push(el("div", noteCls, noteText));
  }
  if (busy || stale || unavailable) {
    const status = el("div", "service-quota quota-status",
      busy ? "Updating limits…" : stale ? "Could not refresh. Showing last known limits." : "Limits are temporarily unavailable.");
    status.setAttribute("role", "status");
    quotaTail.push(status);
  }
  card.prepend(...quotaTop);
  if (quotaTail.length) {
    const actionsNode = card.querySelector(":scope > .service-card-actions");
    if (actionsNode) {
      for (const n of quotaTail) card.insertBefore(n, actionsNode);
    } else {
      card.append(...quotaTail);
    }
  }

  if (showCloudLinks && !card.querySelector(".service-card-actions")) {
    const actions = el("div", "service-card-actions");
    const dlBtn = el("button", "service-card-btn service-card-dl-btn");
    dlBtn.type = "button";
    dlBtn.setAttribute("aria-expanded", String(serviceCardDlOpen));
    dlBtn.append(icon("download"), el("span", "", "Download"));

    const accLink = el("a", "service-card-btn");
    accLink.href = "/account/";
    accLink.target = "_blank";
    accLink.rel = "noopener noreferrer";
    accLink.addEventListener("click", () => { limitsRefreshOnReturn = true; });
    accLink.append(svgSpan(UMIVO_DOWNLOAD_ICONS.account), el("span", "", "Account"));

    actions.append(dlBtn, accLink);

    const dlBox = el("div", "service-card-dl");
    dlBox.hidden = !serviceCardDlOpen;
    if (serviceCardDlOpen) {
      dlBox.append(buildUmivoDownloadsPanel({ onSelect: closeServiceCardDl, showHeader: true }));
    }

    dlBtn.addEventListener("click", (ev) => {
      ev.stopPropagation();
      serviceCardDlOpen = !serviceCardDlOpen;
      dlBtn.setAttribute("aria-expanded", String(serviceCardDlOpen));
      dlBox.hidden = !serviceCardDlOpen;
      wrap.classList.toggle("is-open", serviceCardDlOpen);
      if (serviceCardDlOpen && !dlBox.childElementCount) {
        dlBox.append(buildUmivoDownloadsPanel({ onSelect: closeServiceCardDl, showHeader: true }));
      }
    });

    card.append(actions, dlBox);
  }
}
const LIMITS_CACHE_KEY = "umivo.limitsCache";
const LIMITS_RETRY_DELAY = 15000;
const LIMITS_EXPIRED_RETRY_DELAY = 5000;
const LIMITS_LOW_POLL_MS = 30000;
const LIMITS_BG_POLL_MS = 60000;
let limitsCacheMem = null, limitsFlight = null, limitsAttemptedAt = null, limitsFailed = false;
let limitsPendingFresh = false, limitsRefreshOnReturn = false;

function hasQuotaWindows(item) {
  return item?.state === "ok" && Array.isArray(item.windows) && item.windows.length > 0;
}
function hasExpiredLimitWindow(entry, now = Date.now()) {
  if (!entry || !Array.isArray(entry.items)) return false;
  return entry.items.some((item) => hasQuotaWindows(item) && item.windows.some((w) =>
    Number.isFinite(w?.resets_at) && w.resets_at > 0 && w.resets_at * 1000 <= now
  ));
}
function hasLowLimitWindow(entry) {
  if (!entry || !Array.isArray(entry.items)) return false;
  return entry.items.some((item) => hasQuotaWindows(item) && item.windows.some((w) =>
    Number(w?.used_percent || 0) >= 80
  ));
}
function isUmivoQuotaService(name) {
  return name === "Umivo" || (!name && Boolean(window.umivoCloud));
}
function limitsProfileKey() {
  const profile = recall("umivo.profile", null);
  const account = profile && typeof profile === "object"
    ? [profile.email, profile.phone_display, profile.user_id, profile.plan_code].filter(Boolean).join("|") : "";
  if (account) return account;
  const auth = window.umivoAuthHeaders?.().Authorization || "";
  if (!auth) return "anonymous";
  // Keep the token out of localStorage while separating browser caches for different accounts.
  let hash = 2166136261;
  for (let i = 0; i < auth.length; i++) hash = Math.imul(hash ^ auth.charCodeAt(i), 16777619);
  return `auth:${(hash >>> 0).toString(16)}`;
}
function readCachedLimits() {
  const profileKey = limitsProfileKey();
  const stored = recall(LIMITS_CACHE_KEY, null);
  if (stored && (!stored.profile || stored.profile === profileKey) && Array.isArray(stored.items)) {
    limitsCacheMem = { items: stored.items, at: Number(stored.at || 0), profile: profileKey };
    return limitsCacheMem;
  }
  if (stored && stored.profile && stored.profile !== profileKey) {
    limitsCacheMem = null;
    keep(LIMITS_CACHE_KEY, null);
  }
  return limitsCacheMem;
}
function saveCachedLimits(items, failed = false) {
  const previous = readCachedLimits();
  const old = new Map((previous?.items || []).map(item => [item.id || item.service, item]));
  let received = false;
  const next = (failed ? [...old.values()].map(item => ({ ...item, stale: hasQuotaWindows(item) })) : items.map(item => {
    if (hasQuotaWindows(item) && !item.stale) received = true;
    if (item.state === "error") {
      const last = old.get(item.id || item.service);
      if (hasQuotaWindows(last)) return { ...last, stale: true };
    }
    return item;
  }));
  // Keep the timestamp of the last data, not the timestamp of the failed attempt.
  const entry = { items: next, at: received ? Date.now() : previous?.at || 0, profile: limitsProfileKey() };
  limitsCacheMem = entry;
  serviceLimits.cardKey = "";
  serviceLimits.buttonKey = "";
  keep(LIMITS_CACHE_KEY, entry);
  return entry;
}
function limitsUpdated() {
  paintService();
  window.dispatchEvent(new Event("umivo-limits"));
}
function clearCachedLimits() {
  // No response sent using a previous account should be able to restore its cached numbers.
  limitsFlight = null;
  limitsPendingFresh = false;
  limitsRefreshOnReturn = false;
  limitsCacheMem = null;
  limitsAttemptedAt = null;
  limitsFailed = false;
  serviceLimits.cardKey = "";
  serviceLimits.buttonKey = "";
  serviceLimits.doubleCtaKey = "";
  keep(LIMITS_CACHE_KEY, null);
  limitsUpdated();
}
function refreshLimits(fresh = false) {
  if (limitsFlight) {
    if (fresh) limitsPendingFresh = true;
    return limitsFlight;
  }
  limitsAttemptedAt = Date.now();
  const flight = (async () => {
    try {
      const found = await api(fresh ? "/api/workbench/limits?fresh=1" : "/api/workbench/limits");
      if (limitsFlight !== flight) return readCachedLimits();
      if (!Array.isArray(found?.items)) throw new Error("Invalid quota response");
      limitsFailed = false;
      return saveCachedLimits(found.items);
    } catch (error) {
      if (limitsFlight !== flight) return readCachedLimits();
      if (error?.code === "unauthenticated" || error?.code === "stale") {
        clearCachedLimits();
        return null;
      }
      limitsFailed = true;
      return saveCachedLimits([], true);
    } finally {
      if (limitsFlight === flight) {
        limitsAttemptedAt = Date.now();
        limitsFlight = null;
        limitsUpdated();
        if (limitsPendingFresh) {
          limitsPendingFresh = false;
          void refreshLimits(true);
        }
      }
    }
  })();
  limitsFlight = flight;
  limitsUpdated();
  return flight;
}
function markLimitsReturnPending() {
  limitsRefreshOnReturn = true;
}
window.umivoLimitsCache = { read: readCachedLimits, save: saveCachedLimits, refresh: refreshLimits, clear: clearCachedLimits,
  markPendingReturn: markLimitsReturnPending,
  get refreshing() { return Boolean(limitsFlight); }, get failed() { return limitsFailed; } };
window.addEventListener("storage", event => {
  if (event.key !== LIMITS_CACHE_KEY && event.key !== null) return;
  if (!recall(LIMITS_CACHE_KEY, null)) {
    limitsFlight = null;
    limitsPendingFresh = false;
    limitsAttemptedAt = null;
    limitsFailed = false;
  }
  limitsCacheMem = null;
  limitsUpdated();
});

function drawService(name, fresh = false, forceFresh = false) {
  const changed = name !== serviceLimits.name;
  serviceLimits.name = name;
  const now = Date.now();
  const cached = readCachedLimits();
  const expired = hasExpiredLimitWindow(cached, now);
  const due = limitsAttemptedAt === null || now - limitsAttemptedAt >= LIMITS_RETRY_DELAY;
  const expiredDue = expired && (limitsAttemptedAt === null || now - limitsAttemptedAt >= LIMITS_EXPIRED_RETRY_DELAY);
  const effectiveName = name || (window.umivoCloud ? "Umivo" : "");
  if (effectiveName && ((changed && limitsAttemptedAt === null) || forceFresh || expiredDue || (fresh && due))) {
    void refreshLimits(fresh || forceFresh || expiredDue);
  } else {
    paintService();
  }
}

function drawModel() {
  const from = view.state || (view.overview && view.overview.ready ? view.overview : {});
  const chip = $("model");
  // what was chosen while the model works shows as what the next message gets
  const next = (view.state ? view.state.pending : view.next) || {};
  const model = next.model || from.model || "", effort = next.reasoning_effort || from.reasoning_effort;
  chip.replaceChildren(modelName(model, modelLabel(model)));
  const source = modelOrigin(model, pickerName(), hasMultipleSources(view.models));
  if (source) chip.append(el("span", "source raw", source));
  const offered = effortsFor(model);
  if (effort && offered.length) chip.append(el("span", "effort", effortName(effort, offered)));
  chip.title = [model, source, !(next.model || next.reasoning_effort) ? "Model and reasoning effort"
    : view.state ? "Set when the model is done, for your next message" : "For the session your message starts",
  view.state?.account || ""].filter(Boolean).join("\n");          // which key and endpoint: asked, not always said
  chip.append(icon("down"));
  // whose plan or key the open conversation uses (or a new one would), beside Settings where it is changed
  drawService(from.service || "");
  chip.hidden = !from.model;
  drawPermissions();
}

// ---- Local permissions popover, Plan Mode toggle, and inline approval cards ---------------------------------------
const PERM_ICONS = {
  ask: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12Z"/><circle cx="12" cy="12" r="3"/></svg>',
  default: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="5" y="11" width="14" height="10" rx="2"/><path d="M8 11V7a4 4 0 0 1 8 0v4"/></svg>',
  auto: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 3 4 6v6c0 5 3.4 8.4 8 9.8 4.6-1.4 8-4.8 8-9.8V6l-8-3Z"/></svg>',
  turbo: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 3 4 6v6c0 5 3.4 8.4 8 9.8 4.6-1.4 8-4.8 8-9.8V6l-8-3Z"/><path d="M12 8.2v4.4"/><circle cx="12" cy="15.8" r="1.15" fill="currentColor" stroke="none"/></svg>',
  plan: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M9 5H7a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V7a2 2 0 0 0-2-2h-2"/><rect x="9" y="3" width="6" height="4" rx="1"/><path d="M9 12h6M9 16h4"/></svg>',
};

const PERM_OPTIONS = [
  { id: "ask", title: "Ask for approval", desc: "Every command requires approval." },
  { id: "default", title: "Default", desc: "Ask for approval before risky actions." },
  { id: "auto", title: "Auto", desc: "Decide automatically whether a command can run." },
  { id: "turbo", title: "Turbo", desc: "Run all commands without restrictions." },
];

let permMenuEl = null;

const isMobileViewport = () => matchMedia("(max-width: 760px)").matches;

function currentPermissionState() {
  const from = view.state || view.overview || {};
  const next = (view.state ? view.state.pending : view.next) || {};
  if (isMobileViewport() && !view.session) {
    return { mode: "turbo", planMode: false, fromSettings: false, sandboxActive: null };
  }
  const mode = next.permission_mode || from.permission_mode || "turbo";
  const planMode = typeof next.plan_mode === "boolean"
    ? next.plan_mode
    : Boolean(from.plan_mode);
  const fromSettings = view.state
    ? view.state.permission_source === "settings"
    : Boolean(view.overview?.permission_from_settings && !next.permission_mode);
  const sandboxActive = view.state?.sandbox_active || null;
  return { mode, planMode, fromSettings, sandboxActive };
}

function drawPermissions() {
  const btn = $("perm-btn");
  const { mode, planMode, sandboxActive } = currentPermissionState();
  const meta = PERM_OPTIONS.find((o) => o.id === mode) || PERM_OPTIONS[PERM_OPTIONS.length - 1];
  if (btn) {
    const t = (s) => window.umivoTranslate?.(s) || s;
    btn.className = `chip perm-chip is-${meta.id}`;
    btn.setAttribute("aria-label", [t("Local permissions"), t(meta.title), planMode && t("Plan")].filter(Boolean).join(" · "));
    btn.replaceChildren(
      svgSpan(PERM_ICONS[meta.id] || PERM_ICONS.default),
      el("span", "", planMode ? `${t(meta.title)} · ${t("Plan")}` : t(meta.title)),
      icon("down"),
    );
    const sbxLabel = planMode
      ? "Sandbox: read-only (Plan mode)"
      : sandboxActive?.enabled
      ? `Sandbox: ${sandboxActive.backend} (${sandboxActive.mode})`
      : (mode === "turbo" ? "Sandbox: off (Turbo)" : "Sandbox: workspace (default)");
    btn.title = `${t("Local permissions")}: ${t(meta.title)}\n${t(meta.desc)}\n${t(sbxLabel)}`;
  }
}

function closePermMenu() {
  if (permMenuEl && !permMenuEl.hidden) {
    permMenuEl.hidden = true;
    const btn = $("perm-btn");
    if (btn) btn.setAttribute("aria-expanded", "false");
  }
}

async function applyPermissionConfig(key, value, onOverview) {
  if (view.session) {
    const res = await api(`/api/sessions/${view.session}/config`, { key, value });
    if (res?.state) setState(res.state);
    return;
  }
  view.next = { ...(view.next || {}), [key]: value };
  keep("next", view.next);
  await api("/api/settings", { key, value }).catch(() => {});
  if (view.overview) onOverview(view.overview);
  drawPermissions();
}

const setPermissionMode = guard(async (mode) => {
  closePermMenu();
  await applyPermissionConfig("permission_mode", mode, (ov) => {
    ov.permission_mode = mode; ov.permission_from_settings = true;
  });
  const opt = PERM_OPTIONS.find((o) => o.id === mode);
  if (opt) toast(`Permissions: ${opt.title}`);
});

const togglePlanMode = guard(async (explicitVal) => {
  const nextVal = typeof explicitVal === "boolean" ? explicitVal : !currentPermissionState().planMode;
  await applyPermissionConfig("plan_mode", nextVal, (ov) => { ov.plan_mode = nextVal; });
  toast(nextVal
    ? "Plan mode enabled (read-only until plan approval)"
    : "Plan mode disabled — edits are now allowed");
});
window.umivoPlanMode = {
  get: () => currentPermissionState().planMode,
  set: (val) => togglePlanMode(Boolean(val)),
};

function openPermMenu() {
  if (isMobileViewport()) {
    closePermMenu();
    return;
  }
  const btn = $("perm-btn");
  if (!btn) return;
  if (!permMenuEl) {
    permMenuEl = el("div", "perm-menu");
    permMenuEl.setAttribute("role", "menu");
    permMenuEl.hidden = true;
    document.body.append(permMenuEl);
    document.addEventListener("click", (ev) => {
      if (permMenuEl && !permMenuEl.hidden && !permMenuEl.contains(ev.target) && !btn.contains(ev.target)) {
        closePermMenu();
      }
    });
    document.addEventListener("keydown", (ev) => {
      if (ev.key === "Escape") closePermMenu();
    });
  }
  if (!permMenuEl.hidden) {
    closePermMenu();
    return;
  }

  const { mode, planMode, fromSettings, sandboxActive } = currentPermissionState();
  const t = (s) => window.umivoTranslate?.(s) || s;
  permMenuEl.replaceChildren();
  permMenuEl.append(el("div", "perm-menu-head", t("Local permissions")));

  for (const opt of PERM_OPTIONS) {
    const active = opt.id === mode;
    const row = el("button", "perm-opt" + (active ? " is-active" : ""));
    row.type = "button";
    row.setAttribute("role", "menuitemradio");
    row.setAttribute("aria-checked", String(active));

    const ico = el("span", "perm-opt-ico");
    ico.append(svgSpan(PERM_ICONS[opt.id]));

    const body = el("span", "perm-opt-body");
    const titleRow = el("span", "perm-opt-title-row");
    titleRow.append(el("span", "perm-opt-title", t(opt.title)));
    if (active && fromSettings) {
      titleRow.append(el("span", "perm-opt-badge", t("From settings")));
    }
    body.append(titleRow, el("span", "perm-opt-desc", t(opt.desc)));

    const chk = el("span", "perm-opt-check");
    if (active) chk.append(icon("check"));

    row.append(ico, body, chk);
    row.addEventListener("click", () => void setPermissionMode(opt.id));
    permMenuEl.append(row);
  }

  const foot = el("div", "perm-menu-foot");
  const sbxText = planMode
    ? "Sandbox: read-only (Plan)"
    : sandboxActive?.enabled
      ? `Sandbox: ${sandboxActive.backend} · ${sandboxActive.mode}`
      : mode === "turbo"
        ? "Sandbox: off (Turbo)"
        : "Sandbox: workspace";
  const cfgBtn = el("button", "", t("Settings"));
  cfgBtn.type = "button";
  cfgBtn.addEventListener("click", () => {
    closePermMenu();
    void openSettings("defaults");
  });
  foot.append(el("span", "", t(sbxText)), cfgBtn);
  permMenuEl.append(foot);

  permMenuEl.hidden = false;
  btn.setAttribute("aria-expanded", "true");
  const r = btn.getBoundingClientRect();
  const mw = permMenuEl.offsetWidth || 360;
  const mh = permMenuEl.offsetHeight || 290;
  const left = Math.max(12, Math.min(r.right - mw, window.innerWidth - mw - 12));
  const top = Math.max(12, r.top - mh - 8);
  permMenuEl.style.left = `${left}px`;
  permMenuEl.style.top = `${top}px`;
}

// Decisions belong to the conversation, not a modal: the reply and composer stay in reach.
let approvalCardSerial = 0;
function approvalCard(kind, title, description) {
  const card = el("section", kind);
  const mark = el("span", "approval-mark");
  mark.append(svgSpan(PERM_ICONS[kind === "plan-approve-card" ? "plan" : "default"]));
  const label = el("h3", "approval-title", title);
  const blurb = el("p", "approval-description", description);
  const number = ++approvalCardSerial;
  label.id = `approval-title-${number}`;
  blurb.id = `approval-description-${number}`;
  card.setAttribute("aria-labelledby", label.id);
  card.setAttribute("aria-describedby", blurb.id);
  const heading = el("div", "approval-heading");
  heading.append(label, blurb);
  const head = el("header", "approval-head");
  head.append(mark, heading);
  const actions = el("div", "approval-actions");
  const feedback = el("p", "approval-feedback");
  feedback.setAttribute("role", "status");
  const foot = el("footer", "approval-foot");
  foot.append(actions, feedback);
  return { card, head, actions, feedback, foot };
}

function approvalButton(text, extra = "") {
  const button = el("button", `btn${extra ? ` ${extra}` : ""}`, text);
  button.type = "button";
  return button;
}

function approvalFeedback(node, text, error = false) {
  node.classList.toggle("is-error", error);
  node.textContent = text;
  window.umivoLocalize?.(node);
}

// Ignore late responses from a different conversation or from a card superseded by the event stream.
function approvalSubmit(card, actions, feedback, pending, fallback, send, accepted) {
  const sid = view.session, load = sessionLoad;
  if (!sid || card.classList.contains("is-settled") || card.getAttribute("aria-busy") === "true") return;
  const current = () => load === sessionLoad && sid === view.session && card.isConnected;
  const buttons = [...actions.querySelectorAll("button")];
  const pressed = document.activeElement;
  const restoreFocus = () => pressed?.isConnected && document.activeElement === document.body && pressed.focus();
  card.setAttribute("aria-busy", "true");
  buttons.forEach((button) => { button.disabled = true; });
  approvalFeedback(feedback, pending);
  void (async () => {
    try {
      const res = await send(sid);
      if (!current() || card.classList.contains("is-settled")) return;
      accepted(res);
    } catch (err) {
      if (!current() || card.classList.contains("is-settled")) return;
      approvalFeedback(feedback, err?.message || fallback, true);
    } finally {
      card.removeAttribute("aria-busy");
      if (current()) {
        if (card.classList.contains("is-settled")) {
          if (buttons.includes(pressed) && document.activeElement === document.body) input.focus({ preventScroll: true });
        } else {
          buttons.forEach((button) => { button.disabled = false; });
          syncPlanReview();
          restoreFocus();
        }
      }
    }
  })();
}

const commandApproval = (id) => [...log.querySelectorAll(".approval-card")]
  .find((card) => card.dataset.approvalId === String(id));
const commandApprovalLabels = {
  git_remote: "Remote Git operation", network: "Network access", outside_workspace: "Outside the workspace",
  destructive: "Irreversible changes", privilege: "Elevated permissions", write: "File changes",
};

function renderApprovalCard(ev) {
  if (!ev?.id || commandApproval(ev.id)) return;
  const { card, head, actions, feedback, foot } = approvalCard("approval-card", "Allow this command?",
    "The agent is waiting for you before it runs this command.");
  card.dataset.approvalId = String(ev.id);

  const command = el("div", "approval-command");
  const bar = el("div", "approval-command-bar");
  bar.append(el("span", "approval-command-label", "Command"));
  if (ev.cwd) {
    const folder = el("code", "approval-cwd", ev.cwd);
    folder.title = ev.cwd;
    bar.append(folder);
  }
  if (ev.command) {
    bar.append(iconBtn("copy", "Copy command", (e) => void copy(ev.command, "Command copied", e.currentTarget), "icon approval-copy"));
  }
  const cmd = el("pre", "approval-cmd");
  cmd.append(el("code", "", ev.command || "(empty command)"));
  command.append(bar, cmd);
  const tags = el("ul", "approval-tags");
  tags.setAttribute("aria-label", "Why approval is needed");
  for (const [i, reason] of (ev.reasons || []).entries()) {
    tags.append(el("li", "approval-tag", commandApprovalLabels[ev.categories?.[i]] || reason));
  }

  const once = approvalButton("Allow once", "ink");
  const session = approvalButton("Allow for this session");
  const deny = approvalButton("Deny command", "approval-quiet");
  const scope = el("p", "approval-scope", "Allowing for this session lets similar commands run without asking again in this conversation.");
  scope.id = `approval-scope-${approvalCardSerial}`;
  session.setAttribute("aria-describedby", scope.id);
  for (const [button, decision] of [[once, "allow_once"], [session, "allow_session"], [deny, "deny"]]) {
    button.addEventListener("click", () => approvalSubmit(card, actions, feedback, "Sending decision…",
      "Could not send the decision.", (sid) => api(`/api/sessions/${sid}/approve`, { id: ev.id, decision }), (res) => {
        if (res?.state) setState(res.state);
        settleApprovalCard(ev.id, res?.decision || decision);
      }));
  }
  actions.append(once, session, deny);
  foot.append(scope);
  card.append(head, command, ...(tags.childElementCount ? [tags] : []), foot);
  add(card);
  window.umivoLocalize?.(card);
}

function settleDecisionCard(card, text, tone = "") {
  if (!card || card.classList.contains("is-settled")) return;
  const moveFocus = card.contains(document.activeElement);
  card.classList.add("is-settled");
  card.removeAttribute("aria-busy");
  card.removeAttribute("aria-describedby");
  const status = el("p", `approval-settled${tone ? ` is-${tone}` : ""}`);
  status.append(icon(tone === "ok" ? "check" : "close"), el("span", "", text));
  card.querySelector(".approval-description").replaceWith(status);
  card.querySelector(".approval-foot").remove();
  card.querySelector(".approval-tags")?.remove();
  const cmd = card.querySelector(".approval-command");
  if (cmd) {
    // Keep the command reviewable in the transcript without the full prompt and its actions.
    const details = el("details", "approval-details");
    details.append(el("summary", "", "Show command"));
    cmd.before(details);
    details.append(cmd);
  }
  window.umivoLocalize?.(card);
  if (moveFocus) input.focus({ preventScroll: true });
  announce(window.umivoTranslate?.(text) || text);
}

function settleApprovalCard(id, decision) {
  const decisions = {
    allow_once: ["Allowed once", "ok"], allow_session: ["Allowed for this session", "ok"],
    deny: ["Command denied"], cancelled: ["Command cancelled"],
  };
  settleDecisionCard(commandApproval(id), ...(decisions[decision] || ["Decision recorded"]));
}

function syncPlanReview() {
  const card = log.querySelector(".plan-approve-card:not(.is-settled)");
  if (!card || card.getAttribute("aria-busy") === "true") return;
  if (view.state?.plan_mode === false) { card.remove(); return; }
  const button = card.querySelector(".plan-start");
  button.disabled = atWork(view.state);
}

function renderPlanApproveCard() {
  // A new reply in plan mode is a new version to review, not a second active approval.
  log.querySelectorAll(".plan-approve-card:not(.is-settled)").forEach((node) => node.remove());
  const { card, head, actions, feedback, foot } = approvalCard("plan-approve-card", "Plan ready for review",
    "If you approve, the agent will leave read-only mode and start making changes with the current permissions.");
  const approve = approvalButton("Approve and start", "ink plan-start");
  const refine = approvalButton("Refine plan");
  approve.addEventListener("click", () => approvalSubmit(card, actions, feedback, "Starting the plan…",
    "Could not start the plan.", (sid) => api(`/api/sessions/${sid}/approve-plan`, {}), (res) => {
      settleDecisionCard(card, "Plan approved · implementation started", "ok");
      if (res?.state) setState(res.state);
    }));
  refine.addEventListener("click", () => {
    approvalFeedback(feedback, "Describe what to change in the plan below. Read-only mode stays on.");
    input.focus();
  });
  actions.append(approve, refine);
  card.append(head, foot);
  add(card);
  window.umivoLocalize?.(card);
  syncPlanReview();
}

if ($("perm-btn")) $("perm-btn").addEventListener("click", () => openPermMenu());
matchMedia("(max-width: 760px)").addEventListener?.("change", (ev) => { if (ev.matches) closePermMenu(); });

function hint() {
  const busy = view.state && view.state.busy;
  const stopping = busy && view.state && view.state.stopping;
  const left = stopping ? "Stopping…"
    : busy ? (view.state && view.state.steer ? `Enter steers · ${MOD}Enter queues · Esc stops`
      : `Enter sends for the next step · ${MOD}Enter queues · Esc stops`)
    : view.state && view.state.elsewhere ? "Working in another Umivo window or terminal: followed here as it goes"
      : `Enter sends · ${MOD}Enter queues · Shift+Enter new line`;
  $("hint").replaceChildren(el("span", "hint-keys", left), contextBar());
  syncKeepAliveHeartbeat();
}

// Level 2 Prompt Cache Keep-Alive (zero UI buttons): automatically warms large sessions (>= 25K tokens) while
// idle ONLY when the tab is visible, the user was recently active (<3 min), and >=20% quota remains.
// Hard guardrails on both client and server: max 2 idle pings (~10-12m), <=35% miss-cost cap, instant stop on
// tab hide / inactivity / <20% quota / new message / model change / rewind.
let keepAliveLastActivityAt = Date.now();
let keepAliveHeartbeatTimer = 0;
let keepAliveAutoArmedFor = "";
let keepAliveArmedSid = "";
let keepAliveArmInFlight = "";
let keepAliveRearmNotBefore = 0;
const KEEPALIVE_ACTIVE_IDLE_MS = 180_000;

const onKeepAliveActivity = () => {
  const nowMs = Date.now();
  keepAliveLastActivityAt = nowMs;
  const ka = view.state?.keepalive;
  if (
    !document.hidden && view.session && ka && !ka.active && ka.stop_reason === "idle_away"
    && !view.state?.busy && !keepAliveArmInFlight && nowMs >= keepAliveRearmNotBefore
  ) {
    keepAliveRearmNotBefore = nowMs + 5_000;
    keepAliveAutoArmedFor = "";
    syncKeepAliveHeartbeat();
  }
};
for (const evName of ["pointerdown", "pointermove", "keydown", "wheel"]) {
  window.addEventListener(evName, onKeepAliveActivity, { passive: true });
}
window.addEventListener("scroll", onKeepAliveActivity, { capture: true, passive: true });

function disarmKeepAliveSession(sid, reason, useBeacon = false) {
  if (!sid) return;
  if (keepAliveArmedSid === sid) keepAliveArmedSid = "";
  if (reason === "session_left" && keepAliveAutoArmedFor.startsWith(`${sid}:`)) {
    keepAliveAutoArmedFor = "";
  }
  const url = `/api/sessions/${sid}/keepalive`;
  const payload = JSON.stringify({ enabled: false, reason });
  if (useBeacon) {
    try {
      void fetch(url, {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-Requested-With": "umivo", ...(window.umivoAuthHeaders?.() || {}) },
        body: payload,
        credentials: "same-origin",
        keepalive: true,
      }).catch(() => {});
    } catch { /* closing */ }
    return;
  }
  void api(url, { enabled: false, reason }).catch(() => {});
}

window.addEventListener("pagehide", () => {
  const sid = keepAliveArmedSid || (view.state?.keepalive?.active ? view.session : "");
  if (sid) disarmKeepAliveSession(sid, "pagehide", true);
});

function isQuotaLowForKeepAlive() {
  const entry = readCachedLimits();
  const name = serviceLimits.name || (window.umivoCloud ? "Umivo" : "");
  const item = entry?.items?.find((row) => row.service === name || row.service === "Umivo" || row.id === "umivo");
  const windows = hasQuotaWindows(item) ? item.windows : [];
  return windows.some((w) => (100 - Number(w.used_percent || 0)) < 20);
}

function keepAlivePresenceMs(ka) {
  const sec = Number(ka?.presence_timeout_s || 0);
  return sec > 0 ? Math.max(10_000, sec * 1000) : KEEPALIVE_ACTIVE_IDLE_MS;
}

function isKeepAlivePresent(ka) {
  const allowHidden = Boolean(ka?.allow_hidden);
  return (allowHidden || !document.hidden) && (Date.now() - keepAliveLastActivityAt) < keepAlivePresenceMs(ka);
}

function syncKeepAliveHeartbeat() {
  const st = view.state, ka = st?.keepalive, sid = view.session;
  // Switching away to another chat or new session must immediately disarm the previous session's timer.
  if (keepAliveArmedSid && keepAliveArmedSid !== sid) {
    disarmKeepAliveSession(keepAliveArmedSid, "session_left");
  }
  const warmAt = Number(ka?.warm_at || 0);
  const ttlS = Number(ka?.ttl_s || 300);
  // Use server-computed remaining_ttl_s minus local monotonic elapsed delta so client/server clock skew never disables warming.
  const remS = typeof ka?.remaining_ttl_s === "number" ? ka.remaining_ttl_s : null;
  let cacheStillWarm;
  if (remS !== null) {
    const elapsedSinceSync = ka._receivedAt ? Math.max(0, (Date.now() - ka._receivedAt) / 1000) : 0;
    cacheStillWarm = (remS - elapsedSinceSync) > ttlS * 0.05;
  } else {
    cacheStillWarm = Boolean(ka?.eligible);
  }
  const eligible = Boolean(sid && st && !st.busy && !st.elsewhere && ka && ka.eligible && cacheStillWarm);
  const quotaLow = isQuotaLowForKeepAlive();
  const recentlyActive = isKeepAlivePresent(ka);

  // Auto-arm once per completed warm turn (never on old/expired chats) when user is present and quota >=20%.
  // Transient stops (`idle_away`, `session_left`) may re-arm once the user returns while the cache is still warm;
  // permanent stops (`max_pings`, `budget`, `cache_miss`, `quota_guard`, `reconfigured`, etc.) stay stopped until next turn.
  const turnKey = eligible ? `${sid}:${st.model_calls || 0}:${Math.floor(warmAt)}` : "";
  const canArmStop = !ka?.stop_reason || ka.stop_reason === "idle_away" || ka.stop_reason === "session_left";
  if (eligible && !ka.active && canArmStop && recentlyActive && !quotaLow && turnKey !== keepAliveAutoArmedFor && keepAliveArmInFlight !== turnKey) {
    keepAliveAutoArmedFor = turnKey;
    keepAliveArmInFlight = turnKey;
    keepAliveArmedSid = sid;
    void api(`/api/sessions/${sid}/keepalive`, { enabled: true, presence: true, quota_low: false })
      .then((res) => {
        if (res?.keepalive && view.state && view.session === sid) {
          view.state.keepalive = { ...res.keepalive, _receivedAt: Date.now() };
          syncKeepAliveHeartbeat();
        }
      })
      .catch(() => {})
      .finally(() => {
        if (keepAliveArmInFlight === turnKey) keepAliveArmInFlight = "";
      });
  }

  const active = Boolean(eligible && ka.active);
  if (active) keepAliveArmedSid = sid;
  else if (keepAliveArmedSid === sid && !ka?.active) keepAliveArmedSid = "";
  if (!active) {
    if (keepAliveHeartbeatTimer) { clearInterval(keepAliveHeartbeatTimer); keepAliveHeartbeatTimer = 0; }
    return;
  }
  if (keepAliveHeartbeatTimer) return;
  keepAliveHeartbeatTimer = setInterval(() => {
    if (!view.session || !view.state?.keepalive?.active || view.state?.busy) {
      clearInterval(keepAliveHeartbeatTimer); keepAliveHeartbeatTimer = 0; return;
    }
    const low = isQuotaLowForKeepAlive();
    const present = isKeepAlivePresent(view.state.keepalive);
    if (low || !present) {
      void api(`/api/sessions/${view.session}/keepalive`, {
        enabled: false,
        quota_low: low,
        reason: low ? "quota_guard" : "idle_away",
      }).then((res) => { if (res?.state) setState(res.state); }).catch(() => {});
      return;
    }
    void api(`/api/sessions/${view.session}/keepalive`, { presence: true, quota_low: false }).catch(() => {});
  }, 45_000);
}

window.addEventListener("umivo-limits", () => {
  if (!view.state?.keepalive) return;
  if (view.state.keepalive.active && isQuotaLowForKeepAlive() && view.session) {
    void api(`/api/sessions/${view.session}/keepalive`, {
      enabled: false, quota_low: true, reason: "quota_guard",
    }).then((res) => { if (res?.state) setState(res.state); }).catch(() => {});
  }
});

// How full the model's context is, as the CLI's footer bar shows it: the share of the window the last request used.
// Hidden until the first request reports it, and for a model whose window is not known. Pressed, it is the
// /context command: the model's context opens.
function contextBar() {
  if (!view.contextBar) {
    const bar = el("button", "context");
    bar.id = "context";
    bar.type = "button";
    bar.setAttribute("role", "progressbar");
    bar.addEventListener("click", () => showContext());
    bar.append(el("span", "track"), el("span", "pct"));
    view.contextBar = bar;
  }
  const bar = view.contextBar, st = view.state;
  const share = st && st.context_share, window = st && st.context_window;
  bar.hidden = !(st && share != null && window);
  if (bar.hidden) return bar;
  const pct = Math.round(share * 100);
  const fill = bar.querySelector(".fill") || bar.querySelector(".track").appendChild(el("span", "fill"));
  fill.style.width = `${share * 100}%`;
  bar.querySelector(".pct").textContent = `${pct}%`;
  bar.title = `${tokens(st.context_tokens)} of ${tokens(window)} tokens in context · look inside`;
  bar.setAttribute("aria-valuenow", String(pct));
  bar.setAttribute("aria-valuemin", "0");
  bar.setAttribute("aria-valuemax", "100");
  bar.setAttribute("aria-label", `${tokens(st.context_tokens)} of ${tokens(window)} tokens in context`);
  return bar;
}

// ---- the sidebar --------------------------------------------------------------------------------------------------
// Projects past the first few dozen, and the sessions of a project past its first few dozen, are asked for when the
// person asks to see them ("Show more"): the list is complete, and what is polled stays small.
async function loadOverview(cwd, current = () => true) {
  const req = (loadOverview.req = (loadOverview.req || 0) + 1);
  const where = cwd === undefined ? view.cwd : cwd;
  const query = new URLSearchParams();
  if (where === null) query.set("no_project", "1");
  else if (where) query.set("cwd", where);
  if (view.projectsShown) query.set("projects", String(view.projectsShown));
  // a list that shows more sessions than the server sends of one at first: all of it is asked for, while it does
  const whole = [...view.shown].filter(([, shown]) => shown > (view.overview?.listed || 0)).map(([path]) => path);
  if (whole.some((p) => p !== null)) query.set("all", whole.filter((p) => p !== null).join("\n"));
  if (whole.includes(null)) query.set("all_no_project", "1");
  const data = await api("/api/state" + (String(query) ? `?${query}` : ""));
  if (req !== loadOverview.req || !current()) return data;
  noticeFinished(data);
  if (view.cwd !== data.cwd) loadCommands(data.cwd);
  const previousName = pickerName();
  view.overview = data;
  if (view.next?.model && view.next.models_scope !== data.models_scope) {
    delete view.next.model;                          // a draft's model belongs to the connection it was picked on
    delete view.next.models_scope;
    keep("next", view.next);
  }
  if (data.cached_models?.length && data.models_scope) {
    saveCachedModels(data.models_scope, data.cached_models, data.cached_model_efforts || {},
                     data.cached_model_badges || {});
    if (data.default_model && view.next?.model && !data.cached_models.includes(view.next.model)) {
      delete view.next.model;
      delete view.next.models_scope;
      delete view.next.reasoning_effort;
      keep("next", view.next);
    }
  }
  syncModels();
  const moved = view.cwd !== data.cwd;
  view.cwd = data.cwd;
  if (moved) queueMicrotask(() => dispatchEvent(new Event("umivo-state")));
  const scope = modelsScope();
  const refreshedAt = scope ? modelsRefreshed.get(scope) || 0 : 0;
  if (!view.models || (scope && (!refreshedAt || Date.now() - refreshedAt > MODELS_REFRESH_TTL_MS))) prefetchModels(); // instant cache + silent refresh
  try { localStorage.setItem("umivo.cwd", data.cwd); } catch { /* not kept */ }
  applyTheme(data.theme);
  if (!view.state || pickerName() !== previousName) drawModel();
  $("about").textContent = "";                        // the version is in Settings, About
  drawSessions();
  return data;
}

function sessionGroups(data) {
  return [...(data?.no_project ? [data.no_project] : []), ...(data?.projects || [])];
}

// Sessions that worked when the sidebar was last drawn and do not now: finished, here or elsewhere. The open one
// says so itself (its turn_end); the others, with notifications on, through the system.
function noticeFinished(data) {
  const rows = sessionGroups(data).flatMap((p) => p.sessions);
  const busy = new Set(rows.filter((r) => r.busy).map((r) => r.id));
  const before = view.busyIds;
  view.busyIds = busy;
  if (!before) return;
  for (const id of before) {
    const row = rows.find((r) => r.id === id);
    if (!busy.has(id) && row && id !== view.session) ended(id, row.title, "The model is done.");
  }
}

// The slash commands that are messages (the person's own, the project's, the skills), for the / menu.
async function loadCommands(cwd = view.cwd) {
  const query = new URLSearchParams(cwd === null ? { no_project: "1" } : { cwd: cwd || "" });
  if (view.session) query.set("session", view.session);
  try {
    view.commands = (await api(`/api/commands?${query}`)).commands || [];
  } catch {
    view.commands = [];
  }
}

const SHOWN = 6;                                      // leave room for both conversations and projects
const MORE = 10;                                      // what one "Show more" adds to a project's list

// Which sessions the person has seen finished, kept in this browser: a session that ends while they are elsewhere
// gets a green dot until they open it. One met for the first time counts as seen as it is.
const seen = (() => { try { return JSON.parse(localStorage.getItem("umivo.seen") || "{}"); } catch { return {}; } })();
let seenDirty = false;
function flushSeen() {
  if (!seenDirty) return;
  seenDirty = false;
  try { localStorage.setItem("umivo.seen", JSON.stringify(seen)); } catch { /* private mode: in memory only */ }
}
function markSeen(id, at, persist = true) {
  const next = Math.max(seen[id] || 0, at || Date.now() / 1000);
  if (id in seen && seen[id] === next) return;
  seen[id] = next;
  if (persist) {
    seenDirty = false;
    try { localStorage.setItem("umivo.seen", JSON.stringify(seen)); } catch { /* private mode: in memory only */ }
  } else {
    seenDirty = true;
  }
}

// Undoing "Mark reviewed" in Activity: the time it was seen goes back to what it was (0, never, makes it unread).
function unmarkSeen(id, at) {
  seen[id] = at || 0;
  try { localStorage.setItem("umivo.seen", JSON.stringify(seen)); } catch { /* private mode: in memory only */ }
}

// what sessionRow is about to show: a session met for the first time, or open in sight, counts as seen
const unreadRow = (s) => !s.busy && s.id in seen && s.updated > seen[s.id] + 1
  && !(s.id === view.session && !document.hidden);

// Something left in a session's input, kept in this browser (the server does not know of it)
function hasDraft(id) {
  return Boolean((drafts[id] || "").trim() || draftImages[id]?.length || draftFiles[id]?.length);
}

// Status takes precedence over recency, so a finished or reviewed session cannot split the working ones.
// Within each status, keep pinned sessions first and otherwise retain the server's order.
function orderSessions(sessions) {
  const rank = (s) => s.busy ? 0 : unreadRow(s) ? 1 : hasDraft(s.id) ? 2 : 3;
  return [...sessions].sort((a, b) => rank(a) - rank(b) || Number(Boolean(b.pinned)) - Number(Boolean(a.pinned)));
}

function sessionRow(s, meta) {
  if (!(s.id in seen) || (s.id === view.session && !document.hidden)) markSeen(s.id, s.updated, false);
  const unread = !s.busy && s.updated > seen[s.id] + 1;
  const drafted = !s.busy && !unread && hasDraft(s.id);
  const row = el("div", "row" + (s.id === view.session ? " current" : "") + (s.busy ? " busy" : "")
    + (s.pinned ? " pinned" : ""));
  row.setAttribute("role", "button");
  if (s.id === view.session) row.setAttribute("aria-current", "page");
  row.classList.toggle("unread", unread);
  row.tabIndex = 0;
  if (s.busy || unread) {
    const dot = el("span", "dot " + (s.busy ? "working" : "unread"));
    // the sidebar is drawn again every few seconds: the flow keeps its phase from the clock, so it never jumps
    if (s.busy) dot.style.animationDelay = `-${(Date.now() % 5200) / 1000}s`;
    dot.title = s.busy ? "working" : "finished since you last looked";
    dot.setAttribute("role", "img");
    dot.setAttribute("aria-label", dot.title);
    row.append(dot);
  } else if (drafted) {                              // in the dot's place: the dots say more, and win
    const pen = icon("pencil");
    pen.classList.add("draft");
    pen.setAttribute("role", "img");
    pen.setAttribute("aria-label", "draft in its input");
    pen.removeAttribute("aria-hidden");
    row.append(pen);
  }
  row.classList.toggle("drafted", drafted);
  const more = el("button", "icon x");
  more.type = "button";
  more.setAttribute("aria-label", `Menu of ${s.title || "this session"}`);
  more.dataset.menu = `session:${s.id}`;
  if (document.querySelector(".pop") && view.menuFrom?.dataset.menu === more.dataset.menu) more.classList.add("open");
  more.append(icon("more"));
  more.addEventListener("click", (event) => {
    event.stopPropagation();
    popMenu(more, sessionMenu(s.id, s.title, s, more));
  });
  const name = el("span", "name", s.title || "(no title)");
  if (s.pinned) {
    const pin = icon("pin");
    pin.setAttribute("aria-label", "pinned");
    pin.setAttribute("role", "img");
    name.prepend(pin);
  }
  // the dot already says a conversation is working: the row keeps its time rather than repeating it in words
  row.append(name, el("span", "meta", s.archived ? `archived · ${meta}` : meta), more);
  if (s.ssh) row.querySelector(".meta").before(el("span", "pill ssh-mark", "SSH"));
  const open = () => { $("app").classList.remove("nav"); drawSideButtons(); guard(openSession)(s.id); };
  row.addEventListener("click", open);
  // a right-click (or the keyboard's menu key) opens the row's own menu, where a desktop app has it
  row.addEventListener("contextmenu", (event) => {
    event.preventDefault();
    closeMenus();
    popMenu(more, sessionMenu(s.id, s.title, s, more));
  });
  row.title = s.title || "";                          // the whole name, where the row cuts it
  row.addEventListener("keydown", (event) => {
    if (event.target !== row) return;
    if (event.key === "Enter" || event.key === " ") { event.preventDefault(); open(); }
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {    // through the list, as in a menu
      event.preventDefault();
      const rows = [...$("sessions").querySelectorAll(".row")];
      const next = rows[rows.indexOf(row) + (event.key === "ArrowDown" ? 1 : -1)];
      if (next) next.focus(); else if (event.key === "ArrowUp" && !find.parentNode.hidden) find.focus();
    }
  });
  return row;
}

function projectHead(p, open) {
  const head = el("div", "proj-head");
  head.setAttribute("role", "button");
  head.tabIndex = 0;
  head.title = short(p.path) + (p.missing ? " (this folder is gone)" : "");
  const tools = el("span", "tools");
  const tool = (name, label, action) => tools.append(iconBtn(name, label, (event) => {
    event.stopPropagation(); action(event.currentTarget);
  }));
  tool("more", "Project menu", (button) => popMenu(button, [
    ...(p.missing ? [] : [["New conversation here", () => openFolder(p.path)]]),
    ["Copy its path", () => copy(p.path, "path copied")],
    ...(p.archived ? [[`Archived sessions (${p.archived})…`, () => showArchived(p)]] : []),
    "-", ["Remove from the sidebar", () => removeProject(p)],
  ]));
  tools.querySelector("button").dataset.menu = `project:${p.path}`;
  if (!p.missing) tool("plus", `New conversation in ${p.name}`, () => openFolder(p.path));
  // a closed folder for a folded project, an open one for a project whose conversations show
  const mark = icon(open ? "folderOpen" : "folder");
  mark.classList.add("fold-mark");
  head.append(mark, el("span", "name", p.name), tools);
  if (p.ssh) head.querySelector(".name").after(el("span", "pill ssh-mark", "SSH"));
  // folded, a project still says that a conversation in it is working, or has finished since it was looked at:
  // its rows, which say so, are out of sight
  if (!open) {
    const working = p.sessions.filter((s) => s.busy).length;
    const fresh = p.sessions.filter((s) => !s.busy && s.id in seen && s.updated > seen[s.id] + 1).length;
    if (working || fresh) {
      const dot = el("span", "dot " + (working ? "working" : "unread"));
      if (working) dot.style.animationDelay = `-${(Date.now() % 5200) / 1000}s`;
      dot.title = working ? `${plural(working, "conversation")} working`
        : `${plural(fresh, "conversation")} finished since you last looked`;
      dot.setAttribute("role", "img");
      dot.setAttribute("aria-label", dot.title);
      head.querySelector(".name").after(dot);
    }
  }
  const fold = () => {
    if (open) view.folded.add(p.path); else view.folded.delete(p.path);
    keep("folded", [...view.folded]);
    drawSessions();
  };
  head.addEventListener("click", fold);
  head.addEventListener("contextmenu", (event) => {
    event.preventDefault();
    closeMenus();
    tools.querySelector("button").click();
  });
  head.addEventListener("keydown", (event) => {
    if ((event.key === "Enter" || event.key === " ") && event.target === head) { event.preventDefault(); fold(); }
  });
  return head;
}

function appendSessions(box, group) {
  const sessions = orderSessions(group.sessions);
  const at = sessions.findIndex((s) => s.id === view.session);
  const count = Math.min(sessions.length, Math.max(view.shown.get(group.path) || SHOWN, at + 1));
  for (const s of sessions.slice(0, count)) box.append(sessionRow(s, when(s.updated)));
  if (!group.sessions.length) {
    const kind = group.path === null ? "conversations" : "sessions";
    box.append(el("div", "none", group.archived ? `Only archived ${kind}` : `No ${kind} yet`));
  }
  const grown = view.shown.has(group.path);
  const button = (label) => {
    const b = el("button", "all", label);
    b.type = "button";
    b.dataset.group = String(group.path);
    return b;
  };
  const fold = () => {
    view.shown.delete(group.path);
    drawSessions();
    // what is left of the list, in sight, and the keys with it
    const again = [...$("sessions").querySelectorAll(".all[data-group]")]
      .find((b) => b.dataset.group === String(group.path));
    again?.focus({ preventScroll: true });
    again?.parentNode.scrollIntoView({ block: "nearest" });
  };
  if (group.count > count) {
    // a step at a time: a project with hundreds of sessions does not push the others out of the sidebar
    const all = button(`Show ${Math.min(MORE, group.count - count)} more`);
    all.addEventListener("click", guard(async () => {
      view.shown.set(group.path, count + MORE);
      // past what the server sent of this list at first: the rest of it, from the server
      if (count + MORE > group.sessions.length && group.sessions.length < group.count) {
        all.disabled = true;
        await loadOverview();
      } else drawSessions();
    }));
    if (!grown) return void box.append(all);
    const line = el("div", "more-line"), fewer = el("button", "icon fewer");
    fewer.type = "button";
    fewer.title = "Show fewer";
    fewer.setAttribute("aria-label", "Show fewer");
    fewer.append(icon("up"));
    fewer.addEventListener("click", fold);
    line.append(all, fewer);
    box.append(line);
  } else if (grown && group.count > SHOWN) {
    const fewer = button("Show fewer");
    fewer.addEventListener("click", fold);
    box.append(fewer);
  }
}

function drawSessions() {
  const active = document.activeElement, root = $("sessions"), scroll = root.scrollTop;
  const focused = root.contains(active) ? active.closest?.(".row") : null;
  const menu = focused?.querySelector("[data-menu]")?.dataset.menu;
  // the button under a list is drawn again as its rows are: the key that asked for more sessions can ask again,
  // and the rows it adds are where it was
  const more = root.contains(active) && active.matches(".all[data-group]") ? active.dataset.group : null;
  drawSessionLists();
  if (menu) {
    const button = [...root.querySelectorAll("[data-menu]")].find((b) => b.dataset.menu === menu);
    const target = active.tagName === "BUTTON" ? button : button?.closest(".row");
    target?.focus({ preventScroll: true });
    root.scrollTop = scroll;
  }
  if (more !== null) {
    const again = [...root.querySelectorAll(".all[data-group]")].find((b) => b.dataset.group === more);
    again?.focus({ preventScroll: true });
    root.scrollTop = scroll;
  }
}

function drawSessionLists() {
  const conversations = $("conversation-list"), list = $("project-list"), results = $("session-search");
  const pinnedList = $("pinned-list");
  pinnedList.replaceChildren();
  conversations.replaceChildren();
  list.replaceChildren();
  results.replaceChildren();
  const q = view.filter.trim().toLowerCase();
  // conversations outside a project are listed once there are some: an empty heading is not worth its room
  const loose = view.overview?.no_project;
  const none = !loose || (!loose.sessions.length && !loose.archived);
  const pinned = view.overview?.pinned || [];
  $("pinned").hidden = Boolean(q) || !pinned.length;
  $("conversations").hidden = Boolean(q) || none;
  $("projects").hidden = Boolean(q);
  results.hidden = !q;
  stackHeads();
  const projects = view.overview?.projects || [];
  if (q) {                                            // search spans both lists, including their archived sessions
    const found = view.found && view.found.q === q ? view.found : null;
    const named = found ? found.projects : projects.filter((p) => p.name.toLowerCase().includes(q) && !p.missing);
    for (const p of named) {
      const row = el("div", "row project");
      row.setAttribute("role", "button");
      row.tabIndex = 0;
      row.title = short(p.path);
      row.append(icon("chev"), el("span", "name", p.name), el("span", "meta", plural(p.count || 0, "session")));
      const go = () => { search(false); openFolder(p.path); };
      row.addEventListener("click", go);
      row.addEventListener("keydown", (event) => { if (event.key === "Enter") { event.preventDefault(); go(); } });
      results.append(row);
    }
    const hits = found ? found.hits.map((s) => [s, s.project])
      : sessionGroups(view.overview).flatMap((p) => p.sessions.filter((s) => (s.title || "").toLowerCase().includes(q)
        || p.name.toLowerCase().includes(q)).map((s) => [s, p.name])).sort((a, b) => b[0].asked - a[0].asked);
    for (const [s, name] of hits) {
      const row = results.appendChild(sessionRow(s, name));
      if (s.line) { row.classList.add("hit"); row.querySelector(".name").after(hitLine(s.line, q, 12)); }
    }
    if (!hits.length && !named.length) results.append(el("div", "empty", found ? "No session matches." : "Searching…"));
    flushSeen();
    drawActivity();
    return;
  }
  for (const s of orderSessions(pinned)) pinnedList.append(sessionRow(s, s.project));
  if (!none) appendSessions(conversations, loose);
  for (const p of projects) {
    const open = !view.folded.has(p.path);
    const box = el("section", "proj" + (open ? " open" : "") + (p.path === view.cwd ? " here" : ""));
    box.append(projectHead(p, open));
    if (open) appendSessions(box, p);
    list.append(box);
  }
  if (!projects.length) list.append(el("div", "none", "No projects yet"));
  const more = (view.overview?.projects_total || 0) - projects.length;
  if (more > 0) {                                     // the projects past the first ones
    const all = el("button", "all projects", `Show ${plural(more, "more project")}`);
    all.type = "button";
    all.addEventListener("click", guard(async () => {
      all.disabled = true;
      view.projectsShown = projects.length + 60;
      await loadOverview();
    }));
    list.append(all);
  }
  flushSeen();
  drawActivity();
  drawTitle();
  markStuck();
}

// The sidebar's three headings stay in sight: one whose list is above the fold stacks at the top, one whose list is
// below it at the bottom. Clicked there it scrolls to its list; in its place it folds the list away.
const SECTIONS = ["pinned", "conversations", "projects"];
function stackHeads() {
  const shown = SECTIONS.filter((id) => !$(id).hidden);
  for (const id of SECTIONS) {
    const head = $(id).querySelector(".side-head"), at = shown.indexOf(id);
    head.style.setProperty("--above", String(Math.max(at, 0)));
    head.style.setProperty("--below", String(Math.max(shown.length - 1 - at, 0)));
  }
}

// where a heading is now against where it would be without sticking: "top", "bottom" or ""
function stuck(id) {
  const head = $(id).querySelector(".side-head"), mark = $(id).querySelector(".side-mark");
  if (!mark || $(id).hidden) return "";
  const at = head.getBoundingClientRect().top, natural = mark.getBoundingClientRect().bottom;
  return natural > at + 1 ? "bottom" : natural < at - 1 ? "top" : "";
}

function markStuck() {
  const states = SECTIONS.map((id) => ($(id).hidden ? null : [$(id).querySelector(".side-head"), stuck(id)]));
  for (const item of states) {
    if (!item) continue;
    const [head, where] = item;
    head.classList.toggle("stuck-top", where === "top");
    head.classList.toggle("stuck-bottom", where === "bottom");
  }
}

function setupSection(id) {
  const box = $(id), head = box.querySelector(".side-head"), root = $("sessions");
  head.before(el("div", "side-mark"));
  head.querySelector("h2").after(icon("chev"));    // after the name, as a hint: the name keeps its place
  head.setAttribute("role", "button");
  head.tabIndex = 0;
  const fold = (on) => {
    box.classList.toggle("folded", on);
    head.setAttribute("aria-expanded", String(!on));
    if (on) view.sectionsFolded.add(id); else view.sectionsFolded.delete(id);
    keep("sectionsFolded", [...view.sectionsFolded]);
  };
  const act = () => {
    const where = stuck(id);
    if (where) {                                      // out of its place: bring its list into sight, unfolded
      if (box.classList.contains("folded")) fold(false);
      const above = Number(head.style.getPropertyValue("--above") || 0);
      const offset = box.querySelector(".side-mark").getBoundingClientRect().bottom - root.getBoundingClientRect().top;
      root.scrollTo({ top: root.scrollTop + offset - above * head.offsetHeight, behavior: "smooth" });
    } else fold(!box.classList.contains("folded"));
    markStuck();
  };
  head.addEventListener("click", (event) => { if (!event.target.closest(".side-tools")) act(); });
  head.addEventListener("keydown", (event) => {
    if ((event.key === "Enter" || event.key === " ") && event.target === head) { event.preventDefault(); act(); }
  });
  box.classList.toggle("folded", view.sectionsFolded.has(id));
  head.setAttribute("aria-expanded", String(!view.sectionsFolded.has(id)));
}

// Activity, in the navigation, counts what may want a look: conversations working, or finished since they were
// seen. With none it says nothing.
function drawActivity() {
  const ids = new Set();
  let busy = false;
  for (const s of [...sessionGroups(view.overview).flatMap((g) => g.sessions), ...(view.overview?.pinned || [])]) {
    if (s.busy || (s.id in seen && s.updated > seen[s.id] + 1)) ids.add(s.id);
    busy ||= Boolean(s.busy);
  }
  const link = $("inbox");
  let badge = link.querySelector(".badge");
  if (!badge) { badge = el("span", "badge"); link.append(badge); }
  badge.textContent = ids.size > 99 ? "99+" : String(ids.size || "");
  badge.hidden = !ids.size;
  link.classList.toggle("quiet-nav", !ids.size);
  // something working: the logo's colours flow along the trace and round the count; only finished ones waiting to
  // be read: green and still, as their dots in the sidebar
  link.classList.toggle("live", busy);
  link.classList.toggle("unread", !busy && ids.size > 0);
}

// Archived sessions stay out of both lists until restored from their menu.
const showArchived = guard(async (p) => {
  const { hits } = await api(p.path === null ? "/api/archived?no_project=1"
    : `/api/archived?path=${encodeURIComponent(p.path)}`);
  const title = p.path === null ? "Archived conversations" : `Archived in ${p.name}`;
  const id = await choose(title, "Open one, then Unarchive it from its menu to list it again.",
    hits.map((s) => ({ value: s.id, label: s.title || "(no title)", detail: when(s.updated) })));
  if (id) await openSession(id);
});

function sessionMenu(id, title, flags = {}, anchor = $("more"), extra = []) {
  const path = !window.umivoCloud && (flags.transcript_path || flags.session_folder_path);
  const copyLabel = flags.transcript_path ? "Copy transcript path" : "Copy session folder path";
  return [
    ["Rename", () => renameSession(id, title)],
    ...(flags.archived ? [] : [[flags.pinned ? "Unpin" : "Pin to the top", () => flagSession(id, "pinned",
                                                                                         !flags.pinned)]]),
    [flags.archived ? "Unarchive" : "Archive", () => flagSession(id, "archived", !flags.archived)],
    ...(path ? [[copyLabel, () => copy(path, flags.transcript_path ? "file path copied" : "folder path copied")]] : []),
    [extra.length ? "More actions…" : "Export…", () => popMenu(anchor, [
      ...extra,
      ["Export as a web page", () => { void exportSession(id); }],
      ["Export as Markdown", () => { void exportSession(id, "md"); }],
    ])],
    "-",
    ["Delete", () => deleteSession(id, title), "danger"],
  ];
}

const flagSession = guard(async (id, name, on, undone = false) => {
  const data = await api(`/api/sessions/${id}/flag`, { name, on });
  if (id === view.session) setState(data.state);
  await loadOverview();
  if (view.found) find.dispatchEvent(new Event("input"));     // a search showing it: found again, as it now is
  // archiving takes the session out of sight: one click brings it back, without a search for it
  toast(name === "pinned" ? (on ? "pinned to the top of the list" : "unpinned")
    : on ? "archived: out of the list, and found by search" : "back in the list",
  name === "archived" && on && !undone ? ["Undo", () => flagSession(id, name, false, true)] : null);
});

const renameSession = guard(async (id, title) => {
  const name = await askText("Rename", "A title for this session.", title || "", { action: "Rename" });
  if (!name) return;
  const data = await api(`/api/sessions/${id}/title`, { title: name });
  if (id === view.session) setState(data.state);
  await loadOverview();
});

const deleteSession = guard(async (id, title) => {
  const sure = await confirmDialog("Delete this session?", `“${title || id}”\nIt is moved to the trash folder in `
    + "Umivo's home, not erased. The files it changed stay as they are.", "Delete", { danger: true });
  if (!sure) return;
  view.deleting = id;                                 // its "deleted" event is this tab's own doing
  await api(`/api/sessions/${id}/delete`, {});
  const wasOpen = id === view.session;
  if (wasOpen) clearSession();
  await loadOverview();
  toast("moved to the trash", ["Undo", guard(async () => {
    const back = await api("/api/workbench/restore", { session: null, id });
    await loadOverview();
    if (wasOpen && !view.session) await openSession(back.id);
    toast("restored");
  })]);
});

const NEEDS_MODEL = "Sign in to Umivo to send this. Your message stays here until you do.";

// Direct Umivo sign-in (Google OAuth PKCE or Telegram @umivoai phone) right from the welcome screen.
async function startWelcomeUmivoAuth(payload, statusBox, controls) {
  const isRu = () => document.documentElement.lang === "ru-RU";
  const isZh = () => document.documentElement.lang === "zh-CN";
  const msg = (en, ru, zh) => isRu() ? ru : isZh() ? (zh || en) : en;
  controls.forEach((b) => { b.disabled = true; });
  statusBox.hidden = false;
  statusBox.className = "umivo-auth-status";
  statusBox.replaceChildren(el("span", "", msg("Starting sign-in…", "Начинаем вход…", "正在启动登录…")));
  try {
    let { signin } = await api("/api/login", { service: "umivo", ...payload });
    let opened = false;
    for (let i = 0; i < 400 && statusBox.isConnected; i++) {
      if (signin?.error) throw new Error(signin.error);
      if (signin?.url && !opened) {
        opened = true;
        window.open(signin.url, "_blank", "noopener");
        const isPhone = signin.mode === "phone";
        const bot = signin.bot || "umivoai";
        const link = el("a", "", isPhone
          ? msg(`Open Telegram (@${bot})`, `Открыть Telegram (@${bot})`, `打开 Telegram (@${bot})`)
          : msg("Open sign-in page", "Открыть страницу входа", "打开登录页面"));
        link.href = signin.url;
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        const hint = isPhone
          ? msg(`Confirm ${signin.phone || "your phone"} in Telegram (@${bot}).`,
            `Подтвердите ${signin.phone || "номер"} в Telegram (@${bot}).`,
            `请在 Telegram (@${bot}) 中确认 ${signin.phone || "手机号"}。`)
          : msg("Finish signing in in your browser.", "Завершите вход в браузере.", "请在浏览器中完成登录。");
        statusBox.replaceChildren(el("span", "", hint), link);
      }
      if (signin?.done) {
        clearCachedLimits();
        await loadOverview();
        view.models = null;
        drawModel();
        if (!view.session) log.replaceChildren(welcome(true));
        toast(msg("Signed in to Umivo", "Вход в Umivo выполнен", "已登录 Umivo"));
        return;
      }
      await new Promise((r) => setTimeout(r, 1500));
      const next = await api(withCwd("/api/settings")).catch(() => null);
      if (next?.signin) signin = next.signin;
    }
    if (statusBox.isConnected) throw new Error(msg("Sign-in timed out. Try again.", "Время входа истекло. Попробуйте снова.", "登录超时，请重试。"));
  } catch (err) {
    statusBox.hidden = false;
    statusBox.className = "umivo-auth-status err";
    statusBox.replaceChildren(el("span", "", err?.message || String(err)));
  } finally {
    controls.forEach((b) => { b.disabled = false; });
  }
}

// *still*: the same page drawn again in place (after Settings changed), not a new session arriving: it does not write
// itself again
function welcome(still = false) {
  const box = el("div", "welcome");
  const brand = el("div", "welcome-brand");
  for (const theme of ["light", "dark"]) {
    const logo = el("img", `on-${theme}`);
    logo.src = `logo-on-${theme}.svg`;
    logo.alt = "Umivo";
    brand.append(logo);
  }
  box.append(brand);
  const ready = !view.overview || view.overview.ready;
  if (ready && $("notice").querySelector("[data-needs-model]")) notice("");   // connected: said and done
  if (!ready) {
    const tUi = (en) => window.umivoTranslate?.(en) || en;
    const wTitle = el("h2", "welcome-title", tUi("Sign in to Umivo"));
    wTitle.dataset.i18nSrc = "Sign in to Umivo";
    box.append(wTitle);
    const setup = el("div", "setup umivo-welcome-setup");
    const lede = el("p", "setup-lede", tUi("Sign in with your umivo.pro account to use your plan's models and 5h/7d quotas."));
    lede.dataset.i18nSrc = "Sign in with your umivo.pro account to use your plan's models and 5h/7d quotas.";
    setup.append(lede);
    const authCard = el("div", "umivo-welcome-card");
    const statusBox = el("div", "umivo-auth-status");
    statusBox.hidden = true;
    statusBox.setAttribute("role", "status");

    const googleBtn = el("button", "btn ink umivo-google-btn");
    googleBtn.type = "button";
    googleBtn.dataset.umivoAuth = "google";
    const gSvg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    gSvg.setAttribute("viewBox", "0 0 24 24");
    gSvg.setAttribute("width", "16");
    gSvg.setAttribute("height", "16");
    gSvg.setAttribute("aria-hidden", "true");
    for (const [d, fill] of [
      ["M22.56 12.25c0-.78-.07-1.53-.2-2.25H12v4.26h5.92c-.26 1.37-1.04 2.53-2.21 3.31v2.77h3.57c2.08-1.92 3.28-4.74 3.28-8.09z", "#4285F4"],
      ["M12 23c2.97 0 5.46-.98 7.28-2.66l-3.57-2.77c-.98.66-2.23 1.06-3.71 1.06-2.86 0-5.29-1.93-6.16-4.53H2.18v2.84C3.99 20.53 7.7 23 12 23z", "#34A853"],
      ["M5.84 14.09c-.22-.66-.35-1.36-.35-2.09s.13-1.43.35-2.09V7.07H2.18C1.43 8.55 1 10.22 1 12s.43 3.45 1.18 4.93l2.85-2.22.81-.62z", "#FBBC05"],
      ["M12 5.38c1.62 0 3.06.56 4.21 1.64l3.15-3.15C17.45 2.09 14.97 1 12 1 7.7 1 3.99 3.47 2.18 7.07l3.66 2.84c.87-2.6 3.3-4.53 6.16-4.53z", "#EA4335"],
    ]) {
      const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
      path.setAttribute("d", d);
      path.setAttribute("fill", fill);
      gSvg.append(path);
    }
    googleBtn.append(gSvg, el("span", "", "Sign in with Google"));

    const divider = el("div", "umivo-auth-divider");
    divider.append(el("span", "", "or by phone"));

    const phoneRow = el("div", "umivo-welcome-phone");
    const phoneInput = el("input");
    phoneInput.type = "tel";
    phoneInput.placeholder = "+7 (999) 123-45-67";
    phoneInput.autocomplete = "tel";
    phoneInput.setAttribute("aria-label", "Phone number");
    const phoneBtn = el("button", "btn umivo-phone-btn", "Continue in Telegram");
    phoneBtn.type = "button";
    phoneBtn.dataset.umivoAuth = "phone";
    phoneRow.append(phoneInput, phoneBtn);

    const controls = [googleBtn, phoneBtn, phoneInput];
    googleBtn.addEventListener("click", () => startWelcomeUmivoAuth({ method: "google" }, statusBox, controls));
    const submitPhone = () => {
      const phone = phoneInput.value.trim();
      if (!phone) { phoneInput.focus(); return; }
      void startWelcomeUmivoAuth({ method: "phone", phone }, statusBox, controls);
    };
    phoneBtn.addEventListener("click", submitPhone);
    phoneInput.addEventListener("keydown", (event) => { if (event.key === "Enter") { event.preventDefault(); submitPhone(); } });

    authCard.append(googleBtn, divider, phoneRow, statusBox);

    const alt = el("div", "umivo-auth-alt");
    const otherBtn = el("button", "quiet umivo-other-btn", "Use an API key or another provider…");
    otherBtn.type = "button";
    otherBtn.dataset.service = "umivo";
    otherBtn.addEventListener("click", () => connect("umivo"));
    alt.append(otherBtn);

    setup.append(authCard, alt, el("p", "setup-note", "Umivo connects directly to your account or API key."));
    box.append(setup);
    return box;
  }
  box.append(el("h2", "welcome-title", "What shall we work on?"));
  if (view.overview) {                                // the next session's project, or its own persistent folder
    const where = el("button", "chip where");
    const projects = sessionGroups(view.overview).filter((p) => !p.missing);
    if (window.umivoCloud && projects.length <= 1) where.classList.add("is-default-workspace");
    where.type = "button";
    where.title = view.cwd === null ? "Each conversation has its own local folder" : short(view.cwd);
    // no project is just a conversation, not a place to "work in"
    if (view.cwd === null) where.append(icon("folder"), el("b", "", "Conversation"), icon("chev"));
    else where.append(icon("folder"), el("span", "", "Work in"), el("b", "", baseName(view.cwd)), icon("chev"));
    where.addEventListener("click", () => pickProject(where));
    box.append(where);
  }
  return box;
}

// The welcome page's project picker: a panel of its own, as the model picker is, so that a long list scrolls under
// a search while "Add a project…" stays in reach, and it opens on whichever side of the chip has room.
function pickProject(anchor) {
  if (toggleMenuClosed(anchor)) return;
  closeMenus();
  view.menuFrom = anchor;
  anchor.setAttribute("aria-expanded", "true");
  const projects = sessionGroups(view.overview).filter((p) => !p.missing);
  const pop = el("div", "pop projects-menu");
  pop.setAttribute("role", "dialog");
  pop.setAttribute("aria-label", "Choose a project");
  pop.tabIndex = -1;
  const search = el("input");
  search.type = "search";
  search.placeholder = "Search projects";
  search.setAttribute("aria-label", "Search projects");
  search.autocomplete = "off";
  const list = el("div", "project-list");
  list.setAttribute("role", "listbox");
  list.setAttribute("aria-label", "Projects");
  const add = el("button", "project-add");
  add.type = "button";
  add.append(icon("plus"), el("span", "menu-label", "Add a project…"));
  add.addEventListener("click", () => { closeMenus(); addProject(); });
  let shown = [], at = -1;
  const pick = (p) => { closeMenus(); openFolder(p.path); };
  const mark = () => list.querySelectorAll("button").forEach((b, i) => {
    b.classList.toggle("on", i === at);
    if (i === at) b.scrollIntoView({ block: "nearest" });
  });
  const draw = () => {
    const q = search.value.trim().toLowerCase();
    shown = projects.filter((p) => !q || `${p.name} ${p.path || ""}`.toLowerCase().includes(q));
    list.replaceChildren();
    shown.forEach((p, i) => {
      const current = p.path === view.cwd;
      const row = el("button", (current ? "current" : "") + (p.path === null ? " loose" : ""));
      row.type = "button";
      row.tabIndex = -1;
      row.setAttribute("role", "option");
      row.setAttribute("aria-selected", String(current));
      row.title = p.path === null ? "Each conversation has its own local folder" : p.path;
      const text = el("span", "project-text");
      text.append(el("span", "menu-label", p.path === null ? "Conversation" : p.name),
                  el("span", "overview-hint", p.path === null ? "Its own folder" : short(p.path)));
      row.append(icon("folder"), text);
      if (current) row.append(icon("check"));
      row.addEventListener("click", () => pick(p));
      row.addEventListener("pointermove", () => { if (at !== i) { at = i; mark(); } });
      list.append(row);
    });
    if (!shown.length) list.append(el("p", "empty", "No project matches"));
    at = q ? (shown.length ? 0 : -1) : shown.findIndex((p) => p.path === view.cwd);
    mark();
  };
  const keys = (event) => {
    if (event.isComposing) return;
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      if (shown.length) at = (at + (event.key === "ArrowDown" ? 1 : shown.length - 1 + (at < 0 ? 1 : 0)))
        % shown.length;
      mark();
    } else if (event.key === "Enter" && shown[at] && !event.target.closest?.(".project-add")) {
      event.preventDefault();
      pick(shown[at]);
    }
  };
  pop.addEventListener("keydown", keys);
  search.addEventListener("input", draw);
  const searchable = projects.length > 6;             // a handful is read at a glance; a search would only crowd it
  if (searchable) pop.append(search);
  pop.append(list, add);
  draw();
  document.body.append(pop);
  const box = anchor.getBoundingClientRect();
  const chrome = pop.offsetHeight - list.offsetHeight;
  const want = Math.min(list.scrollHeight, 320);
  const roomBelow = innerHeight - box.bottom - 16, roomAbove = box.top - 16;
  // below the chip, as its chevron says, over the composer, when a fair part of the list fits there: above, it
  // would cover the page's title
  const below = roomBelow >= Math.min(want + chrome, 260) || roomBelow >= roomAbove;
  list.style.maxHeight = `${Math.max(96, Math.min(want, (below ? roomBelow : roomAbove) - chrome))}px`;
  const left = Math.min(Math.max(box.left + box.width / 2 - pop.offsetWidth / 2, 8), innerWidth - pop.offsetWidth - 8);
  pop.style.left = `${left}px`;
  pop.style.top = `${below ? box.bottom + 6 : Math.max(box.top - pop.offsetHeight - 6, 8)}px`;
  growFrom(pop, box, left, below);
  mark();
  (searchable ? search : pop).focus({ preventScroll: true });
  watchMenu(pop, anchor);
  return pop;
}

// ---- sessions -----------------------------------------------------------------------------------------------------
let sessionLoad = 0;
let sessionReady = null;

function stopListening() {
  sessionLoad += 1;                                  // even two loads of the same session can finish out of order
  clearTimeout(view.assetTimer);
  view.assetTimer = null;
  view.assetTicket = "";
  notice("");
  if (dialog.open && dialog.classList.contains("rewind-dialog")) dialogResolve?.(null);
  view.reconnecting = false;
  if (view.stream) view.stream.close();
  view.stream = null;
  if (sessionReady) sessionReady();                   // close() does not settle a wait for the first event
  return sessionLoad;
}

// What is typed (and the images attached) belongs to the session it was typed in, a new session included: switching
// keeps it there and brings back the other one's. The text outlives a reload (localStorage), the images do not.
const drafts = (() => { try { return JSON.parse(localStorage.getItem("umivo.drafts") || "{}"); } catch { return {}; } })();
const draftImages = recall("umivo.draftImages", {}), draftFiles = recall("umivo.draftFiles", {});
for (const images of Object.values(draftImages)) {
  for (const image of images) {
    const mime = image.mime || (/\.png$/i.test(image.name) ? "image/png" : "image/jpeg");
    image.url = `data:${mime};base64,${image.data}`;
  }
}
const draftKey = () => view.session || `new:${view.cwd || ""}`;
let draftTimer = 0;
const draftsTouched = new Set();                      // only these are this tab's to write: another tab has its own
function saveDrafts() {
  clearTimeout(draftTimer);
  try {
    const stored = JSON.parse(localStorage.getItem("umivo.drafts") || "{}");
    for (const key of draftsTouched) { if (key in drafts) stored[key] = drafts[key]; else delete stored[key]; }
    draftsTouched.clear();
    const keys = Object.keys(stored);
    for (const key of keys.slice(0, Math.max(0, keys.length - 40))) delete stored[key];   // bounded
    localStorage.setItem("umivo.drafts", JSON.stringify(stored));
    keep("umivo.draftImages", draftImages);
    const serializableFiles = {};
    for (const [k, list] of Object.entries(draftFiles)) {
      const kept = (list || []).filter((f) => !f.upload || f.path);
      if (kept.length) serializableFiles[k] = kept;
    }
    keep("umivo.draftFiles", serializableFiles);
  } catch { /* full or private */ }
}
addEventListener("storage", (event) => {               // typed in another tab: known here, for a switch to it
  if (event.key !== "umivo.drafts") return;
  try {
    const stored = JSON.parse(event.newValue || "{}");
    for (const key of Object.keys(drafts)) if (!(key in stored) && !draftsTouched.has(key)) delete drafts[key];
    for (const [key, text] of Object.entries(stored)) {
      if (!draftsTouched.has(key) && key !== draftKey()) drafts[key] = text;
    }
    if (view.overview) drawSessions();               // a pen may have come or gone
  } catch { /* not ours to read */ }
});
// a reload or a closed window within the wait would lose the last words typed
addEventListener("pagehide", saveDrafts);
function keepDraft() {
  window.umivoSuggestions?.draftChanged();
  const key = draftKey(), had = hasDraft(key);
  if ((drafts[key] || "") !== input.value) draftsTouched.add(key);
  if (input.value) drafts[key] = input.value; else delete drafts[key];
  if (view.images.length || pendingAttachments().some((r) => r.image)) draftImages[key] = view.images;
  else delete draftImages[key];
  if (view.files.length || pendingAttachments().some((r) => !r.image)) draftFiles[key] = view.files;
  else delete draftFiles[key];
  clearTimeout(draftTimer);
  draftTimer = setTimeout(saveDrafts, 300);
  // the first character typed, or the last one taken out, moves the session in the sidebar and puts its pen on or off
  if (view.session && view.overview && had !== hasDraft(key)) drawSessions();
}
function bringDraft() {
  hidePopup();
  const key = draftKey();
  backlog.at = -1;
  input.value = drafts[key] || "";
  view.images = draftImages[key] || [];
  view.files = draftFiles[key] || [];
  drawThumbs();
  grow();
}

// Text that comes back to the input (a rewound message, messages a stop left unsent) goes before what is being
// typed there, never in its place.
function putInInput(text) {
  const typed = input.value;
  setInput(text + (typed.trim() ? "\n\n" + typed : ""), text.length);
  backlog.at = -1;
  grow();
}

// *loading*: the page has just loaded, and the input is empty because nothing has been brought to it yet, not
// because the draft of the new session was taken out
function startOptimisticTurn(text, images, files) {
  clearOptimisticTurn(false);
  log.querySelector(".welcome")?.remove();
  closeBlocks();
  endGroup();
  foldTurn(view.clock);
  view.workDescription = "";
  const prevTitle = $("title").textContent;
  const opt = userNode({ text: withFiles(text, files), pics: images.map((i) => i.url) });
  opt.dataset.optimistic = "1";
  opt.classList.add("fresh");
  setTimeout(() => opt.classList.remove("fresh"), 400);
  add(opt);
  view.turnStart = Date.now();
  ensureLive();
  setWorking(true);
  $("composer").classList.add("busy");
  const live = log.lastElementChild?.matches(".turn.live") ? log.lastElementChild : null;
  if (!view.session && text && !$("title").isContentEditable) {
    $("title").textContent = clipTitle(text);
  }
  view.optimistic = { node: opt, live, prevTitle };
  toBottom();
}

function clearOptimisticTurn(restoreWelcome = false) {
  const opt = view.optimistic;
  view.optimistic = null;
  if (!opt) return;
  if (opt.node?.isConnected) opt.node.remove();
  if (opt.live?.isConnected) opt.live.remove();
  if (restoreWelcome) {
    setWorking(false);
    $("composer").classList.remove("busy");
    if (!view.session && !$("title").isContentEditable && opt.prevTitle !== undefined) {
      $("title").textContent = opt.prevTitle;
    }
    if (!view.session && !log.children.length) {
      log.replaceChildren(welcome());
    }
  }
}

// A turn number survives lazy layout changes better than an absolute scrollTop.
const chatPositions = new Map();
function rememberChatPosition() {
  if (!view.session) return;
  chatPositions.delete(view.session);
  if (nearBottom()) return;
  const edge = log.getBoundingClientRect().top;
  let current;
  for (const n of log.querySelectorAll(":scope > .you[data-n]:not(.queued)")) {
    if (n.getBoundingClientRect().top > edge && current) break;
    current = n;
  }
  if (current) {
    chatPositions.set(view.session, {n: current.dataset.n, offset: current.getBoundingClientRect().top - edge});
    if (chatPositions.size > 50) chatPositions.delete(chatPositions.keys().next().value);
  }
}
function restoreChatPosition(id) {
  const saved = chatPositions.get(id);
  if (!saved) return;
  const node = log.querySelector(`:scope > .you[data-n="${CSS.escape(saved.n)}"]`);
  if (!node) return;
  for (let n = node.nextElementSibling; n && !n.matches(".you"); n = n.nextElementSibling) {
    if (n.hasAttribute("data-deferred")) expandReply(n);
  }
  view.stuck = false;
  log.scrollTop += node.getBoundingClientRect().top - log.getBoundingClientRect().top - saved.offset;
  lastScrollTop = log.scrollTop;
  syncLatest();
}

function clearSession(loading = false) {
  rememberChatPosition();
  view.olderReplies?.disconnect();
  window.umivoVoice?.cancel?.();
  clearOptimisticTurn(false);
  window.umivoSuggestions?.leave();
  if (!loading) keepDraft();
  keep("umivo.lastSession", "");
  stopListening();
  clearTimeout(view.retryTimer);
  Object.assign(view, { retry: null, callNodes: new Set(), session: null, stream: null,
    text: null, tool: null, tools: [], group: null, waiting: [], optimistic: null,
    configSync: null, configOverlay: null,
                       userMessages: new Set(), sent: [], workDescription: "" });
  bringDraft();
  setWorking(false);
  closeDrawer();
  if (location.hash) history.pushState(null, "", location.pathname);
  log.replaceChildren(welcome());
  toBottom();
  setState(null);
  window.umivoSuggestions?.resume();
  if (view.overview) drawSessions();
  // drawn again under a menu opened meanwhile (a project that has loaded): the menu keeps the focus, and stays open
  if (!document.querySelector(".pop")) $("input").focus();
}

// carry: the session is being made for what is in the input (picking a model, sending): the text and the images
// stay where they are, instead of the input showing the new session's empty draft
async function openSession(id, carry = false, opts = {}) {
  const { prefetched = null, after = null, waitForStream = true, preserveOptimistic = false } = opts;
  window.umivoVoice?.cancel?.();
  window.umivoSuggestions?.leave();
  const focusStart = typeof document === "undefined" ? null : document.activeElement;
  const load = stopListening();
  const current = () => load === sessionLoad;
  let data = prefetched;
  if (!data || !data.state || !data.asset_ticket) {
    try {
      data = await api(`/api/sessions/${id}`);
    } catch (err) {
      if (!current()) return false;
      window.umivoSuggestions?.resume();
      throw err;
    }
  }
  if (!current()) return false;
  if (!data.asset_ticket) throw new Error("This page is from a server that does not issue session tickets; reload it.");
  view.assetTicket = String(data.asset_ticket);
  scheduleAssetTicket(id, data.asset_ticket_expires_in);
  if (view.session !== id) {
    rememberChatPosition();
    view.configSync = null;
    view.configOverlay = null;
    closeDrawer();
    if (carry) {
      const from = draftKey();
      delete drafts[from];
      draftsTouched.add(from);
      delete draftImages[from];
      delete draftFiles[from];
      view.session = id;
      keepDraft();
    } else {
      keepDraft();
      view.session = id;
      bringDraft();
    }
  }
  markSeen(id);
  keep("umivo.lastSession", id);
  if (location.hash !== `#${id}`) history.pushState(null, "", `#${id}`);    // Back goes to the one before
  const keepOpt = preserveOptimistic && (!data.history || !data.history.length) && view.optimistic?.node?.isConnected;
  setState(null);
  if (keepOpt) {
    view.userMessages = new Set();
    view.sent = [];
    view.waiting = [];
  } else {
    clearOptimisticTurn(false);
    drawHistory(data.history || [], atWork(data.state));
    if (!carry) restoreChatPosition(id);
  }
  setState(data.state);
  window.umivoSuggestions?.resume();
  // Focus the loaded conversation now, not after the stream handshake: the person may navigate while it connects.
  if (typeof document === "undefined" || document.activeElement === focusStart
    || document.activeElement === document.body) $("input").focus();
  const project = data.state.project === undefined ? data.state.cwd : data.state.project;
  loadCommands(project);
  const attachStream = () => new Promise((resolve) => {
    const evPath = after !== null && after !== undefined
      ? `/api/sessions/${id}/events?after=${encodeURIComponent(after)}`
      : `/api/sessions/${id}/events`;
    const stream = new EventSource(authURL(evPath));
    view.stream = stream;
    const ready = () => {
      if (sessionReady === ready) sessionReady = null;
      resolve();
    };
    sessionReady = ready;
    let greeted = false, recovering = false;
    stream.onmessage = (message) => {
      if (!current() || view.session !== id || view.stream !== stream) {
        stream.close();
        ready();
        return;
      }
      const ev = JSON.parse(message.data);
      if (typeof notice === "function" && view.reconnecting) { view.reconnecting = false; notice(""); }
      if (ev.type === "hello" && greeted) {
        if (ev.resumed) {                             // server replayed missed events via Last-Event-ID
          show(ev);
          ready();
          return;
        }
        stream.close();                              // replay gap: reload history and get a fresh ticket
        if (!recovering) {
          recovering = true;
          watchServer(id, stream, true);
        }
        return;
      }
      if (ev.type === "hello") greeted = true;
      show(ev);
      ready();
    };
    stream.onerror = () => {
      if (current() && view.stream === stream && (greeted || stream.readyState === EventSource.CLOSED)
          && typeof notice === "function") {
        view.reconnecting = true;
        notice("Connection interrupted — reconnecting…");
        // CONNECTING is handled by native Last-Event-ID replay. CLOSED needs a new ticket.
        if (stream.readyState === EventSource.CLOSED && !recovering) {
          recovering = true;
          watchServer(id, stream);
        }
      }
      ready();
    };
  });
  if (!waitForStream) {
    // 1-RTT start: open EventSource immediately with ?after=0 replay without blocking on overview or stream handshake.
    void attachStream();
    if (project !== view.cwd) loadOverview(project, current).catch(() => { if (current()) drawSessions(); });
    else drawSessions();
    refreshChanged();
    return true;
  }
  // a session whose folder is gone still opens: the sidebar then stays where it was
  if (project !== view.cwd) {
    await loadOverview(project, current).catch(() => { if (current()) drawSessions(); });
  }
  else drawSessions();
  if (!current()) return false;
  refreshChanged();
  await attachStream();
  if (!current()) return false;
  return true;
}

function watchServer(id, stream, immediate = false) {
  const current = () => view.stream === stream && view.session === id;
  let delay = 1000;
  const check = async () => {
    if (!current()) return;
    try {
      // The actual session GET also checks worker readiness. Never replay the user's POST.
      const data = await api(`/api/sessions/${id}`);
      if (!current()) return;
      if (!data?.state || !data.asset_ticket) throw Object.assign(new Error("Missing session state"), {code: "gone"});
      await guard(openSession, true)(id, false, {prefetched: data, waitForStream: false});
    } catch (err) {
      if (!current()) return;
      if (err.code !== "gone" && ![408, 429, 500, 502, 503, 504].includes(err.httpStatus)) {
        view.reconnecting = false;
        notice(err.message);
        return;
      }
      view.reconnecting = true;
      notice("Connection interrupted — reconnecting…");
      delay = Math.min(15000, delay * 2);
      setTimeout(check, delay);
    }
  };
  if (immediate) void check();
  else setTimeout(check, delay);
}

async function createSession(payloadExtra = {}) {
  const extra = window.umivoNewSession?.() || {};      // a worktree of its own, chosen under the message
  const made = (res) => {
    dispatchEvent(new CustomEvent("umivo-session-created", { detail: { id: res.id, ...extra } }));
    return res;
  };
  const body = { ...locationBody(), ...extra, ...payloadExtra };
  try {
    return made(await api("/api/sessions", body));
  } catch (err) {
    if (err.code !== "needs_trust") throw err;
    // the folder on a line of its own, where it can be read, and what trusting it does and does not mean
    const about = el("div");
    const folder = el("div", "trust-folder");
    folder.title = err.project;
    folder.append(icon("folder"), el("span", "", short(err.project)));
    about.append(folder, el("p", "", "Commands run with your permissions unless Command sandbox is enabled in "
      + "Settings → General. Destructive command protection stays active."));
    const trusted = await choose("Do you trust the files in this folder?", about, [
      { value: true, label: "Yes, I trust this folder", detail: "Its AGENTS.md and project skills are loaded" },
      { value: false, label: "No", detail: "Its AGENTS.md and project skills are left out" }]);
    if (trusted === null) return null;
    await api("/api/trust", { cwd: view.cwd, trusted });
    return made(await api("/api/sessions", body));
  }
}

function peekNextConfig() {
  const chosen = view.next || {};                     // picked on the new-session page: now the session's
  const out = {};
  if (chosen.model) {
    out.model = chosen.model;
    if (chosen.models_scope) out.models_scope = chosen.models_scope;
  }
  if (chosen.reasoning_effort) out.reasoning_effort = chosen.reasoning_effort;
  if (isMobileViewport()) {
    out.permission_mode = "turbo";
    out.plan_mode = false;
  } else {
    if (chosen.permission_mode) out.permission_mode = chosen.permission_mode;
    if (typeof chosen.plan_mode === "boolean") out.plan_mode = chosen.plan_mode;
  }
  return out;
}

function clearNextConfig() {
  view.next = null;
  keep("next", null);
}

async function ensureSession({ preserveOptimistic = false } = {}) {
  if (view.session) {
    if (view.configSync) await view.configSync.catch(() => {});
    return true;
  }
  if (view.opening) await view.opening.catch(() => {});   // the project just chosen, not the one before it
  if (view.session) {
    if (view.configSync) await view.configSync.catch(() => {});
    return true;
  }
  const chosen = peekNextConfig();
  const res = await createSession(chosen);
  if (!res || !res.id) return false;
  clearNextConfig();
  if (!(await openSession(res.id, true, { prefetched: res, preserveOptimistic }))) return false;
  return true;
}

// ---- the composer -------------------------------------------------------------------------------------------------
const input = $("input");

// ↑ and ↓ go through what you sent, as in a shell and in the terminal: this session's messages first (read back from
// the session, so in any browser), then what this browser sent in other sessions. Past the newest, ↓ brings back
// what you were typing.
const SENT_KEY = "umivo.sent";
const backlog = { at: -1, list: [], draft: "" };
function sentElsewhere() {
  try {
    const all = JSON.parse(localStorage.getItem(SENT_KEY) || "[]");
    return Array.isArray(all) ? all.filter((t) => typeof t === "string") : [];
  } catch {
    return [];
  }
}
function rememberSent(text) {
  const all = sentElsewhere().filter((t) => t !== text);
  all.push(text);
  try { localStorage.setItem(SENT_KEY, JSON.stringify(all.slice(-100))); } catch { /* full or private */ }
}
// Returns whether it moved through the history; when not, the key moves the caret as usual.
function backlogStep(older) {
  const before = input.value.slice(0, input.selectionStart), after = input.value.slice(input.selectionEnd);
  // a draft is left only from its very start (a long line wraps: ↑ first goes up its rows); a recalled message
  // from its first line, as before
  if (older && backlog.at < 0 && before) return false;
  if (older ? before.includes("\n") : backlog.at < 0 || after.includes("\n")) return false;
  if (backlog.at < 0) {
    backlog.list = [...new Set([...view.sent.slice().reverse(), ...sentElsewhere().reverse()])];
    backlog.draft = input.value;
  }
  const next = backlog.at + (older ? 1 : -1);
  if (next >= backlog.list.length) return false;
  backlog.at = next;
  setInput(next < 0 ? backlog.draft : backlog.list[next]);
  grow();
  backlog.at = next;
  return true;
}
// What the page puts in the input, through the editing commands, so Cmd+Z takes it back.
function setInput(text, caret = text.length) {
  window.umivoSuggestions?.editing();
  view.settingInput = true;
  input.focus();
  input.setSelectionRange(0, input.value.length);
  const done = text ? document.execCommand("insertText", false, text) : document.execCommand("delete");
  if (!done) input.value = text;
  view.settingInput = false;
  input.setSelectionRange(caret, caret);
}

function grow() {
  input.style.height = "auto";
  input.style.height = `${Math.min(input.scrollHeight, innerHeight * 0.4)}px`;
  $("composer").classList.toggle("shell", input.value.startsWith("!"));
  drawSendButton();
  keepDraft();
}

// Shift+Enter inside a list: the next line starts with the next marker ("1. " -> "2. ", "- " -> "- "), and on an
// item left empty it ends the list instead, as text editors do. Returns null outside a list.
function continueList(text, at) {
  const start = text.lastIndexOf("\n", at - 1) + 1;
  const end = text.indexOf("\n", at) < 0 ? text.length : text.indexOf("\n", at);
  const m = /^(\s*)(?:(\d{1,3})([.)])|([-*•]))( +)/.exec(text.slice(start, end));
  if (!m || at < start + m[0].length) return null;
  if (!text.slice(start + m[0].length, end).trim()) {
    return { text: text.slice(0, start) + text.slice(start + m[0].length), at: start };
  }
  const marker = m[2] !== undefined ? `${Number(m[2]) + 1}${m[3]}` : m[4];
  const insert = `\n${m[1]}${marker}${m[5]}`;
  return { text: text.slice(0, at) + insert + text.slice(at), at: at + insert.length };
}

function drawThumbs() {
  drawSendButton();
  keepDraft();
  const box = $("thumbs");
  box.replaceChildren();
  box.hidden = !view.images.length && !view.files.length && !attachmentReads.some((r) => r.key === draftKey());
  view.files.forEach((file, i) => {
    if (file.path || file.upload) { box.append(localFileCard(file, i)); return; }
    const chip = el("span", "file");
    chip.title = `${file.name} · ${file.text.length.toLocaleString(document.documentElement.lang || undefined)} characters, sent with the message`;
    const type = el("span", "attachment-type");
    type.innerHTML = fileIcon(file.name);
    chip.append(type, el("span", "", file.name),
                el("small", "sub", `Contents · ${file.size ? fileSize(file.size) : file.text.length + " chars"}`));
    const remove = el("button", "", "×");
    remove.type = "button";
    remove.setAttribute("aria-label", `Remove ${file.name}`);
    remove.addEventListener("click", () => { view.files.splice(i, 1); drawThumbs(); input.focus(); });
    chip.append(remove);
    box.append(chip);
  });
  view.images.forEach((image, i) => {
    const figure = el("figure", "image-thumb");
    const preview = el("button", "image-preview");
    preview.type = "button";
    const size = image.originalSize > image.size ? `${fileSize(image.originalSize)} → ${fileSize(image.size)}`
      : image.size ? fileSize(image.size) : "";
    preview.title = image.name + (size ? " · " + size : "");
    preview.setAttribute("aria-haspopup", "dialog");
    const img = el("img");
    img.src = image.url;
    img.alt = image.name;
    preview.append(img);
    preview.addEventListener("click", viewPicture);
    const remove = iconBtn("close", `Remove the image ${image.name}`, () => {
      const [gone] = view.images.splice(i, 1);
      if (gone?.url?.startsWith("blob:")) URL.revokeObjectURL(gone.url);
      drawThumbs();
      input.focus();
    }, "icon image-remove", "Remove");
    figure.append(preview, remove);
    box.append(figure);
  });
  for (const read of attachmentReads.filter((r) => r.key === draftKey())) {
    const chip = el("span", "file" + (read.error ? " bad" : " reading"));
    chip.append(el("span", "", read.name), el("small", "", read.error || "Reading contents…"));
    const remove = el("button", "", "×");
    remove.type = "button";
    remove.setAttribute("aria-label", `Remove ${read.name}`);
    remove.addEventListener("click", () => {
      read.cancelled = true;
      attachmentReads.splice(attachmentReads.indexOf(read), 1);
      drawThumbs();
    });
    chip.append(remove);
    box.append(chip);
  }
}

// Local file cards keep paths out of the editable message. Only the path goes to the model, not the thumbnail;
// images and text keep their existing content-attachment behavior. Shift-drop explicitly inserts editable paths.
const filePreviews = new WeakMap();
function localFileCard(file, index) {
  const card = el("figure", "file-card");
  card.title = file.path || file.name;
  const preview = el("img", "file-card-preview");
  preview.alt = "";
  preview.hidden = true;
  const showPreview = (url) => {
    if (!/^data:image\/png;base64,/.test(url || "")) return;
    preview.onload = () => { preview.hidden = false; };
    preview.onerror = () => { preview.hidden = true; };
    preview.src = url;
  };
  showPreview(file.preview);
  filePreviews.get(file)?.then(showPreview);
  const caption = el("figcaption", "file-card-caption");
  const type = el("span", "file-card-type");
  type.innerHTML = fileIcon(file.name);
  const info = el("div", "file-card-info");
  const ext = (file.name.match(/\.([a-z0-9]{1,10})$/i) || [])[1];
  const meta = el("small", "file-card-meta");
  const details = [ext?.toUpperCase(), Number.isFinite(file.size) ? fileSize(file.size) : ""].filter(Boolean);
  const label = nativeRecording(file) ? trUi("Запись для Astra", "Astra recording")
    : file.upload && !file.path ? "Attached file" : "Local file";
  meta.append(el("span", "", label),
              document.createTextNode(details.length ? " · " + details.join(" · ") : ""));
  info.append(el("span", "file-card-name file-name", file.name), meta);
  const remove = iconBtn("close", `Remove ${file.name}`,
    () => { view.files.splice(index, 1); drawThumbs(); input.focus(); }, "icon file-card-remove", "Remove");
  caption.append(type, info, remove);
  card.append(preview, caption);
  return card;
}

// Desktop references stay as local paths; in browser/cloud sessions binary files (docx, pdf, xlsx, etc.) are uploaded
// into the session's workspace on send so the agent can read and edit them directly.
// Larger text is attached by reference so large logs never flood the model context.
const INLINE_TEXT_BYTES = 200_000;
const recordingFiles = new WeakMap();
const recordingName = /\.(wav|mp3|m4a|ogg|webm|mp4|mov|m4v|mkv|avi|flac|aac|opus)$/i;
function nativeRecording(file) {
  const model = view.state?.pending?.model || view.state?.model || view.next?.model || view.overview?.model || "";
  return recordingName.test(file.name) && /(^|\/)gpt-6\.3-astra(:|@|$)/i.test(model);
}
async function uploadAttachment(sid, file, recording = false) {
  const headers = { ...window.umivoAuthHeaders(), "Content-Type": "application/octet-stream",
                    "X-Umivo-Filename": encodeURIComponent(file.name) };
  if (recording) headers["X-Umivo-Media"] = "1";
  const body = file.blob || recordingFiles.get(file);
  if (!body) throw new Error(trUi("Прикрепите запись заново", "Please attach the recording again"));
  const response = await fetch(`/api/sessions/${sid}/upload`, { method: "POST", headers, body });
  return readResponse(response);
}
const readDataURL = (blob, errMsg = "Could not read this file") => new Promise((resolve, reject) => {
  const reader = new FileReader();
  reader.onload = () => resolve(String(reader.result || ""));
  reader.onerror = () => reject(new Error(errMsg));
  reader.readAsDataURL(blob);
});
const fileToBase64 = (blob) => readDataURL(blob).then((r) => r.split(",")[1] || "");
const TEXTISH = new RegExp("\\.(txt|md|markdown|rst|log|csv|tsv|json|jsonl|ya?ml|toml|ini|cfg|conf|env|xml|html?|css|"
  + "scss|less|js|mjs|cjs|jsx|ts|tsx|py|rb|go|rs|java|kt|kts|swift|c|h|cc|cpp|hpp|cs|m|mm|php|pl|lua|r|sql|sh|bash|"
  + "zsh|fish|ps1|bat|vue|svelte|tex|bib|diff|patch|proto|graphql|gradle|make|mk|cmake|dockerfile|gitignore|lock)$",
                         "i");
// Match text media types, not substrings: Office ZIP containers also have "openxmlformats" in their MIME type.
const TEXT_MIME =
  /^application\/(?:(?:[\w.-]+\+)?(?:json|xml)|(?:x-)?(?:yaml|toml|javascript|typescript|sh|sql))(?:;|$)/i;
const isText = (file) => /^text\//.test(file.type)
  || TEXT_MIME.test(file.type) || TEXTISH.test(file.name)
  || /^(Makefile|Dockerfile|LICENSE|README|Gemfile|Procfile)$/i.test(file.name);
const pathOf = (file) => (desktop && desktop.pathFor ? desktop.pathFor(file) : "");

const quotePath = (path) => /\s/.test(path) ? JSON.stringify(path) : path;
function insertPaths(paths) {
  const at = input.selectionStart, text = paths.map(quotePath).join(" ");
  const before = input.value.slice(0, at), after = input.value.slice(input.selectionEnd);
  const pad = before && !/\s$/.test(before) ? " " : "";
  setInput(before + pad + text + (after.startsWith(" ") ? "" : " ") + after, (before + pad + text).length + 1);
  grow();
}

const attachmentReads = [];
const pendingAttachments = () => attachmentReads.filter((r) => r.key === draftKey() && !r.error);
const fileSize = (n) => n < 1000 ? `${n} B` : n < 1e6 ? `${(n / 1000).toFixed(1)} KB` : `${(n / 1e6).toFixed(1)} MB`;
// Bound concurrent 4K decodes and commit their results in selection order.
let imageWork = Promise.resolve(), imageSlot = 0;
const imageQueue = [imageWork, imageWork];

function backgroundImage(file, budget) {
  return new Promise((resolve) => {
    const worker = new Worker("/image-worker.js");
    const finish = blob => { clearTimeout(timer); worker.terminate(); resolve(blob); };
    const timer = setTimeout(() => finish(null), 30000);
    worker.onmessage = e => finish(e.data);
    worker.onerror = worker.onmessageerror = () => finish(null);
    try { worker.postMessage({ file, budget }); } catch { finish(null); }
  });
}

async function fitImage(file, budget) {
  if (file instanceof Blob && file.size > 400000 && typeof Worker !== "undefined" &&
      typeof OffscreenCanvas !== "undefined" && typeof createImageBitmap === "function") {
    const blob = await backgroundImage(file, budget).catch(() => null);
    if (blob) return blob;
  }
  const url = file.url || URL.createObjectURL(file), image = new Image(), canvas = document.createElement("canvas");
  try {
    await new Promise((resolve, reject) => {
      image.onload = resolve;
      image.onerror = () => reject(new Error("Could not read this image"));
      image.src = url;
    });
    return await encodeAttachment(file, budget, image, canvas, image.naturalWidth, image.naturalHeight);
  } finally {
    canvas.width = canvas.height = 0;
    if (!file.url) URL.revokeObjectURL(url);
  }
}

// Share the encoded request envelope across all images, including restored drafts.
const imageBudget = (count = 1) => Math.min(view.state?.image_max_bytes || view.overview?.image_max_bytes || 4e6,
                                           Math.floor(32e6 / Math.max(1, count)));
function readImage(file, read, budget = imageBudget()) {
  const slot = imageSlot++ % imageQueue.length;
  const prepared = imageQueue[slot].then(() => read.cancelled ? null : imageCopy(file, read, budget));
  imageQueue[slot] = prepared.then(() => {}, () => {});
  const task = imageWork.then(async () => {
    const result = await prepared;
    if (!read.cancelled) return result;
    if (result) URL.revokeObjectURL(result.url);
    return null;
  });
  imageWork = task.then(() => {}, () => {});
  return task;
}

async function imageCopy(file, read, budget) {
  const blob = await fitImage(file, budget);
  if (read.cancelled) return;
  const data = await new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result).split(",")[1]);
    reader.onerror = () => reject(new Error("Could not read this image"));
    reader.readAsDataURL(blob);
  });
  if (!read.cancelled) return { name: read.name, size: blob.size, originalSize: file.originalSize || file.size,
                                mime: blob.type, data, url: URL.createObjectURL(blob) };
}

function attach(files, asPaths = false) {
  const paths = [], key = draftKey(), texts = view.files, images = view.images;
  const count = images.length + files.filter(f => /^image\/(png|jpeg|gif|webp)$/.test(f.type)).length;
  let inlineBytes = texts.reduce((n, f) => n + (f.text ? f.size : 0), 0);
  // Hold the original draft's arrays, not view: a slow file read must never land in another conversation.
  draftFiles[key] = texts;
  draftImages[key] = images;
  for (const file of files) {
    const path = pathOf(file);
    if (path && asPaths) { paths.push(path); continue; }
    const image = /^image\/(png|jpeg|gif|webp)$/.test(file.type);
    const text = !/^image\//.test(file.type) && isText(file) && inlineBytes + file.size <= INLINE_TEXT_BYTES;
    if (!text && !image) {
      if (path) {
        if (texts.some((f) => f.path === path)) continue;
        const attached = { name: file.name, size: file.size, path };
        if (recordingName.test(file.name)) recordingFiles.set(attached, file);
        texts.push(attached);
        if (desktop?.thumbnailFor) {
          // A slow/unavailable system preview must not block sending, move drafts, or resurrect a removed file.
          const preview = Promise.resolve().then(() => desktop.thumbnailFor(file)).catch(() => "").then((url) => {
            if (texts.includes(attached) && /^data:image\/png;base64,/.test(url || "")) {
              attached.preview = url;
              saveDrafts();
            }
            return url;
          });
          filePreviews.set(attached, preview);
        }
        continue;
      }
      if (texts.some((f) => f.blob === file)) continue;
      texts.push({ name: file.name, size: file.size, blob: file, upload: true });
      continue;
    }
    const read = { key, name: file.name || "image", image };
    attachmentReads.push(read);
    if (text) inlineBytes += file.size;
    const promise = text ? file.text() : readImage(file, read, imageBudget(count));
    promise.then((data) => {
      if (read.cancelled) return;
      if (text && data.includes("\u0000")) throw new Error("Not a text file");
      if (text) texts.push({ name: file.name, size: file.size, text: data });
      else images.push(data);
      draftFiles[key] = texts;
      draftImages[key] = images;
      attachmentReads.splice(attachmentReads.indexOf(read), 1);
    }).catch((err) => { if (!read.cancelled) read.error = err.message || "Could not read this file"; })
      .finally(() => { saveDrafts(); if (draftKey() === key) drawThumbs(); });
  }
  if (paths.length) { insertPaths(paths); toast("Paths inserted only — file contents are not attached"); }
  drawThumbs();
}

// Keep the existing model-facing representation: local paths, or text contents fenced under their name.
function withFiles(text, files) {
  const blocks = (files || []).map((f) => {
    if (f.path) return quotePath(f.path);
    if (typeof f.text !== "string") return quotePath(f.name || "attachment");
    let longest = 2;
    for (const match of f.text.matchAll(/`+/g)) longest = Math.max(longest, match[0].length);
    const fence = "`".repeat(longest + 1);
    const lang = (f.name.match(/\.(\w+)$/) || [])[1] || "";
    return `${f.name}:\n${fence}${lang.toLowerCase()}\n${f.text.replace(/\n$/, "")}\n${fence}`;
  });
  return [text, ...blocks].filter(Boolean).join("\n\n");
}

// Images kept with the session (a message's, given back by a rewind) into the input again.
async function attachStored(names) {
  const sid = view.session, key = draftKey(), images = view.images;
  const reads = (names || []).map((name) => ({ name, key, image: true }));
  attachmentReads.push(...reads);
  draftImages[key] = images;
  drawThumbs();
  for (const read of reads) {
    try {
      const response = await fetch(`/api/sessions/${sid}/images/${read.name}`,
                                   { headers: window.umivoAuthHeaders() });
      if (!response.ok) throw new Error("This image could not be read back");
      const blob = await response.blob();
      const data = (await readDataURL(blob)).split(",")[1];
      if (!read.cancelled) {
        images.push({ name: read.name, data, size: blob.size, url: URL.createObjectURL(blob) });
        draftImages[key] = images;
        attachmentReads.splice(attachmentReads.indexOf(read), 1);
      }
    } catch { if (!read.cancelled) read.error = "This image could not be read back"; }
    if (draftKey() === key) drawThumbs();
  }
}

function syncOutbox() {
  const box = $("outbox");
  // Keep focused controls and expanded details attached across routine state refreshes.
  for (const node of [...box.children]) if (!view.waiting.includes(node)) node.remove();
  view.waiting.forEach((node, i) => { if (box.children[i] !== node) box.insertBefore(node, box.children[i] || null); });
  box.hidden = !view.waiting.length;
}

function removeWaiting(ev) {
  const i = view.waiting.findIndex((n) => ev.queue_id ? n.dataset.id === ev.queue_id
    : n.dataset.text === ev.text && (!ev.queued || n.dataset.mode !== "queue"));
  if (i !== -1) {
    const note = view.waiting.splice(i, 1)[0];
    note.remove();
    if (view.state) {
      const queued = [...(view.state.queued || [])], at = queued.indexOf(ev.text);
      if (at !== -1) queued.splice(at, 1);
      view.state = { ...view.state, queued };
      if (view.state.queued_messages) {
        view.state.queued_messages = view.state.queued_messages.filter((e) => e.id !== note.dataset.id);
      }
    }
  }
  syncOutbox();
}

function waitingNode(entry) {
  const sid = view.session;
  const node = el("div", "note queued");
  node.dataset.text = entry.text;
  node.dataset.mode = entry.mode || "";
  if (entry.id) node.dataset.id = entry.id;
  const details = el("details"), summary = el("summary");
  const how = entry.mode === "queue" ? "Queued for after this turn" : "Waiting to be sent";
  const message = splitMessageFiles(entry.text);
  const preview = message.text.split("\n")[0]
    || [...message.files, ...(entry.images || [])].map((file) => file.name).join(", ") || "Attached files";
  summary.append(el("span", "queue-preview", preview));
  summary.setAttribute("aria-label", how + ": " + preview);
  details.addEventListener("toggle", () => {
    summary.setAttribute("aria-label", details.open ? "Collapse queued message" : how + ": " + preview);
  });
  details.append(summary);
  const body = el("div", "queue-body", message.text);
  if (message.files.length) body.append(sentFileList(message.files));
  if (entry.images?.length) {
    const pics = el("div", "pics");
    for (const image of entry.images) {
      const img = el("img");
      img.src = image.url || authURL(`/api/sessions/${sid}/queued-images/${image.picture}`);
      img.alt = image.name;
      pics.append(img);
    }
    pics.addEventListener("click", viewPicture);
    body.append(pics);
  }
  details.append(body);
  const back = el("button", "link", "take back");
  back.type = "button";
  back.title = "Back into the input, before the model reads it";
  back.addEventListener("click", guard(async () => {
    back.disabled = true;
    try {
      // Read attachments before withdrawing: a failed read must leave the message safely in the queue.
      const images = await Promise.all((entry.images || []).map(async (image) => {
        if (image.data) return image;
        const response = await fetch(`/api/sessions/${sid}/queued-images/${image.picture}`,
                                     { headers: window.umivoAuthHeaders() });
        if (!response.ok) throw new Error("This image could not be read back");
        const blob = await response.blob();
        const url = await readDataURL(blob);
        return { name: image.name, data: url.split(",")[1], url, size: blob.size };
      }));
      const result = await api(`/api/sessions/${sid}/unqueue`, { text: entry.text, queue_id: entry.id });
      if (view.session === sid) {
        if (result.state) setState(result.state); else removeWaiting({ text: entry.text, queue_id: entry.id });
        restoreUserMessage(entry.text);
        view.images.push(...images);
        drawThumbs();
        keepDraft();
        input.focus();
      } else {
        // A navigation during the request must return input to its own conversation, not discard it.
        drafts[sid] = message.text + (drafts[sid] ? "\n\n" + drafts[sid] : "");
        draftFiles[sid] = [...(draftFiles[sid] || []), ...message.files];
        draftImages[sid] = [...(draftImages[sid] || []), ...images];
        draftsTouched.add(sid);
        saveDrafts();
      }
    } finally { back.disabled = false; }
  }));
  node.append(details, back);
  return node;
}

function syncWaiting(state) {
  if (state && !Array.isArray(state.queued_messages) && !Array.isArray(state.queued)) return;
  const entries = state?.queued_messages || (state?.queued || []).map((text) => ({ text }));
  const previous = [...view.waiting];
  view.waiting = entries.map((entry) => {
    const i = previous.findIndex((n) => entry.id ? n.dataset.id === entry.id : n.dataset.text === entry.text);
    return i < 0 ? waitingNode(entry) : previous.splice(i, 1)[0];
  });
  syncOutbox();
}

// Only direct composer input can save a preference. No agent, model call or chat history entry.
async function chatMemory(arg = "") {
  const where = { ...locationBody(), session: view.session };
  const call = (arg) => api("/api/memory", { ...where, arg });
  let result = await call(arg);
  if (result.action === "list") {
    const global = trUi("Все чаты", "All chats");
    const project = trUi("Этот проект", "This project");
    const title = trUi("Память между чатами", "Memory across chats");
    const hint = trUi("Заметки передаются модели в новых чатах. Не сохраняйте секреты. Выберите запись для удаления.",
      "Notes are shared with the model in new chats. Keep secrets out. Select a note to remove it.");
    const options = [{ label: trUi("Добавить для всех чатов", "Add for all chats"), value: "add" }];
    if (result.project) options.push({ label: trUi("Добавить для проекта", "Add for this project"), value: "project" });
    for (const note of result.notes) {
      options.push({ label: note.text, detail: (note.scope === "project" ? project : global) + " · " + note.id,
        value: note });
    }
    const picked = await choose(title, hint, options);
    if (!picked) return;
    if (typeof picked === "string") {
      const text = await askText(picked === "project" ? project : global,
        trUi("Одна строка до 200 символов", "One line, up to 200 characters"));
      if (!text) return;
      result = await call(picked + " " + text);
    } else {
      if (!await confirmDialog(trUi("Забыть запись?", "Forget this note?"), picked.text,
        trUi("Забыть", "Forget"), { danger: true })) return;
      result = await call("forget " + picked.id);
    }
  }
  toast(result.action === "removed" ? trUi("Запись удалена из памяти для новых чатов", "Removed from future chats")
    : result.scope === "project" ? trUi("Сохранено для новых чатов проекта", "Saved for new project chats")
    : trUi("Сохранено для всех новых чатов", "Saved for all new chats"));
}

async function send(mode = "steer") {
  if (window.umivoVoice?.recording?.()) { void window.umivoVoice.stop(); return; }
  if (window.umivoVoice?.polishing?.()) return;
  if (view.sending) return;                           // prevent duplicate turns on rapid double-Enter
  if (pendingAttachments().length) { toast("Wait for the attached files to finish reading"); return; }
  if (attachmentReads.some((r) => r.key === draftKey() && r.error)) {
    notice("Some attachments could not be added. Remove or reattach the failed files before sending.");
    return;
  }
  const text = input.value.trim();
  if (!text && !view.images.length && !view.files.length) return;
  const note = text.match(/^(?:запомни|remember)( для проекта| for this project)? *: *(.+)$/iu);
  if (!/^\s/.test(input.value) && (note || /^\/memory(?:\s|$)/.test(text))) {
    if (view.files.length || view.images.length) {
      notice(trUi("Уберите вложения перед изменением памяти", "Remove attachments before changing memory"));
      return;
    }
    hidePopup();
    notice("");
    const key = draftKey();
    view.sending = true;
    try {
      await chatMemory(note ? (note[1] ? "project " : "add ") + note[2] : text.slice(7).trim());
      if (key === draftKey() && input.value.trim() === text) { setInput(""); grow(); }
    } catch (error) { notice(error.message); }
    finally { view.sending = false; }
    return;
  }
  if (text) rememberSent(text);
  backlog.at = -1;
  notice("");
  hidePopup();
  if (text.startsWith("!")) return runShell(text);
  if (input.value.startsWith("/")) {                 // " /like this" goes to the model as it is
    const ran = runCommand(text);
    if (ran === "ran") { setInput(""); grow(); return; }
    if (ran === "unknown") return;
  }
  // nothing to send it with yet: the way to connect comes first, before any question about the folder, and what
  // was written stays where it is
  if (!view.session && view.overview && view.overview.ready === false) {
    notice(NEEDS_MODEL);
    $("notice").firstChild.dataset.needsModel = "";  // the language of the page may change its words
    connect("umivo");
    return;
  }
  // Development windows can load new UI files against an older service that silently ignores mode.
  if (mode === "queue" && !view.overview?.message_modes?.includes("queue")) {
    notice("This running service cannot queue a separate turn. Your message has not been sent. "
      + "Wait for running tasks to finish, then restart the local service; reloading the window is not enough.");
    return;
  }
  // A model switch or restored draft may have a tighter budget than the initial attachment.
  const draft = view.images, budget = imageBudget(draft.length);
  if (draft.some(image => image.size > budget)) {
    view.sending = true;
    try {
      for (const [i, image] of draft.entries()) {
        if (!(image.size > budget)) continue;
        const copy = await readImage(image, image, budget);
        if (draft !== view.images || draft[i] !== image) { URL.revokeObjectURL(copy.url); return; }
        if (image.url.startsWith("blob:")) URL.revokeObjectURL(image.url);
        draft[i] = copy;
        drawThumbs();
      }
    } catch (error) { notice(error.message); return; }
    finally { view.sending = false; }
    if (input.value.trim() !== text || imageBudget(draft.length) !== budget || attachmentReads.some(r => r.key === draftKey())) {
      return;
    }
  }
  view.sending = true;
  view.sentAt = Date.now();
  const images = view.images, files = view.files;
  const giveBack = () => { input.value = text; view.images = images; view.files = files; drawThumbs(); grow(); };
  input.value = "";
  view.images = [];
  view.files = [];
  drawThumbs();
  grow();
  let targetSid = view.session;
  try {
    if (!view.session && view.opening) await view.opening.catch(() => {});
    targetSid = view.session;
    const recordings = files.filter(nativeRecording);
    const needsUpload = recordings.length || files.some((f) => f.upload && f.blob && !f.path);
    if (recordings.length && atWork(view.state)) {
      throw new Error(trUi("Дождитесь завершения ответа перед отправкой записи",
                           "Wait for the current response before sending a recording"));
    }
    const canOptimistic = !atWork(view.state);
    if (canOptimistic) startOptimisticTurn(text, images, files);

    // 1-RTT fast path for a brand-new chat (no binary file upload needed before message):
    // creates session, applies model/effort, starts LLM generation immediately, then attaches SSE with ?after=0 replay.
    if (!view.session && !needsUpload) {
      const chosen = peekNextConfig();
      const body = { mode, text: withFiles(text, files), images: images.map(({ name, data }) => ({ name, data })) };
      view.sentPics = images.length ? images.map((i) => i.url) : null;
      const made = await createSession({ ...chosen, message: body });
      if (!made || !made.id) {
        clearOptimisticTurn(true);
        view.sentPics = null;
        giveBack();
        return;
      }
      targetSid = made.id;
      clearNextConfig();
      if (made.result === "started") {
        await openSession(made.id, true, {
          prefetched: made,
          after: 0,
          waitForStream: false,
          preserveOptimistic: true,
        });
        loadOverview().catch(() => {});
        view.relist = true;
        return;
      }
      // Fallback for older servers that don't handle inline `message` in POST /api/sessions
      if (!(await openSession(made.id, true, { prefetched: made, preserveOptimistic: true }))) {
        clearOptimisticTurn(true);
        view.sentPics = null;
        giveBack();
        return;
      }
      const sentSession = view.session, sentState = view.state;
      const { result } = await api(`/api/sessions/${sentSession}/message`, body);
      if (view.session !== sentSession) return;
      if (result !== "queued") {
        view.turnStart = view.turnStart || Date.now();
        if (view.state === sentState) setState({ ...view.state, busy: true, stopping: false });
        loadOverview().catch(() => {});
        view.relist = true;
      }
      return;
    }

    if (!(await ensureSession({ preserveOptimistic: canOptimistic }))) { clearOptimisticTurn(true); giveBack(); return; }
    targetSid = view.session;
    if (view.configSync) await view.configSync.catch(() => {});
    const recordingIds = [];
    for (const f of files) {
      if (recordings.includes(f)) {
        if (f.mediaSession !== targetSid || !f.mediaId) {
          const uploaded = await uploadAttachment(targetSid, f, true);
          if (!uploaded.recording) throw new Error(trUi("Обновите сервер Umivo", "Update the Umivo server"));
          f.mediaId = uploaded.recording;
          f.mediaSession = targetSid;
        }
        recordingIds.push(f.mediaId);
      } else if (f.upload && f.blob && !f.path) {
        const uploaded = await uploadAttachment(targetSid, f);
        f.path = uploaded.path;
        delete f.blob;
        delete f.upload;
      }
    }
    if (view.session === targetSid) log.querySelector(".welcome")?.remove();
    view.sentPics = images.length ? images.map((i) => i.url) : null;
    const references = files.map(f => recordings.includes(f) ? {name: f.name} : f);
    const body = { mode, text: withFiles(text, references), images: images.map(({ name, data }) => ({ name, data })) };
    if (recordingIds.length) body.recordings = recordingIds;
    const sentState = view.session === targetSid ? view.state : null;
    const { result } = await api(`/api/sessions/${targetSid}/message`, body);
    if (view.session !== targetSid) return;
    if (result === "queued") {
      clearOptimisticTurn(false);
      view.sentPics = null;
      // New services publish the authoritative queue over SSE, including to other tabs. Never add a
      // receipt from a late HTTP acknowledgement: the model may already have consumed that message.
      if (!Array.isArray(view.state?.queued_messages)) {
        const entry = { text: body.text || "(see the image)", mode, images };
        view.waiting.push(waitingNode(entry));
        syncOutbox();
      }
    } else {
      view.turnStart = view.turnStart || Date.now();
      // The event stream can finish a fast turn before its HTTP acknowledgement reaches this window.
      if (sentState && view.state === sentState) setState({ ...view.state, busy: true, stopping: false });
      loadOverview().catch(() => {});                 // on the sidebar's list from its first message
      view.relist = true;                             // and again once it is on disk: see model_call
    }
  } catch (err) {
    if (view.session === targetSid) {
      clearOptimisticTurn(true);
      giveBack();
    }
    view.sentPics = null;
    notice(err.message);
    if (/umivo login/.test(err.message)) connect("umivo");
  } finally {
    view.sending = false;
  }
}

const runShell = async (text) => {
  const share = !text.startsWith("!!");
  const command = text.slice(share ? 1 : 2).trim();
  if (!command) {
    notice("Write a command after ! to run it in your shell (!! keeps its output from the model).");
    return;
  }
  try {
    if (!(await ensureSession())) return;
    input.value = "";
    grow();
    log.querySelector(".welcome")?.remove();
    await api(at("shell"), { command, share });
  } catch (err) {
    if (!input.value.trim()) putInInput(text);       // not run: the command back, to try again
    notice(err.message);
  }
};

// What typing "/" offers. Each does its thing here, in the page; nothing of it goes to the model.
const COMMANDS = [
  ["/new", "start a new session in this folder", () => clearSession()],
  ["/model", "switch the model", () => pickModelAndEffort()],
  ["/connection", "switch this session's connection", () => {
    if (window.umivoCloud) { toast("Connection switching is unavailable in cloud mode."); return; }
    pickConnection(view.session && !$("head-connection")?.hidden ? $("head-connection") : $("model"));
  }],
  ["/effort", "reasoning effort", () => pickEffort($("model"))],
  ["/plan", "toggle plan mode (read-only → approve plan)", () => void togglePlanMode()],
  ["/diff", "what the files changed since your last message", () => showChanges()],
  ["/undo", "put the files back as they were before your last message", () => undo()],
  ["/rewind", "go back to before one of your messages", () => pickRewind()],
  ["/context", "look inside the model's context", () => showContext()],
  ["/memory", "manage saved preferences for new chats", guard(() => chatMemory())],
  ["/rename", "give this session a title",
   () => (view.session ? renameSession(view.session, view.state.title) : toast("there is no session yet"))],
  ["/export", "save this session as a web page",
   () => (view.session ? void exportSession(view.session) : toast("there is no session yet"))],
  ["/copy", "copy the model's last reply", () => copyLast()],
  ["/pin", "pin this session to the top of its project, or unpin it",
   () => (view.session ? flagSession(view.session, "pinned", !view.state.pinned) : toast("there is no session yet"))],
  ["/archive", "archive this session (search still finds it)",
   () => (view.session ? flagSession(view.session, "archived", !view.state.archived)
     : toast("there is no session yet"))],
  ["/mcp", "MCP servers", () => openSettings("mcp")],
  ["/skills", "the skills a session here is told about", () => openSettings("skills")],
  ["/login", "sign in, or add an API key", () => openSettings("account")],
  ["/settings", "theme, notifications and the rest", () => openSettings("defaults")],
  ["/help", "keys and commands", () => help()],
];

// "ran", "unknown" (said so, the text stays in the input), or "message": a command that is a message (the server
// puts in its text), or a path such as /usr/local/bin, sent as it is.
function runCommand(text) {
  const name = text.split(/\s/)[0];
  const found = COMMANDS.find((c) => c[0] === name);
  if (found) { found[2](); return "ran"; }
  if (view.commands.some((c) => `/${c.name}` === name.toLowerCase())) return "message";
  if (name.slice(1).includes("/") || name === "/") return "message";
  const near = [...COMMANDS.map((c) => c[0]), ...view.commands.map((c) => `/${c.name}`)]
    .find((c) => c.slice(1, 3) === name.slice(1, 3));
  notice(`${name} is not a command here${near ? ` (${near}?)` : ""}. Type / to see them; `
    + "start with a space to send it to the model as it is.");
  return "unknown";
}

let fileQuery = 0, fileSuggestPending = false;
function showPopup(items, pick) {
  if (items.length) window.umivoSuggestions?.cancel();
  const popup = $("popup");
  view.popupItems = items;
  view.popupPick = pick;
  view.popupAt = Math.min(view.popupAt, Math.max(items.length - 1, 0));
  popup.replaceChildren();
  popup.hidden = !items.length;
  items.forEach((item, i) => {
    const button = el("button", i === view.popupAt ? "on" : "");
    button.type = "button";
    button.setAttribute("role", "option");
    button.setAttribute("aria-selected", String(i === view.popupAt));
    button.append(el("span", "k", item.key), el("span", "d", item.detail || ""));
    button.addEventListener("mousedown", (event) => { event.preventDefault(); pick(item); });
    popup.append(button);
  });
  popup.querySelector(".on")?.scrollIntoView({ block: "nearest" });
}

function hidePopup() {
  fileQuery += 1;
  fileSuggestPending = false;
  $("popup").hidden = true;
  view.popupItems = [];
  view.popupAt = 0;
}

async function suggest() {
  const mine = ++fileQuery, draft = draftKey();
  fileSuggestPending = false;
  const before = input.value.slice(0, input.selectionStart);
  if (/^\/[\w-]*$/.test(before)) {
    const word = before.toLowerCase();
    const items = [...COMMANDS.filter((c) => c[0].startsWith(word)).map(([key, detail, run]) => ({ key, detail, run })),
                   ...view.commands.filter((c) => `/${c.name}`.startsWith(word))
                     .map((c) => ({ key: `/${c.name}`, detail: c.description, message: true }))];
    showPopup(items, (item) => {
      hidePopup();
      if (item.message) {                             // a command that is a message: written out, for its words
        const rest = input.value.slice(input.selectionStart).replace(/^\s+/, "");
        setInput(`${item.key} ${rest}`, item.key.length + 1);
        grow();
        return;
      }
      // the command's word goes; what was written after it stays
      setInput(input.value.slice(input.selectionStart).replace(/^\s+/, ""), 0);
      grow();
      item.run();
    });
    return;
  }
  const mention = before.match(/(^|\s)@([^\s@]*)$/);
  const workdir = view.state?.cwd || view.cwd;
  if (mention && workdir) {
    fileSuggestPending = true;
    const { files } = await api(`/api/files?cwd=${encodeURIComponent(workdir)}&q=${encodeURIComponent(mention[2])}`)
      .catch(() => ({ files: [] }));
    if (mine !== fileQuery) return;
    fileSuggestPending = false;
    if (draft !== draftKey() || document.activeElement !== input
        || input.value.slice(0, input.selectionStart) !== before) return;
    showPopup(files.map((f) => ({ key: f })), (item) => {
      const start = before.length - mention[2].length - 1;
      setInput(input.value.slice(0, start) + item.key + " " + input.value.slice(input.selectionStart),
               start + item.key.length + 1);
      hidePopup();
      grow();
    });
    return;
  }
  hidePopup();
}

function copyLast() {
  const says = log.querySelectorAll(".say:not(.think)");
  if (says.length) copy(says[says.length - 1].dataset.raw || says[says.length - 1].textContent, "reply copied");
  else toast("nothing to copy yet");
}

function help() {
  openDialog((box, done) => {
    box.append(el("h2", "", "Keys and commands"));
    const list = el("div", "list");
    const rows = [["Enter", "send; while working, steer"], [`${MOD}Enter`, "queue until the current turn finishes"],
      ["Shift+Enter", "a new line"],
                  ["↑ ↓", "what you sent before"], ["Esc", "stop the model; close a menu or panel"],
                  [NEW_KEY, "new session"], [`${MOD}K`, "sessions, projects and actions"],
                  [`${MOD}B`, "show or hide the sidebar"],
                  [`${MOD},`, "settings"], [`${MOD}/`, "this list"], ["F2", "rename this session"],
                  ...(desktop ? [[`${MOD}F`, "find in this conversation"]] : []),
                  ["@", "mention a file"], ["!command", "run in your own shell and share it"],
                  ["!!command", "run without sharing"], ...COMMANDS.map(([k, d]) => [k, d]),
                  ...view.commands.map((c) => [`/${c.name}`, `${c.description} (sent to the model)`])];
    for (const [key, detail] of rows) {
      const row = el("button");
      row.type = "button";
      row.append(el("span", "k", key), el("span", "d", detail));
      list.append(row);
    }
    box.append(list);
    const row = el("div", "row");
    const ok = el("button", "btn ink", "Close");
    ok.addEventListener("click", () => done(null));
    row.append(ok);
    box.append(row);
  });
}

// ---- model and effort ---------------------------------------------------------------------------------------------
// Before there is a session, what is picked is kept here and set when the first message makes one: picking a model
// does not start a session (nor ask whether the folder is trusted).
const nextModel = () => ({ model: view.next?.model || view.overview?.model,
                           reasoning_effort: view.next?.reasoning_effort || view.overview?.reasoning_effort });
const chooseNext = (key, value, scope) => {
  view.next = { ...(view.next || {}), [key]: value };
  if (key === "model") view.next.models_scope = scope ?? view.overview?.models_scope;
  keep("next", view.next);
  drawModel();
};

// One panel from the chip, as model pickers go: a search, the models, and the reasoning effort under them. It opens
// at once with the list fetched last (the server keeps it too: a gateway's takes seconds), and a fresh list, fetched
// as it opens, takes its place.
const fetchModels = (refresh = false) => {
  const qs = refresh ? "?refresh=1" : "";
  if (view.session) return api(at("models") + qs);
  return api(withCwd(`/api/models${qs}`)).then((got) => {
    const list = Array.isArray(got.models) ? got.models : [];
    const draft = view.next?.model;
    const validDraft = draft && (!got.default_model || !list.length || list.includes(draft)) ? draft : null;
    return {
      ...got,
      server_current: got.current || null,
      current: validDraft || got.default_model || got.current || nextModel().model,
    };
  });
};

const MODELS_CACHE_KEY = "umivo.modelsCache";
const MODELS_REFRESH_TTL_MS = 60_000;
const modelsCacheMem = new Map();
const modelsRefreshed = new Map();

function cleanBadges(raw) {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return {};
  const out = {};
  for (const [k, v] of Object.entries(raw)) {
    if (typeof k === "string" && k && typeof v === "string" && v.trim()) out[k] = v.trim().slice(0, 32);
  }
  return out;
}

function readCachedModels(scope) {
  if (!scope) return null;
  if (modelsCacheMem.has(scope)) return modelsCacheMem.get(scope);
  const stored = recall(MODELS_CACHE_KEY, {});
  const entry = stored && typeof stored === "object" && !Array.isArray(stored) ? stored[scope] : null;
  if (entry && Array.isArray(entry.models) && entry.models.length) {
    const clean = {
      models: entry.models.filter((m) => typeof m === "string"),
      efforts: entry.efforts && typeof entry.efforts === "object" ? entry.efforts : {},
      badges: cleanBadges(entry.badges),
    };
    if (clean.models.length) {
      modelsCacheMem.set(scope, clean);
      return clean;
    }
  }
  return null;
}

function saveCachedModels(scope, models, efforts, badges = {}) {
  if (!scope || !Array.isArray(models) || !models.length) return;
  const clean = {
    models: [...models],
    efforts: efforts && typeof efforts === "object" ? { ...efforts } : {},
    badges: cleanBadges(badges),
  };
  modelsCacheMem.set(scope, clean);
  const stored = recall(MODELS_CACHE_KEY, {});
  const next = stored && typeof stored === "object" && !Array.isArray(stored) ? { ...stored } : {};
  next[scope] = clean;
  // Keep at most 8 scopes in localStorage
  const keys = Object.keys(next);
  if (keys.length > 8) {
    for (const k of keys.slice(0, keys.length - 8)) delete next[k];
  }
  keep(MODELS_CACHE_KEY, next);
}

const modelsScope = () => (view.session ? view.state : view.overview)?.models_scope;
const modelsContext = () => JSON.stringify([view.session, modelsScope()]);

function syncModels() {
  const context = modelsContext();
  if (view.modelsContext === context) return false;
  view.modelsContext = context;
  const cached = readCachedModels(modelsScope());
  view.models = cached ? cached.models : null;
  if (cached) {
    view.modelEfforts = cached.efforts;
    view.modelBadges = cached.badges || {};
  } else {
    view.modelBadges = {};
  }
  view.modelsError = null;
  view.modelsLoading = null;
  if (document.querySelector(".pop.models")) closeMenus();
  return true;
}

function prefetchModels({ refresh = false } = {}) {
  syncModels();
  if (view.modelsLoading) return view.modelsLoading;
  const context = view.modelsContext, scope = modelsScope();
  // A response can arrive after switching away and back; only this context's latest request may fill its list.
  const current = () => view.modelsLoading === loading && modelsContext() === context;
  const loading = fetchModels(refresh)
    .then((got) => {
      if (!current()) return;
      if (got.models_scope && got.models_scope !== scope) {
        loadOverview().catch(() => {});              // the default connection changed while discovery was in flight
        return;
      }
      const nextModels = got.models || [];
      const nextEfforts = got.efforts || {};
      const nextBadges = cleanBadges(got.badges);
      const changed = !Array.isArray(view.models)
        || JSON.stringify(view.models) !== JSON.stringify(nextModels)
        || JSON.stringify(view.modelEfforts || {}) !== JSON.stringify(nextEfforts)
        || JSON.stringify(view.modelBadges || {}) !== JSON.stringify(nextBadges);
      view.models = nextModels;
      view.modelEfforts = nextEfforts;
      view.modelBadges = nextBadges;
      view.modelsError = null;
      const doneScope = got.models_scope || scope;
      if (doneScope) modelsRefreshed.set(doneScope, Date.now());
      saveCachedModels(doneScope, nextModels, nextEfforts, nextBadges);
      if (!view.session) {
        if (got.default_model && view.next?.model && nextModels.length && !nextModels.includes(view.next.model)) {
          delete view.next.model;
          delete view.next.models_scope;
          delete view.next.reasoning_effort;
          keep("next", view.next);
        }
        const resolvedDefault = got.default_model
          || (!view.next?.model && got.server_current && (!nextModels.length || nextModels.includes(got.server_current))
            ? got.server_current : null);
        if (view.overview && resolvedDefault && (!nextModels.length || nextModels.includes(resolvedDefault))) {
          view.overview.model = resolvedDefault;
          if (nextEfforts[resolvedDefault]) {
            view.overview.efforts = nextEfforts[resolvedDefault];
            view.overview.reasoning_effort = fitEffort(view.overview.reasoning_effort, nextEfforts[resolvedDefault]);
          }
        }
      } else if (view.state && got.current && got.current !== view.state.model && !view.state.busy) {
        view.state.model = got.current;
        if (nextEfforts[got.current]) {
          view.state.efforts = nextEfforts[got.current];
          view.state.reasoning_effort = fitEffort(view.state.reasoning_effort, nextEfforts[got.current]);
        }
      }
      drawModel();                                  // the chip can now tell whether its prefix distinguishes a source
      return changed;
    })
    .catch((err) => {
      if (current() && !view.models) {
        view.modelsError = err.message;
        return true;
      }
      return false;
    })
    .finally(() => { if (view.modelsLoading === loading) view.modelsLoading = null; });
  view.modelsLoading = loading;
  return loading;
}

const modelNow = () => (view.state ? view.state.pending?.model || view.state.model : nextModel().model);

// Recent and favorite models are kept per connection: one model ID on two services is two different choices.
// The lists kept before, one for every connection, are what a connection shows until its own list is first
// written, so nothing starred disappears; from then on each connection's lists are its own.
const MODEL_LISTS = { recent: ["umivo.recentByConnection", "umivo.recentModels"],
                      favorites: ["umivo.favoritesByConnection", "umivo.favoriteModels"] };
const pickerConnection = () => (view.state ? view.state.connection : view.overview?.connection) || "current";
const pickerName = () => view.overview?.connection_names?.[pickerConnection()]
  || (view.state || view.overview)?.service || "";
const modelLists = (kind) => {
  const all = recall(MODEL_LISTS[kind][0], {});
  return all && typeof all === "object" && !Array.isArray(all) ? all : {};
};
const modelList = (kind, connection = pickerConnection()) => {
  const own = modelLists(kind)[connection];
  const names = Array.isArray(own) ? own : recall(MODEL_LISTS[kind][1], []);
  return Array.isArray(names) ? names.filter((name) => typeof name === "string") : [];
};
const keepModelList = (kind, connection, names) => {
  keep(MODEL_LISTS[kind][0], { ...modelLists(kind), [connection]: names });
};

const rememberModel = (picked, connection = pickerConnection()) => {
  const recent = modelList("recent", connection).filter((n) => n !== picked);
  keepModelList("recent", connection, [picked, ...recent].slice(0, 8));
};

function withoutPendingKey(pending, key) {
  if (!pending || !Object.prototype.hasOwnProperty.call(pending, key)) return pending || {};
  const copy = { ...pending };
  delete copy[key];
  return copy;
}

function queueSessionConfig(key, value, optimisticPatch) {
  const sid = view.session;
  const prevState = view.state;
  if (!sid || !prevState) return Promise.resolve();
  const seq = (view.configSeq = (view.configSeq || 0) + 1);
  // Accumulate optimistic overlay so rapid model+effort switches and SSE state events never flicker back.
  const mergedPatch = view.configOverlay && view.configOverlay.sid === sid
    ? { ...view.configOverlay.patch, ...optimisticPatch }
    : { ...optimisticPatch };
  view.configOverlay = { sid, patch: mergedPatch };
  // Apply immediately in UI (0 ms) so model & effort switching feels instant.
  setState({ ...prevState, ...optimisticPatch });
  const prevChain = view.configSync || Promise.resolve();
  const next = prevChain.catch(() => {}).then(async () => {
    const res = await api(`/api/sessions/${sid}/config`, { key, value });
    if (view.session === sid && view.configSeq === seq) {
      view.configOverlay = null;
      if (res?.state) setState(res.state);
    }
    return res;
  }).catch((err) => {
    if (view.session === sid && view.configSeq === seq) {
      view.configOverlay = null;
      setState(prevState);
    }
    notice(err.message);
  });
  view.configSync = next;
  next.finally(() => { if (view.configSync === next) view.configSync = null; });
  return next;
}

const chooseModel = guard(async (picked) => {
  closeMenus();
  input.focus();                                      // back to writing the message the model was picked for
  const before = effortNow();
  if (!view.session) {
    chooseNext("model", picked);
    const fitted = fitEffort(before, effortsFor(picked));
    if (fitted !== before) chooseNext("reasoning_effort", fitted);
    toast(`model: ${picked}, for this new session${effortChange(before, picked)}`);
  } else if (picked !== modelNow() || view.state.pending?.model) {
    const busy = Boolean(view.state.busy);
    const offered = effortsFor(picked);
    const fitted = fitEffort(before, offered);
    const patch = busy
      ? { pending: { ...(view.state.pending || {}), model: picked } }
      : {
          model: picked,
          efforts: offered,
          ...(fitted ? { reasoning_effort: fitted } : {}),
          pending: withoutPendingKey(view.state.pending, "model"),
        };
    toast((busy ? `model: ${picked}, from your next message` : `model: ${picked}`)
      + (busy || !fitted || fitted === before ? ""
        : ` · reasoning effort ${effortName(before)} → ${effortName(fitted, offered)}`));
    void queueSessionConfig("model", picked, patch);
  }
  rememberModel(picked);
});

// Picking another connection's model on the new-session page makes that connection the default, as Settings'
// "Make default" does, and keeps the picked model pending for the first message. A connection that has no default
// model (the server's own rule: its saved model, or the provider's default) is activated with the picked model in
// one request; the server sets only the model on the stored profile, so edits made elsewhere are never overwritten.
const chooseConnectionModel = guard(async (connection, model) => {
  const hasDefault = Boolean(connection.config.model || connection.default_model);
  await api("/api/workbench/connection", { operation: "activate", id: connection.id,
    ...(hasDefault ? {} : { model }) });
  closeMenus();
  const data = await loadOverview();                // the new default's models and scope, before the pick is set
  chooseNext("model", model, data.models_scope);    // the pick's own answer: a newer reload cannot take it away
  rememberModel(model, connection.id);
  toast(hasDefault ? `New conversations will use ${connection.name} with ${model}`
    : `Saved ${model} as ${connection.name}'s default; new conversations will use ${connection.name}`);
  input.focus();
});

const setEffort = guard(async (effort) => {
  if (!view.session) chooseNext("reasoning_effort", effort);
  else if (effort !== effortNow() || view.state.pending?.reasoning_effort) {
    const busy = Boolean(view.state.busy);
    const patch = busy
      ? { pending: { ...(view.state.pending || {}), reasoning_effort: effort } }
      : { reasoning_effort: effort, pending: withoutPendingKey(view.state.pending, "reasoning_effort") };
    void queueSessionConfig("reasoning_effort", effort, patch);
  }
  input.focus();
});
const effortNow = () => (view.state ? view.state.pending?.reasoning_effort || view.state.reasoning_effort
  : nextModel().reasoning_effort);
// The efforts a model takes at this service. The server lists them for the open session's model, the default one
// and every listed model; any other name (typed, or behind a gateway) is offered every level but "none".
function effortsFor(model) {
  if (view.state && model === modelNow() && view.state.efforts) return view.state.efforts;
  if (view.modelEfforts?.[model]) return view.modelEfforts[model];
  if (!view.state && model === view.overview?.model && view.overview?.efforts) return view.overview.efforts;
  return view.overview?.default_efforts || ["low", "medium", "high", "xhigh", "max"];
}
// Said, not done quietly: a model that does not take the effort set gets the nearest one it does.
function effortChange(before, model) {
  const after = effortNow(), offered = effortsFor(model);
  if (!before || !after || after === before || !offered.length) return "";
  return ` · reasoning effort ${effortName(before)} → ${effortName(after, offered)} (${model} takes `
    + `${offered.map((e) => effortName(e, offered)).join(", ")})`;
}

function pickModelAndEffort(touch = false) {
  syncModels();
  const anchor = $("model");
  if (toggleMenuClosed(anchor)) return;
  closeMenus();
  view.menuFrom = anchor;
  anchor.setAttribute("aria-expanded", "true");
  const pop = el("div", "pop models");
  pop.setAttribute("role", "dialog");
  pop.setAttribute("aria-label", "Model and reasoning effort");
  const search = el("input");
  search.type = "search";
  search.placeholder = "Search models, connections or sources";
  search.setAttribute("aria-label", search.placeholder);
  search.autocomplete = "off";
  // a combobox whose options are the rows below: arrowing through them is announced and Enter on a group row
  // switches the default connection, so the active row is named for assistive technology.
  search.setAttribute("role", "combobox");
  search.setAttribute("aria-expanded", "true");
  search.setAttribute("aria-autocomplete", "list");
  search.setAttribute("aria-controls", "model-list");
  const list = el("div", "model-list");
  list.id = "model-list";
  list.setAttribute("role", "listbox");
  list.setAttribute("aria-label", "Models");
  const groups = el("div", "model-groups");        // appended (role, label and all) only when there are groups
  groups.id = "model-groups";
  let shown = [], at = -1, lastQuery = null, seq = 0;
  let groupOrder = [];                                // the other saved connections, in the overview's order
  let mainName = pickerName();
  const groupData = new Map();                        // connection id -> what its group shows, once it answered
  // a star on each model, as bookmarks have it: on the row under the pointer, and kept in sight once starred.
  // From the keyboard, Mod-D stars the highlighted one.
  // Each connection has its own stars: a group row's are that connection's, the list above the one it runs on.
  const starredOn = (connection) => new Set(modelList("favorites", connection?.id ?? pickerConnection()));
  const toggleFavorite = (name, connection = null) => {
    const id = connection?.id ?? pickerConnection(), favorites = starredOn(connection);
    if (favorites.has(name)) favorites.delete(name); else favorites.add(name);
    keepModelList("favorites", id, [...favorites]);
    draw();
    // back to the row that was clicked, not to another connection's row that lists the same model id
    at = shown.findIndex((row) => row.name === name && row.connection === connection);
    mark();
    if (!touch) search.focus();
  };
  // A connection's models with its favorites first, then the ones it used last, then the rest in listed order.
  const ordered = (connection, available) => {
    const favorites = [...starredOn(connection)].filter((name) => available.has(name));
    const recent = modelList("recent", connection?.id ?? pickerConnection()).filter((name) => available.has(name));
    return [...new Set([...favorites, ...recent, ...available])];
  };
  const mark = () => {
    const buttons = [...list.querySelectorAll("button"), ...groups.querySelectorAll("button")];
    buttons.forEach((b, i) => {
      b.classList.toggle("on", i === at);
      if (i === at) b.scrollIntoView({ block: "nearest" });
    });
    const active = at >= 0 ? buttons[at] : null;
    if (active) search.setAttribute("aria-activedescendant", active.id);
    else search.removeAttribute("aria-activedescendant");
  };
  const badgeFor = (name, connection) => {
    const map = connection ? groupData.get(connection.id)?.badges : view.modelBadges;
    const raw = map && typeof map[name] === "string" ? map[name].trim() : "";
    return raw.slice(0, 32);
  };
  // One row shape for the default list and every group, so the search, the stars and the keyboard behave the same
  // across them. A group row carries its connection and is never marked current: exactly one row is.
  const modelRow = (name, listed, connection, index) => {
    const now = modelNow();
    const current = !connection && name === now;
    const button = el("button", current ? "current" : "");
    button.id = `model-option-${index}`;
    button.type = "button";
    button.tabIndex = -1;
    button.setAttribute("role", "option");
    button.setAttribute("aria-selected", String(current));
    if (connection) button.dataset.connection = connection.id;
    button.append(listed ? modelName(name, modelLabel(name)) : el("span", "name", `Use “${name}”`));
    const badge = listed ? badgeFor(name, connection) : "";
    if (badge) button.append(el("span", "model-badge", badge));
    if (current) button.append(icon("check"));        // by the name, so the sources stay in one column
    const models = connection ? groupData.get(connection.id).models : view.models;
    const source = listed ? modelOrigin(name, connection?.name || mainName, hasMultipleSources(models)) : "";
    if (source) {
      const label = el("span", "source raw", source);
      label.title = source;
      button.append(label);
    }
    button.title = name;
    if (listed) {                                     // a name only typed is not one to keep
      const starred = starredOn(connection).has(name);
      const star = el("span", starred ? "star on" : "star");
      star.title = `${starred ? "Remove from favorites" : "Add to favorites"} (${MOD}D)`;
      star.append(icon("star"));
      button.append(star);
    }
    button.addEventListener("click", (event) => {
      if (event.target.closest(".star")) toggleFavorite(name, connection);
      else if (connection) chooseConnectionModel(connection, name);
      else chooseModel(name);
    });
    button.addEventListener("pointermove", () => {
      if (at !== index) { at = index; mark(); }
    });
    return button;
  };
  const draw = () => {
    const typed = search.value.trim(), q = typed.toLowerCase(), now = modelNow();
    // The highlighted row's identity (name and connection) survives a redraw with the same query, so a late
    // group answer cannot move it. On the first draw and whenever the query changed the initial rule runs: an
    // exact id a group lists first (over the default list's first match), otherwise the first match of the
    // query, otherwise the default connection's current model.
    const queryChanged = lastQuery !== q;
    const prev = !queryChanged && at >= 0 && at < shown.length ? shown[at] : null;
    const matches = (name, service, connection = null) => !q
      || `${name} ${modelLabel(name)} ${badgeFor(name, connection)}`.toLowerCase().includes(q)
      || modelOrigin(name, service).toLowerCase().includes(q);
    list.replaceChildren();
    const available = new Set(view.models || []);
    // Where discovery is unavailable, the configured model and explicitly typed names still work, not global history.
    if (view.models && !view.models.length && now) available.add(now);
    const favorites = starredOn(null);
    const recent = modelList("recent").filter((name) => available.has(name));
    // With other connections' groups below, this list is one more group: named for its connection and ordered
    // like the others, as Favorites/Recent/All models headings would read as every connection's.
    const grouped = groupOrder.length > 0;
    shown = ordered(null, available).filter((name) => matches(name, mainName, null))
      .map((name) => ({ name, connection: null }));
    // Searching another connection or prefix should highlight its models, not offer the source as a custom ID.
    if (typed && !shown.length) {
      const sourceMatch = groupOrder.some(({ id, name }) => {
        const data = groupData.get(id);
        if (name.toLowerCase().includes(q)) return true;
        const models = data.models?.length ? data.models : data.current ? [data.current] : [];
        return models.some((model) => modelOrigin(model, name).toLowerCase().includes(q));
      });
      if (!sourceMatch) shown.push({ name: typed, connection: null });
    }
    if (grouped && (shown.length || !q)) {
      const heading = el("h3", "model-heading");
      heading.append(mainName, " · ", el("span", "", "Default"));
      list.append(heading);
    }
    if (!view.models) list.append(el("p", "empty", view.modelsError || "Loading models…"));
    // A deliberate custom ID, never an advertised service model, still applies to the default connection.
    let section = "";
    shown.forEach((row, i) => {
      const name = row.name, listed = available.has(name);
      const group = listed && favorites.has(name) ? "Favorites" : recent.includes(name) ? "Recent" : "All models";
      if (!grouped && group !== section) { list.append(el("h3", "model-heading", group)); section = group; }
      list.append(modelRow(name, listed, null, i));
    });
    if (view.models && !view.models.length && !typed) {
      list.append(el("p", "empty", "This service does not list its models. Type a model's name to use it."));
    }
    // The same filter over the other connections' groups, each fetched on its own below. Groups are drawn in the
    // order their answers arrived, the still-loading ones below: a late answer appends its rows, it never inserts
    // them above rows already shown (a click aimed at one row then cannot land on another).
    groups.replaceChildren();
    const settled = groupOrder.filter((connection) => groupData.get(connection.id)?.state !== "loading");
    settled.sort((x, y) => groupData.get(x.id).seq - groupData.get(y.id).seq);
    const loading = groupOrder.filter((connection) => groupData.get(connection.id)?.state === "loading");
    const order = [...settled, ...loading];
    order.forEach((connection) => {
      const data = groupData.get(connection.id);
      const group = el("div", "model-group");
      group.setAttribute("role", "group");
      if (data.state === "loading") {
        group.append(el("p", "empty", "Loading models…"));
      } else if (data.state === "setup") {
        group.append(el("p", "empty", "Add a key or sign in under Settings → Models."));
      } else if (data.state === "error") {
        group.append(el("p", "empty", data.message));   // the server's message, not a silent disappearance
      } else {
        const listed = new Set(data.models);
        if (!listed.size && data.current) listed.add(data.current);
        group.append(...ordered(connection, listed).filter((name) => matches(name, connection.name, connection)).map((name) => {
          const index = shown.length;
          shown.push({ name, connection });
          return modelRow(name, listed.has(name), connection, index);
        }));
        if (!data.models.length && !q) group.append(el("p", "empty", "This connection lists no models."));
      }
      if (!group.childElementCount) return;              // the search filtered the group out, heading included
      const heading = el("h3", "model-heading", connection.name);
      heading.id = `model-group-${connection.id}`;      // the group is named by its heading, so a screen reader
      group.prepend(heading);                            // tells apart the same model id in different groups
      group.setAttribute("aria-labelledby", heading.id);
      groups.append(group);
    });
    // The highlight is the row it was on (name and connection) across same-query redraws. Otherwise — the query
    // changed, the row is gone, or nothing was highlighted yet — the initial rule: a namesake in another
    // connection's group is never what Enter picks right after opening the panel.
    at = prev ? shown.findIndex((row) => row.name === prev.name && row.connection === prev.connection) : -1;
    if (at < 0) {
      // An exact id the default connection lists keeps main's behaviour (Enter picks it there); only without
      // one does an exact id another connection lists win — still over "Use “id”" and prefix matches.
      const exactMain = q ? shown.findIndex((row) => !row.connection && available.has(row.name)
        && row.name.toLowerCase() === q) : -1;
      const exactGroup = q ? shown.findIndex((row) => row.connection && row.name.toLowerCase() === q) : -1;
      if (exactMain >= 0) at = exactMain;
      else if (exactGroup >= 0) at = exactGroup;
      else {
        const first = shown.findIndex((row) => !row.connection);
        at = q ? (shown.length ? 0 : -1)
          : Math.max(shown.findIndex((row) => row.name === now && !row.connection), first >= 0 ? first : -1);
      }
    }
    lastQuery = q;
    mark();
  };
  search.addEventListener("input", () => { draw(); place(); });
  search.addEventListener("keydown", (event) => {
    if (event.isComposing) return;
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      if (shown.length) at = (at + (event.key === "ArrowDown" ? 1 : shown.length - 1)) % shown.length;
      mark();
    } else if (event.key === "Enter") {
      event.preventDefault();
      const pick = shown[at];
      if (pick) {
        if (pick.connection) chooseConnectionModel(pick.connection, pick.name);
        else chooseModel(pick.name);
      }
    } else if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "d") {
      event.preventDefault();
      const button = [...list.querySelectorAll("button"), ...groups.querySelectorAll("button")][at];
      if (shown[at] && button?.querySelector(".star")) toggleFavorite(shown[at].name, shown[at].connection);
    }
  });
  const efforts = el("div", "efforts");
  efforts.append(el("span", "sub", "Reasoning effort"));
  {
    const row = el("div", "seg");
    row.setAttribute("role", "group");
    row.setAttribute("aria-label", "Reasoning effort");
    const offered = effortsFor(modelNow());
    if (!offered.length) row.append(el("span", "sub", "Set by the model"));
    for (const effort of offered) {
      const button = el("button", effort === effortNow() ? "on" : "", effortName(effort, offered));
      button.type = "button";
      button.setAttribute("aria-pressed", String(effort === effortNow()));
      button.addEventListener("click", () => { closeMenus(); setEffort(effort); });
      row.append(button);
    }
    efforts.append(row);
  }
  const grab = el("div", "sheet-grab");
  grab.setAttribute("aria-hidden", "true");
  pop.append(grab, search, list, efforts);
  if (view.session && !window.umivoCloud) {
    const bar = el("div", "model-connection");
    const name = view.state?.connection_name || view.state?.service || "Current";
    bar.append(el("span", "conn-name", `Connection: ${name}`));
    const btn = el("button", "", "Switch…");
    btn.type = "button";
    btn.addEventListener("click", () => { closeMenus(); pickConnection(anchor); });
    bar.append(btn);
    pop.append(bar);
  }
  const sheetMode = isMobileViewport();
  if (sheetMode) {
    const scrim = el("div", "pop-scrim");
    scrim.addEventListener("click", (event) => { event.preventDefault(); event.stopPropagation(); closeMenus(); });
    document.body.append(scrim);
    pop.classList.add("sheet");
    let dragY = null;
    pop.addEventListener("touchstart", (event) => {
      if (event.touches.length !== 1) { dragY = null; return; }
      const onGrab = Boolean(event.target.closest?.(".sheet-grab"));
      if (onGrab || list.scrollTop <= 0) dragY = event.touches[0].clientY;
      else dragY = null;
    }, { passive: true });
    pop.addEventListener("touchmove", (event) => {
      if (dragY === null || event.touches.length !== 1) return;
      const dy = event.touches[0].clientY - dragY;
      if (dy > 68) { dragY = null; closeMenus(); }
    }, { passive: true });
    pop.addEventListener("touchend", () => { dragY = null; }, { passive: true });
  }
  const place = () => {
    // Mobile keyboards can shrink just the visual viewport, leaving the composer behind the keyboard.
    const viewport = window.visualViewport;
    const top = viewport?.offsetTop || 0, height = viewport?.height || innerHeight;
    if (isMobileViewport()) {
      pop.classList.add("sheet");
      pop.style.left = "";
      pop.style.top = "";
      pop.style.transformOrigin = "";
      const bottomInset = viewport ? Math.max(0, innerHeight - (top + height)) : 0;
      pop.style.bottom = bottomInset > 2 ? `${Math.round(bottomInset)}px` : "";
      pop.style.maxHeight = `${Math.max(220, Math.round(height * 0.78))}px`;
      list.style.maxHeight = "";
      if (groupOrder.length) {
        groups.style.maxHeight = `${Math.max(96, Math.round(height * 0.24))}px`;
        const filtering = search.value.trim() && groupOrder.every(({ id }) => groupData.get(id).state !== "loading");
        groups.style.height = filtering ? "auto" : groups.style.maxHeight;
      } else {
        groups.style.maxHeight = "";
        groups.style.height = "";
      }
      return;
    }
    pop.classList.remove("sheet");
    pop.style.bottom = "";
    const box = anchor.getBoundingClientRect();
    const bottom = top + height;
    const room = Math.min(height, Math.max(box.top - top, bottom - box.bottom)) - 16;
    pop.style.maxHeight = "";  // measure before flexbox shrinks the two lists
    if (groupOrder.length) {
      // With groups, both boxes share the room: the list keeps at least 120px and the groups get the rest, up to
      // 220px. Their heights are fixed from here on, so the panel's size and position stay put while the groups
      // load and answers only fill the reserved space.
      const fixed = pop.offsetHeight - list.offsetHeight - groups.offsetHeight;
      const budget = room - fixed;
      groups.style.maxHeight = `${Math.max(0, Math.min(220, budget - 120))}px`;
      // Once discovery has settled a filter need not leave a blank pane below its matches.
      const filtering = search.value.trim() && groupOrder.every(({ id }) => groupData.get(id).state !== "loading");
      groups.style.height = filtering ? "auto" : groups.style.maxHeight;
      list.style.maxHeight = `${Math.max(120, Math.min(340, budget - groups.offsetHeight))}px`;
    } else {
      list.style.maxHeight = `${Math.max(120, Math.min(340, room - (pop.offsetHeight - list.offsetHeight)))}px`;
    }
    pop.style.maxHeight = `${Math.max(0, Math.min(height - 16, Math.max(room, 240)))}px`;
    // A shorter result list should not jump across the composer while typing.
    const below = bottom - box.bottom > box.top - top && box.bottom + 6 + pop.offsetHeight < bottom;
    const left = Math.min(Math.max(box.right - pop.offsetWidth, 8), innerWidth - pop.offsetWidth - 8);
    pop.style.left = `${left}px`;
    const y = below ? box.bottom + 6 : box.top - pop.offsetHeight - 6;
    pop.style.top = `${Math.max(top + 8, Math.min(y, bottom - pop.offsetHeight - 8))}px`;
    growFrom(pop, box, left, below);
  };
  draw();
  document.body.append(pop);
  place();
  // A tap opens the choices first. Only tapping the search field should summon the keyboard.
  pop.tabIndex = -1;
  (touch || sheetMode ? pop : search).focus({ preventScroll: true });
  watchMenu(pop, anchor, place);
  prefetchModels({ refresh: true }).then((changed) => {
    if (pop.isConnected && changed !== false) { draw(); place(); }
  });
  if (!view.session) {
    // The other saved connections' models, one request per connection so a slow one does not hold the others
    // back — the default list's own request included. Only this panel's latest answers are drawn (guarded like
    // prefetchModels is), so an answer arriving after the panel was closed or reopened, or after the context
    // changed, is dropped.
    const context = modelsContext();
    const loadGroups = async () => {
      const current = () => pop.isConnected && modelsContext() === context;
      const appendGroups = () => {
        groups.setAttribute("role", "listbox");
        groups.setAttribute("aria-label", "Other connections' models");
        pop.insertBefore(groups, efforts);
        search.setAttribute("aria-controls", "model-list model-groups");
      };
      let overview;
      try {
        overview = await api("/api/workbench/connections");
      } catch (err) {
        if (current()) {
          appendGroups();
          groups.append(el("p", "empty", err.message));
          place();
        }
        return;
      }
      if (!current()) return;
      // Every overview item is a real connection (Settings' "Your connections" lists them all, the legacy
      // "current" profile included); only the active one is already the default list above.
      const others = (overview.items || []).filter((item) => item.id !== overview.active);
      if (!others.length) return;                     // one connection: the panel is exactly as before
      mainName = (overview.items || []).find((item) => item.id === overview.active)?.name || mainName;
      groupOrder = others;
      others.forEach((connection) => {
        // Without credentials its list cannot be fetched — except an OpenAI-compatible service, which lists
        // without a key (the same rule ui._fetch_models uses; its route error, if any, shows inline).
        const canList = connection.credential?.ready || connection.config.provider === "openai-chat";
        groupData.set(connection.id, canList ? { state: "loading" } : { state: "setup", seq: seq++ });
      });
      appendGroups();
      draw();
      place();
      others.forEach((connection) => {
        if (groupData.get(connection.id).state !== "loading") return;
        const own = () => current() && groupData.get(connection.id)?.state === "loading";
        fetchConnectionModels(connection.id, true).then((got) => {
          if (!own()) return;
          groupData.set(connection.id, { state: "ready", models: got.models || [], current: got.current,
                                         badges: cleanBadges(got.badges), seq: seq++ });
          draw();                                      // the layout is fixed: answers only fill their group's rows
        }).catch((err) => {
          if (!own()) return;
          groupData.set(connection.id, { state: "error", message: err.message, seq: seq++ });
          draw();
        });
      });
    };
    loadGroups();
  }
}

function pickEffort(anchor) {
  const offered = effortsFor(modelNow());
  if (!offered.length) { toast(`The reasoning effort of ${modelNow()} is set by the model`); return; }
  popMenu(anchor, ["reasoning effort", ...offered.map((effort) => [
    effortName(effort, offered).toLowerCase() + (effort === effortNow() ? "  ✓" : ""), () => setEffort(effort)])]);
}

const chooseSessionConnection = guard(async (connection) => {
  closeMenus();
  input.focus();
  if (!view.session || window.umivoCloud) return;
  const current = view.state?.pending?.connection || view.state?.connection;
  if (connection.id === current && !view.state?.pending?.connection) {
    toast(`connection: ${connection.name}`);
    return;
  }
  view.connectionNames = view.connectionNames || new Map();
  view.connectionNames.set(connection.id, connection.name);
  const data = await api(at("config"), { key: "connection", value: connection.id });
  setState(data.state);
  toast(view.state.busy ? `connection: ${connection.name}, from your next message`
    : `connection: ${connection.name} · ${data.state.model}`);
});

function pickConnection(anchor = $("head-connection")) {
  if (window.umivoCloud) {
    toast("Connection switching is unavailable in cloud mode.");
    return;
  }
  if (!view.session) {
    toast("Start a conversation or pick a connection in the model picker");
    return;
  }
  if (!anchor || anchor.hidden) anchor = $("model");
  if (toggleMenuClosed(anchor)) return;
  closeMenus();
  view.menuFrom = anchor;
  anchor.setAttribute("aria-expanded", "true");
  const pop = el("div", "pop connections");
  pop.setAttribute("role", "dialog");
  pop.setAttribute("aria-label", "Connection");
  pop.tabIndex = -1;
  pop.append(el("div", "sub", "Switch this session's connection"), el("p", "empty", "Loading connections…"));
  const place = () => {
    const box = anchor.getBoundingClientRect();
    const below = box.bottom + 6 + pop.offsetHeight < innerHeight;
    const alignedRight = box.right > innerWidth / 2;
    const rawLeft = alignedRight ? box.right - pop.offsetWidth : box.left;
    const left = Math.min(Math.max(rawLeft, 8), innerWidth - pop.offsetWidth - 8);
    pop.style.left = `${left}px`;
    pop.style.top = `${below ? box.bottom + 6 : Math.max(box.top - pop.offsetHeight - 6, 8)}px`;
    growFrom(pop, box, left, below);
  };
  pop.addEventListener("keydown", (event) => {
    if (composing(event) || event.ctrlKey || event.metaKey || event.altKey) return;
    if (event.key === "Tab") { leaveMenu(); return; }
    const items = [...pop.querySelectorAll('button:not(:disabled)')];
    const at = items.indexOf(document.activeElement);
    if (["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key) && items.length) {
      event.preventDefault();
      const next = event.key === "Home" ? 0 : event.key === "End" ? items.length - 1
        : (at + (event.key === "ArrowDown" ? 1 : items.length - 1)
           + (at < 0 && event.key === "ArrowUp" ? 1 : 0)) % items.length;
      items[next]?.focus();
    }
  });
  document.body.append(pop);
  place();
  watchMenu(pop, anchor);
  const currentSession = view.session;
  api("/api/workbench/connections").then((overview) => {
    if (!pop.isConnected || view.session !== currentSession) return;
    const current = view.state?.pending?.connection || view.state?.connection;
    const items = overview.items || [];
    view.connectionNames = view.connectionNames || new Map();
    items.forEach((item) => view.connectionNames.set(item.id, item.name));
    pop.replaceChildren(el("div", "sub", "Switch this session's connection"));
    if (!items.length) {
      pop.append(el("p", "empty", "No saved connections."));
      place();
      return;
    }
    for (const item of items) {
      const isCurrent = item.id === current;
      const button = el("button", isCurrent ? "current" : "");
      button.type = "button";
      button.setAttribute("role", "option");
      button.setAttribute("aria-selected", String(isCurrent));
      button.dataset.connection = item.id;
      button.append(el("span", "name", item.name));
      if (isCurrent) button.append(icon("check"));
      const model = item.config?.model || item.default_model || "";
      const detail = [item.service, model].filter(Boolean).join(" · ");
      if (detail) button.append(el("span", "source", detail));
      button.title = [item.name, detail].filter(Boolean).join(" · ");
      button.addEventListener("click", () => chooseSessionConnection(item));
      pop.append(button);
    }
    place();
    const active = pop.querySelector("button.current") || pop.querySelector("button");
    if (active) active.focus({ preventScroll: true });
    else pop.focus({ preventScroll: true });
  }).catch((err) => {
    if (!pop.isConnected) return;
    pop.replaceChildren(el("div", "sub", "Switch this session's connection"), el("p", "empty", err.message));
    place();
  });
}

// ---- the drawer: changes, context ---------------------------------------------------------------------------------
let drawerFocusFrom = null;
function openDrawer(kind, title, tools, body) {
  if (!view.drawer) drawerFocusFrom = document.activeElement;
  const reading = readingPosition();
  if (view.drawer === "files" && kind !== "files") savePreviewScroll();
  if (view.drawer !== kind) drawerRequest++;
  view.drawer = kind;
  $("drawer-title").textContent = title;
  const toolMenuOpen = $("drawer-tools").contains(view.menuFrom);
  if (toolMenuOpen) closeMenus();
  $("drawer-tools").replaceChildren(...tools);
  const container = $("drawer-body");
  container.onscroll = null;
  if (kind === "files") {
    // Replace the header without moving the still-connected document host (PDF viewers reload on reparenting).
    for (const node of [...container.childNodes]) if (!body.includes(node)) node.remove();
    body.forEach((node, i) => { if (container.childNodes[i] !== node) container.insertBefore(node,
      container.childNodes[i] || null); });
  } else container.replaceChildren(...body);
  $("drawer").classList.toggle("document-preview", kind === "files");
  $("drawer-body").scrollTop = 0;
  $("drawer").hidden = false;
  if (toolMenuOpen) $("drawer-close").focus({ preventScroll: true });
  $("app").classList.add("drawer");
  window.umivoPanels?.drawTabs(kind);
  restoreReading(reading);
  $("app").classList.remove("nav");
  drawSideButtons();
}

// an empty panel says what would be there, and how it gets there, in the middle of the space it would fill
function panelEmpty(glyph, title, detail, ...actions) {
  const box = el("div", "panel-empty");
  const mark = el("span", "mark");
  mark.append(icon(glyph));
  box.append(mark, el("h3", "", title));
  if (detail) box.append(el("p", "", detail));
  if (actions.length) {
    const row = el("div", "actions");
    row.append(...actions);
    box.append(row);
  }
  return box;
}

function closeDrawer() {
  const toolMenuOpen = $("drawer-tools").contains(view.menuFrom);
  const returnFocus = toolMenuOpen || $("drawer").contains(document.activeElement);
  if (toolMenuOpen) closeMenus();
  const reading = readingPosition();
  if (view.drawer === "files") savePreviewScroll();
  drawerRequest++;
  view.drawer = null;
  view.drawerCommit = null;
  $("drawer").hidden = true;
  $("drawer-body").onscroll = null;
  $("app").classList.remove("drawer", "nav");
  window.umivoPanels?.drawTabs(null);
  restoreReading(reading);
  drawSideButtons();
  if (returnFocus) {
    const target = drawerFocusFrom?.isConnected && drawerFocusFrom.checkVisibility()
      && drawerFocusFrom !== document.body ? drawerFocusFrom : document.querySelector(".panel-toggle");
    target?.focus({ preventScroll: true });
  }
  drawerFocusFrom = null;
}

// Overview counts use the same checkpoint as Undo and the Changes panel, not the repository's working-tree count.
const since = (label) => (label ? `since “${label.length > 60 ? label.slice(0, 59) + "…" : label}”`
  : "since your last message");
let changesRequest = 0;
function setChanges(data) {
  changesRequest += 1;
  view.changes = data;
  dispatchEvent(new Event("umivo-changes"));
}
const refreshChanged = guard(async () => {
  if (!view.session) { setChanges(null); return; }
  const load = sessionLoad, request = ++changesRequest;
  const data = await api(at("changes")).catch(() => ({ files: [] }));
  if (load !== sessionLoad || request !== changesRequest) return;
  setChanges({ files: data.files, label: data.label });
  if (view.drawer === "changes" && !view.drawerCommit) showChanges(null, null, true);
});
let changedTimer = 0;
const refreshChangedSoon = () => { clearTimeout(changedTimer); changedTimer = setTimeout(refreshChanged, 700); };

const diffPreferences = { split: recall("umivo.diffSplit", false), wrap: recall("umivo.diffWrap", false) };
let diffKey = "", diffData = null, diffJump = null;
const showChanges = guard(async (commit, to, background = false) => {
  if (!view.session) { toast("no session yet"); return; }
  const load = sessionLoad;
  const query = commit ? `?commit=${encodeURIComponent(commit)}${to ? `&to=${encodeURIComponent(to)}` : ""}` : "";
  const key = `${view.session}:${commit || ""}:${to || ""}`;
  const same = view.drawer === "changes" && diffKey === key;
  if (!background && !same) {
    view.drawerCommit = commit || null;
    openDrawer("changes", "Changes", [], [el("p", "lede", "Loading changes…")]);
  }
  const request = ++drawerRequest;
  let data;
  try { data = await api(at("changes") + query); }
  catch (error) {
    if (load !== sessionLoad || request !== drawerRequest || view.drawer !== "changes") return;
    if (!background) {
      const retry = el("button", "btn", "Try again");
      retry.addEventListener("click", () => showChanges(commit, to));
      $("drawer-body").replaceChildren(el("p", "lede", error.message), retry);
    }
    return;
  }
  if (load !== sessionLoad || request !== drawerRequest || view.drawer !== "changes") return;
  diffData = { data, commit, to, key };
  drawChanges(same);
});
async function revertFiles(paths) {
  const sure = await confirmDialog(`Revert ${paths.length === 1 ? paths[0] : plural(paths.length, "file")}?`,
    `Back as ${paths.length === 1 ? "it was" : "they were"} ${since(diffData?.data?.label)}. The other files keep `
    + "their changes; the model is told with your next message.", "Revert", { danger: true });
  if (!sure) return;
  const done = await api(at("revert-files"), { paths });
  toast(done.files.length ? `Reverted ${plural(done.files.length, "file")}` : "Nothing to revert");
  showChanges(null, null, true);
}

function changesDiffPath(path) {
  // In Changes, Git leaves Unicode paths as-is but still quotes backslashes, quotes, and control characters.
  const quoted = path.match(/^"a\/(?:[^"\\]|\\.)*" "b\/((?:[^"\\]|\\.)*)"$/);
  if (!quoted) return path;
  const escapes = { a: "\x07", b: "\b", f: "\f", n: "\n", r: "\r", t: "\t", v: "\v" };
  return quoted[1].replace(/\\([0-7]{3}|.)/g, (_, code) =>
    code.length === 3 ? String.fromCharCode(parseInt(code, 8)) : escapes[code] || code);
}

function drawChanges(preserve = true) {
  const { data, commit, key } = diffData;
  const pane = $("drawer-body"), scroll = preserve ? pane.scrollTop : 0;
  const previousJump = preserve && diffKey === key && diffJump?.scroll === scroll ? diffJump.path : null;
  diffJump = null;
  const previousPicker = $("changes-files");
  const menuOpen = previousPicker && view.menuFrom === previousPicker;
  const restorePicker = previousPicker && (document.activeElement === previousPicker || menuOpen);
  const reopenMenu = menuOpen && preserve && diffKey === key;
  const focusedPath = reopenMenu && document.activeElement.closest(".diff-files-menu")
    ? document.activeElement.dataset.path : null;
  const folded = preserve ? new Set([...pane.querySelectorAll(".d-file:not([open])")].map((n) => n.dataset.path))
    : new Set();
  const horizontal = new Map([...pane.querySelectorAll(".d-file")].map((n) =>
    [n.dataset.path, n.querySelector(".d-body").scrollLeft]));
  const top = pane.getBoundingClientRect().top;
  const old = preserve && [...pane.querySelectorAll(".d-file")].find((n) => n.getBoundingClientRect().bottom > top);
  const anchor = old ? { path: old.dataset.path, y: old.getBoundingClientRect().top } : null;
  const body = [];
  let files = [], byPath = new Map(), picker, openPicker, menu;
  let lastMarkedPath = Symbol(), lastMenu = null;
  const mark = () => {
    if (view.drawer !== "changes") return;
    if (diffJump && diffJump.scroll !== pane.scrollTop) diffJump = null;
    let path = diffJump?.path;
    if (path === undefined) {
      const edge = pane.getBoundingClientRect().top + 8;
      const current = files.find((n) => n.getBoundingClientRect().bottom > edge) || files.at(-1);
      path = current && changesDiffPath(current.dataset.path);
    }
    const activeMenu = menu?.isConnected ? menu : null;
    if (path === lastMarkedPath && activeMenu === lastMenu) return;
    lastMarkedPath = path;
    lastMenu = activeMenu;
    for (const row of [...pane.querySelectorAll(".d-list button"), ...(activeMenu ? activeMenu.children : [])]) {
      if (row.dataset.path === path) row.setAttribute("aria-current", "true");
      else row.removeAttribute("aria-current");
    }
  };
  if (data.off) body.push(panelEmpty("pencil", "Changes are not tracked here", data.off));
  else if (!data.files.length) body.push(panelEmpty("pencil", commit ? "Nothing changed" : "No changes yet",
    "No file has changed" + (commit ? " in that turn." : ` ${since(data.label)}. What the model edits shows up `
      + "here, to review before you keep it.")));
  else {
    const added = data.files.reduce((n, f) => n + f.added, 0), deleted = data.files.reduce((n, f) => n + f.deleted, 0);
    const lede = el("p", "lede", `${plural(data.files.length, "file")} · `);
    lede.append(el("span", "plus", `+${added}`), " ", el("span", "minus", `−${deleted}`),
                commit ? " in that turn" : ` ${since(data.label)}`);
    const list = el("div", "d-list");
    const diff = el("div", "diff" + (diffPreferences.wrap ? " wrap" : ""));
    diff.innerHTML = diffHtml(data.patch, diffPreferences.split);
    files = [...diff.querySelectorAll(".d-file")];
    for (const file of files) byPath.set(changesDiffPath(file.dataset.path), file);
    const setFileTarget = (row, path) => {
      row.dataset.path = path;
      // A capped patch can list files whose diffs aren't rendered.
      if (!byPath.has(path)) {
        row.disabled = true;
        row.title = "Diff not shown";
      }
    };
    const jump = (path) => {
      const target = byPath.get(path);
      if (!target) return;
      target.open = true;
      target.scrollIntoView({ block: "start" });
      // Near the end, scrolling can stop before the chosen header reaches the top.
      diffJump = { path, scroll: pane.scrollTop };
      mark();
    };
    files.forEach((n) => {
      n.open = !folded.has(n.dataset.path);
      n.querySelector(".d-body").scrollLeft = horizontal.get(n.dataset.path) || 0;
      const tools = el("div", "d-tools");
      if (window.umivoWorkbench) {
        const comment = el("button", "quiet review-feedback", "Comment / feedback");
        comment.addEventListener("click", () => window.umivoWorkbench.feedback(n.dataset.path));
        tools.append(comment);
      }
      // one file back as it was before your message; the others stay (undo puts back all of them)
      if (!commit && !(view.state && atWork(view.state))) {
        const back = el("button", "quiet danger", "Revert this file…");
        back.addEventListener("click", () => guard(revertFiles)([n.dataset.path]));
        tools.append(back);
      }
      n.append(tools);
      n.querySelector(".d-body").addEventListener("click", (event) => {
        const num = event.target.closest(".d-num");
        if (!num || !window.umivoWorkbench) return;
        const text = num.parentElement.querySelector(".d-text")?.textContent || "";
        window.umivoWorkbench.feedback(n.dataset.path, num.dataset.line, text);
      });
    });
    const names = { A: "Added", M: "Changed", D: "Removed" };
    for (const f of data.files) {
      const row = el("button");
      row.type = "button";
      setFileTarget(row, f.path);
      row.append(el("span", `st ${f.status}`, names[f.status] || f.status), el("span", "path", "\u200e" + f.path),
                 el("span", "plus", f.binary ? "" : `+${f.added}`),
                 el("span", "minus", f.binary ? "bin" : `−${f.deleted}`));
      row.addEventListener("click", () => jump(f.path));
      list.append(row);
    }
    if (data.files.length > 1) {
      picker = el("button", "btn");
      picker.id = "changes-files";
      picker.type = "button";
      picker.setAttribute("aria-haspopup", "menu");
      picker.setAttribute("aria-expanded", "false");
      picker.append(icon("menu"), `Files (${data.files.length})`);
      openPicker = (focusItem, pathToFocus) => {
        const rows = data.files.map(({ path }) => {
          const type = el("span", "diff-file-type");
          type.innerHTML = fileIcon(path);
          const text = el("span", "diff-file-text");
          text.append(el("bdi", "menu-label", path.split("/").at(-1)), el("bdi", "diff-file-path", path));
          const label = document.createDocumentFragment();
          label.append(type, text, icon("check"));
          return [label, () => {
            picker.focus({ preventScroll: true });
            jump(path);
          }, "", (row) => {
            setFileTarget(row, path);
            row.setAttribute("aria-label", path);
          }];
        });
        menu = popMenu(picker, rows, "diff-files-menu", focusItem ? (pop) => {
          const items = [...pop.querySelectorAll("button:not(:disabled)")];
          return items.find((item) => item.dataset.path === pathToFocus) || items[0];
        } : null);
        if (!menu) return;
        menu.setAttribute("aria-labelledby", picker.id);
        mark();
      };
      picker.addEventListener("click", (event) => openPicker(event.detail === 0));
    }
    // what changed, in one line, with the way to take all of it back beside it
    const summary = el("div", "d-summary");
    summary.append(lede);
    if (!commit && !(view.state && atWork(view.state))) {
      const button = el("button", "btn undo-these", "Undo these");
      button.type = "button";
      button.title = `Put every file back as it was ${since(data.label)}`;
      button.addEventListener("click", () => undo());
      summary.append(button);
    }
    // one file needs no list of files: its diff says which it is
    body.push(...(data.files.length > 1 ? [summary, list] : [summary]), diff);
    if (data.cut) body.push(el("p", "lede", "The diff is long; only its beginning is shown."));
  }
  const tools = [];
  for (const [key, label, glyph] of [["split", "Side by side", "columns"], ["wrap", "Wrap long lines", "wrap"]]) {
    const button = el("button", "icon toggle");
    button.type = "button";
    button.append(icon(glyph));
    button.title = label;
    button.setAttribute("aria-pressed", String(diffPreferences[key]));
    button.setAttribute("aria-label", key === "split" ? "Side-by-side diff" : "Wrap diff lines");
    button.addEventListener("click", () => {
      diffPreferences[key] = !diffPreferences[key];
      keep(key === "split" ? "umivo.diffSplit" : "umivo.diffWrap", diffPreferences[key]);
      drawChanges();
      $("drawer-tools").querySelectorAll("button")[key === "split" ? 0 : 1]?.focus({ preventScroll: true });
    });
    if (data.files.length) tools.push(button);
  }
  if (picker) tools.push(picker);
  openDrawer("changes", commit ? "What that turn changed" : cap(`changes ${since(data.label)}`), tools, body);
  view.drawerCommit = commit || null;
  diffKey = key;
  pane.scrollTop = scroll;
  pane.querySelectorAll(".d-file").forEach((n) => {
    n.querySelector(".d-body").scrollLeft = horizontal.get(n.dataset.path) || 0;
  });
  if (anchor) {
    const target = [...pane.querySelectorAll(".d-file")].find((n) => n.dataset.path === anchor.path);
    if (target) pane.scrollTop += target.getBoundingClientRect().top - anchor.y;
  }
  const previousTarget = byPath.get(previousJump);
  if (previousTarget) {
    const viewport = pane.getBoundingClientRect(), box = previousTarget.getBoundingClientRect();
    if (box.bottom > viewport.top && box.top < viewport.bottom) {
      diffJump = { path: previousJump, scroll: pane.scrollTop };
    }
  }
  if (reopenMenu && openPicker) openPicker(Boolean(focusedPath), focusedPath);
  else if (restorePicker) (picker || $("drawer-close")).focus({ preventScroll: true });
  pane.onscroll = mark;
  mark();
}

const undo = guard(async () => {
  if (!view.session || !view.state) { toast("no session yet"); return; }
  if (view.state.busy) { toast("this waits until the model is done"); return; }
  const data = await api(at("changes"));
  if (data.off) { notice(data.off); return; }
  if (!data.files.length) { toast("no file has changed since your last message"); return; }
  const verbs = { A: "remove ", M: "restore", D: "restore" };
  const lines = data.files.map((f) => `${verbs[f.status] || f.status}  ${f.path}`);
  const listing = el("div", "files-list", lines.join("\n"));
  listing.style.whiteSpace = "pre";
  const about = `The files go back to how they were before “${data.label}”. `
    + "The model is told with your next message.";
  const sure = await confirmDialog("Undo these changes?", about, "Yes, restore these files", { extra: listing });
  if (!sure) return;
  const done = await api(at("undo"), {});
  setState(done.state);
  toast(`${plural(done.files.length, "file")} restored`);
  await refreshChanged();
  if (view.drawer === "changes" && !view.drawerCommit) showChanges();   // what is left to undo, if anything
});

async function rewindPreview(id, n) {
  const base = `/api/sessions/${id}`;
  try { return await api(`${base}/rewind-preview?n=${n}`); }
  catch (error) { if (error.httpStatus !== 404) throw error; }
  // Source-mode desktop can show new UI while an older service keeps a turn alive. Its existing diff API
  // can preview a recorded checkpoint; never substitute the latest turn for the message the person chose.
  const { history, state } = await api(base);
  if (state && atWork(state)) throw new Error("This waits until the model is done.");
  const start = history.findIndex(event => event.type === "user" && event.n === n);
  if (start < 0) throw new Error("There is no such message to go back to.");
  const later = history.slice(start + 1);
  const next = later.findIndex(event => event.type === "user" && Number.isInteger(event.n));
  const turn = next < 0 ? later : later.slice(0, next);
  const checkpoint = turn.find(event => event.type === "changes" && /^[a-f0-9]{7,64}$/.test(event.commit || ""));
  if (!checkpoint) {
    if (next < 0) {
      const current = await api(`${base}/changes`);
      if (!current.off && current.label === history[start].text.slice(0, 200) && !current.files.length) return current;
    }
    throw Object.assign(new Error("This running service cannot preview this message. "
      + "You can still choose whether to revert files; they will be checked when you confirm."),
      { code: "preview_unsupported" });
  }
  const owned = new Set(later.filter(event => event.type === "changes")
    .flatMap(event => (event.files || []).map(file => file.path)));
  const data = await api(`${base}/changes?commit=${encodeURIComponent(checkpoint.commit)}`);
  if (!Array.isArray(data.files)) throw new Error("The service returned an invalid file preview.");
  return { ...data, files: data.files.filter(file => owned.has(file.path)), legacy: true,
    partial: later.some(event => event.type === "changes" && event.files?.length >= 200) };
}

function confirmRewind(id, n) {
  return openDialog((box, done) => {
    const form = el("form"), header = el("div", "rewind-header");
    const title = el("h2", "", "Confirm Undo");
    title.id = "rewind-title";
    box.setAttribute("aria-labelledby", title.id);
    header.append(title, iconBtn("close", "Close", () => done(null), "icon rewind-close", ""));
    const about = el("p", "", "The conversation will go back to before this message.");
    const label = el("label", "rewind-option"), files = el("input");
    files.type = "checkbox";
    files.name = "revert-files";
    files.checked = true;
    let desiredFiles = true, loading = true, conflicts = 0;
    label.append(files, el("span", "", "Revert file changes"));
    const listing = el("div", "rewind-files");
    const status = el("p", "rewind-status", "Loading changes…");
    status.setAttribute("role", "status");
    const actions = el("div", "row"), cancel = el("button", "btn", "Cancel");
    cancel.type = "button";
    cancel.addEventListener("click", () => done(null));
    const confirm = el("button", "btn rewind-confirm", "Confirm");
    confirm.type = "submit";
    confirm.disabled = true;
    const enter = el("kbd", "", "↵");
    enter.setAttribute("aria-hidden", "true");
    confirm.append(enter);
    actions.append(cancel, confirm);
    form.append(header, about, label, listing, status, actions);
    box.append(form);
    const active = () => box.open && form.isConnected && view.session === id;
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      const revert = files.checked && !files.disabled;
      if (confirm.disabled || !active()) return;
      done({ what: revert ? "both" : "conversation", force: revert && conflicts > 0 });
    });
    box.onkeydown = (event) => {
      if (event.key === "Enter" && event.target === box && !composing(event)) {
        event.preventDefault();
        if (!confirm.disabled) form.requestSubmit();
      }
    };
    // Overwriting someone else's change to the same lines is a separate, named choice.
    const relabel = () => {
      confirm.firstChild.textContent = conflicts && files.checked && !files.disabled ? "Revert anyway" : "Confirm";
      confirm.classList.toggle("danger", Boolean(conflicts && files.checked && !files.disabled));
    };
    relabel();
    files.addEventListener("change", () => {
      desiredFiles = files.checked;
      listing.classList.toggle("not-restoring", !files.checked);
      confirm.disabled = loading && desiredFiles;
      relabel();
    });
    const load = async () => {
      status.textContent = "Loading changes…";
      status.hidden = false;
      loading = true;
      confirm.disabled = desiredFiles;
      try {
        const data = await rewindPreview(id, n);
        if (!Array.isArray(data.files)) throw new Error("The service returned an invalid file preview.");
        if (!active()) return;
        listing.replaceChildren();
        for (const file of data.files) {
          const row = el("div", "rewind-file");
          const mark = el("span", "rewind-file-icon");
          mark.innerHTML = fileIcon(file.path);
          mark.setAttribute("aria-hidden", "true");
          const name = el("span", "file-name", file.path);
          name.title = file.path;
          row.append(mark, name);
          if (file.conflict) row.append(el("span", "rewind-conflict", "Overwrites your changes"));
          else if (file.kept) row.append(el("span", "rewind-kept", "Keeps your changes"));
          if (file.status === "A") row.append(el("span", "removed", "Delete"));
          else if (file.status === "D") row.append(el("span", "added", "Restore"));
          else if (file.binary) row.append(el("span", "", "Restore"));
          else row.append(el("span", "added", `+${file.added}`), el("span", "removed", `−${file.deleted}`));
          listing.append(row);
        }
        files.disabled = Boolean(data.off) || !data.files.length;
        files.checked = desiredFiles && !files.disabled;
        listing.classList.toggle("not-restoring", !files.checked);
        conflicts = data.files.filter((file) => file.conflict).length;
        relabel();
        status.textContent = data.off || (conflicts
          ? `${plural(conflicts, "file")} also changed after the agent edited ${conflicts > 1 ? "them" : "it"}, in the `
            + "same places. Reverting replaces those changes; you can put them back afterwards."
          : data.partial
          ? "Some file changes may not be listed. Files are checked again when you confirm."
          : data.files.length ? (data.legacy ? "Files are checked again when you confirm." : "")
            : "No file changes to revert.");
        status.hidden = !status.textContent;
      } catch (error) {
        if (!active()) return;
        // A missing preview is not a failed safety check and must not silently change the person's choice.
        files.disabled = false;
        files.checked = desiredFiles;
        recordDiag("rewind-preview", error.message);
        status.replaceChildren(el("span", "", "File preview unavailable. Your selection has not changed."),
          el("span", "rewind-error-detail", error.message));
        const retry = el("button", "btn", "Try again");
        retry.type = "button";
        retry.addEventListener("click", load);
        status.append(retry);
        if (error.code === "preview_unsupported" && window.umivoWorkbench) {
          const health = el("button", "btn", "Service health");
          health.type = "button";
          health.addEventListener("click", () => { done(null); window.umivoWorkbench.open("health"); });
          status.append(health);
        }
      }
      loading = false;
      if (active()) confirm.disabled = false;
    };
    void load();
  }, "rewind-dialog");
}

function restoreUserMessage(text) {
  const message = splitMessageFiles(text);
  if (message.text) putInInput(message.text);
  for (const file of message.files) {
    if (!view.files.some((f) => f.path === file.path)) view.files.push(file);
  }
  drawThumbs();
}

const rewind = guard(async (n, text) => {
  if (!view.state) return;
  const id = view.session, load = sessionLoad;
  const current = () => load === sessionLoad && view.session === id;
  // The event stream can lag behind Stop (or a turn started in another window).
  const latest = await api(`/api/sessions/${id}`);
  if (!current()) return;
  setState(latest.state);
  if (atWork(latest.state)) {
    toast(latest.state.stopping ? "still stopping — try again in a moment" : "this waits until the model is done");
    return;
  }
  notice("");
  const choice = await confirmRewind(id, n);
  if (!choice || !current()) return;
  const done = await api(`/api/sessions/${id}/rewind`, { n, what: choice.what, force: choice.force });
  if (!current()) return;
  if (done.conversation) drawHistory(done.history);
  setState(done.state);
  if (done.text) restoreUserMessage(done.text);
  if (done.pictures && done.pictures.length) await attachStored(done.pictures);   // its images, back with it
  if (!current()) return;
  keepDraft();
  const overwritten = done.overwritten || [];
  toast(overwritten.length ? `rewound; your changes to ${plural(overwritten.length, "file")} were replaced`
    : done.conversation ? "rewound" : `${plural(done.files, "file")} restored`,
  overwritten.length ? ["Put them back", putBack(id)] : null);
  refreshChanged();
  loadOverview().catch(() => {});
}, true);

// What a forced rewind replaced, back as the person had it.
function putBack(id) {
  return async () => {
    try {
      const done = await api(`/api/sessions/${id}/put-back`, {});
      if (view.session === id) setState(done.state);
      toast(`${plural(done.files.length, "file")} put back`);
      refreshChanged();
    } catch (error) { toast(error.message); }
  };
}

// "Try again": the conversation back to before the person's message *n*, and *text* sent in its place with the
// message's images. Not sent, the words and images go to the input.
const tryAgain = guard(async (n, text) => {
  if (view.state && atWork(view.state)) { toast("this waits until the model is done"); return; }
  const id = view.session, load = sessionLoad;
  const current = () => view.session === id && sessionLoad === load;
  const done = await api(at("rewind"), { n, what: "conversation" });
  if (!current()) return;
  drawHistory(done.history);
  setState(done.state);
  const pictures = done.pictures || [];
  view.sentPics = pictures.length ? pictures.map((name) => authURL(`/api/sessions/${view.session}/images/${name}`)) : null;
  const sentState = view.state;
  try {
    await api(at("message"), { text, pictures });
  } catch (err) {
    if (!current()) return;
    view.sentPics = null;
    restoreUserMessage(text);                        // rewound but not sent: keep its files out of the editable text
    await attachStored(pictures);
    throw err;
  }
  if (!current()) return;
  view.turnStart = Date.now();
  if (view.state === sentState) setState({ ...view.state, busy: true, stopping: false });
  input.focus();
});

const branch = guard(async (n) => {
  if (view.state && view.state.busy) { toast("this waits until the model is done"); return; }
  const done = await api(at("branch"), { n });
  await openSession(done.id);
  loadOverview();
  toast("branched into a new chat");
});

function pickRewind() {
  const mine = [...log.querySelectorAll(".you .back")];
  if (!mine.length) { toast("nothing to go back to yet"); return; }
  mine[mine.length - 1].click();
}

const KINDS = { user: ["You", "#3a78ff"], assistant: ["The model", "#7a4dff"], reasoning: ["Thinking", "#d43dd0"],
                call: ["Commands", "#ff4d8d"], result: ["Output", "#ff8a2a"], note: ["Notes", "#9aa0a8"] };

const showContext = guard(async () => {
  if (!view.session) { toast("no session yet"); return; }
  const load = sessionLoad;
  const request = ++drawerRequest;
  const data = await api(at("context"));
  if (load !== sessionLoad || request !== drawerRequest) return;
  const used = data.tokens || data.items.reduce((n, i) => n + i.tokens, 0);
  const lede = el("p", "lede", `${plural(data.items.length, "item")}, about ${tokens(used)} tokens`
    + (data.window ? ` of ${tokens(data.window)}. ` : ". ")
    + "This is the transcript the model reads on every step and edits itself: when something is no longer needed, "
    + "it cuts it out. Nothing here changes it.");
  const eco = data.cache_economics || view.state?.cache_economics;
  const ecoLine = (() => {
    if (!eco || (!eco.useful?.calls && !eco.keepalive?.pings)) return null;
    const parts = [];
    if (eco.useful?.calls) {
      const pct = typeof eco.useful.hit_rate === "number"
        ? `${Math.round(eco.useful.hit_rate * 100)}% cached`
        : (eco.useful.hit_rate_unknown ? "insufficient data" : "cache unreported");
      parts.push(`Requests: ${plural(eco.useful.calls, "call")} · ${pct} · $${Number(eco.useful.cost_usd || 0).toFixed(3)}`);
    }
    if (eco.keepalive?.pings) {
      const kpct = typeof eco.keepalive.hit_rate === "number"
        ? `${Math.round(eco.keepalive.hit_rate * 100)}% cached`
        : (eco.keepalive.hit_rate_unknown ? "insufficient data" : "unreported");
      const share = Math.round(Number(eco.keepalive_cost_share || 0) * 100);
      parts.push(`Keep-alive: ${plural(eco.keepalive.pings, "ping")} · ${kpct} · $${Number(eco.keepalive.cost_usd || 0).toFixed(3)} (${share}%)`);
    }
    const breaks = eco.prefix_breaks && typeof eco.prefix_breaks === "object" ? Object.entries(eco.prefix_breaks) : [];
    if (breaks.length) {
      parts.push(`Prefix breaks: ${breaks.map(([k, v]) => `${k}=${v}`).join(", ")}`);
    }
    return parts.length ? el("p", "lede cache-economics", parts.join(" · ")) : null;
  })();
  const strip = el("div", "strip");
  const legend = el("div", "legend");
  const sums = {};
  for (const item of data.items) {
    sums[item.kind] = (sums[item.kind] || 0) + item.tokens;
    const last = strip.lastChild;
    if (last && last.dataset.kind === item.kind && data.items.length > 160) {   // too many to draw one by one
      last.style.flexGrow = String(Number(last.style.flexGrow) + item.tokens);
      continue;
    }
    const block = el("i");
    block.dataset.kind = item.kind;
    block.style.background = KINDS[item.kind][1];
    block.style.flexGrow = String(Math.max(item.tokens, 1));
    block.title = `${KINDS[item.kind][0]} · ${tokens(item.tokens)}`;
    strip.append(block);
  }
  for (const [kind, [label, colour]] of Object.entries(KINDS)) {
    if (!sums[kind]) continue;
    const entry = el("span");
    const dot = el("i");
    dot.style.background = colour;
    entry.append(dot, `${label} ${tokens(sums[kind])}`);
    legend.append(entry);
  }
  const table = el("table", "items");
  data.items.forEach((item) => {
    const row = el("tr");
    const kind = el("td", "kind", KINDS[item.kind][0]);
    kind.style.color = KINDS[item.kind][1];
    row.append(kind, el("td", "size", tokens(item.tokens)),
               el("td", "prev", item.preview + (item.images ? `  [${plural(item.images, "image")}]` : "")));
    table.append(row);
  });
  const path = el("button", "btn", "Copy the file's path");
  path.addEventListener("click", () => copy(data.path, "path copied"));
  openDrawer("context", "The model's context", [path], [lede, ...(ecoLine ? [ecoLine] : []), strip, legend, table]);
});

// ---- settings -----------------------------------------------------------------------------------------------------
const TABS = [["defaults", "General"], ["appearance", "Appearance"], ["shortcuts", "Shortcuts"],
              ["account", "Models"], ["context", "Context"], ["mcp", "MCP servers"], ["skills", "Skills"],
              ["usage", "Usage"], ["workspaces", "Workspaces"], ["trash", "Trash"],
              ...(window.umivoCloud ? [["cloud", "Account & cloud"]] : []),
              ["about", "About"]];
const SETTINGS_GROUPS = { mcp: "Tools", usage: "Data", ...(window.umivoCloud ? { cloud: "Umivo" } : { about: "Umivo" }) };
// what each page is for, under its title: one line, in the person's terms
const SETTINGS_HEADS = {
  defaults: ["General", "How conversations behave, and when Umivo asks for your attention."],
  appearance: ["Appearance", "Theme, type and spacing. The theme follows you to every window."],
  shortcuts: ["Shortcuts", "Keys for what you do most. Choose one and press the new keys."],
  account: ["Models", "The model new conversations use, and how Umivo reaches it. Open conversations keep theirs."],
  context: ["Context", "How Umivo keeps a long conversation inside the model's context window."],
  mcp: ["MCP servers", "Tools from MCP servers. The model reaches them from bash with umivo mcp."],
  skills: ["Skills", "Type / followed by a skill name to include its instructions in your message."],
  usage: ["Usage", "Your current plan quota limits and reset schedule."],
  workspaces: ["Workspaces", "Folders Umivo made so a conversation could work apart from your checkout."],
  trash: ["Trash", "Deleted conversations, with their history, until you delete them for good."],
  cloud: ["Account & cloud", "Background tasks, personal account, Umivo desktop app and sign-out."],
  about: ["About", ""],
};
// the pages the workbench draws (its panels), in the one settings window rather than in a second one of their own
const WORKBENCH_TABS = { context: "compaction", appearance: "appearance", shortcuts: "shortcuts",
  usage: "usage", workspaces: "workspaces", trash: "trash" };

// an option with a glyph shows only the glyph; its words stay in the button, for a screen reader and a tooltip
function seg(options, current, change) {
  const box = el("div", "seg");
  for (const [value, label, glyph] of options) {
    const button = el("button", value === current ? "on" : "", glyph ? "" : label);
    button.type = "button";
    if (glyph) {
      button.classList.add("glyph");
      button.title = label;
      button.append(icon(glyph), el("span", "vh", label));
    }
    button.addEventListener("click", () => change(value));
    box.append(button);
  }
  return box;
}

// a service's or a model's brand mark on a quiet tile, the first of *names* that has one, or its initial while
// none does (the marks come from the server, once asked for, as before a model's name)
function brandTile(names, initial) {
  const tile = el("span", "svc-mark");
  tile.setAttribute("aria-hidden", "true");
  const fill = () => {
    let logo = null;
    for (const n of names) if (n && (logo = modelLogo(n, fill))) break;
    tile.replaceChildren(logo || el("span", "initial", initial));
    tile.classList.toggle("has-logo", Boolean(logo));
  };
  fill();
  return tile;
}
// the brand of a service as the icon catalog names it: ChatGPT is OpenAI's, Anthropic shows Claude's spark (what
// people know it by), a mainland endpoint its maker's
// Kimi's coloured mark has a black K lost on a dark page: Moonshot's one-colour mark takes the text's colour
const serviceBrand = (id) => ({ chatgpt: "openai", anthropic: "claude", kimi: "moonshot", "kimi-cn": "moonshot",
  vertex: "vertexai" })[id]
  || String(id || "").replace(/-cn$/, "");
// a service's tile: its brand, with the service named on it for styles that want it
function serviceTile(id, initial) {
  const tile = brandTile([serviceBrand(id)], initial);
  tile.classList.add(`svc-${id}`);
  return tile;
}

function card(title, detail, ...controls) {
  const row = el("div", "card");
  const what = el("div", "what");
  what.append(el("b", "", title));
  if (detail) what.append(el("span", "", detail));
  row.append(what, ...controls);
  return row;
}

// an on/off choice, drawn as the system draws one
function toggle(on, change, label) {
  const button = el("button", "switch");
  button.type = "button";
  button.setAttribute("role", "switch");
  button.setAttribute("aria-checked", String(Boolean(on)));
  if (label) button.setAttribute("aria-label", label);
  button.addEventListener("click", () => {
    const next = button.getAttribute("aria-checked") !== "true";
    button.setAttribute("aria-checked", String(next));
    change(next);
  });
  return button;
}

// *adding*: open Models on adding a connection, to that service ("pick" for the list of them)
async function openSettings(tab = null, adding = null) {
  // the models page while there is none to talk to; the general one after
  // the old Advanced page is each connection's Advanced settings now; a page there is not, General
  if (tab === "connections") { tab = "account"; adding = "advanced"; }
  tab = { health: "about" }[tab] || tab || (view.overview && !view.overview.ready ? "account" : "defaults");
  if (!SETTINGS_HEADS[tab]) tab = "defaults";
  let data = null, loadError = null;
  const settingsUrl = withCwd("/api/settings"), settingsLocation = locationBody();
  const mcpPolls = new Map();
  const clearMcpPoll = (name) => {
    const id = mcpPolls.get(name);
    if (id) { clearInterval(id); mcpPolls.delete(name); }
  };
  // a question asked in place (a dialog cannot open over this one): what would be removed or replaced
  let confirming = null, notifyNote = "";
  window.umivoWorkbench?.resetModels(adding);
  const progressSession = view.session;
  const communicationScopes = {progress_updates: progressSession ? "current" : "defaults",
    next_question: progressSession ? "current" : "defaults"};
  const mcpDraft = { name: "", target: "", pairs: "" };
  const mcpAuth = {};  // name -> { pending, url, error }
  let titleDraft = null, titleSaving = false;
  const settingsOutcome = await openDialog((box, done) => {
    const alive = () => dialog.open && dialogResolve === done;
    const close = iconBtn("close", "Close settings", () => done(null), "icon settings-close", "Close (Esc)");
    const shell = el("div", "tabs");
    const nav = el("nav");
    nav.setAttribute("aria-label", "Settings sections");
    nav.append(el("div", "settings-caption", "Settings"));
    const select = el("select", "settings-select");
    select.setAttribute("aria-label", "Settings section");
    const page = el("div", "settings-page");
    const head = el("header", "page-head");
    const pane = el("div", "pane");
    page.append(head, pane);
    const post = async (path, body) => {
      try {
        data = await api(path, { ...body, ...settingsLocation });
        if (data?.values) view.notify = data.values.notify;
        draw();
        loadOverview().then(() => { if (!view.session) log.replaceChildren(welcome(true)); });
        return true;
      } catch (err) {
        toast(err.message);
        return false;
      }
    };
    const set = (key, value) => post("/api/settings", { key, value });
    // "Remove" asks first, in place: the button becomes the question
    const ask = (key, question, action, run) => {
      if (confirming !== key) {
        const button = el("button", "btn danger", action);
        button.type = "button";
        button.addEventListener("click", () => { confirming = key; draw(); });
        return [button];
      }
      const q = el("span", "ask", question);
      const yes = el("button", "btn danger", action), no = el("button", "btn", "Cancel");
      yes.type = no.type = "button";
      yes.addEventListener("click", () => { confirming = null; run(); });
      no.addEventListener("click", () => { confirming = null; draw(); });
      setTimeout(() => no.focus());
      return [q, no, yes];
    };
    let modelConnection = null;
    const panes = {
      account() {
        const modelSettings = el("div", "settings-more model-settings");
        pane.append(modelSettings);
        window.umivoWorkbench?.render("models", modelSettings, {connectionId: modelConnection,
          selected: (id) => { modelConnection = id; }, saved: async () => {
          if (!alive()) return;
          data = await api(settingsUrl);
          if (alive()) draw();
        }});
      },
      defaults() {
        const v = data.values;
        pane.append(el("h3", "", "Conversation"));
        const communicationSetting = (key, words) => {
          const cls = key === "progress_updates" ? "progress" : "suggestion";
          const current = communicationScopes[key] === "current" && progressSession === view.session && view.state;
          const has = (obj) => Object.prototype.hasOwnProperty.call(obj, key);
          const supported = has(v) && (!current || has(view.state));
          const on = current ? (view.state.pending?.[key] ?? view.state[key]) === true
            : (v[key] ?? words.default) === true;
          const control = toggle(on, async (enabled) => {
            // Consent, where asked, precedes persistence: cancelling, Esc or a failed save leave the switch as it was.
            control.setAttribute("aria-checked", String(on));
            control.disabled = true;
            try {
              if (enabled && words.warning && !await confirmDialog(words.question, words.warning, words.enable)) return;
              if (!alive()) return;
              if (current) {
                if (view.session !== progressSession) return;
                const result = await api(`/api/sessions/${progressSession}/config`, {key, value: enabled});
                if (view.session === progressSession) setState(result.state);
                data.values[key] = enabled;
                toast(result.state.busy ? "Applies after the current turn" : words.saved);
                draw();
              } else {
                await post("/api/settings", {key, value: enabled});
              }
            } catch (err) { toast(err.message); }
            finally {
              control.disabled = false;
              if (alive()) pane.querySelector(`.${cls}-setting .switch`)?.focus();
            }
          }, words.title);
          let shown = control, detail = words.detail;
          if (!supported) {
            detail = words.restart;
            if (window.umivoDesktop?.restartService) {
              shown = el("button", "btn", "Restart service…");
              shown.type = "button";
              shown.addEventListener("click", async () => {
                if (!await confirmDialog("Restart local service?", "Running agent tasks block restart. Local terminals "
                  + "will be closed. Conversations and saved drafts are kept.", "Restart")) return;
                shown.disabled = true;
                try {
                  keepDraft(); saveDrafts(); await window.umivoStorage.flush();
                  await window.umivoDesktop.restartService();
                } catch (err) { toast(err.message); }
                finally { shown.disabled = false; }
              });
            } else {
              shown = el("span", "hand", "Restart required");
              detail += " Stop and restart umivo web, then reopen its address.";
            }
          }
          const row = card(words.title, detail, shown);
          row.classList.add(`${cls}-setting`);
          pane.append(row);
          if (supported && progressSession && progressSession === view.session) {
            const scope = el("select");
            for (const [value, label] of [["current", "This conversation and new ones"],
              ["defaults", "New conversations"]]) {
              const option = el("option", "", label);
              option.value = value;
              scope.append(option);
            }
            scope.value = communicationScopes[key];
            scope.setAttribute("aria-label", words.apply);
            scope.addEventListener("change", () => { communicationScopes[key] = scope.value; draw(); });
            const scopeCard = card(words.apply, "", scope);
            scopeCard.classList.add(`${cls}-scope`);
            pane.append(scopeCard);
            if (current && Object.prototype.hasOwnProperty.call(view.state.pending || {}, key)) {
              pane.append(el("p", "lede", "Applies after the current turn"));
            }
          }
        };
        communicationSetting("progress_updates", {
          title: "Progress updates", default: false,
          saved: "Progress updates saved", apply: "Apply progress updates to",
          detail: "Remind the model to share progress during long stretches of silent work. Off by default.",
          restart: "Restart the local service to use progress updates. Reloading the window only refreshes "
            + "the interface.",
        });
        communicationSetting("next_question", {
          title: "Next question", question: "Enable next-question suggestions?", enable: "Enable suggestions",
          saved: "Next-question suggestions saved", apply: "Apply next-question suggestions to",
          detail: "A suggested next message after a reply. Tab or → accepts; nothing is sent automatically. Off by default.",
          warning: "This may increase your costs. Each suggestion sends recent conversation text to this conversation's "
            + "model in a separate request, not included in its cost counter. Cancelling cannot undo tokens already "
            + "billed. Suggestions never send themselves.",
          restart: "Restart the local service to use next-question suggestions. Reloading the window only refreshes "
            + "the interface.",
        });
        const tabPrefix = el("input"), titleSave = el("button", "btn", "Save");
        tabPrefix.type = "text";
        tabPrefix.maxLength = 80;
        tabPrefix.value = titleDraft ?? v.web_title_prefix ?? "";
        tabPrefix.placeholder = "For example: Work";
        tabPrefix.setAttribute("aria-label", "Browser tab title prefix");
        tabPrefix.disabled = titleSave.disabled = titleSaving;
        tabPrefix.addEventListener("input", () => { titleDraft = tabPrefix.value; });
        titleSave.type = "button";
        titleSave.setAttribute("aria-label", "Save browser tab title prefix");
        titleSave.addEventListener("click", async () => {
          if (titleSaving) return;
          const submitted = tabPrefix.value;
          titleSaving = true;
          tabPrefix.disabled = titleSave.disabled = true;
          try { if (await set("web_title_prefix", submitted || null)) titleDraft = null; }
          finally { titleSaving = false; if (alive()) draw(); }
        });
        const tabField = el("div", "inline-key");
        tabField.append(tabPrefix, titleSave);
        const tabCard = card("Browser tab title prefix", "Optional name before the conversation title", tabField);
        tabCard.classList.add("editing");                // the input and Save button take the card's second line
        pane.append(tabCard);
        const editors = el("select");
        for (const [value, name] of [["code", "VS Code"], ["cursor", "Cursor"], ["windsurf", "Windsurf"],
          ["zed", "Zed"]]) {
          const option = el("option", "", name);
          option.value = value;
          editors.append(option);
        }
        editors.value = recall("umivo.editor", "code");
        editors.setAttribute("aria-label", "Open files in");
        editors.addEventListener("change", () => keep("umivo.editor", editors.value));
        pane.append(card("Open files in", "The editor that Open in editor uses", editors));
        pane.append(el("h3", "", "Notifications"));
        const blocked = "Notifications are blocked for this page: allow them in the browser's settings for this "
          + "site, then turn this on again.";
        // the desktop app notifies through its own process, not the page's permission (which an unsigned build denies)
        const web = !(desktop && desktop.notify);
        if (web && v.notify === "system" && window.Notification && Notification.permission === "denied") {
          notifyNote = blocked;
        }
        pane.append(card("When a reply is ready", "A notification, while you are in another window or conversation",
          toggle(v.notify === "system", async (on) => {
            notifyNote = "";
            if (on && !web) set("notify", "system");
            else if (on) {
              if (!window.Notification) { notifyNote = "This browser cannot show notifications."; draw(); return; }
              const answer = Notification.permission === "default" ? await Notification.requestPermission()
                : Notification.permission;
              if (answer === "denied") { notifyNote = blocked; draw(); return; }
              set("notify", "system");
            } else if (v.notify === "system") set("notify", null);  // the terminal's own choice (a bell) is left
            else draw();
          }, "Notify when a reply is ready")));
        if (notifyNote) pane.append(el("p", "lede warn", notifyNote));
        const limits = el("div", "settings-more");
        pane.append(limits);
        window.umivoWorkbench?.render("limits", limits);
      },
      mcp() {
        const startMcpLogin = async (serverName, toolsEl = null) => {
          mcpAuth[serverName] = { pending: true, url: null, error: null };
          if (toolsEl) toolsEl.textContent = "Opening browser to sign in…";
          draw();
          try {
            const res = await api(`/api/mcp/${encodeURIComponent(serverName)}/login`, {});
            if (!alive()) return;
            if (res.error) {
              mcpAuth[serverName] = { pending: false, url: null, error: res.error };
              if (toolsEl) toolsEl.textContent = res.error;
              toast(res.error);
              draw();
              return;
            }
            if (res.done || res.signed_in) {
              delete mcpAuth[serverName];
              data = await api(settingsUrl);
              if (alive()) { draw(); toast(`${serverName} connected`); }
              return;
            }
            mcpAuth[serverName] = { pending: true, url: res.url || null, error: null };
            if (res.url) window.open(res.url, "_blank", "noopener");
            draw();
            clearMcpPoll(serverName);
            const deadline = Date.now() + 10 * 60 * 1000;
            const timerId = setInterval(async () => {
              if (!alive() || Date.now() > deadline) {
                clearMcpPoll(serverName);
                if (alive() && mcpAuth[serverName]?.pending) {
                  mcpAuth[serverName] = { pending: false, url: null, error: "Sign-in timed out." };
                  draw();
                }
                return;
              }
              try {
                const st = await api(`/api/mcp/${encodeURIComponent(serverName)}/login`);
                if (!alive()) { clearMcpPoll(serverName); return; }
                if (st.done || st.signed_in) {
                  clearMcpPoll(serverName);
                  delete mcpAuth[serverName];
                  data = await api(settingsUrl);
                  if (alive()) { draw(); toast(`${serverName} connected`); }
                } else if (st.error) {
                  clearMcpPoll(serverName);
                  mcpAuth[serverName] = { pending: false, url: null, error: st.error };
                  toast(st.error);
                  draw();
                }
              } catch { /* transient poll error */ }
            }, 1500);
            mcpPolls.set(serverName, timerId);
          } catch (err) {
            mcpAuth[serverName] = { pending: false, url: null, error: err.message };
            if (toolsEl) toolsEl.textContent = err.message;
            toast(err.message);
            draw();
          }
        };

        pane.append(el("h3", "", "Servers"));
        for (const server of data.mcp) {
          const tools = el("div", "tools");
          const authState = mcpAuth[server.name];
          if (authState?.pending && authState.url) {
            const link = el("a", "", "Open sign-in page");
            link.href = authState.url; link.target = "_blank"; link.rel = "noopener";
            tools.append("Waiting for sign-in in your browser… ", link);
          } else if (authState?.error) {
            tools.textContent = authState.error;
          }
          const check = el("button", "btn", "Check");
          check.type = "button";
          check.title = "Ask the server which tools it offers";
          check.addEventListener("click", async () => {
            tools.textContent = "Asking…";
            try {
              const found = await api(`/api/mcp/${encodeURIComponent(server.name)}/tools`);
              const lines = found.tools.map((t) => `${t.name}: ${(t.description || "").split("\n")[0]}`);
              tools.textContent = lines.length ? lines.join("\n") : "It answers, and offers no tools.";
            } catch (err) {
              if (err.code === "mcp_auth_required" && server.oauth && !window.umivoCloud) {
                await startMcpLogin(server.name, tools);
              } else {
                tools.textContent = err.message;
              }
            }
          });
          const authBtns = [];
          if (server.oauth && !window.umivoCloud) {
            if (server.signed_in) {
              const outBtn = el("button", "btn", "Sign out");
              outBtn.type = "button";
              outBtn.addEventListener("click", async () => {
                if (await post(`/api/mcp/${encodeURIComponent(server.name)}/logout`, {})) {
                  delete mcpAuth[server.name];
                  toast(`${server.name} signed out`);
                }
              });
              authBtns.push(outBtn);
            } else {
              const inBtn = el("button", "btn ink", authState?.pending ? "Signing in…" : "Sign in");
              inBtn.type = "button";
              inBtn.disabled = Boolean(authState?.pending);
              inBtn.addEventListener("click", () => startMcpLogin(server.name, tools));
              authBtns.push(inBtn);
            }
          }
          const remove = ask(`mcp:${server.name}`, `Remove ${server.name}?`, "Remove", async () => {
            if (await post("/api/mcp", { name: server.name, remove: true })) {
              delete mcpAuth[server.name];
              toast(`${server.name} removed`);
            }
          });
          const detail = server.signed_in
            ? `${server.target} · Connected`
            : (server.oauth && window.umivoCloud
                ? `${server.target} · OAuth requires Umivo Desktop or Authorization header`
                : server.target);
          const row = card(server.name, detail, ...(confirming === `mcp:${server.name}` ? [] : [...authBtns, check]),
                           ...remove);
          row.querySelector(".what span")?.classList.add("mono");
          pane.append(row, tools);
        }
        if (!data.mcp.length) pane.append(el("div", "card empty", "No MCP servers yet."));

        const presets = window.umivoCloud ? [] : [
          { name: "figma", label: "Figma", url: "https://mcp.figma.com/mcp", detail: "Designs, frames and components via Figma MCP" },
        ];
        const missingPresets = presets.filter((p) => !data.mcp.some((m) => m.name === p.name || m.target === p.url));
        if (missingPresets.length) {
          pane.append(el("h3", "", "Quick connect"));
          for (const preset of missingPresets) {
            const btn = el("button", "btn ink", "Connect");
            btn.type = "button";
            btn.addEventListener("click", async () => {
              btn.disabled = true;
              const ok = await post("/api/mcp", { name: preset.name, url: preset.url });
              if (ok) {
                if (!window.umivoCloud) {
                  await startMcpLogin(preset.name);
                } else {
                  toast(`${preset.label} added`);
                }
              } else {
                btn.disabled = false;
              }
            });
            pane.append(card(preset.label, preset.detail, btn));
          }
        }
        pane.append(el("h3", "", "Add a server"));
        const form = el("form");
        const field = (label, detail, placeholder, key) => {
          const wrap = el("label", "wb-field"), node = el("input"), name = el("span", "", label);
          if (detail) name.append(el("small", "", detail));
          node.type = "text";
          node.placeholder = placeholder;
          node.spellcheck = false;
          node.value = mcpDraft[key];                 // kept while the pane is drawn again (a question, an error)
          node.addEventListener("input", () => { mcpDraft[key] = node.value; });
          wrap.append(name, node);
          form.append(wrap);
          return node;
        };
        field("Name", "How the model refers to it", "files", "name");
        field("Command or address", "What starts it, or its http(s) address", "npx -y some-mcp-server ~/notes",
              "target");
        field("Environment", "NAME=VALUE pairs (headers, for an address)", "TOKEN=${MY_TOKEN}", "pairs");
        const add = async () => {
          const value = mcpDraft.target.trim(), named = mcpDraft.name.trim();
          const ok = await post("/api/mcp", { name: named, pairs_line: mcpDraft.pairs,
            ...(/^https?:\/\//.test(value) ? { url: value } : { command_line: value }) });
          if (ok) {
            Object.assign(mcpDraft, { name: "", target: "", pairs: "" });
            draw();
            toast(`${named} added`);
          }
        };
        const row = el("div", "row settings-actions");
        const taken = data.mcp.some((m) => m.name === mcpDraft.name.trim());
        if (confirming === "mcp-replace" && taken) {
          row.append(el("span", "ask note", `There is a server named ${mcpDraft.name.trim()} already. Replace it?`));
          const no = el("button", "btn", "Cancel"), yes = el("button", "btn danger", "Replace");
          no.type = yes.type = "button";
          no.addEventListener("click", () => { confirming = null; draw(); });
          yes.addEventListener("click", () => { confirming = null; add(); });
          row.append(no, yes);
          setTimeout(() => no.focus());
        } else {
          row.append(el("button", "btn ink", "Add server"));
        }
        form.append(row);
        form.addEventListener("submit", (event) => {
          event.preventDefault();
          if (data.mcp.some((m) => m.name === mcpDraft.name.trim())) { confirming = "mcp-replace"; draw(); return; }
          add();
        });
        pane.append(form);
      },
      skills() {
        // the person's own skills are listed (and edited) above, by the workbench; shared and project skills below
        const mine = joinPath(data.home, "skills");
        const source = (skill) => skill.source || (pathInside(skill.path, mine) ? "umivo" : "project");
        const groups = [["shared", "Shared personal skills (read-only)"], ["project", "From this project"]];
        for (const [group, title] of groups) {
          const skills = data.skills.filter((skill) => source(skill) === group);
          if (!skills.length) continue;
          pane.append(el("h3", "", title));
          for (const skill of skills) pane.append(card(skill.name, skill.description || short(skill.path)));
        }
        pane.append(el("h3", "", "Instructions for every conversation"));
        const where = data.instructions || joinPath(data.home, "AGENTS.md");
        const copyPath = el("button", "btn", "Copy path");
        copyPath.type = "button";
        copyPath.addEventListener("click", () => copy(where, "path copied"));
        pane.append(card("AGENTS.md", data.instructions ? `${short(data.instructions)}, given to the model at the `
          + "start of every conversation" : `Not written yet. Write ${short(where)} and the model reads it at the `
          + "start of every conversation.", copyPath));
      },
      cloud() {
        pane.append(el("h3", "", "Cloud & tasks"));
        const tasksBtn = el("button", "btn", cloudActiveTasksCount > 0 ? `Open tasks (${cloudActiveTasksCount})` : "Open tasks");
        tasksBtn.type = "button";
        tasksBtn.addEventListener("click", () => {
          done("openCloudTasks");
        });
        pane.append(card(
          "Cloud background tasks",
          "Isolated Docker containers, environment presets, and automatic PRs/MRs in GitHub and GitLab.",
          tasksBtn,
        ));

        pane.append(el("h3", "", "Umivo account"));
        const cabinetLink = el("a", "btn", "Open account");
        cabinetLink.href = "/account/";
        cabinetLink.target = "_blank";
        cabinetLink.rel = "noopener noreferrer";
        pane.append(card(
          "Personal account",
          "Plans, billing, remaining quotas, API keys, and linked Google & Telegram accounts.",
          cabinetLink,
        ));

        const logoutBtn = el("button", "btn danger", "Sign out");
        logoutBtn.type = "button";
        logoutBtn.addEventListener("click", () => void performUmivoLogout(logoutBtn));
        pane.append(card(
          "Sign out of account",
          "End the current session in this browser and clear local cache.",
          logoutBtn,
        ));

        pane.append(el("h3", "", "Umivo app"));
        const dlWrap = el("div", "settings-dl-card");
        dlWrap.append(buildUmivoDownloadsPanel({ showHeader: true }));
        pane.append(dlWrap);
      },
      about() {
        const hero = el("div", "about-hero");
        const mark = el("img");
        mark.src = "favicon.svg";
        mark.alt = "";
        const words = el("div");
        words.append(el("b", "", `Umivo ${data.version}`),
                     el("span", "", "One loop, one bash tool, and a transcript the model edits itself."));
        hero.append(mark, words);
        pane.append(hero, el("h3", "", "Where things are"));
        for (const [label, path] of [["Settings", data.paths.config], ["Conversations", data.paths.sessions]]) {
          const button = el("button", "btn", "Copy path");
          button.type = "button";
          button.addEventListener("click", () => copy(path, "path copied"));
          const row = card(label, short(path), button);
          row.querySelector(".what span")?.classList.add("mono");
          pane.append(row);
        }
        pane.append(el("p", "lede", "The terminal has the same conversations: umivo -c continues the latest one "
          + "here, umivo --resume picks one."));
      },
    };

    let renderedWorkbench = null;
    const draw = () => {
      if (dialogResolve !== done) return;
      const [title, detail] = SETTINGS_HEADS[tab];
      // Settings pages are rebuilt after a language change. Translate these generated strings at creation time,
      // because the i18n observer only sees existing text nodes and cannot reliably catch a redraw during a dialog
      // transition.
      const translateUi = (value) => window.umivoTranslate?.(value) || value;
      head.replaceChildren(el("h2", "", translateUi(title)));
      if (detail) head.append(el("p", "", translateUi(detail)));
      select.value = tab;
      nav.querySelectorAll("button").forEach((b) => {
        b.classList.toggle("on", b.dataset.tab === tab);
        if (b.dataset.tab === tab) b.setAttribute("aria-current", "page");
        else b.removeAttribute("aria-current");
      });
      if (WORKBENCH_TABS[tab]) {
        if (renderedWorkbench === tab && pane.childElementCount) return;
        renderedWorkbench = tab;
        pane.replaceChildren();
        pane.dataset.tab = tab;
        window.umivoWorkbench?.render(WORKBENCH_TABS[tab], pane);
        return;
      }
      renderedWorkbench = null;
      pane.replaceChildren();
      pane.dataset.tab = tab;
      if (tab === "cloud") {
        panes.cloud();
        return;
      }
      if (!data) {
        pane.append(el("p", "lede", loadError || "Loading…"));
        if (loadError) {
          const retry = el("button", "btn settings-retry", "Try again");
          retry.type = "button";
          retry.addEventListener("click", load);
          pane.append(retry);
        }
        return;
      }
      panes[tab]();
      // a page of the workbench's with this one's own part: the person's skills above the rest, the service's
      // health below what this is
      const extra = { skills: "skills", about: "health" }[tab];
      if (extra && window.umivoWorkbench) {
        const more = el("div", "settings-more");
        if (tab === "skills") pane.prepend(more); else pane.append(more);
        window.umivoWorkbench.render(extra, more);
      }
    };
    for (const [id, label] of TABS) {
      if (SETTINGS_GROUPS[id]) nav.append(el("h3", "settings-group", SETTINGS_GROUPS[id]));
      const button = el("button", "", label);
      button.type = "button";
      button.dataset.tab = id;
      button.addEventListener("click", () => { tab = id; confirming = null; page.scrollTop = 0; draw(); });
      nav.append(button);
      const option = el("option", "", label);
      option.value = id;
      select.append(option);
    }
    select.addEventListener("change", () => { tab = select.value; confirming = null; page.scrollTop = 0; draw(); });
    shell.append(nav, page);
    const topbar = el("div", "settings-topbar");
    topbar.append(select, close);
    box.append(topbar, shell);
    draw();
    const load = async () => {
      loadError = null;
      draw();
      pane.setAttribute("aria-busy", "true");
      try {
        const next = await api(settingsUrl);
        if (!alive()) return;
        data = next;
        draw();
      } catch (error) {
        if (!alive()) return;
        loadError = error.message;
        draw();
      } finally { pane.removeAttribute("aria-busy"); }
    };
    void load();
  }, "wide settings");
  for (const id of mcpPolls.values()) clearInterval(id);
  mcpPolls.clear();
  if (data) view.notify = data.values.notify;
  if (settingsOutcome === "openCloudTasks") {
    await openCloudTasks();
  }
}

function connect(which) {
  openSettings("account", which === "more" || !which ? "pick" : which);
}

// ---- wiring -------------------------------------------------------------------------------------------------------
$("menu").append(icon("menu"));
$("head-new")?.append(icon("compose"));
$("more").append(icon("moreVertical"));
$("attach").append(icon("plus"));
$("new").prepend(icon("plus"));
$("add-project").append(icon("plus"));
$("new-conversation").append(icon("plus"));
for (const id of SECTIONS) setupSection(id);
$("sessions").addEventListener("scroll", markStuck, { passive: true });
new ResizeObserver(markStuck).observe($("sessions"));
$("drawer-close").append(icon("close"));
$("hide-side").append(icon("side"));
$("settings").prepend(icon("gear"));
const NEW_KEY = desktop ? `${MOD}N` : `⇧${MOD}O`;
$("new").querySelector("kbd").textContent = NEW_KEY;
if (desktop) document.documentElement.classList.add("desktop", desktop.platform === "darwin" ? "mac" : "other");

// Safari/WebKit can emit keyCode 229 with isComposing === false when confirming an IME candidate.
const composing = (event) => Boolean(event.isComposing || event.keyCode === 229);
const isTouchKeyboard = () => matchMedia("(pointer: coarse)").matches;
const syncEnterKeyHint = () => { input.enterKeyHint = isTouchKeyboard() ? "enter" : "send"; };
syncEnterKeyHint();
matchMedia("(pointer: coarse)").addEventListener?.("change", syncEnterKeyHint);

$("composer").addEventListener("submit", (event) => { event.preventDefault(); send(); });
let lastTitleActivity = 0, lastTitleSession = null;
input.addEventListener("input", () => {
  if (view.settingInput) return;
  // Abort a running prefill as soon as the user starts composing. The
  // controller also cancels the timer on submit, including other clients.
  if (view.session && keepAliveArmedSid === view.session && view.state?.keepalive?.warming && !view.state.busy) {
    disarmKeepAliveSession(view.session, "typing");
  }
  if (view.state?.title_pending && view.session &&
      (lastTitleSession !== view.session || Date.now() - lastTitleActivity >= 2000)) {
    lastTitleActivity = Date.now();
    const sid = view.session;
    lastTitleSession = sid;
    api(`/api/sessions/${sid}/title-activity`, {}).then(({pending}) => {
      if (!pending && sid === view.session && view.state) view.state.title_pending = false;
    }).catch(() => {});
  }
  window.umivoSuggestions?.editing();
  backlog.at = -1;
  grow();
  suggest();
});
input.addEventListener("keydown", (event) => {
  if (composing(event)) return;
  if (event.key === "Escape" && window.umivoVoice?.active?.()) {
    event.preventDefault();
    event.stopPropagation();
    window.umivoVoice.cancel();
    return;
  }
  const menu = view.popupItems.length > 0;
  if (!menu && !fileSuggestPending && !event.shiftKey && !event.altKey && !event.metaKey && !event.ctrlKey
      && (event.key === "Tab" || event.key === "ArrowRight") && window.umivoSuggestions?.accept()) {
    event.preventDefault();
  } else if (!menu && !fileSuggestPending && event.key === "Escape" && !$("next-question").hidden) {
    event.preventDefault();
    event.stopPropagation();
    window.umivoSuggestions?.cancel();
  } else if (menu && (event.key === "ArrowDown" || event.key === "ArrowUp")) {
    event.preventDefault();
    const n = view.popupItems.length;
    view.popupAt = (view.popupAt + (event.key === "ArrowDown" ? 1 : n - 1)) % n;
    showPopup(view.popupItems, view.popupPick);
  } else if (menu && (event.key === "Tab" || (event.key === "Enter" && !event.shiftKey))) {
    event.preventDefault();
    view.popupPick(view.popupItems[view.popupAt]);
  } else if ((menu || fileSuggestPending) && event.key === "Escape") {
    event.stopPropagation();
    hidePopup();
  } else if ((event.key === "ArrowUp" || event.key === "ArrowDown") && !event.shiftKey && !event.altKey
             && !event.metaKey && !event.ctrlKey && input.selectionStart === input.selectionEnd
             && backlogStep(event.key === "ArrowUp")) {
    event.preventDefault();
  } else if (event.key === "Enter" && !event.shiftKey && (!isTouchKeyboard() || event.metaKey || event.ctrlKey)) {
    event.preventDefault();
    send(event.metaKey || event.ctrlKey ? (isTouchKeyboard() ? "steer" : "queue") : "steer");
  } else if (event.key === "Enter" && (event.shiftKey || isTouchKeyboard()) && input.selectionStart === input.selectionEnd) {
    const next = continueList(input.value, input.selectionStart);
    if (!next) return;
    event.preventDefault();
    // Through the editing command, so Cmd+Z takes the marker back; setRangeText where that is not available.
    input.setSelectionRange(0, input.value.length);
    if (!document.execCommand("insertText", false, next.text)) input.setRangeText(next.text, 0, input.value.length);
    input.setSelectionRange(next.at, next.at);
    grow();
  }
});
input.addEventListener("paste", (event) => {
  const files = [...(event.clipboardData?.files || [])];
  if (files.length) { event.preventDefault(); attach(files); return; }
  const pasted = event.clipboardData?.getData("text/plain");
  if (pasted && pasted.length > INLINE_TEXT_BYTES / 3) {
    const file = new File([pasted], "pasted.txt", { type: "text/plain" });
    if (file.size > INLINE_TEXT_BYTES) { event.preventDefault(); attach([file]); }
  }
});
input.addEventListener("blur", () => setTimeout(hidePopup, 150));
$("attach").addEventListener("click", () => $("file").click());
$("file").addEventListener("change", (event) => { attach([...event.target.files]); event.target.value = ""; });
// Files dropped anywhere on the window attach to the message (the input lights up while they are over it).
const carriesFiles = (event) => [...(event.dataTransfer?.types || [])].includes("Files");
let dragDepth = 0;
document.addEventListener("dragenter", (event) => {
  if (!carriesFiles(event)) return;
  event.preventDefault();
  dragDepth += 1;
  $("composer").classList.add("drop");
});
document.addEventListener("dragover", (event) => { if (carriesFiles(event)) event.preventDefault(); });
document.addEventListener("dragleave", (event) => {
  if (!carriesFiles(event)) return;
  dragDepth = Math.max(dragDepth - 1, 0);
  if (!dragDepth) $("composer").classList.remove("drop");
});
document.addEventListener("drop", (event) => {
  if (!carriesFiles(event)) return;
  event.preventDefault();                             // never let the window navigate to the file
  dragDepth = 0;
  $("composer").classList.remove("drop");
  attach([...event.dataTransfer.files], event.shiftKey);    // with Shift, in the desktop app: their paths
  input.focus();
});
const stop = () => {
  if (!view.state || !view.state.busy || view.state.stopping) return;
  const load = sessionLoad;
  setStopping(true);
  api(at("interrupt"), {}).catch((err) => {
    if (load !== sessionLoad) return;
    setStopping(false);
    notice(err.message);
  });
};
$("send").addEventListener("click", (event) => {
  if (!$("send").classList.contains("stop")) { setTimeout(() => input.focus()); return; }   // the form sends
  event.preventDefault();
  // the second click of a double click, or one just after sending, would stop the turn it has just started
  if (event.detail > 1 || Date.now() - view.sentAt < 700) { input.focus(); return; }
  stop();
  input.focus();
});
$("new").addEventListener("click", () => {
  $("app").classList.remove("nav"); drawSideButtons(); clearSession();
});
$("head-new")?.addEventListener("click", () => {
  $("app").classList.remove("nav"); drawSideButtons(); clearSession();
});

// The sidebar: in its column on a wide window (⌘B or its button hides it, and the choice is kept), else over the
// page, opened from the header and closed by a tap beside it. On a window too narrow for three columns the drawer
// takes the sidebar's place while it is open.
const app = $("app");
// over the page: on a phone, and beside the drawer on a window too narrow for three columns
const sideOver = () => innerWidth <= 1000 || (app.classList.contains("drawer") && innerWidth <= 1320);
function toggleSide() {
  if (sideOver()) app.classList.toggle("nav");
  else {
    const hide = !app.classList.contains("noside");
    app.classList.toggle("noside", hide);
    keep("noside", hide);
    $("side").classList.toggle("entering", !hide);
    if (!hide) setTimeout(() => $("side").classList.remove("entering"), 320);
  }
  drawSideButtons();
  if (sideOver() && app.classList.contains("nav")) $("quick").focus();
}
function drawSideButtons() {
  const docked = !sideOver();
  const hidden = docked && app.classList.contains("noside");
  const overlay = !docked && app.classList.contains("nav");
  const sideHidden = docked ? hidden : !overlay;
  const focusWasInside = $("side").contains(document.activeElement);
  $("side").inert = sideHidden;
  $("side").setAttribute("aria-hidden", String(sideHidden));
  document.querySelector("main").inert = overlay;
  $("drawer").inert = overlay;
  if (sideHidden && focusWasInside && !dialog.open) $("menu").focus();
  $("hide-side").title = docked ? `Hide the sidebar (${MOD}B)` : "Close the sidebar";
  $("menu").title = hidden ? `Show the sidebar (${MOD}B)` : "Sessions";
  $("menu").setAttribute("aria-label", hidden ? "Show the sidebar" : "Sessions");
  $("menu").setAttribute("aria-expanded", String(docked ? !hidden : app.classList.contains("nav")));
}
if (recall("noside", false)) app.classList.add("noside");
drawSideButtons();
addEventListener("resize", drawSideButtons);
$("menu").addEventListener("click", toggleSide);
$("hide-side").addEventListener("click", () => {
  if (sideOver()) { app.classList.remove("nav"); drawSideButtons(); } else toggleSide();
});
$("scrim").addEventListener("click", () => {
  if (app.classList.contains("nav")) { app.classList.remove("nav"); drawSideButtons(); } else closeDrawer();
});
// Keep mobile shell synced with iOS visualViewport when the virtual keyboard opens, and keep theme-color in sync.
function syncMobileViewportHeight() {
  const root = document.documentElement;
  const vv = window.visualViewport;
  if (!isMobileViewport() || !vv) {
    root.style.removeProperty("--app-vh");
    return;
  }
  if (vv.height > 150 && vv.height < innerHeight - 60) {
    root.style.setProperty("--app-vh", `${Math.round(vv.height)}px`);
    if (window.scrollY) window.scrollTo(0, 0);
  } else {
    root.style.removeProperty("--app-vh");
  }
}
window.visualViewport?.addEventListener("resize", syncMobileViewportHeight);
window.visualViewport?.addEventListener("scroll", syncMobileViewportHeight);
addEventListener("resize", syncMobileViewportHeight);
syncThemeColor();
matchMedia("(prefers-color-scheme: dark)").addEventListener?.("change", syncThemeColor);

// Touch swipe gestures for the overlay sidebar: right from the left edge opens, left on the sidebar/scrim closes.
(() => {
  let swipe = null;
  const canStartOpenSwipe = (target) => {
    if (!sideOver() || app.classList.contains("nav")) return false;
    if (document.querySelector("dialog[open], .pop") || !$("drawer").hidden) return false;
    for (let node = target; node && node !== document.body; node = node.parentElement) {
      if (node.tagName === "INPUT" || node.tagName === "TEXTAREA") return false;
      if (node.scrollWidth > node.clientWidth + 4) {
        const ox = getComputedStyle(node).overflowX;
        if (ox === "auto" || ox === "scroll") return false;
      }
    }
    return true;
  };
  document.addEventListener("touchstart", (event) => {
    if (event.touches.length !== 1 || !sideOver()) { swipe = null; return; }
    const t = event.touches[0];
    if (app.classList.contains("nav")) {
      if (event.target.closest?.("#side, #scrim")) {
        swipe = { mode: "close", x: t.clientX, y: t.clientY, done: false };
      }
    } else if (t.clientX <= 36 && canStartOpenSwipe(event.target)) {
      swipe = { mode: "open", x: t.clientX, y: t.clientY, done: false };
    }
  }, { passive: true });
  document.addEventListener("touchmove", (event) => {
    if (!swipe || swipe.done || event.touches.length !== 1) return;
    const t = event.touches[0];
    const dx = t.clientX - swipe.x;
    const dy = t.clientY - swipe.y;
    if (Math.abs(dy) > 20 && Math.abs(dy) > Math.abs(dx) * 0.9) {
      swipe = null;
      return;
    }
    if (swipe.mode === "open" && dx >= 56 && dx > Math.abs(dy) * 1.4) {
      swipe.done = true;
      app.classList.add("nav");
      drawSideButtons();
    } else if (swipe.mode === "close" && dx <= -56 && Math.abs(dx) > Math.abs(dy) * 1.4) {
      swipe.done = true;
      app.classList.remove("nav");
      drawSideButtons();
    }
  }, { passive: true });
  const endSwipe = () => { swipe = null; };
  document.addEventListener("touchend", endSwipe, { passive: true });
  document.addEventListener("touchcancel", endSwipe, { passive: true });
})();
$("settings").addEventListener("click", () => openSettings());
$("service").addEventListener("click", () => openSettings("usage"));
for (const kind of ["mouseenter", "focus"]) {
  $("service").addEventListener(kind, () => drawService(serviceLimits.name || (window.umivoCloud ? "Umivo" : ""), true));
}
$("model").addEventListener("click", (event) => pickModelAndEffort(
  event.pointerType === "touch" || (!event.pointerType && event.detail > 0 && matchMedia("(pointer: coarse)").matches)
));
$("head-connection")?.addEventListener("click", () => pickConnection($("head-connection")));
$("drawer-close").addEventListener("click", closeDrawer);
$("latest").addEventListener("click", () => {
  if (matchMedia("(prefers-reduced-motion: reduce)").matches) { toBottom(); return; }
  view.stuck = true;                                  // what streams in meanwhile keeps to the bottom
  view.unseenContent = false;
  lastScrollTop = log.scrollTop;
  log.scrollTo({ top: log.scrollHeight, behavior: "smooth" });
});
const find = $("find");
function search(on) {
  find.parentNode.hidden = !on;
  if (on) { $("app").classList.add("nav"); drawSideButtons(); find.focus(); find.select(); return; }
  find.value = view.filter = "";
  drawSessions();
}
const filterSessions = () => search(true);
$("quick").replaceChildren(icon("search"), el("span", "", "Search"), el("kbd", "", `${MOD}K`));
$("quick").title = `Sessions, projects and actions (${MOD}K)`;
$("quick").addEventListener("click", commandPalette);
let searchTimer = 0;
find.addEventListener("input", () => {
  view.filter = find.value;
  drawSessions();
  clearTimeout(searchTimer);
  const q = find.value.trim().toLowerCase();
  if (!q) return;
  searchTimer = setTimeout(async () => {
    try {
      const { hits, projects } = await api(withCwd(`/api/search?q=${encodeURIComponent(q)}`));
      if (view.filter.trim().toLowerCase() !== q) return;      // typed on meanwhile
      view.found = { q, hits, projects: projects || [] };
      drawSessions();
    } catch { /* the names already shown stay */ }
  }, 150);
});
find.addEventListener("keydown", (event) => {
  if (event.key === "Escape") { event.stopPropagation(); search(false); $("input").focus(); }
  if (event.key === "Enter") { event.preventDefault(); $("sessions").querySelector(".row")?.click(); }
  if (event.key === "ArrowDown") { event.preventDefault(); $("sessions").querySelector(".row")?.focus(); }
});
find.addEventListener("blur", () => { if (!find.value) search(false); });
for (const node of [log, $("drawer-body")]) {
  node.addEventListener("click", fileClick);
  node.addEventListener("contextmenu", fileClick);
}
log.addEventListener("scroll", followScroll, { passive: true });
initPanelResize();
conversationTimeline(log, () => { view.stuck = false; syncLatest(); });
for (const node of [log, $("drawer-body")]) node.addEventListener("click", (event) => {
  const button = event.target.closest("[data-copy], [data-wrap]");
  if (!button) return;
  const block = button.closest(".code");
  if (button.hasAttribute("data-copy")) copy(block.querySelector("code").textContent, "code copied", button);
  else {
    const reading = readingPosition();
    const wrapped = block.classList.toggle("wrap");
    button.setAttribute("aria-pressed", String(wrapped));
    button.title = wrapped ? "Unwrap lines" : "Wrap lines";
    button.setAttribute("aria-label", button.title);
    restoreReading(reading);
  }
});
$("more").addEventListener("click", () => {
  if (!view.session || !view.state) return;
  const st = view.state;
  const mobile = isMobileViewport();
  const used = !mobile && st.context_window
    ? `${tokens(st.context_tokens)} of ${tokens(st.context_window)} tokens in context`
    : "";
  popMenu($("more"), sessionMenu(view.session, st.title, st, $("more"), [
    ...(used || st.cost ? [[used, st.cost].filter(Boolean).join(" · ")] : []),
    ["Undo those changes", () => undo()],
    ["Go back to an earlier message", () => pickRewind()],
    ...(!mobile ? [["Look inside the model's context", () => showContext()]] : []),
    ["Copy the last reply", () => copyLast()],
    "-",
    ["Copy working directory", () => copy(view.state.cwd, "working directory copied")],
    "-",
  ]));
});

// The title is renamed in place: a click, or Enter on it, or F2 anywhere.
$("title").addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !$("title").isContentEditable && !composing(event)) {
    event.preventDefault();
    $("title").click();
  }
});
$("title").addEventListener("click", () => {
  const title = $("title");
  if (!view.session || title.isContentEditable) return;
  const sid = view.session;
  const origTitle = view.state?.title || "";
  title.contentEditable = "true";
  title.focus();
  document.getSelection().selectAllChildren(title);
  const finish = guard(async (save) => {
    title.contentEditable = "false";
    title.removeEventListener("keydown", keys);
    const name = title.textContent.trim();
    if (!save || !sid || !name || name === origTitle) {
      if (view.session === sid) title.textContent = origTitle || defaultNewTitle();
      return;
    }
    const res = await api(`/api/sessions/${sid}/title`, { title: name });
    if (view.session === sid && res?.state) setState(res.state);
    loadOverview();
  });
  const keys = (event) => {
    if (composing(event)) return;
    if (event.key === "Enter") { event.preventDefault(); title.blur(); }
    if (event.key === "Escape") {                     // the rename is cancelled; the model is not stopped
      event.preventDefault();
      event.stopPropagation();
      title.textContent = origTitle;
      title.blur();
      input.focus();
    }
  };
  title.addEventListener("keydown", keys);
  title.addEventListener("blur", () => finish(true), { once: true });
});

// A project chosen takes a moment to load (its sessions, its state). A message sent meanwhile waits for it and goes
// there (ensureSession), and the conversation it opens is left open; what is typed meanwhile stays in the input.
// Before, the message went to the project before, and the page went back to the new one's start, empty.
let folderLoad = 0;
const openFolder = guard(async (folder) => {
  const load = ++folderLoad;
  clearSession();
  const shown = input.value;
  const loading = view.opening = loadOverview(folder);
  try { await loading; } finally { if (view.opening === loading) view.opening = null; }
  if (load !== folderLoad) return;                    // another project was chosen since
  if (desktop && desktop.rememberFolder) desktop.rememberFolder(view.cwd);   // where the app starts next time
  if (view.session || view.sending) return;           // a message sent meanwhile: its conversation is the page
  const typed = input.value !== shown ? input.value : null;
  clearSession(true);                                 // again: the welcome names the folder, its draft back
  if (typed !== null) setInput(typed);
});
const newConversation = () => {
  $("app").classList.remove("nav");
  drawSideButtons();
  return openFolder(null);
};
async function cloudApi(path, opts = {}) {
  const init = {
    method: opts.method || (opts.body !== undefined ? "POST" : "GET"),
    credentials: "same-origin",
    headers: { Accept: "application/json", ...(opts.headers || {}) },
  };
  if (opts.signal) init.signal = opts.signal;
  if (opts.body !== undefined) {
    init.headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(opts.body);
  }
  const res = await fetch(path, init);
  let data = null;
  try {
    data = await res.json();
  } catch {
    data = null;
  }
  if (!res.ok) {
    const msg = data?.error?.message || data?.error || `Ошибка сервера (${res.status})`;
    const err = new Error(msg);
    err.status = res.status;
    throw err;
  }
  return data || {};
}

// Dynamic assets share the version of this app.js, including pages kept open across a deploy.
const appAssetVersion = new URL(document.currentScript?.src || location.href).searchParams.get("v");
const versionedURL = (path) => {
  const url = new URL(path, location.href);
  if (appAssetVersion) url.searchParams.set("v", appAssetVersion);
  return url;
};
const lazyModule = (path, errMsg, extra) => {
  let pending, retry = 0;
  return () => {
    if (!pending) {
      const source = versionedURL(path);
      // Browsers remember failed dynamic imports for the life of the page.
      if (retry) source.searchParams.set("retry", retry);
      const mod = import(source.href).catch((error) => { retry += 1; throw error; });
      pending = (extra ? Promise.all([mod, extra()]).then(([m]) => m) : mod).catch(() => {
        pending = undefined;
        throw new Error(errMsg);
      });
    }
    return pending;
  };
};
function loadProjectDialogStyles() {
  const href = versionedURL("/project-dialog.css");
  const loaded = document.getElementById("project-dialog-styles");
  if (loaded?.sheet) return Promise.resolve();
  return new Promise((resolve, reject) => {
    const link = loaded || el("link");
    link.id = "project-dialog-styles";
    link.rel = "stylesheet";
    link.href = href.href;
    link.onload = resolve;
    link.onerror = () => { link.remove(); reject(new Error("Project styles unavailable")); };
    if (!loaded) document.head.append(link);
  });
}
const loadProjectDialog = lazyModule(
  "/project-dialog.js", "Could not load the project dialog. Please try again.", loadProjectDialogStyles);
const loadExtraDialogs = lazyModule("/extra-dialogs.js", "Could not load the dialog. Please try again.");
function openCreateProjectDialog(opts = {}) {
  // Share an open/load in progress so a double click cannot create two dialogs.
  if (!openCreateProjectDialog.pending) {
    const load = sessionLoad, existingDialog = dialogResolve;
    openCreateProjectDialog.pending = loadProjectDialog()
      .then((mod) => load === sessionLoad && existingDialog === dialogResolve ? mod.openProjectDialog(opts, {
        openDialog, el, icon, api, cloudApi, toast, desktop, fileToBase64,
        isCloud: Boolean(window.umivoCloud || view.overview?.cloud), cwd: view.cwd,
      }) : null)
      .finally(() => { openCreateProjectDialog.pending = null; });
  }
  return openCreateProjectDialog.pending;
}
function openCloudTasksDialog(opts = {}) {
  const load = sessionLoad, existingDialog = dialogResolve;
  return loadExtraDialogs().then((mod) => load === sessionLoad && existingDialog === dialogResolve
    ? mod.openCloudTasksDialog(opts, { openDialog, el, icon, iconBtn, api, cloudApi, view, updateCloudTasksBadge, modelNow, effortNow }) : null);
}
function addProjectSheet(opts = {}) {
  const load = sessionLoad, existingDialog = dialogResolve;
  return loadExtraDialogs().then((mod) => load === sessionLoad && existingDialog === dialogResolve
    ? mod.openAddProjectSheet(opts, { openDialog, el, icon, api, desktop, view, sessionGroups, MOD }) : null);
}

let cloudActiveTasksCount = 0;
function updateCloudTasksBadge(activeCount) {
  cloudActiveTasksCount = Number(activeCount || 0);
}

const openCloudTasks = guard(async (opts = {}) => {
  const res = await openCloudTasksDialog(opts);
  if (!res) return;
  if (res.openCreateProjectRemote) {
    await addProject(null, { initialTab: "remote" });
    return;
  }
  if (res.openSessionId) {
    await loadOverview().catch(() => {});
    await openSession(res.openSessionId);
  }
});

const addProject = guard(async (folder, opts = {}) => {
  if (folder) {
    await openFolder((await api("/api/projects", { path: folder })).path);
    return;
  }
  if (openCreateProjectDialog.pending) return;
  const result = await openCreateProjectDialog(opts);
  if (!result) return;
  if (result.openSshSheet) {
    await loadOverview();
    const picked = await addProjectSheet({ preferSsh: true });
    if (picked) await openFolder(picked);
    return;
  }
  if (result.openCloudTasks) {
    await openCloudTasks({ environmentId: result.environmentId });
    return;
  }
  if (!result.path) return;
  await openFolder(result.path);
});
const removeProject = guard(async (p) => {
  await api("/api/projects", { path: p.path, remove: true });
  const next = sessionGroups(view.overview).find((other) => other.path !== p.path && !other.missing);
  if (p.path !== view.cwd) await loadOverview();
  else if (next) await openFolder(next.path);
  else { toast("this is the folder Umivo was opened in: it stays"); return; }
  toast("removed from the sidebar; its sessions are kept");
});
$("add-project").addEventListener("click", () => addProject());
$("new-conversation").addEventListener("click", newConversation);

// Typing with nothing to type into (after clicking the conversation, say) writes in the message input, as chat apps
// do. Not over a control that takes keys of its own, nor in a dialog.
const takesKeys = (node) => node && (node.isContentEditable || ["INPUT", "TEXTAREA", "SELECT", "BUTTON", "A",
                                                                  "SUMMARY"].includes(node.tagName));
document.addEventListener("keydown", (event) => {
  if (event.defaultPrevented) return;
  const mod = event.metaKey || event.ctrlKey;
  const active = document.activeElement;
  // a button clicked a moment ago (send, copy) takes Space and Enter, not the letters of the next message
  const pressable = active && (["BUTTON", "A", "SUMMARY"].includes(active.tagName)
                               || active.getAttribute("role") === "button");
  const typing = pressable ? event.key !== " " : !takesKeys(active);
  if (!mod && !event.altKey && !dialog.open && !active?.closest(".pop") && typing
      && (event.key.length === 1 || event.keyCode === 229)) {
    input.focus();                                    // the key itself then lands in the input
    return;
  }
  if (composing(event)) return;                       // Esc that ends a composition (pinyin, kana) stops nothing
  if (event.key === "Escape" && !dialog.open) {
    if (window.umivoVoice?.active?.()) window.umivoVoice.cancel();
    else if (permMenuEl && !permMenuEl.hidden) closePermMenu();
    else if (serviceCardDlOpen) closeServiceCardDl();
    else if (document.querySelector(".pop")) leaveMenu();
    else if (!$("findbar").hidden) closeFind();
    else if (app.classList.contains("nav") && sideOver()) { app.classList.remove("nav"); drawSideButtons(); }
    else if (view.drawer) closeDrawer();
    else if (view.shelling) api(at("interrupt"), {}).catch(() => {});
    else if (view.state && view.state.busy) stop();
  } else if (dialog.open) {
    // ⌘N or ⌘K behind Settings changed the page under it
  } else if (mod && ((event.key.toLowerCase() === "n" && !event.shiftKey)
                     || (event.key.toLowerCase() === "o" && event.shiftKey))) {   // ⇧⌘O, as ChatGPT: browsers keep ⌘N
    event.preventDefault();
    clearSession();
  } else if (mod && event.key.toLowerCase() === "k") {
    event.preventDefault();
    commandPalette();
  } else if (mod && event.key === ",") {
    event.preventDefault();
    openSettings();
  } else if (mod && event.key.toLowerCase() === "b" && !event.shiftKey && !event.altKey) {
    event.preventDefault();
    toggleSide();
  } else if (mod && (event.key === "/" || event.code === "Slash")) {
    event.preventDefault();
    help();
  } else if (event.key === "F2" && view.session && !$("title").isContentEditable) {
    event.preventDefault();
    $("title").click();
  }
});

// ---- find in the conversation -------------------------------------------------------------------------------------
// The desktop app has no find of its own; the browser's does not open folded work. Matches are marked with the CSS
// highlight API, so the page itself is not changed, and a match in folded work opens its fold.
const finder = { ranges: [], at: -1 };
function findMatches() {
  const q = $("findtext").value.toLowerCase();
  finder.ranges = [];
  if (q) {
    log.querySelectorAll("[data-deferred]").forEach(expandReply);
    const walk = document.createTreeWalker(log, NodeFilter.SHOW_TEXT);
    for (let node = walk.nextNode(); node; node = walk.nextNode()) {
      const text = node.data.toLowerCase();
      for (let i = text.indexOf(q); i >= 0; i = text.indexOf(q, i + q.length)) {
        const range = new Range();
        range.setStart(node, i);
        range.setEnd(node, i + q.length);
        finder.ranges.push(range);
      }
    }
  }
  finder.at = finder.ranges.length ? Math.min(Math.max(finder.at, 0), finder.ranges.length - 1) : -1;
  showMatch();
}
function showMatch() {
  const marks = window.CSS && CSS.highlights;
  const here = finder.ranges[finder.at];
  if (marks) {
    marks.set("find", new Highlight(...finder.ranges));
    if (here) marks.set("find-here", new Highlight(here)); else marks.delete("find-here");
  }
  $("findcount").textContent = !$("findtext").value ? "" : here ? `${finder.at + 1} of ${finder.ranges.length}`
    : "none";
  if (!here) return;
  for (let n = here.startContainer.parentElement; n && n !== log; n = n.parentElement) {
    if (n.tagName === "DETAILS" && !n.open) n.open = true;
  }
  // A match can sit deep inside command output, itself inside the bounded work panel. Centre the text, not
  // its containing <pre>, from the innermost scrollport out so it is visible through every clipping edge.
  for (let n = here.startContainer.parentElement; n; n = n.parentElement) {
    const style = getComputedStyle(n);
    const rect = here.getClientRects()[0] || here.getBoundingClientRect();
    const box = n.getBoundingClientRect();
    if (/auto|scroll/.test(style.overflowY) && n.scrollHeight > n.clientHeight) {
      n.scrollTop += rect.top + rect.height / 2 - box.top - n.clientTop - n.clientHeight / 2;
    }
    if (/auto|scroll/.test(style.overflowX) && n.scrollWidth > n.clientWidth) {
      n.scrollLeft += rect.left + rect.width / 2 - box.left - n.clientLeft - n.clientWidth / 2;
    }
    if (n === log) break;
  }
  view.stuck = false;
  syncLatest();
}
function stepMatch(by) {
  if (!finder.ranges.length) return findMatches();
  finder.at = (finder.at + by + finder.ranges.length) % finder.ranges.length;
  showMatch();
}
function openFind() {
  $("findbar").hidden = false;
  $("findtext").focus();
  $("findtext").select();
  findMatches();
}
function closeFind() {
  $("findbar").hidden = true;
  finder.ranges = [];
  if (window.CSS && CSS.highlights) { CSS.highlights.delete("find"); CSS.highlights.delete("find-here"); }
  input.focus();
}
$("findtext").addEventListener("input", () => { finder.at = 0; findMatches(); });
$("findtext").addEventListener("keydown", (event) => {
  if (event.key === "Enter") { event.preventDefault(); stepMatch(event.shiftKey ? -1 : 1); }
  if (event.key === "Escape") { event.preventDefault(); event.stopPropagation(); closeFind(); }
});
$("findprev").addEventListener("click", () => stepMatch(-1));
$("findnext").addEventListener("click", () => stepMatch(1));
$("findclose").addEventListener("click", closeFind);
document.addEventListener("keydown", (event) => {
  if (event.defaultPrevented || dialog.open) return;
  const mod = event.metaKey || event.ctrlKey;
  if (!mod || event.altKey) return;
  const key = event.key.toLowerCase();
  if (key === "f" && !event.shiftKey && desktop) { event.preventDefault(); openFind(); }   // a browser has its own
  else if (key === "g" && !$("findbar").hidden) { event.preventDefault(); stepMatch(event.shiftKey ? -1 : 1); }
});

if (desktop && desktop.onCommand) {                   // the application menu's items
  desktop.onCommand((name, value) => {
    if (dialog.open) {
      if (name === "settings" && dialog.classList.contains("settings")
          && !document.querySelector("dialog.stacked[open]")) dialog.focus();
      return;
    }
    if (name === "new") clearSession();
    else if (name === "settings") openSettings();
    else if (name === "find") commandPalette();
    else if (name === "findtext") openFind();
    else if (name === "findnext" || name === "findprev") {
      if ($("findbar").hidden) openFind(); else stepMatch(name === "findnext" ? 1 : -1);
    }
    else if (name === "folder" && value) addProject(value);
    else if (name === "sidebar") toggleSide();
    else if (name === "workbench") window.umivoWorkbench?.open(value);
    else if (name === "session" && value && value !== view.session) guard(openSession)(value);   // its notification
  });
}

// Seamless desktop background update card (sidebar footer, shown only inside Electron app).
let desktopUpdateCardEl = null;
function formatUpdateSpeed(bps) {
  const n = Number(bps || 0);
  if (!n || n < 1024) return "";
  if (n >= 1024 * 1024) return `${(n / (1024 * 1024)).toFixed(1)} MB/s`;
  return `${Math.round(n / 1024)} KB/s`;
}
function formatUpdateBytes(bytes) {
  const n = Number(bytes || 0);
  if (!n || n < 1024) return "";
  if (n >= 1024 * 1024) return `${(n / (1024 * 1024)).toFixed(0)} MB`;
  return `${Math.round(n / 1024)} KB`;
}
function renderDesktopUpdateCard(st) {
  if (!desktop || !$("side")) return;
  const visible = st && !st.dismissed && (
    st.phase === "downloading"
    || st.phase === "downloaded"
    || st.phase === "installing"
    || (st.phase === "error" && st.version)
  );
  if (!visible) {
    if (desktopUpdateCardEl) {
      desktopUpdateCardEl.remove();
      desktopUpdateCardEl = null;
    }
    return;
  }
  const foot = $("side").querySelector(".side-foot");
  if (!foot) return;
  if (!desktopUpdateCardEl) {
    desktopUpdateCardEl = el("div", "umivo-update-card");
    desktopUpdateCardEl.id = "umivo-update-card";
    foot.before(desktopUpdateCardEl);
  }
  desktopUpdateCardEl.className = "umivo-update-card"
    + (st.phase === "downloaded" ? " is-ready" : "")
    + (st.phase === "downloading" ? " is-downloading" : "")
    + (st.phase === "installing" ? " is-installing" : "")
    + (st.phase === "error" ? " is-error" : "");
  desktopUpdateCardEl.replaceChildren();

  const head = el("div", "umivo-update-head");
  const ver = st.version ? ` ${st.version}` : "";
  const label = st.phase === "downloading"
    ? `Downloading${ver}`
    : st.phase === "installing"
    ? `Installing${ver}`
    : st.phase === "error"
    ? "Update failed"
    : `Update${ver}`;
  head.append(el("span", "umivo-update-title", label));

  const headRight = el("div", "umivo-update-head-right");
  if (st.phase === "downloading") {
    const pct = Math.max(0, Math.min(100, Math.round(Number(st.percent || 0))));
    headRight.append(el("span", "umivo-update-pct", `${pct}%`));
  }
  if (st.phase !== "installing") {
    headRight.append(iconBtn("close", "Dismiss update notification",
      () => { void desktop.dismissUpdate?.(); }, "umivo-update-close", "Hide"));
  }
  head.append(headRight);
  desktopUpdateCardEl.append(head);

  if (st.phase === "downloading") {
    const pct = Math.max(3, Math.min(100, Number(st.percent || 0)));
    const bar = el("div", "umivo-update-bar");
    const fill = el("div", "umivo-update-bar-fill");
    fill.style.width = `${pct}%`;
    bar.append(fill);
    desktopUpdateCardEl.append(bar);

    const stats = el("div", "umivo-update-stats");
    const doneStr = formatUpdateBytes(st.transferred);
    const totalStr = formatUpdateBytes(st.total);
    const sizeText = doneStr && totalStr ? `${doneStr} / ${totalStr}` : "Background download";
    const speed = formatUpdateSpeed(st.bytesPerSecond);
    stats.append(el("span", "umivo-update-stat", sizeText));
    if (speed) stats.append(el("span", "umivo-update-stat", speed));
    desktopUpdateCardEl.append(stats);
    return;
  }

  if (st.phase === "installing") {
    const bar = el("div", "umivo-update-bar is-indeterminate");
    bar.append(el("div", "umivo-update-bar-fill"));
    desktopUpdateCardEl.append(bar);
    return;
  }

  if (st.phase === "error") {
    desktopUpdateCardEl.append(el("div", "umivo-update-meta", st.error || "Could not download the update."));
    const actions = el("div", "umivo-update-actions");
    const retryBtn = el("button", "umivo-update-primary", "Try again");
    retryBtn.type = "button";
    retryBtn.addEventListener("click", () => { void desktop.checkUpdates?.(); });
    actions.append(retryBtn);
    desktopUpdateCardEl.append(actions);
    return;
  }

  // phase === "downloaded"
  const actions = el("div", "umivo-update-actions");
  const installBtn = el(
    "button",
    "umivo-update-primary",
    st.canAutoInstall ? "Update and restart" : "Install",
  );
  installBtn.type = "button";
  installBtn.addEventListener("click", async () => {
    installBtn.disabled = true;
    installBtn.textContent = "Restarting…";
    const res = await desktop.installUpdate?.();
    if (res && res.ok === false && res.error) {
      installBtn.disabled = false;
      installBtn.textContent = st.canAutoInstall ? "Update and restart" : "Install";
      toast(res.error);
    }
  });
  actions.append(installBtn);
  desktopUpdateCardEl.append(actions);
}
if (desktop?.onUpdateState) {
  desktop.onUpdateState((st) => renderDesktopUpdateCard(st));
}
if (desktop?.getUpdateState) {
  desktop.getUpdateState().then((st) => renderDesktopUpdateCard(st)).catch(() => {});
}

// Back to the page: the session open is seen now (the tab's mark goes), what changed meanwhile is drawn,
// and quota limits refresh promptly when returning from payment/account tabs.
function refreshLimitsOnReturn() {
  if (document.hidden) return;
  const targetService = serviceLimits.name || (window.umivoCloud ? "Umivo" : "");
  if (!targetService) return;
  if (limitsRefreshOnReturn) {
    limitsRefreshOnReturn = false;
    drawService(targetService, true, true);
  } else {
    drawService(targetService, true, false);
  }
}
document.addEventListener("visibilitychange", () => {
  flushPaced();
  if (document.hidden) {
    if (view.session && view.state?.keepalive?.active && !view.state.keepalive.allow_hidden) {
      void api(`/api/sessions/${view.session}/keepalive`, { enabled: false, reason: "idle_away" })
        .then((res) => { if (res?.state) setState(res.state); }).catch(() => {});
    }
  } else {
    keepAliveLastActivityAt = Date.now();
    if (view.session && view.state?.keepalive && !view.state?.busy) {
      if (view.state.keepalive.active) {
        void api(`/api/sessions/${view.session}/keepalive`, {
          presence: true, quota_low: isQuotaLowForKeepAlive(),
        }).catch(() => {});
      } else if (view.state.keepalive.stop_reason === "idle_away") {
        keepAliveAutoArmedFor = "";
        syncKeepAliveHeartbeat();
      }
    }
    if (view.overview) drawSessions();
    refreshLimitsOnReturn();
  }
});
window.addEventListener("focus", () => {
  refreshLimitsOnReturn();
});
window.setInterval(() => {
  if (document.hidden) return;
  const targetService = serviceLimits.name || (window.umivoCloud ? "Umivo" : "");
  if (!targetService) return;
  const now = Date.now();
  const cached = readCachedLimits();
  const age = cached?.at ? (now - cached.at) : Infinity;
  const expired = hasExpiredLimitWindow(cached, now);
  const low = hasLowLimitWindow(cached);
  if (expired || (low && age >= LIMITS_LOW_POLL_MS) || age >= LIMITS_BG_POLL_MS) {
    drawService(targetService, true, false);
  } else {
    paintService();
  }
}, 30000);

// A session's address pasted into a tab that has the page open, or Back and Forward, change the hash: that session
// opens. (The page's own pushState fires no hashchange.)
const missing = () => {
  try { localStorage.removeItem("umivo.lastSession"); } catch { /* ignore */ }
  clearSession();
  notice("That session is not here: deleted, or from another machine.");
};
const isLegacyAuthHash = (raw) => /(?:^|&)umivo_(?:key|gateway)=/.test(String(raw || ""));
const normalizeSessionHash = (raw) => {
  const s = String(raw || "").trim();
  return s.startsWith("session=") ? s.slice("session=".length) : s;
};
window.addEventListener("hashchange", () => {
  const raw = location.hash.slice(1);
  if (isLegacyAuthHash(raw)) {
    history.replaceState(null, "", location.pathname + location.search);
    return;
  }
  const id = normalizeSessionHash(raw);
  if (id && id !== view.session) openSession(id).catch(missing);
  else if (!id && view.session) clearSession();
});

(async function start() {
  if (window.umivoCloud) {
    paintService();
    cloudApi("/api/v1/cloud/tasks").then((res) => {
      const running = (res?.tasks || []).filter((t) => ["queued", "preparing", "running"].includes(t.status)).length;
      updateCloudTasksBadge(running);
    }).catch(() => {});
  }
  const initialLoad = sessionLoad;
  let explicitHash = normalizeSessionHash(location.hash.slice(1));
  if (isLegacyAuthHash(location.hash.slice(1))) {
    history.replaceState(null, "", location.pathname + location.search);
    explicitHash = "";
  }
  const qsInit = new URLSearchParams(location.search);
  const gitConnectedProvider = qsInit.get("git_connected") || "";
  const openGitProvider = qsInit.get("open_git") || gitConnectedProvider;
  const gitOauthError = qsInit.get("git_error") || "";
  if (gitConnectedProvider || qsInit.has("open_git") || gitOauthError) {
    qsInit.delete("git_connected");
    qsInit.delete("open_git");
    qsInit.delete("git_error");
    const cleanSearch = qsInit.toString();
    history.replaceState(null, "", location.pathname + (cleanSearch ? `?${cleanSearch}` : "") + location.hash);
  }
  const remembered = recall("umivo.lastSession", "");
  const wanted = explicitHash || remembered;
  try {
    // the folder last looked at (a server kept in the background was started in some other one)
    const last = (() => { try { return localStorage.getItem("umivo.cwd"); } catch { return null; } })();
    const saved = desktop?.lastFolder ? await desktop.lastFolder() : desktop ? null : undefined;
    const folder = last === "null" ? null : last || saved;
    await loadOverview(folder).catch(() => loadOverview(desktop ? null : undefined));
    if (sessionLoad !== initialLoad || view.session) {
      // Navigation may still be loading; startup must not cancel the person's selection.
    } else if (wanted) {
      await openSession(wanted).catch(() => {
        if (explicitHash) {
          missing();
        } else {
          try { localStorage.removeItem("umivo.lastSession"); } catch { /* ignore */ }
          clearSession(true);
        }
      });
    } else {
      clearSession(true);
    }
    // The overview makes the controls usable; a slow settings response must not reset them afterwards.
    const initialNotify = (await api(withCwd("/api/settings")).catch(() => ({ values: {} }))).values.notify;
    if (view.notify === undefined) view.notify = initialNotify;
    if (gitOauthError) {
      notice(`Git connection error: ${gitOauthError}`);
    } else if (gitConnectedProvider) {
      toast(`${gitConnectedProvider === "github" ? "GitHub" : "GitLab"} connected — choose a repository.`);
      void addProject(null, { initialTab: "remote", openProvider: openGitProvider });
    }
  } catch (err) {
    notice(err.message);
  }
  // the sidebar follows sessions working elsewhere: often while any works, rarely otherwise
  // (and, while one works, in a tab out of sight too: its end is what a notification says)
  let last = Date.now();
  setInterval(() => {
    const workingElsewhere = sessionGroups(view.overview).some((p) => p.sessions.some((s) => s.busy && s.id !== view.session));
    if (document.hidden && !workingElsewhere) return;
    if (!document.hidden && ($("sessions").contains(document.activeElement) || document.querySelector(".pop"))) return;
    if (!workingElsewhere && Date.now() - last < 20000) return;
    last = Date.now();
    loadOverview().catch(() => {});
  }, 3000);
})();
