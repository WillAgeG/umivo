// Secondary dialogs (cloud background tasks + SSH/folder sheet), loaded on demand.

export function openCloudTasksDialog(opts = {}, { openDialog, el, icon, iconBtn, api, cloudApi, view, updateCloudTasksBadge, modelNow, effortNow }) {
  return openDialog((box, done) => {
    const head = el("div", "ct-head");
    const heading = el("div", "ct-heading");
    const runtimeLine = el("div", "ct-runtime-line");
    runtimeLine.append(el("span", "ct-runtime-dot"), el("span", "", "Checking container isolation…"));
    heading.append(el("h2", "", "Cloud background tasks"), runtimeLine);
    const closeBtn = iconBtn("close", "Close", null, "pm-close", "");
    head.append(heading, closeBtn);

    const body = el("div", "ct-body");
    const compose = el("form", "ct-compose");

    const envSelect = el("select", "ct-select");
    const connectRepoBtn = el("button", "btn ct-connect-btn", "");
    connectRepoBtn.type = "button";
    connectRepoBtn.title = "Connect a new repository";
    if (icon) connectRepoBtn.append(icon("plus"));
    connectRepoBtn.append(el("span", "", "Repository"));
    connectRepoBtn.addEventListener("click", () => finish({ openCreateProjectRemote: true }));

    const envRow = el("div", "ct-env-row");
    envRow.append(envSelect, connectRepoBtn);
    const fEnv = el("div", "ct-field");
    fEnv.append(el("label", "ct-label", "Environment"), envRow);

    const promptIn = el("textarea", "ct-textarea");
    promptIn.placeholder = "Describe the task — the container will finish it in the background even if you close the tab or laptop.";
    promptIn.required = true;
    const fPrompt = el("div", "ct-field");
    fPrompt.append(el("label", "ct-label", "Task for the agent"), promptIn);

    const branchIn = el("input", "ct-input");
    branchIn.type = "text";
    branchIn.placeholder = "Auto: umivo/task-...";
    branchIn.spellcheck = false;
    const branchLabelRow = el("div", "ct-label-row");
    branchLabelRow.append(el("label", "ct-label", "Branch"), el("span", "ct-optional", "optional"));
    const fBranch = el("div", "ct-field");
    fBranch.append(branchLabelRow, branchIn);

    const toggles = el("div", "ct-toggles");
    const mkSwitch = (title, desc, checked) => {
      const row = el("div", "ct-toggle-row");
      const copy = el("div", "ct-toggle-copy");
      copy.append(el("span", "ct-toggle-title", title), el("span", "ct-toggle-desc", desc));
      const sw = el("button", "switch");
      sw.type = "button";
      sw.setAttribute("role", "switch");
      sw.setAttribute("aria-label", title);
      const set = (v) => { sw.setAttribute("aria-checked", v ? "true" : "false"); };
      const get = () => sw.getAttribute("aria-checked") === "true";
      set(Boolean(checked));
      const flip = () => set(!get());
      sw.addEventListener("click", (ev) => { ev.stopPropagation(); flip(); });
      row.addEventListener("click", flip);
      row.append(copy, sw);
      return { row, get, set };
    };
    const cAutoPr = mkSwitch("Create PR / MR", "Pushes the branch and opens a pull/merge request", true);
    const cTg = mkSwitch("Notify in Telegram", "Sends the summary and PR link via @umivoai", true);
    toggles.append(cAutoPr.row, cTg.row);

    const status = el("div", "ct-status");
    const setStatus = (msg, tone = "") => {
      status.textContent = msg || "";
      status.className = "ct-status" + (tone ? ` is-${tone}` : "");
    };

    const submitBar = el("div", "ct-submit-bar");
    const runBtn = el("button", "btn ink ct-run-btn", "");
    runBtn.type = "submit";
    if (icon) runBtn.append(icon("play"));
    runBtn.append(el("span", "", "Run in background"));
    submitBar.append(runBtn, status);

    compose.append(fEnv, fPrompt, fBranch, toggles, submitBar);

    const feed = el("div", "ct-feed");
    const feedHead = el("div", "ct-feed-head");
    const feedCount = el("span", "ct-feed-count", "");
    feedHead.append(el("span", "ct-feed-title", "Tasks"), feedCount);
    const tasksList = el("div", "ct-list");
    feed.append(feedHead, tasksList);

    body.append(compose, feed);

    let environments = [];
    let pollTimer = null;
    const finish = (val) => {
      if (pollTimer) { clearInterval(pollTimer); pollTimer = null; }
      done(val);
    };
    box.addEventListener("close", () => {
      if (pollTimer) { clearInterval(pollTimer); pollTimer = null; }
    }, { once: true });
    closeBtn.addEventListener("click", () => finish(null));

    const statusInfo = (st) => {
      if (st === "completed") return { cls: "is-ok", text: "Done" };
      if (st === "failed") return { cls: "is-err", text: "Failed" };
      if (st === "running") return { cls: "is-live", text: "Running" };
      if (st === "preparing") return { cls: "is-warn", text: "Preparing" };
      if (st === "queued") return { cls: "is-muted", text: "Queued" };
      return { cls: "is-muted", text: st || "—" };
    };

    const loadRuntime = async () => {
      try {
        const r = await fetch("/_umivo/runtime", { credentials: "same-origin" });
        if (!r.ok) return;
        const info = await r.json();
        runtimeLine.replaceChildren();
        const dot = el("span", "ct-runtime-dot is-ok");
        if (info.runtime === "docker" && info.limits) {
          const ram = Math.round((info.limits.memory_mb / 1024) * 10) / 10;
          runtimeLine.append(dot, el("span", "", `Docker · ${ram} GB RAM · ${info.limits.cpus} vCPU · dependency cache`));
        } else {
          runtimeLine.append(dot, el("span", "", "Isolated worker · protected from idle shutdown while running"));
        }
      } catch {
        runtimeLine.replaceChildren(el("span", "ct-runtime-dot"), el("span", "", "Umivo cloud worker"));
      }
    };

    const loadEnvs = async () => {
      try {
        const res = await cloudApi("/api/v1/cloud/environments");
        environments = Array.isArray(res.environments) ? res.environments : [];
        envSelect.replaceChildren();
        if (!environments.length) {
          const opt = el("option", "", "Connect a repository first");
          opt.value = "";
          envSelect.append(opt);
          runBtn.disabled = true;
          return;
        }
        runBtn.disabled = false;
        for (const e of environments) {
          const opt = el("option", "", `${e.name} — ${e.repo_full_name || e.repo_url} (${e.default_branch})`);
          opt.value = e.id;
          envSelect.append(opt);
        }
        if (opts.environmentId && environments.some((e) => e.id === opts.environmentId)) {
          envSelect.value = opts.environmentId;
        }
        const cur = environments.find((e) => e.id === envSelect.value) || environments[0];
        if (cur) {
          cAutoPr.set(Boolean(cur.auto_pr));
          cTg.set(cur.notify_telegram !== false);
        }
      } catch (err) {
        setStatus(err?.message || "Could not load environment presets.", "err");
      }
    };

    envSelect.addEventListener("change", () => {
      const cur = environments.find((e) => e.id === envSelect.value);
      if (cur) {
        cAutoPr.set(Boolean(cur.auto_pr));
        cTg.set(cur.notify_telegram !== false);
      }
    });

    const renderTasks = (tasks) => {
      tasksList.replaceChildren();
      const activeCnt = tasks.filter((t) => ["queued", "preparing", "running"].includes(t.status)).length;
      feedCount.textContent = !tasks.length
        ? "Empty"
        : activeCnt
        ? `${activeCnt} active · ${tasks.length} total`
        : `${tasks.length} total`;

      if (!tasks.length) {
        const empty = el("div", "ct-empty");
        empty.append(
          el("div", "ct-empty-title", "No background tasks yet"),
          el("div", "ct-empty-desc", "Start a task on the left — the container will build, edit and deliver the result."),
        );
        tasksList.append(empty);
        return;
      }

      for (const t of tasks) {
        const item = el("article", "ct-item");
        const st = statusInfo(t.status);
        item.dataset.status = t.status || "";

        const top = el("div", "ct-item-top");
        const stateEl = el("span", `ct-state ${st.cls}`);
        stateEl.append(el("span", "ct-state-dot"), el("span", "", st.text));
        const repoEl = el("span", "ct-item-repo", t.repo_full_name || "Cloud task");
        top.append(stateEl, repoEl);

        item.append(top, el("div", "ct-item-prompt", t.prompt || t.title || ""));

        if (t.branch_name || t.notified_at) {
          const metaRow = el("div", "ct-item-meta");
          if (t.branch_name) {
            const br = el("div", "ct-branch");
            if (icon) br.append(icon("branch"));
            br.append(el("span", "", t.branch_name));
            metaRow.append(br);
          }
          if (t.notified_at) {
            const tgNote = el("span", "ct-tg-sent");
            if (icon) tgNote.append(icon("check"));
            tgNote.append(el("span", "", "Telegram"));
            metaRow.append(tgNote);
          }
          item.append(metaRow);
        }

        if (t.status === "failed" && t.error_text) {
          item.append(el("div", "ct-item-err", t.error_text));
        } else if (t.summary) {
          item.append(el("div", "ct-item-summary", t.summary));
        }

        const acts = el("div", "ct-item-actions");
        if (t.session_id) {
          const openBtn = el("button", "btn ct-item-btn", "Open session");
          openBtn.type = "button";
          openBtn.addEventListener("click", () => finish({ openSessionId: t.session_id }));
          acts.append(openBtn);
        }
        if (t.pr_url) {
          const prLink = el("a", "btn ink ct-item-btn", "");
          prLink.href = t.pr_url;
          prLink.target = "_blank";
          prLink.rel = "noopener noreferrer";
          prLink.append(el("span", "", "Open PR / MR"));
          if (icon) prLink.append(icon("external"));
          acts.append(prLink);
        }
        if (acts.childNodes.length) item.append(acts);
        tasksList.append(item);
      }
    };

    const loadTasks = async () => {
      try {
        const res = await cloudApi("/api/v1/cloud/tasks");
        const tasks = Array.isArray(res.tasks) ? res.tasks : [];
        renderTasks(tasks);
        const runningCount = tasks.filter((t) => ["queued", "preparing", "running"].includes(t.status)).length;
        updateCloudTasksBadge(runningCount);
      } catch {
        // ignore transient poll error
      }
    };

    compose.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const envId = envSelect.value;
      const prompt = promptIn.value.trim();
      if (!envId) { setStatus("Select or connect a repository.", "err"); return; }
      if (!prompt) { promptIn.focus(); return; }
      runBtn.disabled = true;
      setStatus("Starting container…");
      try {
        await api("/api/cloud/tasks/launch", {
          environment_id: envId,
          prompt,
          branch_name: branchIn.value.trim(),
          auto_pr: cAutoPr.get(),
          notify_telegram: cTg.get(),
          model: (modelNow?.() || view.model || undefined),
          reasoning_effort: (effortNow?.() || view.effort || undefined),
        });
        promptIn.value = "";
        branchIn.value = "";
        setStatus("Task started in the background.", "ok");
        runBtn.disabled = false;
        await loadTasks();
      } catch (err) {
        runBtn.disabled = false;
        setStatus(err?.message || "Could not start background task.", "err");
      }
    });

    box.append(head, body);
    void loadRuntime();
    void loadEnvs();
    void loadTasks();
    pollTimer = setInterval(() => void loadTasks(), 4000);
  }, "cloud-tasks-modal");
}

