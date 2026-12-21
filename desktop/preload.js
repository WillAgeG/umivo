// What the page cannot do by itself: ask the system for a folder, hear the application menu, raise a hand in the
// Dock when a turn ends in the background, show its own notice and come to the front when it is clicked, and
// know where a dropped file is. Everything else goes through the same local API the browser uses.
const { contextBridge, ipcRenderer, webUtils } = require("electron");

const subscribe = (channel, forward) => (listener) => {
  const handler = (_event, ...args) => forward(listener, ...args);
  ipcRenderer.on(channel, handler);
  return () => ipcRenderer.removeListener(channel, handler);
};

contextBridge.exposeInMainWorld("umivoDesktop", {
  platform: process.platform,
  pickFolder: () => ipcRenderer.invoke("pick-folder"),
  setShortcuts: (keys) => ipcRenderer.invoke("set-shortcuts", keys),
  saveAs: (name) => ipcRenderer.invoke("save-as", String(name || "")),
  restartService: () => ipcRenderer.invoke("restart-service"),
  getUpdateState: () => ipcRenderer.invoke("update-state"),
  checkUpdates: () => ipcRenderer.invoke("check-updates"),
  installUpdate: () => ipcRenderer.invoke("install-update"),
  skipUpdate: (version) => ipcRenderer.invoke("skip-update", version ? String(version) : ""),
  dismissUpdate: () => ipcRenderer.invoke("dismiss-update"),
  openUpdateDownload: () => ipcRenderer.invoke("open-update-download"),
  onUpdateState: subscribe("update-state", (listener, state) => listener(state)),
  saveUIState: (changes) => ipcRenderer.invoke("save-ui-state", changes),
  ackUIState: (changes) => ipcRenderer.invoke("ack-ui-state", changes),
  lastFolder: () => ipcRenderer.invoke("last-folder"),
  rememberFolder: (folder) => ipcRenderer.send("folder", folder === null ? null : String(folder)),
  attention: () => ipcRenderer.send("attention"),
  focus: () => ipcRenderer.send("focus"),
  notify: (title, body, id, look) => ipcRenderer.send("notify", String(title || ""), String(body || ""),
    String(id || ""), { ok: Boolean(look?.ok), dark: Boolean(look?.dark), lang: String(look?.lang || "") }),
  // a file dropped on the page or picked: its path on disk ("" for one that has none, such as pasted data)
  pathFor: (file) => { try { return webUtils.getPathForFile(file) || ""; } catch { return ""; } },
  thumbnailFor: async (file) => {
    try {
      const filePath = webUtils.getPathForFile(file);
      return filePath ? await ipcRenderer.invoke("file-thumbnail", filePath) : "";
    } catch { return ""; }
  },
  onCommand: subscribe("command", (listener, name, value) => listener(name, value)),
});
