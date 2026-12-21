// Human-operated workbench. Nothing here runs an agent turn or silently adds text to the model's context.
"use strict";
(() => {
  const sections = [["files", "Files", "文件"], ["git", "Git", "Git"], ["jobs", "Jobs", "任务"],
    ["terminal", "Terminal", "终端"], ["preview", "Web preview", "网页预览"], ["tasks", "Activity", "活动"],
    ["workspaces", "Workspaces", "工作空间"],
    ["usage", "Usage", "用量"], ["trash", "Trash", "废纸篓"],
    ["skills", "Skills", "技能管理"], ["appearance", "Appearance", "外观"],
    ["health", "About", "关于"], ["compaction", "Context", "上下文"], ["shortcuts", "Shortcuts", "快捷键"]];
  const prefs = recall("umivo.appearance", { language: "ru", languageChosen: false, font: "system", size: 14, density: "comfortable" });
  if (!prefs.languageChosen) prefs.language = window.umivoDetectLanguage?.() || "ru";
  // The active language may change after the startup preferences were loaded.
  const tr = (en, zh, ru) => document.documentElement.lang === "zh-CN" ? zh || en
    : document.documentElement.lang === "ru-RU" ? ru || window.umivoTranslate?.(en) || en : en;
  const label = (key) => { const s = sections.find((s) => s[0] === key); return tr(s[1], s[2]); };
  const defaultKeys = { new: "Mod+N", switcher: "Mod+K", settings: "Mod+,", sidebar: "Mod+B",
    files: "Alt+1", git: "Alt+2", jobs: "Alt+3", terminal: "Mod+J", tasks: "Alt+4", health: "Alt+5",
    panel: "Mod+Alt+B" };
  let recordingKey = false, stopKeyCapture = null;
  const syncKeys = () => {
    const saved = recall("umivo.keybindings", {});
    const keys = { ...defaultKeys, ...saved };
    desktop?.setShortcuts?.(keys).catch(() => toast("Native shortcut settings could not be updated."));
    const hint = $("new").querySelector("kbd");
    if (hint) {
      const shown = !desktop && !saved.new ? "Shift+Mod+O" : keys.new;
      hint.textContent = shown.replace("Shift+", "⇧").replace("Mod+", MOD);
    }
  };
  let selected = "files";
  let jobsLive = null, usageLive = null;   // single shared listeners per live panel, never one per open
  addEventListener("umivo-changes", () => {
    const live = jobsLive;
    if (!live) return;
    if (!active(live.body)) { if (jobsLive === live) jobsLive = null; return; }
    live.load(true).then(live.sync).catch(() => {});
  });
  addEventListener("umivo-limits", () => {
    const live = usageLive;
    if (!live) return;
    if (!live.body.isConnected) { if (usageLive === live) usageLive = null; return; }
    if (active(live.body)) live.update();
  });
  // a commit message being written outlives the Git panel being drawn again (a stage, an unstage, a refresh), one per
  // repository; it is let go once committed
  const commitDrafts = new Map();
  const filesAt = new Map();                          // the Files list's folder and options, per conversation
  // pages of the settings window (the workbench draws them there) and the settings tab each is on
  const settingsTab = { workspaces: "workspaces", usage: "usage", trash: "trash",
    skills: "skills", appearance: "appearance", health: "about", compaction: "context", shortcuts: "shortcuts" };
  const button = (text, run, cls = "") => {
    const node = el("button", "btn " + cls, text);
    node.type = "button";
    node.addEventListener("click", guard(async () => {
      node.disabled = true;
      try { await run(); } finally { node.disabled = false; }
    }));
    return node;
  };
  const text = (value, cls = "lede") => el("p", cls, value);
  // a settings page's pieces: a heading with tools beside it, a box, a box with its unit, a value read out
  const heading = (title, ...tools) => {
    const node = el("div", "section-head"), box = el("span", "section-tools");
    box.append(...tools);
    node.append(el("h3", "", title), box);
    return node;
  };
  const textBox = (value = "", type = "text", placeholder = "") => {
    const node = el("input");
    node.type = type;
    node.value = value ?? "";
    node.placeholder = placeholder;
    node.spellcheck = false;
    return node;
  };
  const iconButton = (glyph, title, run, cls = "") => {
    const node = el("button", `icon ${cls}`.trim());
    node.type = "button";
    node.append(icon(glyph));
    node.title = title;
    node.setAttribute("aria-label", title);
    node.addEventListener("click", guard(async () => {
      node.disabled = true;
      try { await run(); } finally { node.disabled = false; }
    }));
    return node;
  };
  const unit = (node, word) => { const box = el("span", "unit"); box.append(node, word); return box; };
  const value = (words) => el("span", "value", words);
  const actions = (note, ...buttons) => {
    const box = el("div", "settings-actions");
    if (note) box.append(el("span", "note", note));
    box.append(...buttons);
    return box;
  };
  const disclosure = (title, ...content) => {
    const box = el("details", "more-settings"), summary = el("summary");
    summary.append(icon("chev"), title);
    box.append(summary, ...content);
    return box;
  };
  // a shortcut as the system writes it: ⌥⌘B on a Mac, Ctrl+Alt+B elsewhere
  const pretty = (combo) => {
    const parts = combo.split("+"), key = parts.pop();
    if (MOD !== "⌘") return [...parts.map((p) => (p === "Mod" ? "Ctrl" : p)), key].join("+");
    return ["Alt", "Shift", "Mod"].filter((m) => parts.includes(m))
      .map((m) => ({ Alt: "⌥", Shift: "⇧", Mod: "⌘" })[m]).join("") + key;
  };
  const row = (...nodes) => { const n = el("div", "wb-row"); n.append(...nodes); return n; };
  const field = (title, value = "", type = "text") => {
    const wrap = el("label", "wb-field");
    const input = el(type === "textarea" ? "textarea" : "input");
    if (type !== "textarea") input.type = type;
    input.value = value;
    input.spellcheck = false;
    wrap.append(el("span", "", title), input);
    return { wrap, input };
  };
  const select = (options, value, change) => {
    const node = el("select");
    for (const [v, name] of options) { const opt = el("option", "", name); opt.value = v; node.append(opt); }
    node.value = value;
    if (change) node.addEventListener("change", () => change(node.value));
    return node;
  };
  const request = (name, data = {}, sid = view.session) => {
    const query = new URLSearchParams({ ...(sid ? { session: sid } : {}), ...data });
    return api(`/api/workbench/${name}?${query}`);
  };
  const post = async (name, data = {}, sid = view.session) => {
    const result = await api(`/api/workbench/${name}`, { session: sid, ...data });
    // Saving stays independent of the network, whichever editor submitted the connection.
    if (name === "connection" && result.check_required) checkConnection(result.id, sid, true);
    if (name === "connection" && data.operation === "delete") connectionChecks.delete(data.id);
    return result;
  };
  const connectionChecks = new Map();
  // the saved model list a connection is being edited to: ticking a checklist row edits only this map, so the
  // page is not redrawn (focus and scroll stay) and drafts of other connections are never touched
  const modelListDrafts = new Map();
  const updateConnectionChecks = () => document.querySelectorAll("[data-connection-check]")
    .forEach((node) => node.updateCheck());
  const discoveryMessage = (error) => {
    const messages = {
      discovery_unauthorized: "认证失败（HTTP 401），请检查 API 密钥或重新登录。",
      discovery_forbidden: "访问被拒绝（HTTP 403），请检查凭据权限。",
      discovery_unsupported: "未找到模型列表接口或接口不受支持，请检查地址；仍可手动填写模型 ID。",
      discovery_timeout: "连接检查超时，可稍后重试。",
      discovery_credentials: "凭据不可用，请检查密钥变量或重新登录。",
      discovery_signin: "无法刷新登录，请检查网络或重新登录。",
      discovery_network: "无法访问服务，请检查地址、网络和 TLS 证书。",
      discovery_unknown: "无法加载模型列表，服务可能不支持此功能；仍可手动填写模型 ID。",
    };
    return tr(error.message, messages[error.code]);
  };
  const checkConnection = (id, sid, force = false) => {
    const previous = connectionChecks.get(id);
    if (previous && !force) return previous.promise;
    const check = { pending: true, models: null, error: null };
    connectionChecks.set(id, check);
    check.promise = (async () => {
      let timer;
      try {
        // Bound what the person waits for even during DNS resolution or a sign-in refresh.
        const got = await Promise.race([post("connection-models", { id }, sid), new Promise((resolve, reject) => {
          timer = setTimeout(() => reject(Object.assign(new Error("Connection check timed out. Try again later."),
            { code: "discovery_timeout" })), 5000);
        })]);
        check.models = got.models;
        check.metadata = got.metadata;
      } catch (error) { check.error = error; }
      finally {
        clearTimeout(timer);
        check.pending = false;
        // A newer save owns the status; late results from an older address or key must not repaint it.
        if (connectionChecks.get(id) === check) updateConnectionChecks();
      }
      return check;
    })();
    updateConnectionChecks();
    return check.promise;
  };
  const connectionCheckCard = (id, sid, current = () => true, changed = () => {}) => {
    const status = el("span", "connection-check-status");
    status.setAttribute("role", "status");
    const retry = button(tr("Check again", "重新检查"), () => checkConnection(id, sid, true));
    const node = card(tr("Connection check", "连接检查"), "", retry);
    node.classList.add("connection-check");
    node.dataset.connectionCheck = id;
    node.querySelector(".what").append(status);
    let rendered = null, pending;
    node.updateCheck = () => {
      node.hidden = !current();
      if (node.hidden) return;
      const check = connectionChecks.get(id);
      retry.disabled = Boolean(check?.pending);
      retry.textContent = check ? tr("Check again", "重新检查") : tr("Check connection", "检查连接");
      status.textContent = !check ? tr("Lists models using the saved address and credentials.",
        "使用已保存的地址和凭据获取模型列表。") : tr("Saved · ", "已保存 · ") + (check.pending
        ? tr("Checking connection…", "正在检查连接…") : check.error ? discoveryMessage(check.error)
          : check.models?.length ? tr(`${check.models.length} models found.`, `已获取 ${check.models.length} 个模型。`)
            : tr("No models listed; a model ID can still be entered manually.", "未返回模型，仍可手动填写模型 ID。"));
      if (active(node) && (rendered !== check || pending !== check?.pending)) {
        rendered = check; pending = check?.pending; changed(check);
      }
    };
    node.updateCheck();
    queueMicrotask(() => { if (active(node)) node.updateCheck(); });
    return node;
  };
  const danger = (title, detail, action = "Continue") => confirmDialog(title, detail, action, { danger: true });
  const defaultBadge = () => {
    const badge = el("span", "svc-default");
    badge.append(icon("check"), el("span", "", tr("Default", "默认")));
    badge.title = tr("New conversations use this connection", "新会话使用这个连接");
    return badge;
  };
  const deleteConnectionButton = (id, after, cls) => button(tr("Delete connection", "删除连接"), async () => {
    if (!await danger(tr("Delete connection?", "删除连接？"), tr(
      "Only this saved connection is removed. Existing conversations and saved keys are kept.",
      "仅删除此连接配置；已有会话和已保存的密钥会保留。"), tr("Delete connection", "删除连接"))) return;
    await post("connection", { operation: "delete", id, confirm: true });
    await after();
  }, cls);
  // Settings overlays a still-usable drawer; each surface owns its attached body independently.
  const active = (body) => body.isConnected
    && (!body.closest("dialog") || body.closest("dialog").open)
    && (!body.closest("#drawer") || !$("drawer").hidden);
  const size = (n) => n >= 1e9 ? `${(n / 1e9).toFixed(2)} GB` : fileSize(n || 0);
  const newSession = async () => { await ensureSession(); return Boolean(view.session); };
  const explainFolder = (body) => body.append(panelEmpty("folder", tr("No conversation yet", "还没有会话"), tr(
    "A conversation's files, Git and preview show here. Starting one does not call a model.",
    "会话的文件、Git 与预览会显示在这里。新建会话不会调用模型。"), button(tr("Start a conversation", "新建会话"),
    async () => { if (await newSession()) open(selected); }, "ink")));
  function feedback(path, lines = "", line = "") {
    guard(async () => {
      const quote = (line || window.getSelection()?.toString() || "").slice(0, 4000);
      const note = await askText(tr("Review feedback", "评审反馈"), tr(
        "Describe the change you want. It will be added to your draft, not sent automatically.",
        "描述需要修改的内容。反馈会加入草稿，不会自动发送给模型。"));
      if (!note) return;
      const reference = `${path}${lines ? ":" + lines : ""}`;
      putInInput(`Review: ${reference}\n${quote ? "```\n" + quote + "\n```\n" : ""}${note}`);
      keepDraft(); saveDrafts(); input.focus();
      toast(tr("Feedback added to draft", "反馈已加入草稿"));
    })();
  }
  async function editor(path = ".", line = 1, sid = view.session) {
    await post("editor", { path, line, editor: recall("umivo.editor", "code") }, sid);
  }
  async function saveAs(path, sid) {
    const name = baseName(path);
    const destination = desktop?.saveAs ? await desktop.saveAs(name) : await askText("Save a copy",
      "Absolute destination path, including the new name. Existing files are never overwritten.");
    if (destination) { await post("save-as", { path, destination }, sid); toast("Copy saved"); }
  }
  // where Models is: a connection open, adding one, or one's advanced settings; forgotten when Settings opens
  const modelsView = {};
  let settingsHost = null, settingsKey = "";
  // A page of the settings window, drawn into *host*; open() of the same page later draws it there again.
  async function render(key, host, options = {}) {
    settingsHost = host; settingsKey = key;
    const body = el("div", "workbench");
    body.dataset.section = key;
    host.replaceChildren(body);
    body.append(text(tr("Loading…", "加载中…")));
    try {
      await panels[key](body, view.session, options);
    } catch (error) {
      if (active(body)) body.replaceChildren(text(error.message, "wb-error"),
        button(tr("Try again", "重试"), () => render(key, host, options)));
    }
  }
  async function open(key = selected) {
    if (key === "terminal") { window.umivoPanels?.terminal.toggle(); return; }
    if (settingsTab[key]) {
      if (settingsHost?.isConnected && settingsHost.closest("dialog")?.open && settingsKey === key) {
        return render(key, settingsHost);
      }
      openSettings(settingsTab[key]);                 // not awaited: it settles when the window closes
      return;
    }
    if (!sections.some((s) => s[0] === key)) return;
    selected = key;
    const sid = view.session;
    const body = el("div", "workbench");
    body.dataset.section = key;
    openDrawer("workbench", label(key), [iconButton("refresh", tr("Refresh", "刷新"), () => open(key), "refresh")],
      [body]);
    if (["files", "git", "jobs", "preview"].includes(key) && !sid) { explainFolder(body); return; }
    body.append(text(tr("Loading…", "加载中…")));
    try {
      await panels[key](body, sid);
    } catch (error) {
      if (active(body)) body.replaceChildren(text(error.message, "wb-error"),
        button(tr("Try again", "重试"), () => open(key)));
    }
  }
  // How much of each plan is left, for the services that report it (/api/workbench/limits). Every service is drawn
  // the same way from the same shape; one that needs a program this machine lacks says which.
  function planLimits(items, again) {
    const box = el("div", "usage-limits");
    const qf = window.umivoQuotaFmt || {};
    const tLive = (s) => window.umivoTranslate?.(s) || s;
    const until = (t) => (qf.resetsIn ? tLive(qf.resetsIn(t)) : "");
    const name = (w) => tLive(qf.limitName ? qf.limitName(w) : "Limit");
    const shortDate = (iso) => (qf.formatRenewalShortDate ? qf.formatRenewalShortDate(iso) : "");
    const rubFmt = (kopeks) => (qf.formatRubKopeks ? qf.formatRubKopeks(kopeks) : "");
    const doubleSchedule = (qd) => (qf.formatUmivoDoubleSchedule ? qf.formatUmivoDoubleSchedule(qd, false) : "");
    for (const item of items) {
      const group = el("div", "usage-limit-group"), head = el("div", "usage-limit-head");
      head.append(el("b", "", item.name));
      if (item.plan) head.append(el("span", "plan", item.plan));
      const activeMult = Number(item.active_multiplier || 1);
      if (activeMult > 1) {
        const untilDate = item.boost_until ? shortDate(item.boost_until) : "";
        const until = untilDate ? tr(` until\u00A0${untilDate}`, ` 至\u00A0${untilDate}`, ` до\u00A0${untilDate}`) : "";
        head.append(el("span", "plan-boost", `×${activeMult}${until}`));
      }
      group.append(head);
      if (item.state === "ok") {
        let minLeft = 100;
        for (const w of item.windows) {
          const left = Math.round(100 - w.used_percent), row = el("div", "usage-limit"), what = el("div", "what");
          if (left < minLeft) minLeft = left;
          what.append(el("b", "", name(w)), el("span", "", w.resets_at ? until(w.resets_at) : ""));
          const ring = el("span", "ring" + (left <= 10 ? " low" : ""));
          ring.style.setProperty("--left", String(left));
          ring.setAttribute("aria-hidden", "true");
          row.append(what, el("span", "left", tr(`${left}% left`, `剩余 ${left}%`)), ring);
          group.append(row);
        }
        const isUmivoItem = item.id === "umivo" || item.service === "Umivo";
        const qd = item.quota_double;
        const isFree = item.plan_code === "free";
        if (isUmivoItem && minLeft <= 20 && (qd?.eligible || isFree)) {
          const bar = el("div", "usage-limit-double" + (minLeft === 0 ? " is-exhausted" : ""));
          const copy = el("div", "usage-limit-double-copy");
          const cta = el("a", "btn ink usage-limit-double-btn");
          cta.target = "_blank";
          cta.rel = "noopener noreferrer";
          cta.addEventListener("click", () => { window.umivoLimitsCache?.markPendingReturn?.(); });
          if (qd?.eligible) {
            const mult = Number(qd.next_multiplier || 2);
            const price = rubFmt(qd.price_kopeks);
            const base = window.umivoCloud ? "/account/" : (item.manage || "https://umivo.pro/account/");
            copy.append(
              el("b", "", minLeft === 0
                ? tr(`Limit reached — boost to ×${mult}`, `额度已用完 — 提升至 ×${mult}`, `Лимит исчерпан — подключите ×${mult}`)
                : tr(`Running low (${minLeft}% left)`, `额度即将用完（剩余 ${minLeft}%）`, `Лимит заканчивается (осталось ${minLeft}%)`)),
              el("span", "", doubleSchedule(qd))
            );
            cta.href = `${String(base).replace(/\/?$/, "/")}?double=1`;
            const actionLabel = mult === 2
              ? tr("Double limit ×2", "额度翻倍 ×2", "Удвоить лимит ×2")
              : tr(`Boost to ×${mult}`, `提升至 ×${mult}`, `Увеличить до ×${mult}`);
            cta.textContent = `${actionLabel}${price ? ` — ${price}` : ""}`;
          } else {
            const plusPrice = rubFmt(item.upgrade_price_kopeks || 49000);
            copy.append(
              el("b", "", minLeft === 0
                ? tr("Free limit reached", "免费额度已用完", "Бесплатный лимит исчерпан")
                : tr(`Free limit running low (${minLeft}% left)`, `免费额度即将用完（剩余 ${minLeft}%）`, `Бесплатный лимит заканчивается (осталось ${minLeft}%)`)),
              el("span", "", tr(
                "Upgrade to Umivo Plus for all 3 models and much higher limits.",
                "升级到 Umivo Plus，解锁全部 3 款模型和更高额度。",
                "Перейдите на Umivo Plus — все 3 модели и кратно больше квот."
              ))
            );
            cta.href = window.umivoCloud ? "/subscriptions/" : "https://umivo.pro/subscriptions/";
            cta.textContent = tr(`Upgrade to Plus — ${plusPrice}`, `升级到 Plus — ${plusPrice}`, `Перейти на Plus — ${plusPrice}`);
          }
          bar.append(copy, cta);
          group.append(bar);
        }
      } else {
        const missing = item.state === "missing", hint = el("div", "usage-limit-hint");
        const isUmivoItem = item.id === "umivo";
        hint.append(text(missing ? tr(`${item.name} reports what is left of a plan only through the ${item.source}, `
          + "which is not installed on this computer. Install it and sign in to see your limits here.",
          `${item.name} 只通过 ${item.source} 提供订阅的剩余额度，而这台电脑尚未安装。安装并登录后即可在这里查看。`)
          : item.state === "signed_out"
            ? (isUmivoItem
              ? tr("Sign in to your Umivo account to see 5h and 7d quota limits.",
                "登录 Umivo 账号即可查看 5 小时和 7 天额度。")
              : tr(`The ${item.source} is installed but not signed in.`,
                `${item.source} 已安装但尚未登录。`))
            : (isUmivoItem
              ? tr("Umivo could not report your limits.", "Umivo 未能返回额度。")
              : tr(`The ${item.source} could not report your limits.`, `${item.source} 未能返回额度。`))
              + (item.detail ? ` ${item.detail}` : "")));
        const steps = el("div", "steps");
        if (isUmivoItem && item.state === "signed_out") {
          steps.append(button(tr("Sign in to Umivo", "登录 Umivo"), () => openSettings("account", "umivo"), "ink"));
        }
        for (const command of missing ? [item.install, item.login] : [item.login]) {
          if (command) steps.append(el("code", "", command));
        }
        if (missing && item.can_install) {
          steps.append(button(tr("Install Codex CLI…", "安装 Codex CLI…"), async () => {
            // the button only asks; what will run is spelled out, and nothing runs until the person agrees
            const yes = await confirmDialog(tr("Install the Codex CLI?", "安装 Codex CLI？"),
              tr(`Umivo will run “${item.install}” on this computer. That downloads OpenAI's Codex command-line `
                + "program from the npm registry and installs it for your user account, next to your other global "
                + "npm programs. Nothing else is changed, and Umivo does not read Codex's sign-in. Afterwards, "
                + `run “${item.login}” in a terminal to sign in. You can remove it later with `
                + "“npm uninstall -g @openai/codex”.",
              `Umivo 将在这台电脑上运行“${item.install}”：从 npm 仓库下载 OpenAI 的 Codex 命令行程序，并安装到`
                + "你的用户账号下（与其他全局 npm 程序放在一起）。不会改动其他内容，Umivo 也不会读取 Codex 的登录"
                + `信息。安装后请在终端运行“${item.login}”登录。之后可用“npm uninstall -g @openai/codex”卸载。`),
              tr("Install", "安装"));
            if (!yes) return;
            const done = await post("limits-install", { service: item.id, confirm: true });
            if (!done.ok) toast(tr("Codex CLI was not installed.", "Codex CLI 未能安装。")
              + (done.detail ? ` ${done.detail}` : ""));
            await again();
          }, "ink"));
        }
        steps.append(button(tr("Check again", "重新检查"), again));
        hint.append(steps);
        group.append(hint);
      }
      const foot = el("p", "lede fine-print", item.state === "ok"
        ? (item.id === "umivo"
          ? tr("Reported by Umivo for your umivo.pro account. ", "由 Umivo 为你的 umivo.pro 账号报告。")
          : tr(`Reported by the ${item.source} for the account it is signed in to. `,
            `由 ${item.source} 按其登录的账号报告。`)) : "");
      if (item.manage) {
        const link = el("a", "", tr("Manage usage ↗", "管理用量 ↗"));
        link.href = item.manage; link.target = "_blank"; link.rel = "noopener noreferrer";
        foot.append(link);
      }
      group.append(foot);
      box.append(group);
    }
    return box;
  }
  const panels = {
    async files(body, sid) {
      // where the list was, per conversation: back from a file, or the tab opened again, it is there still
      let { folder, root, order, mode } = filesAt.get(sid) || { folder: ".", root: "work", order: "name", mode: "all" };
      const tree = el("div", "file-tree"), bread = el("div", "wb-breadcrumb");
      // the filter says what it is in the field itself, as a search field does
      const search = el("input", "wb-filter");
      search.type = "search";
      search.placeholder = tr("Filter this folder", "筛选当前文件夹");
      search.setAttribute("aria-label", search.placeholder);
      search.autocomplete = "off";
      search.spellcheck = false;
      let items = [];
      const select1 = (row) => {
        tree.querySelectorAll(".file-row.selected").forEach((r) => r.classList.remove("selected"));
        row.classList.add("selected");
      };
      // a row's other actions are in its menu, under the pointer, instead of a row of buttons above the list
      const rowMenu = (anchor, item, f) => {
        select1(item);
        const ssh = listingRemote;                  // the server says it: local-app actions are not offered there
        if (f.directory) {
          popMenu(anchor, [f.name, ["Open", () => { folder = f.path; guard(load)(); }],
            ...(!ssh ? [["Open in editor", () => editor(f.path, 1, sid)]] : []),
            "-", ["Copy path", () => copy(f.path, "path copied")]]);
        } else {
          // Feedback works everywhere; only Save as… needs the local disk
          const extra = [["Feedback", () => feedback(f.path)]];
          if (!ssh) extra.unshift(["Save as…", () => saveAs(f.path, sid)]);
          void fileMenu(anchor, sid, f.path, extra);
        }
      };
      const render = () => {
        const q = search.value.toLowerCase();
        const found = items.filter((f) => f.name.toLowerCase().includes(q));
        found.sort((a, b) => Number(b.directory) - Number(a.directory)
          || (order === "modified" ? b.modified - a.modified : a.name.localeCompare(b.name)));
        const frag = document.createDocumentFragment();
        for (const f of found) {
          const item = el("div", "file-row");
          const name = button("", async () => {
            select1(item);
            if (f.directory) { folder = f.path; await load(); } else previewFile(sid, f.path);
          }, f.directory ? "file-name folder" : "file-name");
          name.replaceChildren(icon(f.directory ? "folder" : "file"), el("span", "", f.name));
          name.title = f.path;
          name.addEventListener("contextmenu", (event) => { event.preventDefault(); rowMenu(name, item, f); });
          const more = el("button", "icon row-more");
          more.type = "button";
          more.setAttribute("aria-label", `More for ${f.name}`);
          more.append(icon("more"));
          more.addEventListener("click", () => rowMenu(more, item, f));
          item.append(name, el("span", "sub", f.directory ? "" : size(f.bytes)), more);
          frag.append(item);
        }
        if (!found.length) {
          frag.append(text(search.value ? tr("Nothing here matches.", "没有匹配的文件。")
            : tr("This folder is empty.", "此文件夹为空。"), "lede empty"));
        }
        tree.replaceChildren(frag);
      };
      const load = async () => {
        const data = await request("files", { root, path: folder }, sid).catch((error) => {
          // A folder can move while the list is open. Recover within the same root, keeping its view options.
          if (error.httpStatus !== 404 || folder === "." || !active(body)) throw error;
          return request("files", { root, path: "." }, sid);
        });
        if (!active(body)) return;
        folder = data.folder;
        listingRemote = data.ssh === true;
        filesAt.set(sid, { folder, root, order, mode });
        items = data.items;
        if (mode === "changed") {
          const changes = await api(`/api/sessions/${sid}/changes`);
          const paths = new Set(changes.files.map((f) => normPath(joinPath(data.root, f.path))));
          items = items.filter((f) => f.directory || paths.has(normPath(f.path)));
        }
        // the folder as the steps from the top one, each a way back up
        const steps = [];
        const winRoot = isWinPath(data.root);
        const rootLen = data.root.replace(winRoot ? /[\\/]+$/ : /\/+$/, "").length;
        const inside = pathInside(folder, data.root)
          ? folder.slice(rootLen).split(winRoot ? /[\\/]/ : "/").filter(Boolean) : [];
        const top = root === "session" ? tr("Conversation data", "会话数据") : baseName(data.root) || data.root;
        [top, ...inside].forEach((name, i) => {
          const target = joinPath(data.root, ...inside.slice(0, i));
          if (i) steps.push(el("span", "crumb-sep", "/"));
          const step = button(name, () => { folder = target; return load(); }, "crumb");
          step.title = target;
          step.disabled = i === inside.length;
          steps.push(step);
        });
        bread.replaceChildren(...steps);
        bread.title = folder;
        render();
      };
      search.addEventListener("input", render);
      const promote = async () => {
        const destination = await askText("Move to project", "Choose a new absolute project folder. Files will be "
          + "copied or moved there. You will choose how to preserve the original files next.");
        if (!destination) return;
        const mode = await openDialog((box, done) => {
          box.append(el("h2", "", "Copy or move working files?"), text("The original conversation and its context "
            + "stay in place. Moving leaves its working folder empty and old file links may no longer work. "
            + "Shared workspaces can only be copied."), row(button("Cancel", () => done(null)),
            button("Copy (keep original)", () => done("copy")), button("Move files", () => done("move"))));
        });
        if (!mode) return;
        const done = await post("promote", { destination, move: mode === "move", confirm: true }, sid);
        await addProject(done.path);
        toast("Project ready. Start a new conversation there; the original conversation history is preserved.");
      };
      const tools = el("button", "icon");
      let listingRemote = false;                     // the server's flag for the last listing
      tools.type = "button";
      tools.title = tr("View options and actions", "显示选项与操作");
      tools.setAttribute("aria-label", tr("Folder actions", "文件夹操作"));
      tools.setAttribute("aria-haspopup", "menu");
      tools.append(icon("more"));
      const tick = (on, words) => `${on ? "✓ " : ""}${words}`;
      tools.addEventListener("click", () => popMenu(tools, [
        tr("Show", "显示"),
        [tick(root === "work" && mode === "all", tr("All files", "全部文件")), () => {
          root = "work"; mode = "all"; folder = "."; guard(load)(); }],
        // the changed mode is built from file checkpoints, which are off in SSH workspaces: nothing to show there
        ...(!listingRemote
          ? [[tick(root === "work" && mode === "changed", tr("Changed files", "改动的文件")), () => {
              root = "work"; mode = "changed"; folder = "."; guard(load)(); }]]
          : []),
        [tick(root === "session", tr("Conversation data", "会话数据")), () => {
          root = "session"; mode = "all"; folder = "."; guard(load)(); }],
        "-",
        tr("Sort by", "排序"),
        [tick(order === "name", tr("Name", "名称")), () => { order = "name"; filesAt.set(sid, { folder, root, order,
          mode }); render(); }],
        [tick(order === "modified", tr("Recently modified", "最近修改")), () => { order = "modified";
          filesAt.set(sid, { folder, root, order, mode }); render(); }],
        ...(!listingRemote ? ["-",
        [tr("Open working folder", "打开工作文件夹"), () => post("open-folder", {}, sid)],
        [tr("Open in editor", "在编辑器中打开"), () => editor(".", 1, sid)],
        [tr("Move to project…", "迁移到项目…"), guard(promote)]] : []),
      ]));
      const bar = row(bread, tools);
      bar.classList.add("files-bar");
      body.replaceChildren(bar, search, tree);
      await load();
    },
    async git(body, sid) {
      const data = await request("git", {}, sid);
      if (!active(body)) return;
      if (data.not_repo) {
        body.replaceChildren(panelEmpty("gitbranch",
          tr("Not a Git repository", "尚未初始化 Git 仓库"),
          tr("This working folder is not a Git repository yet. Initialize Git to track changes, branches and commits.",
            "当前工作目录还不是 Git 仓库。初始化 Git 后即可跟踪更改、分支和提交。"),
          button(tr("Initialize Git", "初始化 Git"), guard(async () => {
            await post("git", { action: "init" }, sid);
            toast(tr("Git repository initialized.", "Git 仓库已初始化。"));
            await open("git");
          }), "ink")));
        return;
      }
      const content = el("div", "git-content"), tabs = el("div", "wb-tabs");
      const refresh = () => open("git");
      const op = async (action, extra = {}) => {
        const result = await post("git", { action, ...extra }, sid);
        if (result.output) toast(result.output.slice(-300));
        if (result.path) {
          await addProject(result.path);
          toast("Worktree created. New conversations here have an isolated working folder.");
        } else await refresh();
      };
      const remote = async (action) => {
        if (await danger(cap(action), "Use this branch's configured remote? Git credentials and hooks are used. "
          + "Pull is fast-forward only; push never force-pushes.", cap(action))) {
          let upstream = "";
          if (action === "push" && !data.upstream) {
            upstream = await askText("Set upstream", "Remote name for this branch", data.remotes[0] || "origin");
            if (!upstream) return;
          }
          await op(action, { confirm: true, upstream });
        }
      };
      const summary = el("span", "git-branch");
      summary.append(icon("gitbranch"), el("b", "", data.branch || tr("Detached HEAD", "游离 HEAD")));
      const sync = data.ahead || data.behind ? `↑${data.ahead} ↓${data.behind}`
        : data.upstream ? tr("Up to date", "已同步") : tr("No upstream", "未设置上游");
      summary.append(el("span", "git-sync", sync));
      summary.title = [data.root, data.upstream || tr("No upstream", "未设置上游")].join("\n");
      const more = iconButton("more", tr("Git actions", "Git 操作"), () => popMenu(more, [
        ...["fetch", "pull", "push"].map((action) => [tr(cap(action)), () => guard(remote)(action)]),
        ...(!data.ssh
          ? [[tr("Open in editor", "在编辑器中打开"), () => guard(() => editor(".", 1, sid))()]] : []),
        "-",
        [tr("Stash (including untracked)", "贮藏（含未跟踪文件）"), () => guard(op)("stash")],
        [tr("Pop stash", "恢复最近的贮藏"), () => guard(op)("stash-pop")],
      ]), "git-options");
      more.setAttribute("aria-haspopup", "menu");
      const heading = row(summary, more);
      heading.classList.add("git-heading");
      body.replaceChildren(heading, tabs, content);
      const views = {
        Changes() {
          const chosen = new Set(), list = el("div", "git-files"), patch = el("div", "git-patch diff");
          const selection = row();
          selection.hidden = true;
          selection.classList.add("git-selection");
          patch.tabIndex = 0;
          const detail = el("div", "wb-review"), selected = { path: "", staged: false };
          const show = async (file, staged) => {
            selected.path = file.path; selected.staged = staged;
            const diff = await request("git-diff", { path: file.path, staged: staged ? "1" : "0",
              untracked: file.index === "?" ? "1" : "0" }, sid);
            if (!active(body)) return;
            // coloured as the conversation's diffs are, and opened with the file rather than below the fold
            patch.innerHTML = diff.patch ? diffHtml(diff.patch) : "";
            if (!diff.patch) patch.textContent = tr("No textual difference.", "没有文本差异。");
            if (diff.cut) patch.append(text(tr("Diff truncated", "差异已截断")));
            list.querySelectorAll(".wb-row").forEach((r) => r.classList.toggle("on", r.dataset.path === file.path));
            const ssh = data.ssh === true;   // the server's flag: local-app actions are not offered there
            detail.replaceChildren(row(text(tr(staged ? "Staged" : "Working tree", staged ? "已暂存" : "工作目录")),
              button("Preview", () => previewFile(sid, joinPath(data.root, file.path))),
              button("Feedback", () => feedback(file.path)),
              ...(!ssh ? [button("Editor", () => editor(joinPath(data.root, file.path), 1, sid))] : [])), patch);
          };
          for (const f of data.files) {
            const check = el("input"); check.type = "checkbox"; check.setAttribute("aria-label", `Select ${f.path}`);
            check.addEventListener("change", () => {
              if (check.checked) chosen.add(f.path); else chosen.delete(f.path);
              selection.hidden = !chosen.size;
            });
            const name = button("", () => show(f, false), "file-name");
            const code = `${f.index}${f.worktree}`.trim() || "M";
            name.replaceChildren(el("span", `git-st st-${code[0] === "?" ? "U" : code[0]}`, code), el("span", "",
              f.path));
            const line = row(check, name);
            line.dataset.path = f.path;
            if (f.index !== " " && f.index !== "?") line.append(button("Staged", () => show(f, true)));
            list.append(line);
          }
          if (!data.files.length) list.append(panelEmpty("checkCircle", tr("Nothing to commit", "没有可提交的内容"),
            tr("Working tree clean", "工作区干净")));
          const message = field("Commit message");
          message.input.value = commitDrafts.get(data.root) || "";
          message.input.addEventListener("input", () => commitDrafts.set(data.root, message.input.value));
          const selectedPaths = () => {
            if (!chosen.size) throw new Error("Select files first.");
            return [...chosen];
          };
          selection.append(button("Stage selected", () => op("stage", { paths: selectedPaths() })),
            button("Unstage", () => op("unstage", { paths: selectedPaths() })),
            button("Discard unstaged…", async () => {
              const paths = selectedPaths();
              if (await danger("Discard unstaged changes?", paths.join("\n"), "Discard"))
                await op("discard", { paths, confirm: true });
            }, "danger"));
          content.replaceChildren(list, selection, detail);
          if (data.files.length) content.append(message.wrap,
            button("Commit staged", async () => {
              if (await confirmDialog("Commit staged files?", "Git hooks and signing run as configured. "
                + "Only the index is committed.", "Commit")) {
                const said = message.input.value;
                commitDrafts.delete(data.root);             // before the panel is drawn again around the commit
                try { await op("commit", { message: said }); }
                catch (err) { commitDrafts.set(data.root, said); throw err; }
              }
            }));
          if (data.files.some((f) => `${f.index}${f.worktree}`.includes("U")
            || ["AA", "DD"].includes(`${f.index}${f.worktree}`))) {
            content.append(text("Resolve conflicting files in your editor, then stage."));
          }
          if (data.files.length) show(data.files[0], false).catch(() => {});
        },
        History() {
          content.replaceChildren();
          const detail = el("pre", "git-patch");
          for (const line of data.log.split("\n").filter(Boolean)) {
            content.append(button(line, async () => {
              const found = await request("git-commit", { commit: line.split("\t")[0] }, sid);
              detail.textContent = found.patch + (found.cut ? "\n[Truncated]" : "");
            }, "commit-row"));
          }
          content.append(detail, el("h3", "", "Stashes"), el("pre", "", data.stashes.join("\n") || "No stashes"));
        },
        Branches() {
          content.replaceChildren();
          for (const branch of data.branches) content.append(row(el("code", "file-name", branch),
            button("Switch", () => op("switch", { branch })), button("Delete…", async () => {
              if (await danger("Delete branch?", "Only merged branches can be deleted here. Worktrees are kept.",
                "Delete"))
                await op("branch-delete", { branch, confirm: true });
            }), button("Merge…", async () => {
              if (await danger("Merge branch?", `Merge ${branch} into ${data.branch}?`, "Merge"))
                await op("merge", { branch });
            })));
          content.append(button("Create & switch branch…", async () => {
            const branch = await askText("New branch", "Branch name");
            if (branch) await op("branch", { branch });
          }));
        },
        Remotes() {
          content.replaceChildren(text("Git uses its own credentials. Do not put passwords in remote URLs."));
          for (const name of data.remotes) content.append(card(name, "", button("Remove…", async () => {
            if (await danger("Remove remote?", "Local branches and commits are kept.", "Remove"))
              await op("remote-remove", { name, confirm: true });
          })));
          content.append(button("Add remote…", async () => {
            const name = await askText("Remote name", "For example: origin");
            if (!name) return;
            const url = await askText("Remote URL", "HTTPS or git@host:repository; no embedded passwords.");
            if (url) await op("remote-add", { name, url, confirm: true });
          }));
        },
        Worktrees() {
          content.replaceChildren(text("Parallel conversations sharing a folder can overlap. A worktree isolates "
            + "files and the Git index while sharing repository history."));
          for (const w of data.worktrees) content.append(card(w.branch || "Detached HEAD", w.worktree,
            button("Open project", () => addProject(w.worktree)), button("Remove…", async () => {
              if (await danger("Remove worktree?", "Only a clean worktree without active conversations can be removed. "
                + "Git refuses dirty trees. The branch and history are kept.", "Remove"))
                await op("worktree-remove", { path: w.worktree, confirm: true });
            }, "danger")));
          content.append(button("New isolated worktree…", async () => {
            const branch = await askText("New worktree",
              "New branch name. The folder is managed under Umivo worktrees.");
            if (branch) await op("worktree-add", { branch });
          }));
        },
      };
      for (const [name, draw] of Object.entries(views)) {
        // worktrees live on the local disk; an SSH workspace has none and the server refuses to make them
        if (data.ssh && name === "Worktrees") continue;
        const tab = button(name, () => {
          tabs.querySelectorAll("button").forEach((b) => b.classList.toggle("on", b.dataset.name === name)); draw();
        });
        tab.dataset.name = name; tabs.append(tab);
      }
      tabs.firstChild.classList.add("on"); views.Changes();
    },
    async preview(body, sid) {
      const saved = recall("umivo.previewURLs", {});
      const frame = el("iframe", "dev-preview"); frame.title = "Local development server";
      frame.setAttribute("sandbox", "allow-scripts allow-forms allow-same-origin allow-modals allow-downloads");
      frame.referrerPolicy = "no-referrer";
      const tool = iconButton;
      const address = textBox(saved[sid] || "", "text", "localhost:3000");
      address.className = "preview-address";
      address.setAttribute("aria-label", tr("Development server URL", "开发服务器地址"));
      const stage = el("div", "preview-stage");
      const problem = el("p", "preview-problem");
      const load = () => {
        const typed = address.value.trim() || "localhost:3000";
        const u = new URL(/^[a-z]+:\/\//i.test(typed) ? typed : `http://${typed}`);
        if (!["http:", "https:"].includes(u.protocol) || !["127.0.0.1", "localhost"].includes(u.hostname)
          || !u.port || u.username || u.password || u.port === location.port) throw new Error("Use a different local "
            + "development port, not Umivo's own service. Example: http://localhost:3000");
        address.value = typed;
        // Cookies are host-scoped, not port-scoped. Never disclose this app's cookie to a development server.
        u.hostname = location.hostname === "localhost" ? "127.0.0.1" : "localhost";
        frame.src = u.href;
        saved[sid] = typed; keep("umivo.previewURLs", saved);
        stage.replaceChildren(frame);
        viewportSize.observe(frame);
        problem.textContent = tr("A blank page? The server may refuse to be framed: open it in your browser.",
          "页面空白？服务器可能禁止嵌入，请在浏览器中打开。");
      };
      const connect = () => { try { load(); } catch (error) { problem.textContent = error.message; } };
      const form = el("form", "preview-bar");
      const fallback = recall("umivo.previewPhone", false) ? "390" : "panel";
      const presets = [["panel", tr("Panel", "面板")], ...[360, 390, 768].map((px) => [String(px), `${px} px`])];
      const fit = (width) => {
        stage.classList.toggle("fixed-width", width !== "panel");
        frame.style.width = width === "panel" ? "" : `${width}px`;
      };
      const preset = select(presets, recall("umivo.previewWidth", fallback), (width) => {
        keep("umivo.previewWidth", width);
        fit(width);
      });
      if (!preset.value) preset.value = fallback;
      preset.className = "preview-width";
      preset.setAttribute("aria-label", tr("Preview width", "预览宽度"));
      const actual = el("span", "preview-actual", tr("Actual: —", "实际：—"));
      const sizing = el("div", "preview-sizing"), locationTools = el("div", "preview-location");
      sizing.append(preset, actual);
      locationTools.append(tool("refresh", tr("Load again", "重新加载"), connect), address,
        tool("external", tr("Open in your browser", "在浏览器中打开"), () => {
          connect(); if (frame.src) window.open(frame.src, "_blank", "noopener,noreferrer");
        }));
      form.append(locationTools, sizing);
      form.addEventListener("submit", (event) => { event.preventDefault(); connect(); });
      const terminal = button(tr("Open a terminal", "打开终端"), () => window.umivoPanels?.terminal.show());
      const go = button(tr("Open", "打开"), connect, "ink");
      stage.append(panelEmpty("globe", tr("Preview a local site", "预览本地网站"), tr("Start your dev server in a "
        + "terminal, then type its address above. Only addresses on this computer open here.", "先在终端里启动开发"
        + "服务器，再在上方输入它的地址。这里只能打开本机地址。"), terminal, go));
      fit(preset.value);
      body.replaceChildren(form, stage, problem);
      // Measure the iframe rather than the preset so the readout also works for cross-origin sites.
      const viewportSize = new ResizeObserver((_, observer) => {
        if (!frame.isConnected) { observer.disconnect(); return; }
        const width = frame.clientWidth;
        if (width) actual.textContent = tr(`Actual: ${width} px`, `实际：${width} px`);
      });
      if (saved[sid]) connect();
    },
    async jobs(body, sid) {
      // What the model's commands did, as the conversation shows them, plus which logs outlived their call.
      // Display only: nothing here reaches the model, and the panel never stops or reruns a command. The header's
      // Refresh is the drawer's own; the list also refreshes itself while a turn is running, and only then.
      const list = el("div", "job-list");
      let timer = 0, v = null;
      const stop = () => { if (timer) { clearInterval(timer); timer = 0; } };
      const when = (at) => at ? new Date(at * 1000).toLocaleString() : "";
      const elapsed = (since) => {
        if (!since) return "";
        const s = Math.max(0, Math.floor(Date.now() / 1000 - since));
        if (s < 60) return `${s}s`;
        if (s < 3600) return `${Math.floor(s / 60)}m ${s % 60}s`;
        return `${Math.floor(s / 3600)}h ${Math.floor(s % 3600 / 60)}m`;
      };
      const runningText = (running) => {
        const forMs = running.since ? ` · ${elapsed(running.since)}` : "";
        return `${tr("Running", "运行中")}${forMs}: ${running.text || running.kind}`;
      };
      const render = (data) => {
        list.replaceChildren();
        if (data.running) list.append(el("p", "lede job-running", runningText(data.running)));
        if (!data.items.length) {
          list.append(panelEmpty("terminal",
            tr("No commands yet", "还没有命令"),
            tr("Commands the model runs in this conversation will show here.",
              "模型在此会话中运行的命令将显示在这里。")));
          return;
        }
        for (const item of data.items) {
          const row = el("div", "job");
          const head = el("div", "file-row");
          const name = el("span", "file-name job-command", item.command || tr("(empty command)", "(空命令)"));
          name.title = item.full || item.command;
          head.append(name, el("span", "sub", item.status || ""),
            iconButton("copy", tr("Copy command", "复制命令"), () => copy(item.full || item.command || "")));
          row.append(head);
          const bits = [];
          if (item.at) bits.push(when(item.at));
          if (item.detached) bits.push(tr("detached", "后台任务"));
          if (item.detached && !(item.logs && item.logs.length)) {
            bits.push(tr("no log captured", "未捕获日志"));
          }
          for (const log of item.logs || []) {
            if (!log.exists) bits.push(`${tr("log missing", "日志缺失")}: ${log.target}`);
          }
          if (bits.length) row.append(el("p", "lede job-meta", bits.join(" · ")));
          for (const log of item.logs || []) {
            if (!log.exists) continue;
            const line = el("div", "job-log");
            line.append(el("span", "sub", `${tr("Log", "日志")}: ${log.target} · ${size(log.bytes)}`));
            if (log.path) line.append(button(tr("Open", "打开"), () => previewFile(sid, log.path), "quiet-btn"));
            if (log.tail) {
              const tail = el("details", "job-tail");
              tail.append(el("summary", "", tr("Show tail", "查看末尾")),
                el("pre", "tool-output", log.tail));
              line.append(tail);
            }
            row.append(line);
          }
          if (item.tail) {
            const out = el("details", "job-tail");
            out.append(el("summary", "", tr("Output", "输出")), el("pre", "tool-output", item.tail));
            row.append(out);
          }
          list.append(row);
        }
      };
      const load = async (full) => {
        const data = await request("jobs", full || !v ? {} : { v }, sid);
        if (!active(body)) { stop(); return null; }
        if (data.unchanged) {
          const live = list.querySelector(".job-running");
          if (live && data.running) live.textContent = runningText(data.running);
          return data;
        }
        v = data.v || null;
        render(data);
        return data;
      };
      const poll = async () => {
        if (!timer || !active(body)) return stop();
        let data = null;
        try {
          data = await load(false);
        } catch {
          return stop();      // a failed refresh keeps the last good list instead of blanking it
        }
        if (!data || !data.running) stop();
      };
      const sync = (data) => { stop(); if (data && data.running && active(body)) timer = setInterval(poll, 5000); };
      const data = await load(true);
      if (!active(body)) return;
      body.replaceChildren(list);
      if (jobsLive && jobsLive.body !== body) jobsLive.stop();   // a replaced panel stops its own refresh
      jobsLive = { body, load, sync, stop };
      sync(data);
    },
    async tasks(body) {
      // Cards are kept by conversation and changed in place as the list is fetched again, so a clock keeps
      // running, a button pressed keeps its state, and a card that leaves the tab folds away instead of vanishing.
      let filter = "running", first = true, items = [];
      const cards = new Map(), list = el("div", "act-list"), tabs = el("div", "wb-tabs act-tabs");
      const bar = el("div", "act-bar"), all = el("button", "btn act-all", tr("Mark all reviewed", "全部标为已查看"));
      all.type = "button";
      bar.append(tabs, all);
      body.replaceChildren(bar, list);
      const reviewedAt = (s) => (s.id in seen ? seen[s.id] : s.seen || 0);
      const unread = (s) => !s.busy && s.updated > reviewedAt(s) + 1;
      const failed = (s) => !s.busy && ["error", "failed", "interrupted"].includes(s.status);
      // failed ones wait here until looked at, as the unread do: reviewed, they leave, and All still lists them
      const tests = { running: (s) => s.busy, failed: (s) => failed(s) && unread(s), unread, all: () => true };
      const ago = (ts) => {
        const m = Math.round(Math.max(Date.now() / 1000 - ts, 0) / 60);
        return m < 1 ? tr("just now", "刚刚") : m < 60 ? tr(`${m} min ago`, `${m} 分钟前`)
          : m < 1440 ? tr(`${Math.round(m / 60)} h ago`, `${Math.round(m / 60)} 小时前`)
            : tr(`${Math.round(m / 1440)} d ago`, `${Math.round(m / 1440)} 天前`);
      };
      const clock = (since) => {
        const t = Math.max(0, Math.floor(Date.now() / 1000 - since));
        const pad = (n) => String(n).padStart(2, "0");
        return t < 60 ? `${t}s` : t < 3600 ? `${Math.floor(t / 60)}:${pad(t % 60)}`
          : `${Math.floor(t / 3600)}:${pad(Math.floor(t / 60) % 60)}:${pad(t % 60)}`;
      };
      const doingText = (d) => !d ? tr("Working in another window", "在另一个窗口中运行")
        : { thinking: tr("Working", "工作中"), writing: tr("Writing a reply", "正在写回复"),
          retrying: tr("Retrying…", "正在重试…"), compacting: tr("Compacting the context…", "正在压缩上下文…"),
          tool: tr(`Using ${d.text}…`, `正在使用 ${d.text}…`) }[d.kind] || d.text || tr("Working…", "运行中…");
      const statusText = (s) => ({ replied: tr("Done", "已完成"), error: tr("Failed", "失败"),
        failed: tr("Failed", "失败"), interrupted: tr("Interrupted", "已中断") })[s.status]
        || (s.status ? s.status.replace(/_/g, " ") : tr("Idle", "空闲"));
      const leave = (card) => {                       // fold away, then go; the list says so when it is empty
        if (card.classList.contains("leaving")) return;
        card.style.height = `${card.offsetHeight}px`;
        card.classList.add("leaving");
        requestAnimationFrame(() => { card.style.height = "0px"; });
        setTimeout(() => { card.remove(); drawEmpty(); }, 260);
      };
      const review = (ids) => {
        const before = ids.map((id) => [id, seen[id]]);
        for (const id of ids) markSeen(id);
        drawSessions();
        for (const id of ids) if (cards.get(id) && !tests[filter](items.find((s) => s.id === id) || {})) {
          leave(cards.get(id)); cards.delete(id);
        }
        drawTabs();
        toast(ids.length === 1 ? tr("Marked as reviewed", "已标为已查看")
          : tr(`${ids.length} marked as reviewed`, `已将 ${ids.length} 个标为已查看`), [tr("Undo", "撤销"), () => {
          for (const [id, at] of before) unmarkSeen(id, at);
          drawSessions();
          load().catch(() => {});
        }]);
      };
      const make = (s) => {
        const card = el("div", "act-card");
        card.tabIndex = 0;
        card.setAttribute("role", "button");
        card.dataset.id = s.id;
        const dot = el("span", "act-dot"), main = el("div", "act-main"), side = el("div", "act-side");
        const title = el("div", "act-title"), sub = el("div", "act-sub"), now = el("div", "act-now");
        const actions = el("div", "act-actions");
        main.append(title, sub, now);
        card.append(dot, main, side, actions);
        const go = () => openSession(s.id);
        card.addEventListener("click", (event) => { if (!event.target.closest("button")) go(); });
        card.addEventListener("keydown", (event) => {
          if (event.key === "Enter" && event.target === card) { event.preventDefault(); go(); }
        });
        return card;
      };
      const fill = (card, s) => {
        const [dot, main, side, actions] = card.children;
        const [title, sub, now] = main.children;
        const kind = s.busy ? "working" : failed(s) ? "failed" : unread(s) ? "unread" : "idle";
        if (card.dataset.kind !== kind) {
          card.dataset.kind = kind;
          dot.className = `act-dot ${kind}`;
          if (kind === "working") dot.style.animationDelay = `-${(Date.now() % 5200) / 1000}s`;
          actions.replaceChildren();
          if (s.busy) {
            // a small round stop, there while the row is pointed at or reached by keyboard
            const stop = el("button", "icon act-stop");
            stop.type = "button";
            stop.title = tr("Stop", "停止");
            stop.setAttribute("aria-label", tr("Stop", "停止"));
            stop.append(icon("stop"));
            stop.addEventListener("click", guard(async () => {
              stop.disabled = true;
              stop.title = tr("Stopping…", "正在停止…");
              await api(`/api/sessions/${s.id}/interrupt`, {});
            }));
            actions.append(stop);
          } else if (kind !== "idle") {
            const done = el("button", "icon act-review");
            done.type = "button";
            done.title = tr("Mark reviewed", "标为已查看");
            done.setAttribute("aria-label", done.title);
            done.append(icon("check"));
            done.addEventListener("click", () => review([s.id]));
            actions.append(done);
          }
        }
        title.textContent = s.title || tr("(no title)", "（无标题）");
        // where, with what, and how far it has got: one quiet line
        const project = s.project === "No project" ? tr("Conversation", "对话") : s.project;
        const progress = s.busy ? [s.steps ? tr(`${s.steps} steps`, `${s.steps} 步`) : "",
          s.commands ? tr(`${s.commands} commands`, `${s.commands} 条命令`) : ""] : [];
        sub.textContent = [project, s.branch, modelLabel(s.model), ...progress].filter(Boolean).join(" · ");
        const setSide = (cls, text) => {
          let badge = side.firstElementChild;
          if (!badge || badge.className !== cls) side.replaceChildren(badge = el("span", cls));
          if (badge.textContent !== text) badge.textContent = text;
        };
        if (s.busy) {
          // what the conversation's own live line says: its latest step's description, kept while the model
          // thinks between steps; a command only when its step has none, as the conversation shows it
          const d = s.doing, raw = d?.kind === "command" && !d.label;
          const label = raw ? d.text : d?.label || doingText(d);
          const nowKey = `${raw ? "c" : "s"}:${label}`;
          if (now._key !== nowKey) {
            now._key = nowKey;
            now.className = "act-now" + (raw ? " cmd" : "");
            now.replaceChildren(...(raw ? [icon("prompt"), el("code", "", d.text)] : [el("span", "shimmer", label)]));
            now.title = raw ? d.text : d?.label || "";
          }
          card.dataset.since = String(s.since || s.updated);
          setSide("act-clock", clock(Number(card.dataset.since)));
        } else {
          const isBad = failed(s);
          const summaryText = isBad && s.summary ? `${statusText(s)}: ${s.summary}` : statusText(s);
          const nowKey = `t:${isBad}:${summaryText}`;
          if (now._key !== nowKey) {
            now._key = nowKey;
            now.className = "act-now" + (isBad ? " bad" : "");
            now.title = s.summary || "";
            now.textContent = summaryText;
          }
          setSide("act-ago", ago(s.updated));
        }
      };
      const empty = () => panelEmpty("activity", { running: tr("Nothing running", "没有运行中的会话"),
        failed: tr("Nothing failed", "没有失败的会话"), unread: tr("All caught up", "都看过了"),
        all: tr("No conversations", "没有会话") }[filter], {
        running: tr("Conversations that are working appear here, with what they are doing.",
          "正在运行的会话会显示在这里，以及它们此刻在做什么。"),
        all: "" }[filter] ?? tr("Reviewed ones leave this list; All still has them.",
        "标为已查看后会离开这个列表，“全部”里仍然能找到。"));
      const drawEmpty = () => {
        const none = !list.querySelector(".act-card:not(.leaving)"), shown = list.querySelector(".act-empty");
        if (none && !shown) { const e = empty(); e.classList.add("act-empty"); list.append(e); }
        if (!none && shown) shown.remove();
        all.hidden = !(filter === "failed" || filter === "unread") || none;
      };
      const drawTabs = () => {
        for (const tab of tabs.children) {
          const n = tab.dataset.filter === "all" ? 0 : items.filter(tests[tab.dataset.filter]).length;
          tab.classList.toggle("on", tab.dataset.filter === filter);
          tab.querySelector(".count").textContent = n ? String(n) : "";
        }
      };
      const load = async () => {
        const data = await request("tasks");
        if (!active(body)) return;
        items = data.items;
        // opened with nothing running, it shows what finished since it was looked at: what its badge counted
        if (first && !items.some((s) => s.busy) && items.some(unread)) filter = "unread";
        first = false;
        const shown = items.filter(tests[filter]);
        const ids = new Set(shown.map((s) => s.id));
        for (const [id, card] of cards) if (!ids.has(id)) { leave(card); cards.delete(id); }
        let at = null;                                  // in the order of the list, new ones in their place
        for (const s of shown) {
          let card = cards.get(s.id);
          if (!card) { card = make(s); cards.set(s.id, card); card.classList.add("entering"); }
          fill(card, s);
          const next = at ? at.nextElementSibling : list.firstElementChild;
          if (next !== card) list.insertBefore(card, next);
          at = card;
        }
        drawTabs();
        drawEmpty();
      };
      for (const [key, en, zh] of [["running", "Running", "运行中"], ["failed", "Failed", "失败"],
        ["unread", "Needs review", "待查看"], ["all", "All", "全部"]]) {
        const tab = el("button", "btn", tr(en, zh));
        tab.type = "button";
        tab.dataset.filter = key;
        tab.append(el("span", "count"));
        tab.addEventListener("click", () => {
          if (filter === key) return;
          filter = key;
          for (const card of cards.values()) card.remove();
          cards.clear();
          list.replaceChildren();
          load().catch(() => {});
        });
        tabs.append(tab);
      }
      all.addEventListener("click", () => review(items.filter(tests[filter]).map((s) => s.id)));
      await load();
      if (!active(body)) return;
      let tick = 0;
      const timer = setInterval(() => {
        if (!active(body)) { clearInterval(timer); return; }
        for (const card of cards.values()) {
          const clockNode = card.querySelector(".act-clock");
          if (clockNode) clockNode.textContent = clock(Number(card.dataset.since));
        }
        if (++tick % 3 === 0) load().catch(() => {});
      }, 1000);
    },
    async workspaces(body) {
      const data = await request("workspaces");
      if (!active(body)) return;
      const total = data.items.reduce((n, w) => n + w.bytes, 0);
      body.replaceChildren(card(tr("Space used", "已用空间"), tr(`${size(data.free)} free on this disk`,
        `磁盘剩余 ${size(data.free)}`), value(size(total))), el("h3", "", tr("Folders", "目录")));
      for (const w of data.items) {
        const owners = w.owners.map((o) => o.title || o.id);
        const files = `${w.files}${w.partial ? "+" : ""} ${tr(w.files === 1 ? "file" : "files", "个文件")}`;
        const row = card(owners.length ? owners.join(", ") : tr("Not used by a conversation", "未被会话使用"),
          `${short(w.path)} · ${files}`, value(size(w.bytes)));
        row.querySelector(".what span")?.classList.add("mono");
        const live = w.owners.filter((o) => !o.trash);
        if (live.length === 1) row.append(button(tr("Open", "打开"), () => openSession(live[0].id)));
        if (!w.owners.length) row.append(button(tr("Clean up…", "清理…"), async () => {
          const confirm = await askText(tr("Permanently remove workspace", "永久删除工作空间"), tr(`Type ${w.id} to `
            + "delete these files. This cannot be undone. Export anything important first.",
          `输入 ${w.id} 以删除这些文件。此操作无法撤销，请先导出重要内容。`));
          if (confirm) { await post("cleanup", { id: w.id, confirm }); await open("workspaces"); }
        }, "danger"));
        body.append(row);
      }
      if (!data.items.length) body.append(el("div", "card empty", tr("No workspaces yet.", "还没有工作空间。")));
      body.append(text(tr("A project folder is yours and is never cleaned up here. A workspace of a conversation in "
        + "the Trash stays until that conversation is deleted for good.", "项目目录属于你，这里不会清理。废纸篓中会话"
        + "的工作空间会保留，直到该会话被永久删除。")));
    },
    async usage(body) {
      const current = (view.state || view.overview || {}).service || "";
      const cached = window.umivoLimitsCache?.read?.();
      let service = current;
      let limitItems = cached && Array.isArray(cached.items) ? cached.items : [];
      let loaded = Boolean(cached);
      let lastKey = cached ? JSON.stringify(limitItems) : "";
      let refreshing = false;
      let refreshError = "";
      const limitsBox = el("div", "usage-limits-slot");
      const filterSlot = el("div", "");
      const drawLimits = () => {
        const services = [...new Set(limitItems.map((item) => item.service).filter(Boolean))];
        if (service && !services.includes(service)) service = "";
        if (services.length > 1) {
          const filter = el("label", "usage-filter");
          filter.append(el("span", "", tr("Service", "服务")), select([["", tr("All services", "全部服务")],
            ...services.map((name) => [name, name])], service, (value) => { service = value; drawLimits(); }));
          filterSlot.replaceChildren(filter);
        } else {
          filterSlot.replaceChildren();
        }
        if (!loaded) {
          limitsBox.replaceChildren(el("div", "card empty", tr("Loading…", "加载中…")));
          return;
        }
        const shown = limitItems.filter((item) => !service || item.service === service);
        const staleNote = refreshError && shown.length ? el("div", "usage-refresh-note",
          tr("Showing the last known limits. Refresh is still unavailable.",
            "当前显示的是上次获取的额度，暂时无法刷新。",
            "Показаны последние полученные лимиты. Обновление пока недоступно.")) : null;
        if (staleNote) staleNote.setAttribute("role", "status");
        if (!shown.length) {
          limitsBox.replaceChildren(el("div", "card empty",
            tr("Plan quota limits are not available yet.", "暂无法获取订阅额度。")));
          return;
        }
        const refreshBtn = button(tr("Refresh", "刷新"), () => loadLimits(true));
        refreshBtn.title = refreshError
          ? tr("Retry loading limits", "重试加载额度", "Повторить загрузку лимитов")
          : tr("Refresh limits", "刷新额度", "Обновить лимиты");
        refreshBtn.classList.toggle("is-refreshing", refreshing);
        if (refreshing) refreshBtn.disabled = true;
        const content = [heading(tr("Plan limits", "订阅额度"), refreshBtn), planLimits(shown, () => loadLimits(true))];
        if (staleNote) content.unshift(staleNote);
        limitsBox.replaceChildren(...content);
      };
      const loadLimits = async (fresh) => {
        if (fresh) { refreshing = true; drawLimits(); }
        try {
          const found = await (window.umivoLimitsCache?.refresh
            ? window.umivoLimitsCache.refresh(fresh)
            : request("limits", fresh ? { fresh: 1 } : {}).catch(() => null));
          if (!active(body)) return;
          const snapshot = found?.items ? found : window.umivoLimitsCache?.read?.();
          if (!snapshot?.items) {
            refreshError = "unavailable";
            if (!loaded) { limitItems = []; loaded = true; }
            drawLimits();
            return;
          }
          const nextItems = snapshot.items || [];
          refreshError = nextItems.some(item => item.stale || item.state === "error") ? "stale" : "";
          const nextKey = JSON.stringify(nextItems);
          const changed = !loaded || nextKey !== lastKey;
          limitItems = nextItems;
          lastKey = nextKey;
          loaded = true;
          if (changed || fresh) drawLimits();
        } finally {
          if (refreshing && active(body)) {
            refreshing = false;
            drawLimits();
          }
        }
      };
      usageLive = {
        body,
        update: () => {
          const snapshot = window.umivoLimitsCache?.read?.();
          if (snapshot?.items) {
            limitItems = snapshot.items;
            loaded = true;
            refreshError = snapshot.items.some(item => item.stale || item.state === "error") ? "stale" : "";
            drawLimits();
          }
        },
      };
      body.replaceChildren(filterSlot, limitsBox);
      drawLimits();
      if (loaded) {
        void loadLimits(true);
      } else {
        await loadLimits(true);
      }
    },
    async trash(body) {
      const data = await request("trash");
      if (!active(body)) return;
      body.replaceChildren();
      for (const s of data.items) {
        const forget = button(tr("Delete…", "删除…"), async () => {
          if (!await danger(tr("Delete for good?", "永久删除？"), tr(`“${s.title || s.id}” and its history cannot `
            + "be brought back. The files it changed stay as they are.", `“${s.title || s.id}”及其记录将无法恢复。`
            + "它改动过的文件保持不变。"), tr("Delete", "删除"))) return;
          await post("purge", { id: s.id, confirm: s.id }); await open("trash");
        }, "danger");
        forget.title = tr("Delete permanently", "永久删除");
        body.append(card(s.title || s.id, s.cwd ? short(s.cwd) : tr("No project", "无项目"),
          button(tr("Restore", "恢复"), async () => {
            const done = await post("restore", { id: s.id }); await loadOverview(); await openSession(done.id);
          }), forget));
      }
      if (!data.items.length) body.append(el("div", "card empty", tr("Trash is empty.", "废纸篓是空的。")));
      body.append(text(tr("Restoring brings back the history, attachments and snapshots. Deleting for good does not "
        + "touch the files a conversation changed.", "恢复会带回记录、附件与快照。永久删除不会改动会话改过的文件。")));
    },
    async compaction(body) {
      const data = await request("advanced");
      if (!active(body)) return;
      const sid = view.session;
      let defaults = data.values.compaction || {};
      let scope = sid ? "current" : "defaults";
      const draw = () => {
        const current = scope === "current";
        const saved = current ? (view.state?.pending?.compaction ?? view.state?.compaction ?? {}) : defaults;
        let enabled = saved.enabled === true;
        const threshold = textBox(saved.threshold_tokens ?? "", "number", tr("Auto", "自动"));
        const reserve = textBox(saved.reserve_tokens ?? 16384, "number");
        const recent = textBox(saved.keep_recent_tokens ?? 20000, "number");
        threshold.min = "1";
        reserve.min = recent.min = "0";
        threshold.setAttribute("aria-label", tr("Start at (tokens)", "触发阈值（tokens）"));
        reserve.setAttribute("aria-label", tr("Headroom (tokens)", "预留空间（tokens）"));
        recent.setAttribute("aria-label", tr("Keep recent (tokens)", "保留最近（tokens）"));
        const overrides = field(tr("Per-model overrides (JSON)", "按模型覆盖（JSON）"),
          saved.model_overrides ? JSON.stringify(saved.model_overrides, null, 2) : "", "textarea");
        overrides.input.placeholder = '{ "openai-responses/gpt-6.3-astra": { "threshold_tokens": 150000 } }';
        const example = text("", "note context-example");
        const updateExample = () => {
          // Defaults can be used with a different model, so a window-based example would be misleading there.
          if (!enabled || !current) { example.hidden = true; return; }
          const window = Number(view.state?.context_window);
          const reserveTokens = Number(reserve.value);
          const fixed = threshold.value.trim() ? Number(threshold.value) : null;
          if (!Number.isFinite(reserveTokens) || reserveTokens < 0
              || (fixed !== null && (!Number.isFinite(fixed) || fixed < 1))) {
            example.hidden = true;
            return;
          }
          const number = (n) => n.toLocaleString();
          let value;
          if (window > 0) {
            const cap = Math.max(1, window - reserveTokens);
            if (fixed === null) {
              value = tr(`This model: summarization starts at ${number(cap)} tokens (window ${number(window)} − headroom ${number(reserveTokens)}).`,
                `此模型：达到 ${number(cap)} 个 token 时开始摘要（窗口 ${number(window)} − 预留空间 ${number(reserveTokens)}）。`);
            } else if (fixed > cap) {
              value = tr(`This model: summarization starts at ${number(cap)} tokens (Start at ${number(fixed)} is capped at window minus headroom).`,
                `此模型：达到 ${number(cap)} 个 token 时开始摘要（触发阈值 ${number(fixed)} 被截到“窗口减预留空间”）。`);
            } else {
              value = tr(`This model: summarization starts at ${number(fixed)} tokens (Start at).`,
                `此模型：达到 ${number(fixed)} 个 token 时开始摘要（触发阈值）。`);
            }
          } else if (fixed !== null) {
            value = tr(`This model's context window is unknown; summarization starts at ${number(fixed)} tokens (Start at).`,
              `该模型的上下文窗口未知；达到 ${number(fixed)} 个 token 时开始摘要（触发阈值）。`);
          } else {
            value = tr("This model's context window is unknown. Set Start at explicitly to enable automatic summaries.",
              "该模型的上下文窗口未知。请明确填写“触发阈值”以启用自动摘要。");
          }
          example.textContent = value;
          example.hidden = false;
        };
        threshold.addEventListener("input", updateExample);
        reserve.addEventListener("input", updateExample);
        const tuning = el("div", "settings-block");
        tuning.append(el("h3", "", tr("When to summarize", "何时压缩")),
          card(tr("Start at", "触发阈值"), tr("Context size that triggers a summary. Auto uses the model window "
            + "minus Headroom. Umivo summarizes when the context exceeds this value; a larger value is capped "
            + "at the window minus Headroom. If the window is unknown, set a value explicitly.",
            "触发摘要的上下文大小。自动使用“模型窗口减去预留空间”。上下文超过该值时开始摘要；更大的值会被"
            + "截到“窗口减预留空间”。如果窗口未知，请明确填写。"), unit(threshold, "tokens")),
          card(tr("Headroom", "预留空间"), tr("Tokens kept free for the model's next reply and tool calls. "
            + "A larger value starts summarization earlier and reduces overflow risk.",
            "为模型的下一次回复和工具调用预留的 token。该值越大，摘要开始得越早，溢出风险越低。"),
            unit(reserve, "tokens")),
          card(tr("Keep recent", "保留最近"), tr("Tokens kept verbatim after summarizing, rounded to whole "
            + "messages. Tool calls stay with their results. Larger values preserve more detail.",
            "摘要后原样保留的 token 数，会取整到完整消息。工具调用与其结果不会被拆开。该值越大，保留的细节越多。"),
            unit(recent, "tokens")),
          disclosure(tr("Per-model overrides", "按模型覆盖"), overrides.wrap));
        tuning.hidden = !enabled;
        const target = select([["defaults", tr("New conversations", "新会话")],
          ...(sid ? [["current", tr("This conversation and new ones", "当前会话及新会话")]] : [])], scope,
        (v) => { scope = v; draw(); });
        target.setAttribute("aria-label", tr("Apply to", "应用于"));
        const applyHelp = current
          ? tr("Save for this conversation and as the default for new ones. Other conversations keep their own settings.",
            "保存到当前会话，并作为新会话的默认值。其他会话保留自己的设置。")
          : tr("Save as the default for new conversations. Other conversations keep their own settings.",
            "保存为新会话的默认值。其他会话保留自己的设置。");
        const save = button(tr("Save", "保存"), async () => {
          const next = { enabled, threshold_tokens: threshold.value.trim() ? Number(threshold.value) : null,
            reserve_tokens: Number(reserve.value), keep_recent_tokens: Number(recent.value) };
          if (overrides.input.value.trim()) next.model_overrides = JSON.parse(overrides.input.value);
          if (Array.isArray(saved.pinned_constraints)) next.pinned_constraints = saved.pinned_constraints;
          if (current) {
            const result = await api(`/api/sessions/${sid}/config`, { key: "compaction", value: next });
            if (view.session === sid) setState(result.state);
            if (!result.state.busy) defaults = next;
            toast(result.state.busy ? tr("Applies after the current turn", "将在当前轮次结束后生效")
              : tr("Context settings saved", "上下文设置已保存"));
          } else {
            await post("advanced", { values: { compaction: next } });
            defaults = next;
            toast(tr("Defaults saved for new conversations", "已保存新会话默认值"));
          }
        }, "ink");
        body.replaceChildren(
          card(tr("Summarize automatically", "自动压缩"), tr("By default, the model manages its history. "
            + "An emergency summary may be needed near the context limit. Enable automatic summaries to set an earlier threshold.",
            "默认由模型管理历史记录。接近上下文上限时可能需要紧急摘要。开启自动摘要可设置更早的触发阈值。"), toggle(enabled, (on) => {
            enabled = on; tuning.hidden = !on; updateExample();
          }, tr("Summarize automatically", "自动压缩"))),
          ...(sid ? [card(tr("Apply to", "应用于"), applyHelp, target)] : []),
          tuning,
          example,
          actions("", save),
          text(tr("Summaries lose detail and cost extra tokens. The full transcript is archived before older "
            + "messages are replaced.", "摘要会丢失细节，并产生额外用量。替换较早消息前会归档完整对话记录。")));
        updateExample();
      };
      draw();
    },
    // Models, as a newcomer meets it: what new conversations will use and whether it works, the connections as
    // rows that open in place (model from a list, effort from three steps, the key pasted where it is missing),
    // and adding one as two steps: pick a service, then sign in or paste its key. Everything else about a
    // connection (protocol, endpoint, gateway, limits) is under its Advanced settings, the full editor.
    async models(body, sid, options = {}) {
      if (modelsView.advanced === "active") {
        modelsView.advanced = (await request("connections")).active;
        if (!active(body)) return;
      }
      if (modelsView.advanced) {
        const back = button(tr("Back to Models", "返回模型"), () => {
          modelsView.advanced = null; panels.models(body, sid, options);
        }, "quiet-btn back-link");
        back.prepend(icon("back"));
        const inner = el("div", "workbench");
        inner.dataset.section = "models";
        body.replaceChildren(back, inner);
        await panels.connections(inner, sid, { ...options, connectionId: modelsView.advanced,
          selected: (id) => { modelsView.advanced = id; options.selected?.(id); } });
        return;
      }
      let data = await request("connections");
      if (!active(body)) return;
      body.classList.add("models-simple");
      const ordered = [...data.presets.filter((p) => p.id === "umivo"),
        ...data.presets.filter((p) => p.id === "chatgpt"),
        ...data.presets.filter((p) => !["umivo", "chatgpt", "custom", "ollama", "lmstudio"].includes(p.id)),
        ...["ollama", "lmstudio", "custom"].map((id) => data.presets.find((p) => p.id === id)).filter(Boolean)];
      // the service a connection is to; none for a gateway, which routes each model where its name says, whatever
      // the endpoint left beside it
      const serviceOf = (p) => p.config.gateway ? null : data.presets.find((x) => x.name === p.name)
        || data.presets.find((x) => x.id !== "custom" && (x.config.api_base || "") === (p.config.api_base || "")
          && x.config.provider === p.config.provider
          && (x.config.auth === "chatgpt") === (p.config.auth === "chatgpt"));
      const mark = (p) => {
        const initial = ((p.name || "?").trim() || "?").slice(0, 1).toUpperCase(), service = serviceOf(p);
        if (p.config.gateway) return brandTile([], initial);
        return service ? serviceTile(service.id, initial) : brandTile([p.config.model || p.default_model], initial);
      };
      // a model as people say it (Claude Opus 5.5), with the gateway's word for where it comes from (acme);
      // the exact ID stays in the tooltip and in what is saved
      const modelOf = (p) => p.config.model || p.default_model || "";
      const nameOf = (id) => id ? [modelLabel(id), modelSource(id)].filter(Boolean).join(" · ") : "";
      const isUmivo = (p) => serviceOf(p)?.id === "umivo" || p.config.api_key_env === "UMIVO_API_KEY";
      const signs = (p) => p.config.provider === "copilot" || p.config.auth === "chatgpt"
        || (serviceOf(p)?.id === "chatgpt") || isUmivo(p);
      const refreshConnections = async ({ overview = true, resetPicker = false, beforeDraw = null } = {}) => {
        if (overview) await loadOverview();
        if (resetPicker) { view.models = null; if (!view.session) drawModel(); }
        else if (overview && !view.session) { view.models = null; drawModel(); }
        data = await request("connections");
        beforeDraw?.();
        if (active(body)) draw();
      };
      const finishUmivoSignIn = async () => {
        await refreshConnections({
          beforeDraw: () => {
            const found = data.items.find((p) => isUmivo(p));
            modelsView.adding = null;
            modelsView.replacing = false;
            if (found) { modelsView.open = found.id; connectionChecks.delete(found.id); }
          },
        });
        toast(tr("Signed in to Umivo", "已登录 Umivo"));
      };
      const umivoPhoneControls = (btnLabel) => {
        const phoneBox = textBox("", "tel", "+7 (999) 123-45-67");
        phoneBox.autocomplete = "tel";
        phoneBox.setAttribute("aria-label", tr("Phone number", "手机号"));
        const phoneBtn = button(btnLabel, async () => {
          const phone = phoneBox.value.trim();
          if (!phone) { phoneBox.focus(); return; }
          await signIn(finishUmivoSignIn, "umivo", false, { method: "phone", phone });
        });
        phoneBox.addEventListener("keydown", (event) => { if (event.key === "Enter") phoneBtn.click(); });
        return [phoneBox, phoneBtn];
      };
      const state = (p) => p.credential?.ready ? ["ok", tr("Ready", "可以使用")]
        : signs(p) || p.config.auth === "google" ? ["warn", tr("Needs you to sign in", "需要登录")]
          : ["warn", tr("Needs an API key", "需要 API 密钥")];
      const save = async (p, change, key = null) => {
        await post("connection", { id: p.id, name: p.name, config: { ...p.config, ...change }, key });
        await refreshConnections();
      };
      const draw = () => {
        const current = data.items.find((p) => p.id === data.active);
        if (modelsView.open === undefined) {
          const first = current?.credential?.ready ? null : (current || null);
          modelsView.open = first ? first.id : null;
          if (!data.items.some((p) => p.credential?.ready)) modelsView.adding = modelsView.adding || "pick";
        }
        const nodes = [];
        // what new conversations use, and whether it works yet
        const hero = el("div", "models-hero");
        if (current) {
          const [tone, said] = state(current);
          const words = el("div", "what");
          const id = modelOf(current), title = el("b", "raw", id ? modelLabel(id) : current.name);
          title.title = id;
          words.append(el("span", "eyebrow", tr("New conversations use", "新会话将使用")), title,
            el("span", `status ${tone}`, [current.name, modelSource(id), said].filter(Boolean).join(" · ")));
          // the model's brand in the large tile: what new conversations use is a model, not a route
          const tile = brandTile([id], ((current.name || "?").trim() || "?").slice(0, 1).toUpperCase());
          tile.classList.add("large");
          hero.append(tile, words);
        } else {
          hero.append(el("div", "what", tr("No model is set up yet. Pick a service below to start.",
            "还没有可用的模型。在下面选择一个服务开始。")));
        }
        nodes.push(hero);
        if (modelsView.adding) nodes.push(...adding());
        else {
          const add = button(tr("Add connection", "添加连接"), () => { modelsView.adding = "pick"; draw(); }, "quiet-btn");
          add.prepend(icon("plus"));
          nodes.push(heading(tr("Your connections", "你的连接"), add));
          for (const p of data.items) nodes.push(...row(p, p.id === data.active));
        }
        body.replaceChildren(...nodes);
      };
      const row = (p, isDefault) => {
        const open = modelsView.open === p.id;
        const line = el("div", "card svc model-conn");
        line.dataset.connection = p.id;
        line.tabIndex = 0;
        line.setAttribute("role", "button");
        line.setAttribute("aria-expanded", String(open));
        const [tone, said] = state(p), what = el("div", "what"), sub = el("span", "svc-line");
        what.append(el("b", "raw", p.name));
        const shown = el("span", "svc-detail", nameOf(modelOf(p)));
        shown.title = modelOf(p);
        sub.append(shown, el("span", `state ${tone}`, said));
        what.append(sub);
        line.append(mark(p), what);
        if (isDefault) line.append(defaultBadge());
        else {
          const use = button(tr("Make default", "设为默认"), async () => {
            await post("connection", { id: p.id, operation: "activate" });
            await refreshConnections();
            toast(tr(`New conversations will use ${p.name}`, `新会话将使用 ${p.name}`));
          });
          use.classList.add("reveal");
          line.append(use);
        }
        const chevron = icon("down");
        chevron.classList.add("chevron");
        line.append(chevron);
        const toggleOpen = (event) => {
          if (event.target.closest("button")) return;
          modelsView.open = open ? null : p.id; modelsView.replacing = false; draw();
        };
        line.addEventListener("click", toggleOpen);
        line.addEventListener("keydown", (event) => {
          if (event.target === line && (event.key === "Enter" || event.key === " ")) {
            event.preventDefault(); toggleOpen(event);
          }
        });
        if (!open) return [line];
        line.classList.add("open");
        return [line, ...details(p, isDefault)];
      };
      const details = (p, isDefault) => {
        const rows = [];
        const sub = (title, detail, ...controls) => { const c = card(title, detail, ...controls);
          c.classList.add("conn-sub"); return c; };
        // the key first when it is missing: nothing else works without it
        const keyRow = () => {
          if (p.config.auth === "none") return sub(tr("Key", "密钥"), tr("Not needed for this service.", "这个服务不需要密钥。"));
          if (p.config.provider === "copilot") {
            return sub("GitHub Copilot", p.credential?.ready
              ? tr("Signed in with your Copilot subscription.", "已用你的 Copilot 订阅登录。")
              : tr("Requires the optional official SDK; uses your Copilot subscription.",
                "需要安装可选的官方 SDK；使用你的 Copilot 订阅。"),
            button(tr("Sign in with GitHub", "使用 GitHub 登录"), () => signIn(
              () => refreshConnections({ overview: false }), "copilot"), "ink"));
          }
          if (isUmivo(p)) {
            if (p.credential?.ready) {
              const detail = p.credential?.detail
                || (p.credential?.source === "environment"
                  ? tr("From your environment.", "来自环境变量。")
                  : tr("Signed in to your umivo.pro account.", "已登录你的 umivo.pro 账号。"));
              const controls = [button(tr("Plan limits", "订阅额度"), () => openSettings("usage"))];
              if (p.credential?.saved || p.credential?.source === "sign-in") {
                controls.push(button(tr("Sign out", "退出登录"), async () => {
                  await api("/api/logout", { service: "umivo" });
                  await refreshConnections({ beforeDraw: () => connectionChecks.delete(p.id) });
                  toast(tr("Signed out of Umivo", "已退出 Umivo"));
                }));
              }
              const r = sub("Umivo", detail, ...controls);
              r.classList.add("umivo-account-card");
              return r;
            }
            const googleBtn = button(tr("Sign in with Google", "使用 Google 登录"),
              () => signIn(finishUmivoSignIn, "umivo", false, { method: "google" }), "ink");
            const r = sub("Umivo", tr("Sign in with Google or your phone via @umivoai.",
              "使用 Google 或通过 @umivoai 手机号登录。"), googleBtn, ...umivoPhoneControls(tr("By phone", "手机号登录")));
            r.classList.add("key-entry", "umivo-account-card");
            return r;
          }
          if (signs(p)) {
            if (p.credential?.ready) return sub(tr("ChatGPT", "ChatGPT"), tr("Signed in with your ChatGPT plan.",
              "已用你的 ChatGPT 订阅登录。"));
            return sub(tr("ChatGPT", "ChatGPT"), tr("Sign in with your ChatGPT plan to use it.",
              "用你的 ChatGPT 订阅登录后即可使用。"), button(tr("Sign in with ChatGPT", "使用 ChatGPT 登录"),
              () => signIn(() => refreshConnections({ overview: false })), "ink"));
          }
          // Vertex AI: Google's own tools keep the sign-in; there is no key to paste here
          if (p.config.auth === "google") return sub(tr("Google Cloud sign-in", "Google Cloud 登录"),
            p.credential?.ready ? tr("Found on this computer.", "已在本机找到。")
              : tr("Run `gcloud auth application-default login`, and install umivo[vertex].",
                "请运行 `gcloud auth application-default login`，并安装 umivo[vertex]。"));
          const box = textBox("", "password", tr("Paste your API key", "粘贴 API 密钥"));
          box.autocomplete = "new-password";
          box.setAttribute("aria-label", "API key");
          const keep = button(tr("Save key", "保存密钥"), async () => {
            if (!box.value.trim()) { box.focus(); return; }
            await save(p, {}, box.value.trim());
            toast(tr("Key saved", "密钥已保存"));
          }, "ink");
          const where = { environment: tr("From your environment.", "来自环境变量。"),
            saved: tr("Saved on this computer.", "已保存在本机。") }[p.credential?.source];
          if (where && !modelsView.replacing) {
            const change = button(tr("Replace", "更换"), () => { modelsView.replacing = true; draw(); });
            return sub(tr("API key", "API 密钥"), where, change);
          }
          const r = sub(tr("API key", "API 密钥"), where || tr("Paste the key from your account with this service.",
            "粘贴你在这个服务上的账户密钥。"), box, keep);
          r.classList.add("key-entry");
          box.addEventListener("keydown", (event) => { if (event.key === "Enter") keep.click(); });
          if (!where) setTimeout(() => box.isConnected && box.focus());
          return r;
        };
        let editingKey = false;
        const keyCard = keyRow();
        keyCard.addEventListener("input", () => { editingKey = true; checkCard.updateCheck(); });
        rows.push(keyCard);
        // the model, from what the service lists; any other ID can still be typed
        const currentModel = p.config.model || "";
        let listed = connectionChecks.get(p.id)?.models;
        const picker = select([], "");
        picker.setAttribute("aria-label", tr("Model", "模型"));
        const fillPicker = () => {
          const names = [...new Set([currentModel, ...(p.models || listed || [])].filter(Boolean))];
          picker.replaceChildren();
          const option = (value, label) => { const o = el("option", "", label); o.value = value; o.title = value;
            picker.append(o); };
          const fallback = p.default_model ? nameOf(p.default_model) : "";
          option("", fallback ? tr(`Service default (${fallback})`, `服务默认（${fallback}）`)
            : tr("Service default", "服务默认"));
          names.forEach((n) => option(n, nameOf(n)));
          option("\u0000other", tr("Other model…", "其他模型…"));
          picker.value = currentModel;
        };
        fillPicker();
        const custom = textBox(currentModel, "text", tr("Model ID", "模型 ID"));
        custom.setAttribute("aria-label", tr("Model ID", "模型 ID"));
        custom.hidden = true;
        const choose = async (model) => {
          await save(p, { model });
          if (model && modelsView.pendingDefault === p.id) {
            modelsView.pendingDefault = null;
            await post("connection", { id: p.id, operation: "activate" });
            await refreshConnections();
            toast(tr(`New conversations will use ${modelLabel(model)}; another can be chosen here`,
              `新会话将使用 ${modelLabel(model)}，可在这里更换`));
          } else toast(tr("Model saved", "模型已保存"));
        };
        picker.addEventListener("change", guard(async () => {
          if (picker.value === "\u0000other") { custom.hidden = false; custom.focus(); return; }
          await choose(picker.value || null);
        }));
        custom.addEventListener("change", guard(async () => {
          if (custom.value.trim() === currentModel) return;
          await choose(custom.value.trim() || null);
        }));
        const modelCard = sub(tr("Model", "模型"), "", picker, custom);
        const modelDetail = el("span");
        modelCard.querySelector(".what").append(modelDetail);
        rows.push(modelCard);
        // Models: the list this connection's pickers offer. Saved names and names the last check found are shown
        // (plus names typed below); ticking only edits a per-connection draft, so nothing is fetched or redrawn.
        const modelsCard = sub(tr("Model list", "模型列表"), "");
        modelsCard.classList.add("model-list-card");
        const modelStatus = el("span", "model-list-status");
        modelStatus.setAttribute("role", "status");
        modelsCard.querySelector(".what").append(modelStatus);
        const modelFilter = textBox("", "search", tr("Filter models", "筛选模型"));
        modelFilter.setAttribute("aria-label", tr("Filter models", "筛选模型"));
        modelFilter.hidden = true;
        const addBox = textBox("", "text", tr("Add model ID", "添加模型 ID"));
        addBox.setAttribute("aria-label", tr("Add model ID", "添加模型 ID"));
        const checklist = el("div", "model-checklist");
        const modelListDraft = () => {
          let draft = modelListDrafts.get(p.id);
          if (!draft) {
            draft = { checked: new Set(p.models || []), added: [] };
            modelListDrafts.set(p.id, draft);
          }
          return draft;
        };
        // the candidates in the checklist's own order (default, saved, discovered, typed), independent of the
        // filter: saving and the limit checks use the same order the rows are shown in
        const candidateNames = () => [...new Set([...(currentModel ? [currentModel] : []), ...(p.models || []),
          ...(listed || []), ...(modelListDrafts.get(p.id)?.added || [])])];
        const updateSavedModels = async (names, message) => {
          await post("connection", { operation: "models", id: p.id, models: names });
          await refreshConnections({ resetPicker: true, beforeDraw: () => modelListDrafts.delete(p.id) });
          toast(message);
        };
        const saveList = button(tr("Save list", "保存列表"), () => {
          const draft = modelListDrafts.get(p.id), checked = draft ? draft.checked : new Set(p.models || []);
          return updateSavedModels(candidateNames().filter((name) => name === currentModel || checked.has(name)),
            tr("Model list saved", "模型列表已保存"));
        }, "ink");
        const useService = button(tr("Use the service's list", "使用服务列表"), () => updateSavedModels([],
          tr("Saved list removed; pickers ask the service again", "已移除保存列表；选择器将重新询问服务")));
        const updateSaveButton = () => {
          const draft = modelListDrafts.get(p.id);
          const checked = draft ? draft.checked : new Set(p.models || []);
          const names = candidateNames().filter((name) => name === currentModel || checked.has(name));
          let reason = "";
          if (!names.length) {
            reason = tr("Tick the models to offer — up to 1000.",
              "勾选要提供的模型 —— 最多 1000 个。");
          } else if (names.length > 1000) {
            reason = tr(`At most 1000 models; ${names.length} are ticked.`,
              `最多 1000 个模型；已勾选 ${names.length} 个。`);
          } else if (names.some((name) => name.length > 1000)) {
            reason = tr("Each model ID is at most 1000 characters.", "每个模型 ID 最多 1000 个字符。");
          } else if (JSON.stringify(names).length > 100000) {
            reason = tr("The list is too large to save.", "列表过大，无法保存。");
          }
          saveList.disabled = Boolean(reason);
          saveList.title = reason;
          // button() re-enables its node after a run, so this must run on every draw, not before a click
          useService.disabled = !p.models?.length;
          useService.title = p.models?.length ? ""
            : tr("No saved list to remove", "没有可移除的已保存列表");
        };
        checklist.addEventListener("change", (event) => {
          const box = event.target;
          if (!box.matches?.('input[type="checkbox"][data-name]')) return;
          const d = modelListDraft();
          if (box.checked) d.checked.add(box.dataset.name); else d.checked.delete(box.dataset.name);
          updateSaveButton();
        });
        const drawModelsList = () => {
          const discovered = new Set(listed || []), saved = new Set(p.models || []);
          const draft = modelListDrafts.get(p.id), typed = new Set(draft?.added);
          const all = candidateNames(), query = modelFilter.value.trim().toLowerCase();
          // a check that finishes while the person ticks must not drop their place
          const focusedName = checklist.contains(document.activeElement)
            ? document.activeElement.closest(".model-checklist-row")?.querySelector("input")?.dataset.name : null;
          const checklistScroll = checklist.scrollTop;
          const frag = document.createDocumentFragment();
          let focusBox = null;
          for (const name of all) {
            if (query && !name.toLowerCase().includes(query)) continue;
            const row = el("label", "model-checklist-row");
            const box = el("input");
            box.type = "checkbox";
            box.dataset.name = name;
            const isDefault = name === currentModel;
            box.checked = isDefault || (draft ? draft.checked.has(name) : saved.has(name));
            box.disabled = isDefault;    // the composer shows the in-use model only when the list has it
            if (name === focusedName) focusBox = box;
            row.append(box, el("span", "model-checklist-name", name));
            if (saved.has(name)) row.append(el("span", "model-checklist-mark", tr("saved", "已保存")));
            if (listed && !discovered.has(name) && !typed.has(name)) {
              row.append(el("span", "model-checklist-mark", tr("not listed by the service", "服务未列出")));
            }
            frag.append(row);
          }
          checklist.replaceChildren(frag);
          if (focusBox) { focusBox.focus(); checklist.scrollTop = checklistScroll; }
          modelFilter.hidden = all.length <= 10;
          modelStatus.textContent = saved.size
            ? tr(`Saved list: ${saved.size} models — pickers use it without asking the service`,
              `已保存列表：${saved.size} 个模型 —— 选择器无需询问服务即可使用`)
            : tr("No saved list — pickers ask the service", "没有已保存列表 —— 选择器会询问服务");
          updateSaveButton();
        };
        const addName = button(tr("Add", "添加"), () => {
          const name = addBox.value.trim();
          if (!name) return;
          const draft = modelListDraft();
          if (!draft.added.includes(name)) { draft.added.push(name); draft.checked.add(name); }
          addBox.value = "";
          drawModelsList();
        });
        modelFilter.addEventListener("input", drawModelsList);
        addBox.addEventListener("keydown", (event) => {
          if (event.key === "Enter") { event.preventDefault(); addName.click(); }
        });
        const modelTools = el("div", "model-list-tools");
        modelTools.append(modelFilter, addBox, addName, saveList, useService);
        modelsCard.append(modelTools, checklist);
        drawModelsList();
        const updateModels = (check) => {
          listed = check?.models;
          const selected = picker.value;
          fillPicker();
          if ([...picker.options].some((o) => o.value === selected)) picker.value = selected;
          const offered = p.models?.length ? p.models : listed;
          const detail = modelsView.pendingDefault === p.id && !offered?.length
            ? tr("Choose a model to start using this connection.", "选择一个模型后即可开始使用这个连接。")
            : check?.pending ? tr("Loading the models this service offers…", "正在读取这个服务提供的模型…")
              : !offered?.length
                ? tr("Choose Other model to type a model ID.", "可选“其他模型…”手动填写模型 ID。")
                : tr("Pick one, or choose Other model to type one.", "选择一个，或选“其他模型…”手动填写。");
          modelDetail.textContent = detail;
          if (offered?.length && modelsView.pendingDefault === p.id && !p.config.model && selected !== "\u0000other") {
            guard(() => choose(offered[0]))();
          }
          if (!check?.pending) drawModelsList();   // a pending re-check must not rebuild under a ticking finger
        };
        const checkCard = connectionCheckCard(p.id, sid, () => !editingKey, updateModels);
        checkCard.classList.add("conn-sub");
        rows.push(checkCard);
        rows.push(modelsCard);
        if (p.credential?.ready && !connectionChecks.has(p.id)) checkConnection(p.id, sid);
        // effort in three steps, with the model's own default first
        const efforts = [["", tr("Default", "默认")], ["low", tr("Low", "低")], ["medium", tr("Medium", "中")],
          ["high", tr("High", "高")]];
        const effortNow = p.config.reasoning_effort || "";
        if (effortNow && !efforts.some(([v]) => v === effortNow)) efforts.push([effortNow, effortNow]);
        rows.push(sub(tr("Thinking", "思考强度"), tr("How hard the model thinks before it answers.",
          "模型回答前思考的深度。"), seg(efforts, effortNow, guard(async (v) => {
          await save(p, { reasoning_effort: v || null });
          toast(tr("Saved", "已保存"));
        }))));
        const more = el("div", "card conn-sub conn-links");
        const advanced = button(tr("Advanced settings", "高级设置"), () => {
          modelsView.advanced = p.id; panels.models(body, sid, options);
        }, "quiet-btn");
        more.append(advanced);
        if (!isDefault) {
          more.append(deleteConnectionButton(p.id, () => refreshConnections({ overview: false }), "quiet-btn danger"));
        }
        rows.push(more);
        return rows;
      };
      // adding a connection: the service first, then how to reach it
      const adding = () => {
        const nodes = [];
        const cancel = data.items.length ? button(tr("Cancel", "取消"), () => { modelsView.adding = null; draw(); },
          "quiet-btn") : null;
        if (modelsView.adding === "pick") {
          nodes.push(heading(tr("Add a connection", "添加连接"), ...(cancel ? [cancel] : [])),
            text(tr("Choose the service you have an account with.", "选择你有账户的服务。")));
          const grid = el("div", "service-grid");
          for (const preset of ordered) {
            const tile = el("button", "service-tile");
            tile.type = "button";
            tile.dataset.service = preset.id;
            const hint = preset.id === "umivo" ? tr("Umivo account: Google, phone or key", "Umivo 账号：Google、手机号或密钥")
              : preset.id === "copilot" ? tr("Your Copilot subscription, official SDK", "Copilot 订阅，官方 SDK")
              : preset.id === "chatgpt" ? tr("Your ChatGPT plan, no key", "用 ChatGPT 订阅，无需密钥")
              : ["ollama", "lmstudio"].includes(preset.id) ? tr("Runs on this computer", "在本机运行")
                : preset.id === "custom" ? tr("Any compatible endpoint", "任意兼容接口")
                  : preset.config.auth === "google" ? tr("Google Cloud sign-in, no key", "Google Cloud 登录，无需密钥")
                    : tr("API key", "API 密钥");
            const words = el("span", "words");
            words.append(el("b", "", preset.id === "chatgpt" ? "ChatGPT" : preset.name.replace(/ \(local\)$/, "")),
              el("span", "", hint));
            tile.append(preset.id === "custom" ? brandTile([], preset.name.slice(0, 1))
              : serviceTile(preset.id, preset.name.slice(0, 1)), words);
            tile.addEventListener("click", () => { modelsView.adding = preset.id; draw(); });
            grid.append(tile);
          }
          nodes.push(grid);
          return nodes;
        }
        const preset = data.presets.find((p) => p.id === modelsView.adding);
        if (!preset) { modelsView.adding = null; return []; }
        const back = button(tr("Other services", "选择其他服务"), () => { modelsView.adding = "pick"; draw(); },
          "quiet-btn back-link");
        back.prepend(icon("back"));
        const name = preset.id === "chatgpt" ? "ChatGPT" : preset.id === "custom" ? "" : preset.name;
        nodes.push(back, heading(tr(`Connect ${name || "a compatible service"}`,
          `连接 ${name || "兼容服务"}`), ...(cancel ? [cancel] : [])));
        const rows = [];
        const config = { ...preset.config };
        const fieldsOf = {};
        const named = textBox(name, "text", tr("e.g. Work gateway", "例如：工作网关"));
        named.setAttribute("aria-label", tr("Name", "名称"));
        if (preset.id === "custom") {
          rows.push(card(tr("Name", "名称"), tr("How it is listed here.", "在列表中显示的名称。"), named));
          fieldsOf.api_base = textBox("", "url", "https://…/v1");
          fieldsOf.api_base.setAttribute("aria-label", tr("Address", "地址"));
          rows.push(card(tr("Address", "地址"), tr("The service's API address, usually ending in /v1.",
            "服务的 API 地址，通常以 /v1 结尾。"), fieldsOf.api_base));
          const speaks = seg([["openai-chat", tr("OpenAI compatible", "OpenAI 兼容")], ["anthropic", "Anthropic"]],
            config.provider, (v) => {
              config.provider = v;
              speaks.querySelectorAll("button").forEach((b) => b.classList.toggle("on", b.dataset.value === v));
            });
          speaks.querySelectorAll("button").forEach((b, i) => { b.dataset.value = ["openai-chat", "anthropic"][i]; });
          rows.push(card(tr("Speaks", "接口类型"), "", speaks));
        } else if (config.auth === "none") {
          fieldsOf.api_base = textBox(config.api_base || "", "url", "http://localhost…");
          fieldsOf.api_base.setAttribute("aria-label", tr("Address", "地址"));
          rows.push(card(tr("Address", "地址"), tr("Where it runs on this computer.", "它在本机运行的地址。"),
            fieldsOf.api_base));
        }
        // what a service's address leaves open (Amazon Bedrock's region, an Azure resource), and the name Azure
        // calls a model by: asked here and filled in when the connection is added
        const placeNames = { region: [tr("Region", "区域"), tr("Where your account's models are enabled, like us-east-1.",
          "账户中模型已启用的区域，例如 us-east-1。")], resource: [tr("Resource", "资源名"),
          tr("Your resource's name, as it appears in its endpoint address.", "资源名称，即端点地址中的那一段。")],
          project: [tr("Project", "项目"), tr("Your Google Cloud project's ID, as `gcloud config get project` shows it.",
            "Google Cloud 项目 ID，即 `gcloud config get project` 显示的值。")] };
        const places = Object.entries(preset.places || {}).map(([place, spec]) => {
          const [title, hint] = placeNames[place] || [place, ""];
          const box = textBox(spec.value || "", "text", { region: "us-east-1", project: "my-project" }[place]
            || "my-resource");
          box.setAttribute("aria-label", title);
          rows.push(card(title, hint, box));
          return { place, spec, title, box };
        });
        const deployment = preset.deployment ? textBox(config.model || "", "text", config.model || "") : null;
        if (deployment) {
          deployment.setAttribute("aria-label", tr("Deployment", "部署名"));
          rows.push(card(tr("Deployment", "部署名"), tr("The name the model was given when it was deployed.",
            "部署模型时为它起的名称。"), deployment));
        }
        const key = textBox("", "password", tr("Paste your API key", "粘贴 API 密钥"));
        key.autocomplete = "new-password";
        key.setAttribute("aria-label", "API key");
        if (preset.id === "umivo") {
          rows.push(card(
            tr("Sign in with Google", "使用 Google 登录"),
            tr("One-click sign-in with your umivo.pro account.", "一键登录你的 umivo.pro 账号。"),
            button(tr("Sign in with Google", "使用 Google 登录"),
              () => signIn(finishUmivoSignIn, "umivo", false, { method: "google" }), "ink")));
          const phoneCard = card(
            tr("Sign in by phone", "手机号登录"),
            tr("Confirm your number via Telegram bot @umivoai.", "通过 Telegram 机器人 @umivoai 验证手机号。"),
            ...umivoPhoneControls(tr("Continue in Telegram", "前往 Telegram 验证")));
          phoneCard.classList.add("key-entry", "umivo-phone-card");
          rows.push(phoneCard);
        } else if (config.auth === "api_key") {
          const known = data.items.find((p) => p.config.api_key_env && p.config.api_key_env === config.api_key_env
            && p.credential?.ready);
          rows.push(card(tr("API key", "API 密钥"), known ? tr("Already on this computer; leave empty to use it.",
            "本机已有这个服务的密钥，留空即可使用。") : tr(`From your ${name || "service"} account.`,
            `在你的 ${name || "服务"} 账户中获取。`), key));
        }
        // Vertex AI: no key; requests are signed with the Google Cloud sign-in Google's own tools keep
        if (config.auth === "google") rows.push(card(tr("Google Cloud sign-in", "Google Cloud 登录"),
          preset.signin || tr("Found on this computer; requests are signed with it.", "已在本机找到，请求将用它签名。")));
        let asDefault = true;
        if (preset.id !== "umivo") {
          rows.push(card(tr("Use for new conversations", "用于新会话"), "", toggle(true, (on) => { asDefault = on; },
            tr("Use for new conversations", "用于新会话"))));
        }
        nodes.push(...rows);
        const unique = (n) => {
          const taken = new Set(data.items.map((p) => p.name));
          if (!taken.has(n)) return n;
          for (let i = 2; ; i++) if (!taken.has(`${n} ${i}`)) return `${n} ${i}`;
        };
        const saveError = el("span", "wb-error");
        saveError.setAttribute("role", "alert");
        const create = async () => {
          saveError.textContent = "";
          for (const [k, node] of Object.entries(fieldsOf)) config[k] = node.value.trim() || config[k] || null;
          if (places.length) {
            let address = preset.address;
            for (const { place, spec, title, box } of places) {
              const value = box.value.trim();
              if (!new RegExp(`^(?:${spec.pattern})$`).test(value)) throw new Error(tr(`Enter ${spec.what}.`,
                `请填写有效的${title}。`));
              address = address.replace(`{${place}}`, value);
            }
            config.api_base = address;
          }
          if (deployment) {
            if (!deployment.value.trim()) throw new Error(tr("Enter the deployment's name.", "请填写部署名。"));
            config.model = deployment.value.trim();
          }
          if (preset.id === "custom" && !fieldsOf.api_base.value.trim()) {
            saveError.textContent = tr("Enter the service's address.", "请填写服务地址。");
            return;
          }
          if (preset.id === "custom") config.auth = key.value.trim() ? "api_key" : "none";
          // a connection to this service that never worked (a new install's own) is finished, not doubled
          const unfinished = preset.id !== "custom" && data.items.find((p) => serviceOf(p)?.id === preset.id
            && !p.credential?.ready);
          // a local server or a custom endpoint has no model anyone could name in advance: it is saved first, and
          // made the default once a model is chosen from what it lists
          const later = asDefault && !config.model && ["ollama", "lmstudio", "custom"].includes(preset.id);
          const result = await post("connection", unfinished
            ? { id: unfinished.id, name: unfinished.name, config: { ...unfinished.config, ...config },
              key: key.value.trim() || null, default: asDefault && !later }
            : { name: unique(named.value.trim() || name || "Custom"), config, key: key.value.trim() || null,
              default: asDefault && !later }).catch((error) => {
            if (preset.id !== "custom") throw error;
            saveError.textContent = error.message;
            return null;
          });
          if (result === null) return;
          if (later) modelsView.pendingDefault = result?.id;
          await refreshConnections({
            beforeDraw: () => { modelsView.adding = null; modelsView.open = result?.id || null; },
          });
          toast(tr("Connection added", "连接已添加"));
        };
        if (preset.id === "umivo") {
          const ready = data.items.some((p) => isUmivo(p) && p.credential?.ready);
          const saveKeyBtn = button(tr("Save key", "保存密钥"), create, "ink");
          const keyCard = card(
            tr("API key", "API 密钥"),
            ready ? tr("Already on this computer; leave empty to use it.", "本机已有这个服务的密钥，留空即可使用。")
              : tr("Paste a key from your umivo.pro account.", "粘贴你的 umivo.pro 账号密钥。"),
            key, saveKeyBtn);
          keyCard.classList.add("key-entry");
          key.addEventListener("keydown", (event) => { if (event.key === "Enter" && !saveKeyBtn.disabled) saveKeyBtn.click(); });
          nodes.push(disclosure(tr("Or use an Umivo API key", "或使用 Umivo API 密钥"), keyCard));
          if (ready) {
            nodes.push(actions(tr("Already signed in to Umivo on this computer.", "本机已登录 Umivo。"),
              button(tr("Use Umivo", "使用 Umivo"), create, "ink")));
          } else {
            nodes.push(text(tr("After sign-in, Umivo connects to https://umivo.pro/v1 and loads your plan's models and 5h/7d limits.",
              "登录后，Umivo 将连接 https://umivo.pro/v1，并加载套餐模型及 5 小时 / 7 天额度。")));
          }
        } else if (preset.id === "copilot") {
          const ready = data.items.some((p) => p.config.provider === "copilot" && p.credential?.ready);
          nodes.push(actions(tr("Authorize with a GitHub device code. Requires umivo[copilot].",
            "通过 GitHub 设备码授权。需要安装 umivo[copilot]。"),
          button(ready ? tr("Add", "添加") : tr("Sign in with GitHub", "使用 GitHub 登录"),
            () => ready ? create() : signIn(create, "copilot"), "ink")));
        } else if (preset.id === "chatgpt") {
          const ready = data.items.some((p) => serviceOf(p)?.id === "chatgpt" && p.credential?.ready);
          nodes.push(actions(tr("Opens ChatGPT in your browser to sign in.", "将在浏览器中打开 ChatGPT 登录。"),
            button(ready ? tr("Add", "添加") : tr("Sign in with ChatGPT", "使用 ChatGPT 登录"),
              () => ready ? create() : signIn(create), "ink")));
        } else {
          const submit = actions("", button(tr("Add connection", "添加连接"), create, "ink"));
          if (preset.id === "custom") submit.prepend(saveError);
          nodes.push(submit);
        }
        return nodes;
      };
      // SDK startup can take time on first use; keep polling until the device code is ready.
      let signInSeq = 0;
      const signIn = async (then, service = "chatgpt", agreed = false, extra = null) => {
        const attempt = ++signInSeq;
        const payload = { service, ...(agreed ? { allow_plaintext: true } : {}), ...(extra || {}) };
        let { signin } = await api("/api/login", payload);
        if (attempt !== signInSeq || !active(body)) return;
        if (signin?.consent) {
          // Copilot's runtime runs with its keychain off: the person agrees to a credential file before any device
          // code is issued, instead of authorizing on GitHub and being refused afterwards.
          const ask = el("div", "card signin-consent", tr("Umivo runs the official Copilot runtime with its "
            + "system keychain turned off, so your GitHub sign-in is kept in a file under "
            + `${signin.consent} instead of the keychain.`,
            "Umivo 运行官方 Copilot 运行时时关闭了系统钥匙串，因此你的 GitHub 登录信息会保存在 "
            + `${signin.consent} 下的文件中，而不是钥匙串里。`));
          ask.setAttribute("role", "group");
          ask.append(actions("", button(tr("Cancel", "取消"), () => ask.remove()),
            button(tr("Continue", "继续"), () => { ask.remove(); return signIn(then, service, true, extra); }, "ink")));
          body.querySelector(".signin-consent")?.remove();
          body.prepend(ask);
          return;
        }
        let opened = false;
        const notice = el("div", "card", tr("Starting sign-in…", "正在启动登录…"));
        notice.setAttribute("role", "status");
        body.prepend(notice);
        try {
          for (let i = 0; i < 400 && active(body) && attempt === signInSeq; i++) {
            if (signin?.error) throw new Error(signin.error);
            if (signin?.url && !opened) {
              opened = true;
              window.open(signin.url, "_blank", "noopener");
              const isPhone = signin.mode === "phone";
              const bot = signin.bot || "umivoai";
              const link = el("a", "", isPhone
                ? tr(`Open Telegram (@${bot})`, `打开 Telegram (@${bot})`)
                : tr("Open sign-in page", "打开登录页面"));
              link.href = signin.url; link.target = "_blank"; link.rel = "noopener noreferrer";
              notice.replaceChildren(text(signin.code
                ? tr(`Enter code ${signin.code} on GitHub.`, `在 GitHub 上输入设备码 ${signin.code}。`)
                : isPhone
                  ? tr(`Confirm ${signin.phone || "your phone"} in Telegram (@${bot}).`,
                    `请在 Telegram (@${bot}) 中确认 ${signin.phone || "手机号"}。`)
                  : tr("Finish signing in in your browser.", "请在浏览器中完成登录。")), link);
            }
            if (signin?.done) { await then(); return; }
            await new Promise((r) => setTimeout(r, 1500));
            if (attempt !== signInSeq || !active(body)) return;
            const next = await api(withCwd("/api/settings")).catch(() => null);
            if (next?.signin) signin = next.signin;
          }
          if (active(body) && attempt === signInSeq) throw new Error(tr("Sign-in timed out. Try again.", "登录超时，请重试。"));
        } finally { notice.remove(); }
      };
      draw();
    },
    // how commands and requests behave, whatever the model: safety & sandbox, then commands/network at the foot of General
    async limits(body) {
      const data = await request("advanced");
      if (!active(body)) return;
      const values = data.values, nodes = {};
      const defaults = { request_max_retries: 4, stream_max_retries: 5, stream_idle_timeout_ms: 300000 };
      const number = (key, title, detail, word = "") => {
        const node = textBox(values[key] ?? defaults[key] ?? "", "number", "");
        node.setAttribute("aria-label", title);
        nodes[key] = node;
        return card(title, detail, word ? unit(node, word) : node);
      };
      // Built-in destructive command guard + default permissions + OS sandbox (macOS Seatbelt / Linux bwrap+Landlock / Windows Low-IL)
      let safeCommands = values.safe_commands !== false;
      let defaultPermMode = values.permission_mode || "turbo";
      let sbx = {
        mode: "workspace", backend: "auto", network: "full", allowed_domains: [],
        writable_paths: [], denied_read_paths: [], protect_git: true, allow_env_secrets: false,
        ...(data.sandbox_resolved || {}),
      };
      const host = data.sandbox_host || { supported: false, platform: "", backends: [] };
      const availNames = (host.backends || []).filter((b) => b.ok).map((b) => b.name);
      const sandboxSection = el("div", "safety-sandbox-section");
      const saveSandbox = async (patch) => {
        sbx = { ...sbx, ...patch };
        const payload = sbx.mode === "off" ? { ...sbx, mode: "off" } : { ...sbx };
        await post("advanced", { values: { sandbox: payload } });
        toast(tr("Saved for new conversations", "已保存，新会话生效"));
        drawSafety();
      };
      const drawSafety = () => {
        sandboxSection.replaceChildren();
        sandboxSection.append(el("h3", "", tr("Safety & sandbox", "安全与沙箱")));
        const permSeg = seg([
          ["ask", tr("Ask", "逐条确认", "Проверка")],
          ["default", tr("Default", "默认", "По умолчанию")],
          ["auto", tr("Auto", "自动", "Авто")],
          ["turbo", "Turbo"],
        ], defaultPermMode, guard(async (mode) => {
          defaultPermMode = mode;
          await post("advanced", { values: { permission_mode: mode } });
          toast(tr("Saved for new conversations", "已保存，新会话生效"));
          drawSafety();
        }));
        sandboxSection.append(card(
          tr("Default command permissions", "默认命令权限", "Локальные разрешения по умолчанию"),
          tr("By default, asks for confirmation before network access, git push, deletions, or edits outside the project.",
            "默认在联网、git push、删除或项目外修改前请求确认。",
            "По умолчанию запрашивает подтверждение перед выходом в сеть, git push, удалением и правками вне проекта."),
          permSeg));
        sandboxSection.append(card(
          tr("Protect against destructive commands", "危险命令保护"),
          tr("Blocks catastrophic shell commands (e.g. rm -rf /, disk wipe, system folder deletion) before they run.",
            "在执行前拦截灾难性命令（如 rm -rf /、清空磁盘或删除系统目录）。"),
          toggle(safeCommands, guard(async (on) => {
            safeCommands = on;
            await post("advanced", { values: { safe_commands: on } });
            toast(tr("Saved for new conversations", "已保存，新会话生效"));
          }), tr("Protect against destructive commands", "危险命令保护"))));
        const planOn = Boolean(window.umivoPlanMode?.get?.());
        const planCard = card(
          tr("Plan mode (read-only)", "计划模式（只读）", "Режим плана (только чтение)"),
          tr("The agent only reads code and writes a step-by-step plan first. File edits and risky commands stay blocked until you approve the plan (also available via /plan).",
            "代理先只读代码并制定分步计划；在您批准计划前禁止修改文件（也支持 /plan 命令）。",
            "Агент сначала только читает код и составляет пошаговый план. Все правки файлов и опасные команды заблокированы, пока вы не утвердите план (также доступна команда /plan)."),
          toggle(planOn, guard(async (on) => {
            await window.umivoPlanMode?.set?.(on);
            drawSafety();
          }), tr("Plan mode (read-only)", "计划模式（只读）", "Режим плана (только чтение)")));
        planCard.classList.add("plan-mode-card");
        sandboxSection.append(planCard);

        const sbxDetail = host.supported
          ? tr(`OS isolation (${availNames.join(", ")}): limits shell writes and hides ~/.ssh, ~/.aws and keys.`,
            `系统级隔离（${availNames.join(", ")}）：限制命令写入范围并隐藏 ~/.ssh、~/.aws 与密钥。`)
          : tr("Native OS sandbox is not available on this platform yet; destructive command protection stays active.",
            "当前平台暂不支持原生系统沙箱；危险命令保护依然生效。");
        const modeSeg = seg([
          ["off", tr("Off", "关闭")],
          ["workspace", tr("Workspace", "工作区")],
          ["read-only", tr("Read-only", "只读")],
        ], sbx.mode, guard(async (mode) => {
          if (mode !== "off" && !host.supported) {
            toast(tr("No native OS sandbox backend is available on this platform.",
              "当前平台没有可用的系统沙箱后端。"));
            drawSafety();
            return;
          }
          await saveSandbox({ mode });
        }));
        modeSeg.dataset.sandboxMode = sbx.mode;
        const sbxCard = card(tr("Command sandbox", "命令沙箱"), sbxDetail, modeSeg);
        sbxCard.classList.add("sandbox-mode-card");
        sandboxSection.append(sbxCard);

        if (sbx.mode !== "off") {
          const netSeg = seg([
            ["off", tr("Blocked", "禁止联网")],
            ["allowlist", tr("Allowlist", "白名单")],
            ["full", tr("Public", "公网")],
          ], sbx.network || "off", guard(async (net) => {
            await saveSandbox({ network: net });
          }));
          netSeg.dataset.sandboxNetwork = sbx.network || "off";
          sandboxSection.append(card(
            tr("Sandbox network", "沙箱网络"),
            tr("Blocked cuts off all network access; Allowlist permits only listed hosts; Public blocks local/private IPs.",
              "“禁止联网”完全断网；“白名单”仅放行指定域名；“公网”拦截本机与内网地址。"),
            netSeg));

          if (sbx.network === "allowlist") {
            const domainsBox = textBox((sbx.allowed_domains || []).join(", "), "text", "pypi.org, github.com");
            domainsBox.setAttribute("aria-label", tr("Allowed domains", "允许访问的域名"));
            const saveDomains = button(tr("Save", "保存"), async () => {
              const list = domainsBox.value.split(/[\s,]+/).map((s) => s.trim()).filter(Boolean);
              await saveSandbox({ allowed_domains: list });
            }, "ink");
            domainsBox.addEventListener("keydown", (event) => { if (event.key === "Enter") saveDomains.click(); });
            const domCard = card(
              tr("Allowed domains", "允许访问的域名"),
              tr("Comma-separated hostnames reachable through the sandbox proxy.", "通过沙箱代理放行的域名（逗号分隔）。"),
              domainsBox, saveDomains);
            domCard.classList.add("key-entry");
            sandboxSection.append(domCard);
          }

          sandboxSection.append(card(
            tr("Protect .git directory", "保护 .git 目录"),
            tr("Keep repository metadata read-only inside the sandbox so commands cannot rewrite Git history.",
              "在沙箱中将 .git 保持只读，防止命令改写 Git 历史。"),
            toggle(sbx.protect_git !== false, guard(async (on) => {
              await saveSandbox({ protect_git: on });
            }), tr("Protect .git directory", "保护 .git 目录"))));
        }
      };
      drawSafety();

      let network = values.unbounded_connection_retries ?? true;
      const policy = field(tr("Shell environment policy", "Shell 环境策略"), values.shell_environment_policy
        ? JSON.stringify(values.shell_environment_policy, null, 2) : "", "textarea");
      policy.input.setAttribute("aria-label", tr("Shell environment policy", "Shell 环境策略"));
      policy.wrap.querySelector("span").append(el("small", "", tr("Which variables commands see (JSON)",
        "命令可以读取哪些环境变量（JSON）")));
      const save = button(tr("Save", "保存"), async () => {
        const next = { unbounded_connection_retries: network };
        for (const [key, node] of Object.entries(nodes)) next[key] = node.value.trim() ? Number(node.value) : null;
        const typed = policy.input.value.trim();
        try { next.shell_environment_policy = typed ? JSON.parse(typed) : null; }
        catch { throw new Error(tr("The shell environment policy must be JSON.", "Shell 环境策略必须是 JSON。")); }
        await post("advanced", { values: next });
        toast(tr("Saved for new conversations", "已保存，新会话生效"));
      }, "ink");
      body.replaceChildren(
        sandboxSection,
        disclosure(tr("Commands and network", "命令与网络"),
          number("bash_timeout_s", tr("Command timeout", "命令超时"), tr("How long one shell command may run",
            "单条 shell 命令的最长运行时间"), "s"),
          number("request_max_retries", tr("Request retries", "请求重试"), tr("When a request fails", "请求失败时")),
          number("stream_max_retries", tr("Reconnects", "重连次数"), tr("When a reply's stream breaks", "回复流中断时")),
          number("stream_idle_timeout_ms", tr("Silence before reconnecting", "重连前的静默时长"), "", "ms"),
          number("retry_budget_s", tr("Retry wait budget", "累计重试等待上限"), tr("Optional; excludes request time",
            "可选；不含请求本身的耗时"), "s"),
          card(tr("Wait for the network", "等待网络恢复"), tr("Keep retrying while the connection is down",
            "断网时持续重试"), toggle(network, (on) => { network = on; }, tr("Wait for the network", "等待网络恢复"))),
          policy.wrap,
          actions(tr("New conversations use these.", "新会话使用这些设置。"), save)));
    },
    async connections(body, sid, options = {}) {
      let data = await request("connections");
      if (!active(body)) return;
      const fallbackDraft = () => {
        const p = data.presets?.[0];
        return { name: p && p.id !== "custom" ? p.name : "", config: { ...(p?.config || {}) }, preset: p?.id || "custom" };
      };
      let selected = data.items.find((p) => p.id === options.connectionId)
        || data.items.find((p) => p.id === data.active)
        || data.items[0] || fallbackDraft();
      let dirty = false;
      const discard = async () => !dirty || await confirmDialog(tr("Discard unsaved changes?", "放弃未保存的修改？"),
        tr("The saved connection will not change.", "不会修改已保存的连接。"), tr("Discard changes", "放弃修改"));
      const reload = async (id) => {
        options.selected?.(id);
        if (options.saved) await options.saved();
        else {
          data = await request("connections");
          if (active(body)) await redraw(data.items.find((p) => p.id === id)
            || data.items.find((p) => p.id === data.active));
        }
      };
      // what a row says under its name: the model, then whether it can be used yet
      const status = (p) => {
        const source = p.credential?.source, signs = p.config.auth === "chatgpt" || p.config.provider === "copilot";
        const said = { environment: tr("Key from environment", "密钥来自环境变量"), saved: tr("Key saved", "密钥已保存"),
          "sign-in": tr("Signed in", "已登录"), none: tr("No key needed", "无需密钥") }[source];
        return [p.config.model || p.default_model || tr("Service default", "服务默认"),
          said || (signs ? tr("Sign in below", "请在下方登录") : tr("Needs a key", "需要密钥")), !said];
      };
      // a connection's mark: its service's brand, or for a gateway or a custom endpoint the brand of its model
      const brands = (p) => {
        const preset = data.presets.find((x) => x.id === p.preset || x.name === p.name);
        return [preset && serviceBrand(preset.id), p.config?.model || p.default_model];
      };
      const redraw = async (profile) => {
        profile = profile || data.items[0] || fallbackDraft();
        selected = profile; dirty = false;
        options.selected?.(profile.id);
        body.classList.add("connections-panel");
        // Every saved connection in sight, one row each: which is the default and which still needs a key is read
        // at a glance, and the one being edited is the one lit.
        const list = el("div", "connection-list");
        list.setAttribute("role", "list");
        list.setAttribute("aria-label", "Saved connections");
        const pick = async (p) => {
          if (p.id === selected.id) return;
          if (await discard()) await redraw(p);
        };
        const rowOf = (p) => {
          const row = el("div", "card svc connection-row");
          row.setAttribute("role", "listitem");
          row.dataset.connection = p.id || "";
          const isDefault = p.id && p.id === data.active, editing = p === profile || (p.id && p.id === profile.id);
          if (isDefault) row.classList.add("svc-current");
          if (editing) { row.classList.add("selected"); row.setAttribute("aria-current", "true"); }
          const tile = brandTile(brands(p), ((p.name || "+").trim() || "+").slice(0, 1).toUpperCase());
          const what = el("div", "what");
          // a name the person gave is theirs: "Gateway" stays Gateway in Chinese too
          what.append(el("b", p.name ? "raw" : "", p.name || tr("New connection", "新连接")));
          if (p.id) {
            const [model, state, missing] = status(p);
            const line = el("span", "svc-line");
            line.append(el("span", "svc-detail mono", model), el("span", missing ? "state warn" : "state", state));
            what.append(line);
          } else what.append(el("span", "", tr("Not saved yet", "尚未保存")));
          row.append(tile, what);
          if (isDefault) row.append(defaultBadge());
          else if (p.id) {
            const makeDefault = button(tr("Make default", "设为默认"), async () => {
              if (dirty) throw new Error(tr("Save or cancel your changes first.", "请先保存或取消修改。"));
              await post("connection", { id: p.id, operation: "activate" });
              await loadOverview();
              await reload(p.id);
              toast(tr(`New conversations will use ${p.name}`, `新会话将使用 ${p.name}`));
            });
            makeDefault.classList.add("reveal");
            row.append(makeDefault);
          }
          if (p.id && !editing) {
            row.tabIndex = 0;
            row.title = tr("Edit this connection", "编辑这个连接");
            row.addEventListener("click", guard(async (event) => {
              if (!event.target.closest("button")) await pick(p);
            }));
            row.addEventListener("keydown", guard(async (event) => {
              if (event.target === row && (event.key === "Enter" || event.key === " ")) {
                event.preventDefault(); await pick(p);
              }
            }));
          }
          return row;
        };
        for (const p of data.items) list.append(rowOf(p));
        if (!profile.id) list.append(rowOf(profile));
        const add = button(tr("Add connection", "添加连接"), async () => {
          if (!await discard()) return;
          const preset = data.presets[0];
          await redraw({ name: "", config: { ...preset.config }, preset: preset.id });
        }, "quiet-btn");
        add.prepend(icon("plus"));
        add.disabled = !profile.id;
        const editor = el("div", "connection-editor");
        const title = profile.id ? tr(`Edit ${profile.name}`, `编辑 ${profile.name}`)
          : tr("New connection", "新连接");
        body.replaceChildren(heading(tr("Connections", "连接"), add), list, heading(title), editor);
        const footer = [];
        if (profile.id && profile.id !== data.active) {
          footer.push(deleteConnectionButton(profile.id, () => reload(data.active), "danger quiet-btn delete"));
        }
        footer.push(button(profile.id ? tr("Cancel changes", "取消修改") : tr("Cancel", "取消"), async () => {
          if (await discard()) await redraw(data.items.find((p) => p.id === (profile.id || data.active)));
        }));
        await panels.modelConfiguration(editor, { ...options, connection: profile, footer,
          presets: profile.id ? null : data.presets, pickPreset: async (id) => {
            const preset = data.presets.find((p) => p.id === id);
            if (!await discard()) return false;
            await redraw({ name: preset.id === "custom" ? "" : preset.name, config: { ...preset.config },
              preset: preset.id });
            return true;
          },
          isDefault: profile.id === data.active, saved: async (result) => {
            dirty = false;
            await reload(result?.id || profile.id);
          } });
        if (!active(editor)) return;
        editor.addEventListener("input", () => { dirty = true; });
        editor.addEventListener("change", () => { dirty = true; });
        editor.addEventListener("click", (event) => {
          if (event.target.closest('[role="switch"]')) dirty = true;
        });
      };
      await redraw(selected);
    },
    async modelConfiguration(body, options = {}) {
      const data = await request("advanced");
      if (!active(body)) return;
      const profile = options.connection, values = profile.config;
      const profileName = textBox(profile.name || "", "text", tr("e.g. Work gateway", "例如：工作网关"));
      profileName.setAttribute("aria-label", "Connection name");
      let makeDefault = false, removeKey = false;
      const protocols = { "openai-responses": "OpenAI Responses", "openai-chat": "OpenAI Chat Completions",
        anthropic: "Anthropic Messages", copilot: "GitHub Copilot (official SDK)" };
      const provider = select(data.providers.map((p) => [p, protocols[p] || p]), values.provider || "openai-responses");
      provider.setAttribute("aria-label", "Protocol");
      const authentication = select([["auto", tr("Automatic", "自动")], ["api_key", tr("API key", "API 密钥")],
        ["chatgpt", tr("ChatGPT sign-in", "ChatGPT 登录")], ["google", tr("Google Cloud sign-in", "Google Cloud 登录")],
        ["none", tr("No authentication", "无需认证")]],
      values.auth || "auto");
      authentication.setAttribute("aria-label", "Authentication");
      const fields = {}, numbers = new Set(["context_window", "max_output_tokens"]);
      const entry = (key, title, detail, placeholder = "", word = "") => {
        const node = textBox(values[key] ?? "", numbers.has(key) ? "number" : "text", placeholder);
        node.setAttribute("aria-label", title);
        fields[key] = node;
        return card(title, detail, word ? unit(node, word) : node);
      };
      const ready = profile.credential?.ready;
      const key = textBox("", "password", !ready ? tr("Paste your API key", "粘贴 API 密钥")
        : tr("Leave empty to keep the saved key", "留空保留已保存的密钥"));
      key.autocomplete = "new-password";
      key.setAttribute("aria-label", "API key");
      const jsonField = (name, title, detail) => {
        const f = field(title, values[name] ? JSON.stringify(values[name], null, 2) : "", "textarea");
        f.input.setAttribute("aria-label", title);
        f.wrap.querySelector("span").append(el("small", "", detail));
        fields[name] = f.input;
        return f.wrap;
      };
      const signInHint = text(tr("Use Continue with ChatGPT in Accounts and keys below to sign in. "
        + "Signing in and choosing a default connection are separate steps.",
      "请使用下方“账号和密钥”中的“使用 ChatGPT 继续”完成登录；登录与选择默认连接是两个独立操作。"));
      const showSignIn = () => { signInHint.hidden = authentication.value !== "chatgpt"; };
      authentication.addEventListener("change", showSignIn);
      showSignIn();
      const model = entry("model", tr("Model", "模型"), tr("Any model ID the service offers; empty uses its default.",
        "服务支持的任意模型 ID；留空使用服务默认值。"), data.defaults?.models?.[provider.value] || "");
      model.classList.add("model-row");
      fields.model.setAttribute("aria-label", tr("Default model", "默认模型"));
      provider.addEventListener("change", () => {
        fields.model.placeholder = data.defaults?.models?.[provider.value] || "";
      });
      const effort = entry("reasoning_effort", tr("Reasoning effort", "推理强度"),
        tr("A level your model supports, such as low, medium or high.",
          "填写模型支持的级别，例如 low、medium 或 high。"), data.defaults?.reasoning_effort || "high");
      const tierSelect = (value, inherited = false) => {
        const choices = [["", inherited ? tr("Inherit connection", "继承连接设置")
          : tr("Unspecified (server default)", "未指定（跟随服务端）")],
        ["default", tr("Standard (default)", "标准（default）")],
        ["priority", tr("Priority (fast mode)", "优先（priority）")],
        ["auto", tr("Automatic (auto)", "自动（auto）")], ["flex", "Flex (flex)"],
        ["fast", "Fast (fast)"], ["ultrafast", "Ultrafast (ultrafast)"], ["scale", "Scale (scale)"]];
        // Preserve explicit values from newer APIs or compatible services when editing other settings.
        if (value && !choices.some(([key]) => key === value)) choices.push([value, value]);
        return select(choices, value || "");
      };
      const tier = tierSelect(values.service_tier);
      tier.setAttribute("aria-label", tr("Processing tier", "处理档位"));
      fields.service_tier = tier;
      const tierCard = card(tr("Processing tier", "处理档位"), tr(
        "Unspecified sends no tier. Model and effort stay unchanged. Availability and pricing depend on the service; "
          + "Priority/Fast can cost more. ChatGPT plan support is not confirmed. Applies to new conversations only.",
        "未指定时不发送档位，不改变模型和推理强度。支持情况和计费由服务决定，优先处理可能费用更高；"
          + "ChatGPT 订阅支持情况尚未确认。保存后仅影响新会话。"), tier);
      const tierRows = [tierCard];
      const showTiers = () => {
        for (const row of tierRows) row.hidden = provider.value !== "openai-responses";
      };
      provider.addEventListener("change", showTiers);
      showTiers();
      const cacheTtl = select([["", tr("API default (5 minutes)", "API 默认（5 分钟）")],
        ["5m", tr("5 minutes", "5 分钟")], ["1h", tr("1 hour", "1 小时")]], values.cache_ttl || "");
      cacheTtl.setAttribute("aria-label", tr("Prompt cache TTL", "Prompt 缓存 TTL"));
      fields.cache_ttl = cacheTtl;
      const cacheCard = card(tr("Prompt cache TTL", "Prompt 缓存 TTL"), tr(
        "Anthropic Messages only. One hour can avoid rewriting a large cache after a pause; its cache writes cost "
          + "more. Applies to new conversations; a session's own config.json can override it.",
        "仅用于 Anthropic Messages。1 小时 TTL 可避免暂停后重写大缓存，但缓存写入费用更高；"
          + "仅影响新会话，单个会话可在自己的 config.json 中覆盖。"), cacheTtl);
      const showCacheTtl = () => { cacheCard.hidden = provider.value !== "anthropic"; };
      provider.addEventListener("change", showCacheTtl);
      showCacheTtl();
      const connection = [
        card(tr("Protocol", "协议"), tr("How Umivo talks to the service", "Umivo 与服务通信的方式"), provider),
        entry("api_base", tr("Endpoint", "接口地址"), tr("Empty: the service's own. OpenAI APIs usually include /v1.",
          "留空使用服务默认地址。OpenAI 兼容接口通常需要包含 /v1。"), "https://…"),
        card(tr("Authentication", "认证方式"), tr("Automatic prefers ChatGPT on OpenAI's own endpoint. "
          + "Use API key for compatible services, or no authentication for a local server.",
        "自动模式在 OpenAI 官方接口优先使用 ChatGPT 登录；兼容服务选择 API 密钥，本地服务可选择无需认证。"), authentication),
        entry("api_key_env", tr("Key variable", "密钥变量"), tr("Environment first, then saved credentials. "
          + "Use a separate variable for a custom service to avoid reusing another service's key.",
        "优先读取环境变量，其次读取已保存的凭据。自定义服务请使用独立变量名，避免误用其他服务的密钥。"),
        "CUSTOM_API_KEY"),
      ];
      const keyState = { environment: tr("From the environment variable", "来自环境变量"),
        saved: tr("Saved on this computer. Paste a new one to replace it.", "已保存在本机。粘贴新密钥即可替换。") };
      const keyCard = card(tr("API key", "API 密钥"), keyState[profile.credential?.source]
        || tr("Needed before this connection can be used.", "设置后才能使用这个连接。"), key);
      if (!ready && profile.id) keyCard.classList.add("needs");
      if (profile.credential?.saved) connection.push(card(tr("Remove saved key", "移除已保存的密钥"), tr(
        "Applied when saving. Shared key variables affect other connections too; environment variables stay unchanged.",
        "保存时生效。不会删除环境变量；使用同一密钥变量的其他连接也会受影响。"),
      toggle(false, (on) => { removeKey = on; forgetChoices(); }, tr("Remove saved key", "移除已保存的密钥"))));
      const budgets = [
        entry("context_window", tr("Context window", "上下文窗口"), tr(
          "Tokens available for context. Your entry overrides the connection's catalog defaults.",
          "上下文可用 Token 数；手动填写可覆盖目录建议值。"), "", "tokens"),
        entry("max_output_tokens", tr("Output token limit", "输出 Token 上限"), tr(
          "Maximum tokens per reply. ChatGPT sign-in ignores this setting.",
          "每次回复的 Token 上限；ChatGPT 登录模式不使用此项。"), "", "tokens"),
      ];
      const limitNote = text("", "model-limit-note");
      limitNote.setAttribute("role", "status");
      const automaticLimits = new Map(), manualLimits = new Set(), scopedLimits = new Set();
      const removedModelLimits = new Set();
      const metadata = new Map();
      let limitsRevision = 0, limitsTimer;
      for (const name of ["context_window", "max_output_tokens"]) {
        if (fields[name].value) manualLimits.add(name);
        fields[name].addEventListener("input", () => {
          manualLimits.add(name);
          automaticLimits.delete(name);
          fields[name].removeAttribute("data-catalog");
          const row = modelRows.find((row) => row.box.isConnected && row.id.value.trim() === fields.model.value.trim());
          if (scopedLimits.has(name) && row) row.inputs[name].value = fields[name].value;
        });
      }
      const refreshLimits = async () => {
        clearTimeout(limitsTimer);
        const revision = ++limitsRevision, id = fields.model.value.trim();
        let info = metadata.get(id), failed = false;
        if (id && !info) {
          try {
            info = (await request("model-metadata", { model: id }, null)).metadata || {};
            metadata.set(id, info);
          } catch { failed = true; }
        }
        if (!active(body) || revision !== limitsRevision || fields.model.value.trim() !== id) return;
        const saved = modelRows.find((row) => row.box.isConnected && row.id.value.trim() === id)?.inputs || {};
        let found = false, filled = false;
        for (const name of ["context_window", "max_output_tokens"]) {
          // An empty explicit model override inherits the connection; do not silently pin a catalog value.
          const suggested = saved[name] ? saved[name].value : (!removedModelLimits.has(id) && info?.[name]);
          found ||= Boolean(suggested);
          // Even an intentionally cleared field must survive a late lookup or a subsequent model pick.
          if (manualLimits.has(name)) continue;
          const value = suggested ? String(suggested) : "";
          fields[name].value = value;
          automaticLimits.set(name, value);
          if (saved[name]) scopedLimits.add(name);
          if (value) {
            fields[name].dataset.catalog = "true";
            scopedLimits.add(name);
            filled = true;
          } else fields[name].removeAttribute("data-catalog");
        }
        limitNote.textContent = filled ? tr(
          "Model limits filled in · Saved for this model only. Your entries are kept; service limits may differ.",
          "已自动填入模型限额 · 自动值仅为此模型保存，保留手动填写值；服务实际限额可能不同。")
          : Object.keys(saved).length && !manualLimits.size ? tr(
            "This model inherits connection defaults. Empty output uses the runtime default.",
            "此模型沿用连接默认限额，输出上限留空时使用运行时默认值。")
          : found ? tr("Your manual limits are kept. You can also set limits for individual models below.",
            "已保留手动限额，也可在下方为单个模型设置限额。")
          : failed ? tr("Could not read the local catalog. You can still enter limits manually.",
            "暂时无法读取本地目录，仍可手动填写限额。")
          : id ? tr("No limits in the local catalog. Enter your service's limits, or leave empty for defaults.",
            "本地目录暂无此模型的限额。可按服务说明填写，或留空使用默认值。")
          : tr("Choose or type a model ID to fill limits from the local catalog. No network lookup is needed.",
            "选择或输入模型 ID，即可从本地目录填入限额，无需联网查询。");
      };
      fields.model.addEventListener("input", () => {
        ++limitsRevision;
        clearTimeout(limitsTimer);
        limitsTimer = setTimeout(refreshLimits, 150);
      });
      fields.model.addEventListener("change", () => { void refreshLimits(); });
      const requestFields = [
        jsonField("gateway", tr("Gateway (JSON)", "网关（JSON）"), tr(
          "Uses api_base, api_key_env, accounts and optional anthropic_api_base. Overrides the endpoint; "
            + "routes by model name.",
          "包含 api_base、api_key_env、accounts，可另设 anthropic_api_base。覆盖上面的地址，并按模型名称路由。")),
        jsonField("request_extra", tr("Extra request parameters (JSON)", "额外请求参数（JSON）"), tr(
          "Chat Completions only. For example: {\"temperature\": 0.7}. Not applied to Responses or Anthropic.",
          "仅用于 Chat Completions，例如 {\"temperature\": 0.7}；不作用于 Responses 或 Anthropic。")),
      ];
      const modelOptions = el("div", "model-overrides");
      modelOptions.append(el("h4", "", tr("Per-model overrides", "单模型覆盖")), text(tr(
        "Settings for one model ID of this connection. Empty fields use the connection's own.",
        "按完整模型 ID 单独设置；留空沿用连接的设置。")));
      const modelRows = [];
      const addModel = (id = "", values = {}) => {
        const box = el("div", "connection-model-row");
        const idField = field(tr("Model ID", "模型 ID"), id);
        idField.input.setAttribute("aria-label", "Override model ID");
        const inputs = {};
        for (const [key, title] of [["reasoning_effort", tr("Reasoning effort", "推理强度")],
          ["context_window", tr("Context window", "上下文窗口")],
          ["max_output_tokens", tr("Output token limit", "输出 Token 上限")]]) {
          const f = field(title, values[key] ?? "", key === "reasoning_effort" ? "text" : "number");
          f.input.setAttribute("aria-label", `Override ${key}`);
          inputs[key] = f.input;
          f.input.addEventListener("input", () => {
            if (idField.input.value.trim() !== fields.model.value.trim() || !scopedLimits.has(key)) return;
            fields[key].value = f.input.value;
            manualLimits.delete(key);
            automaticLimits.set(key, f.input.value);
          });
          box.append(f.wrap);
        }
        const modelTier = tierSelect(values.service_tier, true);
        modelTier.setAttribute("aria-label", "Override service_tier");
        inputs.service_tier = modelTier;
        const tierRow = field(tr("Processing tier", "处理档位"), "");
        tierRow.input.replaceWith(modelTier);
        tierRows.push(tierRow.wrap);
        box.append(tierRow.wrap);
        showTiers();
        // Request bodies remain opt-in raw JSON; they are never implied to work for every protocol.
        const extra = field(tr("Extra parameters (Chat only, JSON)", "额外参数（仅 Chat，JSON）"),
          values.request_extra ? JSON.stringify(values.request_extra, null, 2) : "", "textarea");
        extra.input.setAttribute("aria-label", "Override request_extra");
        inputs.request_extra = extra.input;
        box.prepend(idField.wrap);
        box.append(extra.wrap, button(tr("Remove model override", "移除模型覆盖"), () => {
          removedModelLimits.add(idField.input.value.trim());
          box.remove();
          void refreshLimits();
          modelOptions.dispatchEvent(new Event("input", { bubbles: true }));
        }));
        modelRows.push({ box, id: idField.input, inputs });
        modelOptions.insertBefore(box, addOverride);
      };
      const addOverride = el("div", "override-add");
      addOverride.append(button(tr("Add model override", "添加模型覆盖"), () => {
        addModel(); modelOptions.dispatchEvent(new Event("input", { bubbles: true }));
      }));
      modelOptions.append(addOverride);
      for (const [id, config] of Object.entries(values.model_options || {})) addModel(id, config);
      const connectionState = () => JSON.stringify([provider.value, authentication.value, fields.api_base.value,
        fields.api_key_env.value, fields.gateway.value, key.value, removeKey]);
      let savedConnection = connectionState(), saving = false;
      const choices = select([["", tr("Choose a model…", "选择模型…")]], "", (picked) => {
        if (picked) {
          fields.model.value = picked;
          fields.model.dispatchEvent(new Event("input", { bubbles: true }));
          void refreshLimits();
        }
      });
      choices.setAttribute("aria-label", "Available models");
      const available = card(tr("Available models", "可用模型"),
        tr("From this saved connection. You can also type a custom ID below.", "来自当前编辑的已保存连接，也可以在下方填写自定义 ID。"),
        choices);
      const checkCard = profile?.id ? connectionCheckCard(profile.id, view.session,
        () => !saving && connectionState() === savedConnection) : null;
      const forgetChoices = () => { available.remove(); checkCard?.updateCheck(); };
      for (const node of [provider, authentication, fields.api_base, fields.api_key_env, fields.gateway, key]) {
        node.addEventListener("input", forgetChoices);
        node.addEventListener("change", forgetChoices);
      }
      const browse = button(tr("Load models", "加载模型列表"), async () => {
        if (connectionState() !== savedConnection) {
          toast(tr("Save connection changes before loading models.", "请先保存连接配置，再加载模型列表。"));
          return;
        }
        const connection = savedConnection;
        if (!profile.id) {
          toast(tr("Save this connection before loading models.", "请先保存连接，再加载模型列表。"));
          return;
        }
        const got = await checkConnection(profile.id, view.session);
        if (!active(body) || saving || connectionState() !== connection) return;
        if (got.error) throw got.error;
        for (const [id, info] of Object.entries(got.metadata || {})) metadata.set(id, info);
        choices.replaceChildren();
        for (const [id, label] of [["", tr("Choose a model…", "选择模型…")],
          ...got.models.map((id) => [id, id])]) {
          const option = el("option", "", label); option.value = id; choices.append(option);
        }
        if (got.models.length) model.before(available);
        else {
          available.remove();
          toast(tr("No models listed. You can still enter a custom ID.", "服务未返回模型列表，仍可手动填写模型 ID。"));
        }
      });
      // a link under the field it fills, so the box lines up with every other box
      browse.className = "link-btn load-models";
      model.querySelector(".what").append(browse);
      const save = button(tr("Save", "保存"), async () => {
        const selectedModel = fields.model.value.trim();
        await refreshLimits();
        if (fields.model.value.trim() !== selectedModel) throw new Error(tr(
          "The selected model changed. Review its limits and save again.", "所选模型已更改，请确认限额后重新保存。"));
        const next = { provider: provider.value, auth: authentication.value };
        // Preserve advanced image budgets that have no dedicated form field.
        if (values.image_max_bytes) next.image_max_bytes = values.image_max_bytes;
        const overrides = Object.create(null);
        for (const entry of modelRows.filter((r) => r.box.isConnected)) {
          const id = entry.id.value.trim();
          if (!id || Object.hasOwn(overrides, id)) throw new Error(tr(
            "Each override needs a unique model ID.", "每项覆盖需要填写不重复的模型 ID。"));
          overrides[id] = {};
          const bytes = values.model_options?.[id]?.image_max_bytes;
          if (bytes) overrides[id].image_max_bytes = bytes;
          for (const [key, input] of Object.entries(entry.inputs)) {
            const value = input.value.trim();
            if (!value || (key === "service_tier" && provider.value !== "openai-responses")) continue;
            if (key === "request_extra") {
              try { overrides[id][key] = JSON.parse(value); }
              catch { throw new Error(tr("Extra parameters must be valid JSON.", "额外参数必须是有效 JSON。")); }
            } else overrides[id][key] = ["reasoning_effort", "service_tier"].includes(key) ? value : Number(value);
          }
        }
        for (const [name, node] of Object.entries(fields)) {
          const wrongProvider = (name === "service_tier" && provider.value !== "openai-responses")
            || (name === "cache_ttl" && provider.value !== "anthropic");
          const typed = wrongProvider ? "" : node.value.trim();
          const automatic = automaticLimits.has(name) && typed === automaticLimits.get(name);
          if (automatic || scopedLimits.has(name) && selectedModel) {
            // Edits to a suggested limit must change that model's value, not a lower-priority connection default.
            if (selectedModel && typed) {
              overrides[selectedModel] ||= {};
              if (automatic) overrides[selectedModel][name] ??= Number(typed);
              else overrides[selectedModel][name] = Number(typed);
            } else if (selectedModel && overrides[selectedModel] && !automatic) {
              delete overrides[selectedModel][name];
              if (!Object.keys(overrides[selectedModel]).length) delete overrides[selectedModel];
            }
            next[name] = null;
          } else if ((name === "gateway" || name === "request_extra") && typed) {
            try {
              next[name] = JSON.parse(typed);
              if (!next[name] || Array.isArray(next[name]) || typeof next[name] !== "object") throw new Error();
            } catch { throw new Error(tr(`${name} must be a JSON object.`, `${name} 必须是 JSON 对象。`)); }
          } else next[name] = !typed ? null : numbers.has(name) ? Number(typed) : typed;
        }
        next.model_options = Object.keys(overrides).length ? overrides : null;
        const name = next.gateway?.api_key_env || next.api_key_env
          || (next.provider === "anthropic" ? "ANTHROPIC_API_KEY" : "OPENAI_API_KEY");
        if (key.value && !/^[A-Z_][A-Z0-9_]{0,100}$/.test(name)) {
          throw new Error(tr("Use an uppercase key variable, such as CUSTOM_API_KEY.",
            "请使用大写密钥变量名，例如 CUSTOM_API_KEY。"));
        }
        if (authentication.value === "chatgpt" && (next.provider !== "openai-responses" || next.gateway
            || next.api_base && next.api_base.replace(/\/+$/, "") !== "https://api.openai.com/v1")) {
          throw new Error(tr("ChatGPT sign-in is only for the official OpenAI Responses endpoint.",
            "ChatGPT 登录仅用于 OpenAI 官方 Responses 接口。"));
        }
        // Lock the submitted draft so a late refresh cannot discard edits made during the save.
        // the whole page, Models' way back included, not only the form
        let lock = body.closest(".connections-panel") || body;
        lock = lock.parentElement?.closest("[data-section]") || lock;
        const controls = [...lock.querySelectorAll("input, select, textarea, button")]
          .map((node) => [node, node.disabled]);
        for (const [node] of controls) node.disabled = true;
        saving = true;
        try {
          const result = await post("connection", { id: profile.id || null, name: profileName.value,
            config: next, key: key.value || null, remove_key: removeKey, default: makeDefault });
          key.value = "";
          savedConnection = connectionState();
          await loadOverview();
          if (!view.session) { view.models = null; drawModel(); log.replaceChildren(welcome()); }
          if (options.saved) await options.saved(result);
          toast(!options.isDefault && !makeDefault ? tr("Connection saved", "连接已保存")
            : tr("Defaults saved for new conversations", "已保存新会话默认值"));
        } finally {
          saving = false;
          for (const [node, disabled] of controls) node.disabled = disabled;
        }
      }, "ink");
      const identity = [];
      if (options.presets) {
        const presets = select(options.presets.map((p) => [p.id, p.name]), profile.preset || "custom");
        presets.setAttribute("aria-label", "Service preset");
        presets.addEventListener("change", guard(async () => {
          if (!await options.pickPreset(presets.value)) presets.value = profile.preset || "custom";
        }));
        identity.push(card(tr("Service", "服务"), tr("A known service, or any compatible endpoint.",
          "选择已知服务，或任意兼容接口。"), presets));
      }
      identity.push(card(tr("Name", "名称"), "", profileName));
      const forNew = !profile.id ? [card(tr("Use for new conversations", "用于新会话"), "",
        toggle(false, (on) => { makeDefault = on; }, tr("Use for new conversations", "用于新会话")))] : [];
      // A key means nothing to a ChatGPT sign-in or to a local server without authentication.
      const showKey = () => {
        keyCard.hidden = provider.value === "copilot" || authentication.value === "chatgpt"
          || authentication.value === "none";
      };
      authentication.addEventListener("change", showKey);
      showKey();
      body.replaceChildren(...identity, ...(checkCard ? [checkCard] : []), model, ...budgets, limitNote,
        effort, tierCard, cacheCard, keyCard, ...forNew, signInHint,
        disclosure(tr("Endpoint and authentication", "接口与认证"), ...connection, ...requestFields),
        disclosure(tr("Per-model overrides", "单模型覆盖"), modelOptions),
        actions("", ...(options.footer || []), save));
      if (!profile.id && profile.preset === "custom") body.querySelector("details").open = true;
      void refreshLimits();
    },
    async skills(body) {
      const data = await request("skills");
      if (!active(body)) return;
      // a skill's own words for what it is for, from the description line of its front matter
      const about = (words) => ((words || "").match(/^description:\s*["']?(.+?)["']?\s*$/m) || [])[1] || "";
      const name = textBox("", "text", "release-notes"), content = field("SKILL.md", "", "textarea");
      name.setAttribute("aria-label", tr("Skill name", "技能名称"));
      content.input.rows = 14;
      content.input.placeholder = "---\nname: release-notes\ndescription: Write release notes from the git log\n---\n";
      let editing = false;
      const sheet = el("div", "settings-block skill-editor");
      sheet.hidden = true;
      const edit = (skill) => {
        name.value = skill ? skill.name : ""; content.input.value = skill ? skill.text : ""; editing = Boolean(skill);
        sheet.hidden = false;
        (skill ? content.input : name).focus();
      };
      const upload = el("input"); upload.type = "file"; upload.accept = ".md,text/markdown"; upload.hidden = true;
      upload.setAttribute("aria-label", "Import SKILL.md");
      upload.addEventListener("change", guard(async () => {
        const file = upload.files[0]; if (!file) return;
        if (file.size > 1e6) throw new Error("Skill files are limited to 1 MB.");
        edit(null);
        content.input.value = await file.text();
        name.value = (about(content.input.value) && (content.input.value.match(/^name:\s*(.+)$/m) || [])[1]?.trim())
          || file.name.replace(/\.md$/i, "").replace(/^SKILL$/i, "");
        upload.value = "";
      }));
      const rows = data.items.map((skill) => card(skill.name, about(skill.text) || short(skill.path),
        button(tr("Edit", "编辑"), () => edit(skill)),
        button(tr("Remove…", "移除…"), async () => {
          if (await danger("Remove skill?", skill.name, "Remove")) {
            await post("skill", { name: skill.name, remove: true, confirm: true }); await open("skills");
          }
        }, "danger")));
      const nameRow = card(tr("Name", "名称"), tr("Letters, digits and dashes", "字母、数字和连字符"), name);
      sheet.append(el("h3", "", tr("Write a skill", "编写技能")), nameRow, content.wrap,
        actions(tr("Review a skill before you save it: conversations follow it.", "保存前请检查：会话会照做。"),
          button(tr("Cancel", "取消"), () => { sheet.hidden = true; }, "quiet-btn"),
          button(tr("Save skill", "保存技能"), async () => {
            const exists = data.items.some((s) => s.name === name.value.trim());
            if (exists && !editing && !await danger("Replace skill?", "New conversations can discover these "
              + "instructions.", "Replace")) return;
            await post("skill", { name: name.value.trim(), text: content.input.value, replace: editing || exists });
            await open("skills"); toast("Skill saved");
          }, "ink")));
      body.replaceChildren(heading(tr("Your skills", "你的技能"),
        button(tr("Import…", "导入…"), () => upload.click()), button(tr("New skill", "新建技能"), () => edit(null))),
      ...rows, ...(rows.length ? [] : [el("div", "card empty", tr("No skills yet. Write one, or import a SKILL.md.",
        "还没有技能。新建一个，或导入 SKILL.md。"))]), upload, sheet);
    },
    async appearance(body) {
      body.replaceChildren();
      // the theme is kept by the server (every page and window shares it); the rest below is this browser's
      const themeNow = ["light", "dark"].includes(document.documentElement.dataset.theme)
        ? document.documentElement.dataset.theme : "system";
      const change = (key, v) => {
        prefs[key] = v;
        if (key === "language") {
          prefs.languageChosen = true;
          if ((v === "en" || v === "ru") && (location.hostname === "umivo.pro" || location.hostname.endsWith(".umivo.pro"))) {
            document.cookie = `umivo_lang=${v}; Path=/; Domain=.umivo.pro; Max-Age=31536000; SameSite=Lax; Secure`;
          }
        }
        keep("umivo.appearance", prefs);
        applyAppearance();
      };
      const font = select([["system", tr("System", "系统")], ["serif", tr("Serif", "衬线")],
        ["mono", tr("Monospace", "等宽")]], prefs.font, (v) => change("font", v));
      // a size to pick from a list, as in the system's own settings, not a number to type and check
      const px = Math.min(22, Math.max(12, Number(prefs.size) || 14));
      const sizes = [...new Set([12, 13, 14, 15, 16, 17, 18, 20, 22, px])].sort((a, b) => a - b);
      const fontSize = select(sizes.map((n) => [String(n), `${n} px`]), String(px), (v) => change("size", Number(v)));
      const language = select([["ru", "Русский"], ["en", "English"], ["zh", "简体中文"]], prefs.language,
        (v) => change("language", v));
      font.setAttribute("aria-label", "Font"); fontSize.setAttribute("aria-label", "Font size");
      language.setAttribute("aria-label", "Language");
      body.append(el("h3", "", tr("Appearance", "外观")),
        card(tr("Theme", "主题"), tr("System follows your computer's light or dark setting",
          "“系统”跟随电脑的浅色或深色设置"), seg([["system", tr("System", "系统"), "monitor"],
          ["light", tr("Light", "浅色"), "sun"], ["dark", tr("Dark", "深色"), "moon"]], themeNow, async (choice) => {
          applyTheme(choice);                           // at once, before the server has it
          try { await api("/api/settings", { key: "web_theme", value: choice, ...locationBody() }); }
          catch (err) { toast(err.message); }
          if (active(body)) open("appearance");
        })),
        card(tr("Density", "密度"), tr("Room between lines of lists and messages", "列表与消息的间距"),
          seg([["comfortable", tr("Comfortable", "舒适")], ["compact", tr("Compact", "紧凑")]], prefs.density,
            (v) => { change("density", v); open("appearance"); })),
        el("h3", "", tr("Text", "文字")),
        card(tr("Font", "字体"), tr("Of conversations and the message box", "用于对话与输入框"), font),
        card(tr("Font size", "字号"), "", fontSize),
        el("h3", "", tr("Language", "语言")),
        card(tr("Language", "语言"), tr("Of Umivo's own words; the model answers in yours", "界面语言；模型会用你的语言回答"),
          language));
    },
    async shortcuts(body) {
      stopKeyCapture?.();
      body.replaceChildren();
      const bindings = recall("umivo.keybindings", {});
      const VALID_SHORTCUT = /^(?:Mod\+)?(?:Alt\+)?(?:Shift\+)?[A-Z0-9,./;`=-]$/;
      for (const [id, fallback] of Object.entries(defaultKeys)) {
        const title = { new: tr("New conversation", "新建会话"), switcher: tr("Go anywhere", "快速跳转"),
          settings: tr("Settings", "设置"), sidebar: tr("Show or hide the sidebar", "显示或隐藏侧边栏"),
          terminal: tr("Terminal", "终端"), panel: tr("Side panel", "侧边面板"), files: tr("Files", "文件"),
          git: "Git", tasks: tr("Activity", "活动"), health: tr("About", "关于") }[id] || label(id);
        const bind = button(pretty(bindings[id] || fallback), () => {
          stopKeyCapture?.();
          bind.textContent = tr("Press keys…", "请按键…");
          bind.classList.add("recording");
          recordingKey = true;
          const finish = () => {
            document.removeEventListener("keydown", capture, true);
            dialog.removeEventListener("close", onDialogClose);
            recordingKey = false;
            bind.classList.remove("recording");
            if (stopKeyCapture === finish) stopKeyCapture = null;
          };
          const onDialogClose = () => {
            finish();
            if (bind.isConnected) bind.textContent = pretty(bindings[id] || fallback);
          };
          const capture = (e) => {
            e.preventDefault(); e.stopImmediatePropagation();
            if (["Meta", "Control", "Alt", "Shift"].includes(e.key)) return;
            finish();
            if (!active(body)) return;
            if (e.key === "Escape") { bind.textContent = pretty(bindings[id] || fallback); return; }
            const combo = chord(e);
            if (!(e.altKey || e.ctrlKey || e.metaKey) || !VALID_SHORTCUT.test(combo)
              || ["Mod+Q", "Mod+W", "Mod+R", "Mod+L", "Mod+T", "Mod+C", "Mod+V", "Mod+X", "Mod+Z", "Mod+A"]
                .includes(combo)
              || Object.entries({ ...defaultKeys, ...bindings }).some(([k, v]) => k !== id && v === combo)) {
              toast("Choose a unique modified shortcut. Editing and system shortcuts are reserved.");
              bind.textContent = pretty(bindings[id] || fallback); return;
            }
            bindings[id] = combo; keep("umivo.keybindings", bindings); bind.textContent = pretty(combo); syncKeys();
          };
          stopKeyCapture = () => {
            finish();
            if (bind.isConnected) bind.textContent = pretty(bindings[id] || fallback);
          };
          document.addEventListener("keydown", capture, true);
          dialog.addEventListener("close", onDialogClose, { once: true });
        }, "keys-button");
        bind.dataset.combo = bindings[id] || fallback;
        bind.title = tr("Choose, then press the new keys. Esc keeps this one.", "点击后按下新的组合键，Esc 保持不变。");
        body.append(card(title, "", bind));
      }
      body.append(actions("", button(tr("Restore defaults", "恢复默认"), () => { stopKeyCapture?.(); keep("umivo.keybindings", {});
        syncKeys(); open("shortcuts"); }, "quiet-btn")));
    },
    async health(body) {
      const data = await request("health");
      if (!active(body)) return;
      const draftError = window.umivoStorage?.error;
      const help = [];
      help.push(card(tr("Diagnostics", "诊断信息"), tr("The service's state for a bug report, without your files or "
        + "keys", "用于反馈问题的服务状态，不含文件与密钥"), button(tr("Copy diagnostics", "复制诊断信息"),
        () => copy(JSON.stringify({ ...data, home: "[local user directory]", origin: location.origin,
          draft_error: window.umivoStorage?.error || null }, null, 2)))));
      help.push(card(tr("The message box", "输入框"), tr("What you are writing is saved as you type",
        "输入的内容会随时保存"), button(tr("Flush drafts", "立即保存草稿"), async () => {
        keepDraft(); saveDrafts(); await window.umivoStorage.flush(); toast(tr("Drafts saved", "草稿已保存"));
      }), button(tr("Export current draft", "导出当前草稿"), () => {
        const blob = new Blob([JSON.stringify({ text: input.value, files: view.files, images: view.images },
          null, 2)], { type: "application/json" });
        const link = el("a"); link.href = URL.createObjectURL(blob); link.download = "umivo-draft.json";
        link.click(); setTimeout(() => URL.revokeObjectURL(link.href), 5000);
      })));
      if (desktop?.restartService) help.push(card(tr("Restart the service", "重启服务"), tr("Running turns stop a "
        + "restart. Terminals close; conversations and drafts are kept.", "运行中的任务会阻止重启。终端会关闭，会话与草稿"
        + "会保留。"), button(tr("Restart service…", "重启服务…"), async () => {
        if (await danger("Restart local service?", "Running agent tasks block restart. Local terminals will be "
          + "closed. Conversations and saved drafts are kept.", "Restart")) {
          keepDraft(); saveDrafts(); await window.umivoStorage.flush(); await desktop.restartService();
        }
      })));
      if (desktop?.checkUpdates) {
        const updState = desktop.getUpdateState ? await desktop.getUpdateState().catch(() => null) : null;
        if (updState?.phase === "downloaded" && updState.version) {
          help.push(card(
            tr("Updates", "更新"),
            `Доступно и загружено обновление Umivo ${updState.version}.`,
            button(
              updState.canAutoInstall ? "Перезапустить и обновить" : "Установить обновление",
              async () => { await desktop.installUpdate?.(); },
            ),
          ));
        } else if (updState?.phase === "downloading" && updState.version) {
          help.push(card(
            tr("Updates", "更新"),
            `Фоновая загрузка Umivo ${updState.version} (${updState.percent || 0}%)…`,
            value(`${updState.percent || 0}%`),
          ));
        } else {
          help.push(card(
            tr("Updates", "更新"),
            updState?.currentVersion ? `Текущая версия: ${updState.currentVersion}` : "",
            button(tr("Check for updates", "检查更新"), async () => {
              const result = await desktop.checkUpdates();
              if (result?.message) toast(result.message);
              if (result?.status === "downloaded") open("health");
            }),
          ));
        }
      }
      const config = card(tr("Configuration", "配置"), data.config_ok ? "" : data.config_error,
        value(data.config_ok ? tr("Valid", "有效") : tr("Invalid", "无效")));
      if (!data.config_ok) config.append(button(tr("Back up and reset…", "备份并重置…"), async () => {
        if (await danger("Reset invalid configuration?", "The original file is backed up, never discarded.",
          "Back up & reset")) {
          const done = await post("repair-config", { confirm: true }); toast(`Backup: ${done.backup}`); open("health");
        }
      }, "danger"));
      body.replaceChildren(el("h3", "", tr("Local service", "本机服务")),
        card(tr("Status", "状态"), tr(`Started ${new Date(data.started * 1000).toLocaleString(document.documentElement.lang || undefined)}`,
          `启动于 ${new Date(data.started * 1000).toLocaleString(document.documentElement.lang || undefined)}`), value(data.busy ? tr("Working", "运行中")
          : tr("Healthy · idle", "正常 · 空闲"))),
        card(tr("Process", "进程"), "", value(`PID ${data.pid}`)),
        card("Git", "", value(data.git ? tr("Available", "可用") : tr("Not found", "未找到"))),
        card(tr("Storage", "存储"), tr(`${size(data.ui_bytes)} of interface data · ${data.terminals} terminals`,
          `界面数据 ${size(data.ui_bytes)} · ${data.terminals} 个终端`), value(tr(`${size(data.disk_free)} free`,
          `剩余 ${size(data.disk_free)}`))),
        config,
        ...(draftError ? [text(draftError, "lede warn")] : []),
        el("h3", "", tr("Help", "帮助")), ...help);
    },
  };

  function chord(e) {
    const key = /^Key[A-Z]$/.test(e.code || "") ? e.code.slice(3)
      : /^Digit[0-9]$/.test(e.code || "") ? e.code.slice(5) : e.key.toUpperCase();
    return [(e.ctrlKey || e.metaKey) ? "Mod" : "", e.altKey ? "Alt" : "", e.shiftKey ? "Shift" : "", key]
      .filter(Boolean).join("+");
  }
  document.addEventListener("keydown", (event) => {
    if (recordingKey || event.isComposing || dialog.open || !(event.ctrlKey || event.metaKey || event.altKey)) return;
    const bindings = { ...defaultKeys, ...recall("umivo.keybindings", {}) };
    const combo = chord(event), found = Object.entries(bindings).find(([, key]) => key === combo);
    // in the terminal every key is the shell's, but the ones that hide it or the panel
    if (event.target.closest?.(".termdock") && !(found && ["terminal", "panel"].includes(found[0]))) return;
    if (found) {
      event.preventDefault(); event.stopImmediatePropagation();
      const actions = { new: clearSession, switcher: commandPalette, settings: openSettings, sidebar: toggleSide,
        terminal: () => window.umivoPanels?.terminal.toggle(), panel: () => window.umivoPanels?.togglePanel() };
      if (actions[found[0]]) actions[found[0]](); else open(found[0]);
    } else if (Object.values(defaultKeys).includes(combo)) {
      event.preventDefault(); event.stopImmediatePropagation();
    }
  }, true);
  function applyAppearance() {
    // i18n must know the language before tr() writes labels that the DOM walker does not own (the title, the input).
    window.umivoLanguage?.(prefs.language);
    document.documentElement.lang = prefs.language === "zh" ? "zh-CN" : prefs.language === "ru" ? "ru-RU" : "en";
    document.documentElement.dataset.density = prefs.density;
    document.documentElement.dataset.font = prefs.font;
    document.documentElement.style.setProperty("--user-font-size", `${prefs.size || 14}px`);
    const translations = { "#new span": ["New conversation", "新建会话"], "#settings span": ["Settings", "设置"],
      "#conversations-heading": ["Conversations", "会话"], "#projects-heading": ["Projects", "项目"] };
    for (const [selector, labels] of Object.entries(translations)) {
      const node = document.querySelector(selector); if (node) node.textContent = tr(...labels);
    }
    input.placeholder = tr("Ask anything, or describe a task", "问个问题，或描述你想完成的任务");
    input.setAttribute("aria-label", tr("Message to the model", "发给模型的消息"));
    document.querySelector(".term-input")?.setAttribute("aria-label", tr("Terminal input", "终端输入"));
    if (!view.state?.title && !$("title").isContentEditable) $("title").textContent = tr("New conversation", "新建会话");
  }
  const inbox = $("inbox");
  inbox.prepend(activityGlyph());
  inbox.addEventListener("click", () => open("tasks"));
  const storageStatus = el("button", "draft-storage-status");
  storageStatus.textContent = window.umivoStorage?.error || "";
  storageStatus.hidden = !storageStatus.textContent;
  storageStatus.setAttribute("role", "status");
  storageStatus.addEventListener("click", async () => {
    if (await window.umivoStorage.flush()) return;
    open("health");
  });
  $("dock").prepend(storageStatus);
  addEventListener("umivo-storage", (event) => {
    storageStatus.textContent = event.detail; storageStatus.hidden = !event.detail;
  });
  // Settings opening anew: Models starts from its overview, or from adding *adding* when a page asked for that
  const resetModels = (adding = null) => {
    for (const key of Object.keys(modelsView)) delete modelsView[key];
    if (adding === "advanced") modelsView.advanced = "active";     // the default connection's full editor
    else if (adding) modelsView.adding = adding;
  };
  window.umivoWorkbench = { open, render, feedback, editor, resetModels, selected: () => selected,
    actions: () => sections.map((s) => ({
      label: label(s[0]), detail: settingsTab[s[0]] ? tr("Settings", "设置") : tr("Side panel", "侧边面板"),
      run: () => open(s[0]),
    })) };
  applyAppearance();
  syncKeys();
})();