// Text-match tiers, case-insensitive, no typo matching; null when nothing matches.
const scorePathMatch = (query, text) => {
  const boundary = (ch) => !ch || !/[a-z0-9]/.test(ch);
  const q = query.replace(/\\/g, "/").toLowerCase(), t = text.replace(/\\/g, "/").toLowerCase();
  if (!q) return null;
  if (q === t) return { tier: 0, offset: 0 };
  let best = null;
  for (let pos = 0; pos <= t.length - q.length;) {
    const found = t.indexOf(q, pos);
    if (found < 0) break;
    const before = found > 0 ? t[found - 1] : "";
    const after = t[found + q.length] || "";
    const starts = found === 0 || boundary(before), ends = boundary(after);
    const tier = starts && ends ? 1 : found === 0 ? 2 : starts ? 3 : 4;
    if (!best || tier < best.tier || (tier === best.tier && found < best.offset)) best = { tier, offset: found };
    pos = found + 1;
  }
  for (const word of t.split(/\s+/)) {
    let at = 0, ok = true;
    for (const letter of q) {
      at = word.indexOf(letter, at);
      if (at < 0) { ok = false; break; }
      at += 1;
    }
    if (ok) {
      const cand = { tier: 5, offset: word.indexOf(q[0]) };
      if (!best || cand.tier < best.tier || (cand.tier === best.tier && cand.offset < best.offset)) best = cand;
    }
  }
  return best;
};

const isOpenablePath = (q) => q.startsWith("/") || q.startsWith("~") || q.startsWith("\\\\")
  || /^[a-zA-Z]:[\\/]/.test(q);
const pathBasename = (p) => (p.replace(/[\\/]+$/, "").split(/[\\/]/).pop() || p);

export function openAddProjectSheet({ preferSsh = false } = {}, { openDialog, el, icon, api, desktop, view, sessionGroups, MOD }) {
  return openDialog((box, done) => {
    box.classList.add("add-project", "sheet");
    const projects = (sessionGroups(view.overview) || []).filter((p) => !p.missing && p.path);
    const sidebarHosts = [...new Set(projects.filter((p) => p.ssh).map((p) => p.path.split(":", 1)[0]))];
    const current = view.cwd && projects.find((p) => p.path === view.cwd);
    const addedHosts = [];                           // hosts added in this sheet
    const hosts = () => [...new Set([...sidebarHosts, ...addedHosts])];
    const parentDir = (p) => {
      const bare = p.replace(/[\\/]+$/, "");
      const cut = Math.max(bare.lastIndexOf("/"), bare.lastIndexOf("\\"));
      return cut <= 0 ? "/" : bare.slice(0, cut);
    };

    // ---- state ----
    let hostKey = current && current.ssh
      ? current.path.split(":", 1)[0]
      : (preferSsh && sidebarHosts.length ? sidebarHosts[0] : "local");
    let tab = "existing", busy = false, failure = "";
    let seq = 0;
    const homes = {};                                // one home per host, learned with a blank query
    const drafts = { existing: "", name: "" };       // the drafts belong to the tab, not the host
    let locationValue = "";                          // the new-folder location, per host (localStorage)
    const remembered = (key) => localStorage.getItem(`umivo.addproject.location.${key}`);
    const defaultLocation = (key) => {
      const rememberedLocation = remembered(key);
      if (rememberedLocation) return rememberedLocation;
      const recent = recentFor(key);
      return recent.length ? parentDir(recent[0]) : "~";
    };
    const shortPath = (p, home) => {
      const h = (home || "").replace(/\/$/, "") + "/";
      if (!home || p === home) return p === home ? "~" : p;   // the home itself is ~, unknown home stays full
      return p.startsWith(h) ? "~/" + p.slice(h.length) : p;
    };
    const hostHome = async (key) => {
      try {
        const answer = await api("/api/folders/search", key === "local" ? { query: "" } : { ssh: key, query: "" });
        homes[key] = answer.home;
        // rows and the location drawn before the home arrived show full paths: draw them again, shortened
        if (key === hostKey) { buildRows(); drawLocation(); }
      } catch { /* the home stays unknown: full paths show */ }
    };
    const recentFor = (key) => {
      if (key === "local") return projects.filter((p) => !p.ssh).map((p) => p.path);
      return projects.filter((p) => p.ssh && p.path.split(":", 1)[0] === key)
        .map((p) => p.path.split(":").slice(1).join(":"));
    };
    const hostLabel = (key) => key === "local" ? "This computer" : key;

    // ---- the frame ----
    const head = el("div", "sheet-head");
    const pill = el("button", "host-pill", "");
    pill.type = "button";
    const badge = () => el("span", "pill ssh-mark", "SSH");
    const drawPill = () => {
      pill.replaceChildren(icon(hostKey === "local" ? "monitor" : "folder"),
                           el("span", "host-name", hostLabel(hostKey)),
                           ...(hostKey === "local" ? [] : [badge()]),
                           icon("down"));
    };
    drawPill();
    head.append(el("h2", "", "Add project"), pill);

    const seg = el("div", "seg");
    const existingBtn = el("button", "on", "");
    existingBtn.append(icon("folder"), el("span", "", "Existing"));
    existingBtn.title = `${MOD}1`;
    const newBtn = el("button", "", "");
    newBtn.append(icon("folder-plus"), el("span", "", "New folder"));
    newBtn.title = `${MOD}2`;
    seg.append(existingBtn, newBtn);

    // ---- the Existing tab ----
    const existing = el("div", "sheet-tab");
    const searchRow = el("div", "search-row");
    const searchBox = el("div", "search-box");
    const searchInput = el("input");
    searchInput.type = "text";
    searchInput.autocomplete = "off";
    searchInput.spellcheck = false;
    searchInput.placeholder = "Search folders or enter a path";
    searchInput.setAttribute("aria-label", "Search folders");
    searchBox.append(icon("search"), searchInput);
    const browseBtn = el("button", "btn", "");
    browseBtn.append(icon("folderOpen"), el("span", "", "Browse"));
    browseBtn.title = "Open the system's folder window";
    browseBtn.addEventListener("click", () => {
      desktop.pickFolder().then(async (picked) => {
        if (!picked) return;
        try {
          finish((await api("/api/projects", { path: picked })).path);
        } catch (err) {
          failure = err.message || "Unable to add project";
          drawFooter();
        }
      });
    });
    searchRow.append(searchBox, browseBtn);
    const drawBrowse = () => {
      browseBtn.hidden = !(desktop && hostKey === "local");
    };
    drawBrowse();

    const listBox = el("div", "result-list");
    listBox.setAttribute("role", "listbox");
    existing.append(searchRow, listBox);

    // ---- the New folder tab ----
    const newFolder = el("div", "sheet-tab");
    newFolder.hidden = true;
    const nameField = el("div", "field");
    const nameInput = el("input");
    nameInput.type = "text";
    nameInput.autocomplete = "off";
    nameInput.spellcheck = false;
    nameInput.placeholder = "my-project";
    nameInput.setAttribute("aria-label", "Name");
    const nameError = el("div", "field-error");
    nameError.hidden = true;
    nameField.append(el("label", "", "Name"), nameInput, nameError);
    const locationField = el("div", "field");
    const locationBtn = el("button", "location-btn", "");
    locationBtn.type = "button";
    locationBtn.append(icon("folderOpen"), el("span", "location-value", ""));
    locationField.append(el("label", "", "Location"), locationBtn);
    newFolder.append(nameField, locationField);

    const validateName = (name) => {
      const trimmed = name.trim();
      if (!trimmed) return null;                     // a blank name shows no error, it just cannot be submitted
      if (trimmed === "." || trimmed === "..") return "Enter a folder name";
      if (/[\\/]/.test(trimmed)) return "Use a name without slashes";
      if (/^[A-Za-z]:/.test(trimmed)) return "Use a name without a drive letter";
      return null;
    };
    const destination = () => {
      const name = nameInput.value.trim();
      const error = validateName(name);
      return (name && !error) ? `${locationValue.replace(/[\\/]+$/, "")}/${name}` : locationValue;
    };
    const drawLocation = () => {   // shown with ~ once the home is known; created from the full path
      locationBtn.querySelector(".location-value").textContent = shortPath(destination(), homes[hostKey]);
    };
    const drawNameError = () => {
      const error = validateName(nameInput.value);
      nameError.textContent = error || "";
      nameError.hidden = !error;
    };
    nameInput.addEventListener("input", () => {
      drafts.name = nameInput.value;
      drawNameError();
      drawLocation();
      drawFooter();                                 // the Create button enables as the name becomes valid
    });

    // ---- the footer ----
    const foot = el("div", "sheet-foot");
    const failureLine = el("div", "failure", "");
    failureLine.hidden = true;
    const hints = el("div", "hints", "");
    const primary = el("button", "btn ink", "Open project");
    primary.type = "button";
    const drawFooter = () => {
      failureLine.textContent = failure;
      failureLine.hidden = !failure;
      hints.replaceChildren();
      const hint = (key, word) => {
        const piece = el("span", "hint", "");
        piece.append(el("kbd", "", key), el("span", "", word));
        hints.append(piece);
      };
      const rowCount = tab === "existing" ? listBox.querySelectorAll("button.result-row").length : 0;
      if (tab === "existing" && rowCount) hint("↑↓", "Move");
      hint(`${MOD} 1–2`, "Switch");
      if (tab === "existing") {
        primary.textContent = "Open project";
        primary.disabled = busy || activeRow() === null;
      } else {
        primary.textContent = "Create project";
        const name = nameInput.value.trim();
        primary.disabled = busy || !name || validateName(name) !== null;
      }
    };

    foot.append(failureLine, hints, primary);
    box.append(head, seg, existing, newFolder, foot);

    // ---- the host pill popover ----
    const pillPop = el("div", "pop host-pop");
    pillPop.hidden = true;
    const drawHostPop = (form = false) => {
      pillPop.replaceChildren();
      if (form) {
        const label = el("div", "sub", "SSH host");
        const input = el("input");
        input.type = "text";
        input.autocomplete = "off";
        input.spellcheck = false;
        input.placeholder = "my-server or user@192.168.1.10";
        input.setAttribute("aria-label", "SSH host");
        const hint = el("div", "hint", "An alias from ~/.ssh/config, or user@host. It must accept your SSH key "
          + "without a password prompt. Nothing is installed there.");
        const errorLine = el("div", "failure", "");
        errorLine.hidden = true;
        const row = el("div", "row");
        const cancel = el("button", "btn", "Cancel");
        cancel.type = "button";
        cancel.addEventListener("click", () => drawHostPop(false));
        const connect = el("button", "btn ink", "Connect");
        connect.type = "button";
        connect.addEventListener("click", async () => {
          const host = input.value.trim();
          if (!host) return;
          connect.disabled = true;
          connect.textContent = "Connecting…";
          try {
            await api("/api/folders/search", { ssh: host, query: "", warm: true });
            if (!addedHosts.includes(host)) addedHosts.push(host);
            setHost(host);
            closeHostPop();
            searchInput.focus();
          } catch (err) {
            errorLine.textContent = err.message || "The request failed.";
            errorLine.hidden = false;
            connect.disabled = false;
            connect.textContent = "Connect";
          }
        });
        input.addEventListener("keydown", (event) => {
          if (event.key === "Enter") { event.preventDefault(); connect.click(); }
        });
        row.append(cancel, connect);
        pillPop.append(label, input, hint, errorLine, row);
        setTimeout(() => input.focus());
      } else {
        const choice = (key, iconName, withBadge) => {
          const b = el("button", "host-choice", "");
          b.append(icon(iconName), el("span", "host-name", hostLabel(key)), ...(withBadge ? [badge()] : []),
                   ...(key === hostKey ? [icon("check")] : []));
          b.addEventListener("click", () => { setHost(key); closeHostPop(); });
          return b;
        };
        pillPop.append(choice("local", "monitor", false));
        for (const host of hosts()) pillPop.append(choice(host, "folder", true));
        pillPop.append(el("hr"));
        const add = el("button", "host-choice", "");
        add.append(icon("plus"), el("span", "host-name", "Add SSH host…"));
        add.addEventListener("click", () => drawHostPop(true));
        pillPop.append(add);
      }
    };
    const openHostPop = (form = false) => {
      drawHostPop(form);
      pillPop.hidden = false;
      const rect = pill.getBoundingClientRect();
      pillPop.style.top = `${rect.bottom + 4}px`;
      pillPop.style.left = `${Math.max(8, Math.min(rect.right - 260, window.innerWidth - 268))}px`;
    };
    const closeHostPop = () => { pillPop.hidden = true; };
    pill.addEventListener("click", () => (pillPop.hidden ? openHostPop() : closeHostPop()));
    box.append(pillPop);

    // ---- the Existing tab's rows ----
    let rows = [], active = -1, selectedId = null;
    const answer = { host: null, query: null, items: [], more: false, error: null };
    let debounceTimer = null;
    // a query is pending from the keystroke until the answer for exactly that query, on this host, arrives
    const isPending = () => {
      const trimmed = searchInput.value.trim();
      return Boolean(trimmed) && !(answer.host === hostKey && answer.query === trimmed);
    };
    const resultRow = (row) => {
      const b = el("button", "result-row", "");
      const body = el("span", "row-body", "");
      body.append(el("span", "row-title", row.title), el("span", "row-sub", row.subtitle || ""));
      const slot = el("span", "row-mark", "");
      b.append(icon(row.kind === "up" ? "up" : "folder"), body, slot);
      if (row.kind === "inside") {
        const chev = el("span", "row-chev", "›");
        chev.setAttribute("role", "button");
        chev.title = "Show its folders";
        chev.addEventListener("click", (event) => { event.stopPropagation(); enterFolder(row.id); });
        b.append(chev);
        b.addEventListener("dblclick", () => enterFolder(row.id));
      }
      b.addEventListener("click", (event) => {    // the single listener: the kind decides what a click does
        event.stopPropagation();
        if (row.kind === "up") {
          selectedId = null;
          searchInput.value = row.id;
          focusFolderField();
          listNow();
          return;
        }
        selectedId = row.id;
        active = rows.indexOf(row);
        drawRows();
      });
      return b;
    };
    const drawRows = () => {
      listBox.replaceChildren();
      const nodes = rows.map(resultRow);
      nodes.forEach((b, i) => {
        b.classList.toggle("on", i === active);
        const mark = b.querySelector(".row-mark");
        mark.textContent = i === active ? "↵" : "";
        if (i === active) b.querySelector(".row-body")?.after(mark);   // the ↵ sits before the ›
      });
      if (nodes.length) listBox.append(...nodes);
      if (!rows.length) {
        if (isPending()) listBox.append(spinnerNote());
        else listBox.append(el("div", "list-note", answer.error || (searchInput.value.trim()
          ? "No matching folders" : "No folders yet")));
      } else if (isOpenablePath(searchInput.value.trim()) && answer.more) {
        listBox.append(el("div", "list-note",
          "Only the first 500 folders are shown. Type more of the name to narrow them."));
      }
      drawFooter();
    };
    const spinnerNote = () => {
      const n = el("div", "list-note", "");
      n.append(el("span", "spinner", ""), el("span", "", "Searching…"));
      return n;
    };
    const activeRow = () => (active >= 0 && active < rows.length ? rows[active] : null);
    const recommendedPathMatchesQuery = (path, query) => {
      const q = query.trim().replace(/\\/g, "/").toLowerCase();
      const candidate = path.replace(/\\/g, "/").toLowerCase();
      if (["~", "~/"].includes(q)) return true;
      if (scorePathMatch(q, candidate)) return true;
      const compact = (s) => s.replace(/[^a-z0-9]/g, "");
      return Boolean(scorePathMatch(compact(q), compact(candidate)));
    };
    const parentOfField = (text, home) => {
      const bare = text.endsWith("/") ? text.slice(0, -1) : text;
      if (bare === "~") return home ? parentOfAbs(home) : "~/";
      if (bare.startsWith("~/")) {
        const inner = bare.slice(2);
        const cut = inner.lastIndexOf("/");
        if (cut <= 0) return "~/";
        return "~/" + inner.slice(0, cut) + "/";
      }
      const cut = bare.lastIndexOf("/");
      if (cut <= 0) return "/";
      return bare.slice(0, cut) + "/";
    };
    const parentOfAbs = (path) => {
      const cut = path.lastIndexOf("/");
      return cut <= 0 ? "/" : path.slice(0, cut) + "/";
    };
    const focusFolderField = () => {
      searchInput.focus();
      const end = searchInput.value.length;
      searchInput.setSelectionRange(end, end);
    };
    const listNow = () => {                           // a navigation move lists at once, with no debounce wait
      clearTimeout(debounceTimer);
      search();
    };
    const enterFolder = (path) => {
      selectedId = null;                           // every move clears the pick: the first row is active again
      searchInput.value = `${shortPath(path, homes[hostKey])}/`;
      focusFolderField();
      listNow();
    };
    const buildRows = () => {
      const query = searchInput.value;
      const trimmed = query.trim();
      const recent = recentFor(hostKey);
      const home = homes[hostKey];
      const seen = new Set();
      const out = [];
      const oneForm = (path) => {
        let p = String(path || "");
        if (home && (p === "~" || p.startsWith("~/"))) p = home.replace(/\/$/, "") + p.slice(1);
        if (p.endsWith("/") && p !== "/") p = p.slice(0, -1);
        return p;
      };
      const push = (id, title, subtitle, kind = "recent") => {
        if (seen.has(oneForm(id))) return;
        seen.add(oneForm(id));
        out.push({ id, title, subtitle, kind });
      };
      const addSuggestion = (path) => {
        push(path, pathBasename(path), shortPath(path, home));
      };
      const addInside = (path) => {
        push(path, pathBasename(path), shortPath(path, home), "inside");
      };
      if (!trimmed) {
        recent.forEach(addSuggestion);
      } else if (isOpenablePath(trimmed)) {
        const endsSlash = trimmed.endsWith("/") || trimmed === "~";
        push(trimmed, shortPath(trimmed, home), "Open this path", "path");   // always first, even when recent
        if (endsSlash) {
          const atHomeRoot = trimmed === "~" || trimmed === "~/";
          if (trimmed !== "/" && !(atHomeRoot && !home)) {
            push(parentOfField(trimmed, home), "..", "Up one level", "up");
          }
        }
        answer.items.forEach(addInside);
        recent.filter((p) => recommendedPathMatchesQuery(p, trimmed)).forEach(addSuggestion);
      } else {
        recent.filter((p) => recommendedPathMatchesQuery(p, trimmed)).forEach(addSuggestion);
        if (!answer.error) answer.items.forEach(addInside);
      }
      const isTypedPath = isOpenablePath(trimmed);
      rows = isTypedPath ? out : out.slice(0, 30);
      if (selectedId === null) active = rows.length ? 0 : -1;
      else {
        const at = rows.findIndex((r) => r.id === selectedId);
        active = at;
        if (at < 0) selectedId = null;
      }
      if (isPending() && selectedId === null && rows[0] && rows[0].id !== trimmed) active = -1;
      drawRows();
    };
    const search = async () => {
      const query = searchInput.value.trim();
      if (!query) return;                            // a blank query shows the recent folders only
      const myHost = hostKey, my = ++seq;
      buildRows();
      const body = myHost === "local" ? { query } : { ssh: myHost, query };
      try {
        const got = await api("/api/folders/search", body);
        if (my !== seq || myHost !== hostKey) return;   // a late answer for another host or query never shows
        answer.host = myHost;
        answer.query = query;
        answer.items = got.paths;
        answer.more = got.more;
        answer.error = null;
        homes[myHost] = got.home;
        buildRows();
      } catch (err) {
        if (my !== seq || myHost !== hostKey) return;
        answer.error = err.message || "The request failed.";
        buildRows();
      }
    };
    searchInput.addEventListener("input", () => {
      drafts.existing = searchInput.value;
      selectedId = null;                             // a new answer drops the old pick
      clearTimeout(debounceTimer);
      debounceTimer = setTimeout(search, 250);
      buildRows();                                   // rebuild at once with what is known
    });

    // ---- switching hosts and tabs ----
    const setHost = (key) => {
      if (key === hostKey) return;
      hostKey = key;
      drawPill();
      drawBrowse();
      locationValue = defaultLocation(key);
      drawLocation();
      selectedId = null;
      answer.host = null;
      answer.query = null;
      answer.items = [];
      answer.more = false;
      answer.error = null;
      seq += 1;
      buildRows();                                   // the drafts stay: the same query against the new host
      hostHome(key);
      if (searchInput.value.trim()) {
        clearTimeout(debounceTimer);
        debounceTimer = setTimeout(search, 250);
      }
    };
    const setTab = (next) => {
      tab = next;
      existingBtn.classList.toggle("on", tab === "existing");
      newBtn.classList.toggle("on", tab === "new");
      existing.hidden = tab !== "existing";
      newFolder.hidden = tab !== "new";
      if (tab === "existing") {
        searchInput.value = drafts.existing;
        searchInput.focus();
        buildRows();
      } else {
        nameInput.value = drafts.name || "";
        locationValue = locationValue || defaultLocation(hostKey);
        drawLocation();
        drawNameError();
        nameInput.focus();
      }
      drawFooter();
    };
    existingBtn.addEventListener("click", () => setTab("existing"));
    newBtn.addEventListener("click", () => setTab("new"));

    // ---- the Location popover ----
    const locPop = el("div", "pop location-pop");
    locPop.hidden = true;
    box.append(locPop);
    let locQuery = "", locError = null, locSeq = 0;
    const drawLocPop = () => {
      locPop.replaceChildren();
      const input = el("input");
      input.type = "text";
      input.autocomplete = "off";
      input.spellcheck = false;
      input.placeholder = "Search folders or enter a path";
      input.value = locQuery;
      input.setAttribute("aria-label", "Search folders");
      const list = el("div", "result-list", "");
      const pick = (path) => {
        locationValue = path;
        drawLocation();
        locPop.hidden = true;
      };
      const rebuild = (serverPaths, more = false) => {
        const recent = recentFor(hostKey);
        const trimmed = locQuery.trim();
        const home = homes[hostKey];
        const rows = [];
        const seen = new Set();
        const shownPath = (path) => shortPath(path, home);
        const push = (path, description) => {
          if (seen.has(shownPath(path))) return;      // dedupe on the path as it is shown
          seen.add(shownPath(path));
          rows.push({ path, description });
        };
        const suggestions = [locationValue, ...recent.map(parentDir),
                             "~/dev", "~/Developer", "~/src", "~/projects", "~/workspace", "~"];
        if (isOpenablePath(trimmed)) push(trimmed, "Use this folder");
        for (const s of suggestions) if (!trimmed || recommendedPathMatchesQuery(s, trimmed)) push(s, "");
        for (const p of serverPaths) push(p, "");
        list.replaceChildren();
        if (desktop && hostKey === "local") {
          const browse = el("button", "host-choice", "");
          browse.append(icon("folderOpen"), el("span", "host-name", "Browse…"));
          browse.addEventListener("click", () => {
            desktop.pickFolder().then((picked) => { if (picked) pick(picked); });
          });
          list.append(browse);
        }
        const folderRows = rows.slice(0, isOpenablePath(trimmed) ? rows.length : 30).map((r) => {
          const b = el("button", "host-choice", "");
          b.append(icon("folder"), el("span", "host-name", shownPath(r.path)),
                   ...(r.description ? [el("span", "row-sub", r.description)] : []),
                   ...(shownPath(r.path) === shownPath(locationValue) ? [icon("check")] : []));
          if (r.path.startsWith("/") || r.path.startsWith("~")) {
            const chev = el("span", "row-chev", "›");
            chev.setAttribute("role", "button");
            chev.title = "Show its folders";
            chev.addEventListener("click", (event) => {
              event.stopPropagation();
              locQuery = `${r.path.replace(/\/$/, "")}/`;
              input.value = locQuery;
              input.dispatchEvent(new Event("input"));
            });
            b.append(chev);
          }
          b.addEventListener("click", () => pick(r.path));
          return b;
        });
        if (folderRows.length) list.append(...folderRows);
        else list.append(el("div", "list-note", locError || (trimmed ? "No matching folders" : "")));
        if (isOpenablePath(trimmed) && more) {
          list.append(el("div", "list-note",
            "Only the first 500 folders are shown. Type more of the name to narrow them."));
        }
      };
      let locTimer = null;
      input.addEventListener("keydown", (event) => {
        if (event.key === "Enter") {
          event.preventDefault();
          const first = list.querySelector("button.host-choice");
          if (first) first.click();
        }
      });
      input.addEventListener("input", () => {
        locQuery = input.value;
        clearTimeout(locTimer);
        locTimer = setTimeout(async () => {
          const my = ++locSeq, myHost = hostKey;
          locError = null;
          try {
            const body = myHost === "local" ? { query: locQuery } : { ssh: myHost, query: locQuery };
            const got = await api("/api/folders/search", body);
            if (my !== locSeq || myHost !== hostKey) return;
            homes[myHost] = got.home;
            rebuild(got.paths, got.more);
          } catch (err) {
            if (my !== locSeq || myHost !== hostKey) return;
            locError = err.message;
            list.replaceChildren(el("div", "list-note error", locError));
          }
        }, 250);
      });
      rebuild([]);
      locPop.append(input, list);
      setTimeout(() => input.focus());
    };
    locationBtn.addEventListener("click", () => {
      if (!locPop.hidden) { locPop.hidden = true; return; }
      locQuery = "";
      drawLocPop();
      locPop.hidden = false;
      const rect = locationBtn.getBoundingClientRect();
      locPop.style.top = `${rect.bottom + 4}px`;
      locPop.style.left = `${rect.left}px`;
      locPop.style.width = `${Math.max(300, rect.width)}px`;
    });

    // ---- the primary actions ----
    const submit = async () => {
      if (busy) return;
      busy = true;
      failure = "";
      drawFooter();
      try {
        let path = null;
        if (tab === "existing") {
          const row = activeRow();
          if (!row) return;
          const host = hostKey === "local" ? "" : hostKey;
          const added = await api("/api/projects", host ? { ssh: `${host}:${row.id}` } : { path: row.id });
          path = added.path;
        } else {
          const name = nameInput.value.trim();
          const host = hostKey === "local" ? "" : hostKey;
          const created = await api("/api/folders/create", host
            ? { ssh: host, parent: locationValue, name } : { parent: locationValue, name });
          const added = await api("/api/projects", host ? { ssh: `${host}:${created.path}` } : { path: created.path });
          path = added.path;
          localStorage.setItem(`umivo.addproject.location.${hostKey}`, locationValue);
        }
        finish(path);
      } catch (err) {
        failure = /does not exist/.test(err.message || "") ? "Folder not found"
          : (err.message || "Unable to add project");
        drawFooter();
      } finally {
        busy = false;
        drawFooter();
      }
    };
    primary.addEventListener("click", submit);

    // ---- keys ----
    box.onkeydown = (event) => {
      if (event.metaKey || event.ctrlKey) {
        if (event.key === "1") { event.preventDefault(); setTab("existing"); return; }
        if (event.key === "2") { event.preventDefault(); setTab("new"); return; }
        return;
      }
      if (event.key === "Escape") {
        if (!pillPop.hidden) { event.preventDefault(); closeHostPop(); return; }
        if (!locPop.hidden) { event.preventDefault(); locPop.hidden = true; return; }
        return;                                      // the dialog's own Escape closes the sheet
      }
      const onButton = ["BUTTON", "A", "SUMMARY"].includes(event.target.tagName)
        || event.target.closest?.("button");
      if (onButton) return;                          // buttons keep their own Enter
      if (event.key === "Enter") {
        if (event.target === pillPop.querySelector("input")) return;
        if (event.target === locPop.querySelector("input")) return;
        event.preventDefault();
        const row = activeRow();
        if (row && row.kind === "up" && tab === "existing") {
          selectedId = null;
          searchInput.value = row.id;               // Enter on ".." goes up, as a click does
          focusFolderField();
          listNow();
          return;
        }
        if (!primary.disabled) submit();
        return;
      }
      if (event.key === "ArrowRight" && tab === "existing" && event.target === searchInput
          && event.target.selectionStart === event.target.value.length) {
        const row = activeRow();
        if (row && row.kind === "inside") { event.preventDefault(); enterFolder(row.id); }
        return;
      }
      if ((event.key === "ArrowDown" || event.key === "ArrowUp") && tab === "existing"
          && event.target === searchInput) {
        event.preventDefault();
        const list = [...listBox.querySelectorAll("button.result-row")];
        if (!list.length) return;
        active = Math.max(0, Math.min(list.length - 1, active + (event.key === "ArrowDown" ? 1 : -1)));
        selectedId = rows[active].id;
        drawRows();
        listBox.querySelectorAll("button.result-row")[active]?.scrollIntoView({ block: "nearest" });
      }
    };

    // ---- close ----
    const away = (event) => {
      if (!pillPop.hidden && !pillPop.contains(event.target) && !pill.contains(event.target)) closeHostPop();
      if (!locPop.hidden && !locPop.contains(event.target) && !locationBtn.contains(event.target)) locPop.hidden = true;
    };
    document.addEventListener("pointerdown", away, true);
    const cleanup = () => document.removeEventListener("pointerdown", away, true);
    box.addEventListener("close", cleanup, { once: true });
    const finish = (value) => { cleanup(); done(value); };

    // ---- open ----
    setTab("existing");
    locationValue = defaultLocation(hostKey);
    drawLocation();
    drawFooter();
    hostHome(hostKey);
    if (preferSsh && hostKey === "local") {
      setTimeout(() => openHostPop(true));
    } else if (searchInput.value.trim()) {
      clearTimeout(debounceTimer);
      debounceTimer = setTimeout(search, 250);
    }
  }, "add-project sheet");
}
