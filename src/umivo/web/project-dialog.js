// The project picker is loaded on demand, independently of the conversation UI.

const UPLOAD_SKIP_DIRS = new Set([
  ".git", "node_modules", ".venv", "venv", "__pycache__", "target", "dist", "build", ".next", ".nuxt", ".cache", ".pytest_cache",
]);

function parseKeyValueLines(raw) {
  const out = {};
  for (const line of String(raw || "").split(/\r?\n/)) {
    const trimmed = line.trim();
    if (!trimmed || trimmed.startsWith("#")) continue;
    const eq = trimmed.indexOf("=");
    if (eq <= 0) continue;
    const key = trimmed.slice(0, eq).trim();
    const val = trimmed.slice(eq + 1);
    if (key) out[key] = val;
  }
  return out;
}

function formatKeyValueLines(obj) {
  if (!obj || typeof obj !== "object") return "";
  return Object.entries(obj)
    .map(([k, v]) => `${k}=${v ?? ""}`)
    .join("\n");
}

export function openProjectDialog(opts, { openDialog, el, icon, api, cloudApi, toast, desktop, isCloud, cwd, fileToBase64 }) {
  let dispose = () => {};
  return openDialog((box, done) => {
    const svgEl = (markup) => {
      const w = el("span");
      w.innerHTML = markup;
      return w.firstChild;
    };
    const icoCloud = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M17.5 19H7a4 4 0 0 1-.4-7.98A5.5 5.5 0 0 1 17.3 9.2 3.8 3.8 0 0 1 17.5 19z"/></svg>';
    const icoUpload = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z"/><path d="M14 3v5h5"/><path d="M12 17v-5M9.5 14.5 12 12l2.5 2.5"/></svg>';
    const icoGitLab = '<svg viewBox="0 0 24 24" fill="none" aria-hidden="true"><path fill="#E24329" d="M12 21.4 15.6 10.3H8.4L12 21.4Z"/><path fill="#FC6D26" d="M12 21.4 8.4 10.3H3.3L12 21.4Z"/><path fill="#FCA326" d="M3.3 10.3 2.2 13.7a.8.8 0 0 0 .3.9L12 21.4 3.3 10.3Z"/><path fill="#E24329" d="M3.3 10.3h5.1L6.2 3.5a.4.4 0 0 0-.75 0L3.3 10.3Z"/><path fill="#FC6D26" d="M12 21.4l3.6-11.1h5.1L12 21.4Z"/><path fill="#FCA326" d="m20.7 10.3 1.1 3.4a.8.8 0 0 1-.3.9L12 21.4l8.7-11.1Z"/><path fill="#E24329" d="M20.7 10.3h-5.1l2.2-6.8a.4.4 0 0 1 .75 0l2.15 6.8Z"/></svg>';
    const icoGitHub = '<svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M12 2C6.48 2 2 6.58 2 12.26c0 4.54 2.87 8.39 6.84 9.75.5.09.68-.22.68-.49 0-.24-.01-.88-.01-1.73-2.78.62-3.37-1.37-3.37-1.37-.45-1.18-1.11-1.5-1.11-1.5-.91-.64.07-.63.07-.63 1 .07 1.53 1.06 1.53 1.06.89 1.57 2.34 1.12 2.91.85.09-.66.35-1.12.63-1.38-2.22-.26-4.56-1.14-4.56-5.08 0-1.12.39-2.04 1.03-2.76-.1-.26-.45-1.31.1-2.73 0 0 .84-.28 2.75 1.05A9.3 9.3 0 0 1 12 6.84c.85 0 1.71.12 2.51.35 1.91-1.33 2.75-1.05 2.75-1.05.55 1.42.2 2.47.1 2.73.64.72 1.03 1.64 1.03 2.76 0 3.95-2.34 4.82-4.57 5.07.36.32.68.94.68 1.9 0 1.37-.01 2.48-.01 2.82 0 .27.18.59.69.49A10.27 10.27 0 0 0 22 12.26C22 6.58 17.52 2 12 2z"/></svg>';
    const icoSsh = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="5" width="18" height="14" rx="2"/><path d="M7 10l3 2.5L7 15M12.5 15H17"/></svg>';

    const button = (label, cls = "btn", glyph = "") => {
      const b = el("button", cls);
      b.type = "button";
      if (glyph) b.append(icon(glyph));
      if (label) b.append(el("span", "", label));
      return b;
    };
    const textInput = ({ value = "", placeholder = "", required = false, type = "text" } = {}) => {
      const input = el("input");
      input.type = type;
      input.value = value;
      input.placeholder = placeholder;
      input.required = required;
      input.autocomplete = "off";
      input.spellcheck = false;
      return input;
    };
    let fieldNumber = 0;
    const field = (label, inputEl, hint = "") => {
      const wrap = el("div", "pm-field");
      const name = el("label", "pm-field-name", label);
      inputEl.id = `project-field-${++fieldNumber}`;
      name.htmlFor = inputEl.id;
      wrap.append(name, inputEl);
      if (hint) {
        const note = el("small", "pm-hint", hint);
        note.id = `${inputEl.id}-hint`;
        inputEl.setAttribute("aria-describedby", note.id);
        wrap.append(note);
      }
      return wrap;
    };
    const mark = el("span", "pm-dialog-mark");
    const title = el("h2");
    title.id = "project-dialog-title";
    title.tabIndex = -1;
    box.setAttribute("aria-labelledby", title.id);
    const subtitle = el("p", "pm-dialog-subtitle");
    const heading = el("div", "pm-dialog-heading");
    heading.append(title, subtitle);
    const back = button("", "icon pm-dialog-back", "back");
    back.hidden = true;
    back.setAttribute("aria-label", "Назад");
    back.title = "Назад";
    const close = button("", "icon pm-dialog-close", "close");
    close.setAttribute("aria-label", "Закрыть");
    close.title = "Закрыть (Esc)";
    close.addEventListener("click", () => finish(null));
    const head = el("header", "pm-dialog-header");
    head.append(back, mark, heading, close);

    const tabs = el("div", "seg pm-tabs");
    tabs.setAttribute("role", "tablist");
    tabs.setAttribute("aria-label", "Расположение проекта");
    const tab = (id, label, glyph) => {
      const b = button(label, "pm-tab", glyph);
      b.id = `project-tab-${id}`;
      b.setAttribute("role", "tab");
      b.setAttribute("aria-controls", `project-panel-${id}`);
      return b;
    };
    const tabLocal = tab("local", "На компьютере", "monitor");
    const tabRemote = tab("remote", "Удалённо");
    tabRemote.prepend(svgEl(icoCloud));
    tabs.append(tabLocal, tabRemote);
    const panel = (id) => {
      const node = el("div", "pm-panel");
      node.id = `project-panel-${id}`;
      node.setAttribute("role", "tabpanel");
      node.setAttribute("aria-labelledby", `project-tab-${id}`);
      return node;
    };
    const body = el("div", "pm-dialog-body");
    const footerActions = el("div", "pm-footer-actions");
    const status = el("div", "pm-status pm-dialog-status");
    status.setAttribute("role", "status");
    status.setAttribute("aria-atomic", "true");
    const setStatus = (msg, tone = "") => {
      status.className = "pm-status pm-dialog-status" + (tone ? ` is-${tone}` : "");
      status.textContent = msg || "";
    };

    const isOpen = () => box.open && title.isConnected;
    const lifetime = new AbortController();
    const alive = () => isOpen() && !lifetime.signal.aborted;
    let closeProvider = () => {};
    dispose = () => {
      if (lifetime.signal.aborted) return;
      lifetime.abort();
      // openDialog can already be displaying a different view by the time its promise settles.
      if (title.isConnected) box.querySelectorAll('input[type="password"]').forEach(input => { input.value = ""; });
    };
    lifetime.signal.addEventListener("abort", () => closeProvider(), { once: true });
    const finish = (result) => { if (alive()) { dispose(); done(result); } };

    async function runAction({ controls = [], pending = "", error, active = alive }, work) {
      if (!active() || controls.some(control => control.disabled)) return;
      controls.forEach(control => { control.disabled = true; });
      setStatus(pending);
      try {
        await work();
      } catch (err) {
        if (active()) setStatus(err?.message || error, "err");
      } finally {
        controls.forEach(control => { control.disabled = false; });
      }
    }

    let uploading = false;
    const uploadFilesPayload = async (fileList, customName = "") => {
      if (uploading || !alive()) return;
      const picked = Array.from(fileList || []).filter((f) => {
        const rel = (f.webkitRelativePath || f.name || "").replace(/\\/g, "/");
        const parts = rel.split("/").filter(Boolean);
        return parts.length > 0 && !parts.some((p) => UPLOAD_SKIP_DIRS.has(p));
      });
      if (!picked.length) {
        setStatus("В выбранной папке не найдено подходящих файлов.", "err");
        return;
      }
      if (picked.length > 500) {
        setStatus(`Слишком много файлов (${picked.length}). Лимит — 500 файлов за загрузку.`, "err");
        return;
      }
      let totalBytes = 0;
      for (const f of picked) totalBytes += f.size || 0;
      if (totalBytes > 48 * 1024 * 1024) {
        setStatus(`Размер файлов ${(totalBytes / (1024 * 1024)).toFixed(1)} МБ превышает лимит 48 МБ.`, "err");
        return;
      }
      uploading = true;
      setStatus(`Загружаем ${picked.length} файл(ов)…`);
      try {
        const payloadFiles = [];
        for (const f of picked) {
          const b64 = await fileToBase64(f);
          if (!alive()) return;
          payloadFiles.push({ path: f.webkitRelativePath || f.name, data: b64 });
        }
        const res = await api("/api/projects/upload", { name: customName, files: payloadFiles });
        finish({ path: res.path });
      } catch (err) {
        if (alive()) setStatus(err?.message || "Не удалось загрузить файлы.", "err");
      } finally {
        uploading = false;
      }
    };

    // A native folder picker opens a path. In the browser, choosing a folder uploads a copy instead.
    const localPanel = panel("local");
    const nativePicker = Boolean(desktop?.pickFolder);
    const folderInput = el("input");
    folderInput.type = "file";
    folderInput.multiple = true;
    folderInput.setAttribute("webkitdirectory", "");
    folderInput.hidden = true;
    folderInput.addEventListener("change", () => {
      if (folderInput.files?.length) void uploadFilesPayload(folderInput.files);
      folderInput.value = "";
    });

    const pickBtn = button(nativePicker || !isCloud ? "Выбрать папку" : "Загрузить папку", "btn ink");
    pickBtn.addEventListener("click", () => {
      if (!nativePicker) {
        setStatus("");
        folderInput.click();
        return;
      }
      void runAction({ controls: [pickBtn], error: "Не удалось открыть папку." }, async () => {
        const picked = await desktop.pickFolder();
        if (picked && alive()) finish({ path: (await api("/api/projects", { path: picked })).path });
      });
    });
    const folderCard = el("div", "pm-folder-card");
    const folderMark = el("span", "pm-source-mark");
    folderMark.append(icon("folder"));
    const folderCopy = el("div", "pm-source-copy");
    folderCopy.append(el("strong", "pm-source-name", isCloud ? "Папка с файлами" : "Существующая папка"),
      el("span", "pm-source-meta", nativePicker ? "Откройте папку, с которой будет работать агент."
        : isCloud ? "Umivo загрузит копию файлов в облако." : "Браузер добавит копию файлов в Umivo."));
    folderCard.append(folderMark, folderCopy, pickBtn);
    localPanel.append(folderCard, folderInput);

    if (isCloud || !desktop) {
      const form = el("form", "pm-path-form");
      const input = textInput({ required: true, value: isCloud ? "" : cwd || "",
        placeholder: isCloud ? "Название проекта, например my-app" : "/path/to/project" });
      const submit = button(isCloud ? "Создать папку" : "Открыть");
      submit.type = "submit";
      form.append(field(isCloud ? "Новая папка в облаке" : "Путь к папке", input), submit);
      form.addEventListener("submit", (event) => {
        event.preventDefault();
        const value = input.value.trim();
        if (!value) { input.focus(); return; }
        void runAction({ controls: [submit],
          pending: isCloud ? "Создаём папку проекта…" : "Открываем папку…",
          error: isCloud ? "Не удалось создать папку." : "Не удалось открыть папку." }, async () => {
          const res = isCloud ? await api("/api/projects/create", { name: value })
            : await api("/api/projects", { path: value });
          finish({ path: res.path });
        });
      });
      localPanel.append(form);
    }

    // ---- Tab 2: Remote sources (OAuth/PAT GitHub & GitLab, Repo Picker, Env Presets, Upload, SSH) ----
    const remotePanel = panel("remote");
    remotePanel.hidden = true;

    const filesInput = el("input");
    filesInput.type = "file";
    filesInput.multiple = true;
    filesInput.hidden = true;
    filesInput.addEventListener("change", () => {
      if (filesInput.files?.length) void uploadFilesPayload(filesInput.files, "files");
      filesInput.value = "";
    });

    const homeView = el("div");
    const providerView = el("div");
    providerView.hidden = true;
    const envEditorView = el("div");
    envEditorView.hidden = true;

    const repositories = el("div", "pm-source-grid");
    const otherSources = el("div", "pm-source-grid");
    const savedEnvsWrap = el("section", "pm-source-section");
    const subFormWrap = el("form", "pm-project-form");
    subFormWrap.hidden = true;

    let gitCfg = { connections: [] };
    let savedEnvs = [];
    const repoQueries = new Map();
    let activeTab = "local", remotePage = "home", manualProvider = "", backAction = null, returnSource = "";
    const showHeading = (label, desc, glyph = "", goBack = null) => {
      title.textContent = label;
      subtitle.textContent = desc;
      mark.replaceChildren(glyph ? svgEl(glyph) : icon("folder-plus"));
      backAction = goBack;
      back.hidden = !goBack;
      back.disabled = false;
      tabs.hidden = Boolean(goBack);
      footerActions.replaceChildren();
      body.scrollTop = 0;
      setStatus("");
    };
    back.addEventListener("click", () => backAction?.());
    const homeHeading = () => showHeading("Добавить проект", "Откройте папку или подключите репозиторий.");
    const showRemotePage = (page) => {
      if (page !== "manual") iTok.value = "";
      closeProvider();
      closeProvider = () => {};
      if (page !== "provider") providerView.replaceChildren();
      if (page !== "environment") envEditorView.replaceChildren();
      remotePage = page;
      homeView.hidden = page !== "home";
      providerView.hidden = page !== "provider";
      envEditorView.hidden = page !== "environment";
      subFormWrap.hidden = page !== "manual";
    };
    const focusView = (target) => requestAnimationFrame(() => { if (alive() && target?.getClientRects().length) target.focus(); });
    const showRemoteHome = () => {
      showRemotePage("home");
      homeHeading();
      warmRemoteHome();
      focusView([...repositories.querySelectorAll("button")].find(b => b.dataset.source === returnSource) || tabRemote);
    };
    const providerName = (provider) => provider === "gitlab" ? "GitLab" : "GitHub";
    const providerIcon = (provider) => provider === "gitlab" ? icoGitLab : icoGitHub;

    // Manual clone does not save a provider connection or retain the token.
    const iUrl = textInput({ required: true });
    const iTok = textInput({ type: "password", placeholder: "Токен доступа" });
    const iBranch = textInput({ placeholder: "Ветка репозитория по умолчанию" });
    subFormWrap.id = "project-clone-form";
    const sfSubmit = button("Клонировать репозиторий", "btn ink");
    sfSubmit.type = "submit";
    sfSubmit.setAttribute("form", subFormWrap.id);
    subFormWrap.append(field("Ссылка на репозиторий", iUrl, "Можно указать HTTPS-ссылку или владельца и имя проекта."),
      field("Ветка · необязательно", iBranch), field("Токен · для закрытых репозиториев", iTok,
        "Токен используется для клонирования и не сохраняется в настройках Git."));

    const openManualGitForm = (provider, onBack = showRemoteHome) => {
      if (manualProvider !== provider) iUrl.value = iBranch.value = "";
      iTok.value = "";
      manualProvider = provider;
      returnSource = provider;
      showRemotePage("manual");
      showHeading(`Клонировать из ${providerName(provider)}`, "Добавьте репозиторий без подключения аккаунта.", providerIcon(provider), onBack);
      footerActions.append(sfSubmit);
      iUrl.placeholder = provider === "gitlab" ? "https://gitlab.com/group/project" : "https://github.com/owner/repo";
      focusView(iUrl);
    };

    subFormWrap.addEventListener("submit", (event) => {
      event.preventDefault();
      const url = iUrl.value.trim();
      if (!url) { iUrl.focus(); return; }
      const payload = { provider: manualProvider, url, token: iTok.value.trim(), branch: iBranch.value.trim() };
      void runAction({ controls: [sfSubmit, back], pending: "Клонируем репозиторий…",
        error: "Не удалось клонировать репозиторий." }, async () => {
        finish({ path: (await api("/api/projects/clone", payload)).path });
      });
    });

    // ---- Cloud Environment Preset Editor ----
    const openEnvEditor = (preset, onBack) => {
      showRemotePage("environment");
      showHeading("Настроить окружение", preset.repo_full_name || preset.name || "Настройки для работы с репозиторием.", "", onBack);
      envEditorView.replaceChildren();
      const form = el("form", "pm-project-form");
      form.id = "project-environment-form";

      const iName = textInput({ required: true, value: preset.name || "" });
      const iRepoUrl = textInput({ required: true, value: preset.repo_url || "" });
      const iDefBranch = textInput({ value: preset.default_branch || "main" });

      const iSetup = el("textarea", "pm-textarea");
      iSetup.placeholder = "Например:\nnpm ci\n# или: uv sync / cargo fetch / pip install -r requirements.txt";
      iSetup.value = preset.setup_script || "";

      const iEnvVars = el("textarea", "pm-textarea");
      iEnvVars.placeholder = "NODE_ENV=development\nAPP_PORT=3000";
      iEnvVars.value = formatKeyValueLines(preset.env_vars || {});

      const iSecrets = el("textarea", "pm-textarea");
      iSecrets.placeholder = "DATABASE_URL=postgres://...\nAPI_SECRET=...";
      const removedSecretKeys = new Set();
      const secretChips = el("div", "pm-secret-chips");
      const existingSecretKeys = Array.isArray(preset.secret_keys) ? [...preset.secret_keys] : [];
      const renderSecretChips = () => {
        secretChips.replaceChildren();
        for (const key of existingSecretKeys) {
          if (removedSecretKeys.has(key)) continue;
          const chip = el("span", "pm-secret-chip", key);
          const rm = el("button", "", "×");
          rm.type = "button";
          rm.title = `Удалить секрет ${key}`;
          rm.addEventListener("click", () => {
            removedSecretKeys.add(key);
            renderSecretChips();
          });
          chip.append(rm);
          secretChips.append(chip);
        }
      };
      renderSecretChips();

      const checks = el("div", "pm-checks");
      const mkCheck = (label, checked) => {
        const lbl = el("label", "pm-check");
        const cb = el("input");
        cb.type = "checkbox";
        cb.checked = Boolean(checked);
        lbl.append(cb, el("span", "", label));
        return { lbl, cb };
      };
      const cCache = mkCheck("Кеш зависимостей между запусками (pip / uv / npm / cargo / go)", preset.cache_enabled !== false);
      const cAutoPr = mkCheck("Автоматически пушить ветку и открывать PR / MR для фоновых задач", Boolean(preset.auto_pr));
      const cTg = mkCheck(
        gitCfg.telegram_linked
          ? "Присылать уведомление в Telegram (@umivoai) о завершении фоновой задачи"
          : "Уведомление в Telegram (@umivoai) — привяжите Telegram в Кабинете",
        preset.notify_telegram !== false,
      );
      checks.append(cCache.lbl, cAutoPr.lbl, cTg.lbl);

      const savePayload = () => ({
        ...(preset.id ? { id: preset.id } : {}),
        connection_id: preset.connection_id || null,
        name: iName.value.trim(),
        provider: preset.provider || "git",
        repo_full_name: preset.repo_full_name || "",
        repo_url: iRepoUrl.value.trim(),
        default_branch: iDefBranch.value.trim() || "main",
        setup_script: iSetup.value,
        env_vars: parseKeyValueLines(iEnvVars.value),
        secrets: parseKeyValueLines(iSecrets.value),
        remove_secret_keys: [...removedSecretKeys],
        cache_enabled: cCache.cb.checked,
        auto_pr: cAutoPr.cb.checked,
        notify_telegram: cTg.cb.checked,
      });

      const btnOpen = button("Сохранить и открыть", "btn ink");
      btnOpen.type = "submit";
      btnOpen.setAttribute("form", form.id);
      const btnTask = button("К фоновой задаче");
      footerActions.append(btnTask, btnOpen);

      const submitEnv = (mode) => {
        if (!iName.value.trim() || !iRepoUrl.value.trim()) {
          setStatus("Заполните название и URL репозитория.", "err");
          return;
        }
        const payload = savePayload();
        void runAction({ controls: [btnOpen, btnTask, back], pending: "Сохраняем окружение…",
          error: "Не удалось сохранить окружение." }, async () => {
          const { environment } = await cloudApi("/api/v1/cloud/environments", { body: payload });
          if (!alive()) return;
          if (mode === "task") { finish({ openCloudTasks: true, environmentId: environment.id }); return; }
          setStatus(payload.setup_script.trim() ? "Клонируем репозиторий и запускаем setup.sh в контейнере…" : "Клонируем репозиторий…");
          const connected = await api("/api/projects/connect-env", { environment_id: environment.id, run_setup: true });
          if (alive() && connected.setup_ok === false && connected.setup_output) {
            toast("Репозиторий открыт, но setup.sh завершился с предупреждением.");
          }
          finish({ path: connected.path });
        });
      };

      form.addEventListener("submit", (ev) => {
        ev.preventDefault();
        void submitEnv("open");
      });
      btnTask.addEventListener("click", () => void submitEnv("task"));

      const secretsField = field("Секреты окружения", iSecrets, "По одной паре КЛЮЧ=ЗНАЧЕНИЕ на строку. Секреты не добавляются в Git.");
      const advanced = el("details", "pm-advanced");
      const optional = el("div", "pm-project-form pm-advanced-body");
      optional.append(field("Скрипт подготовки", iSetup, "Запускается при открытии и перед фоновыми задачами."),
        field("Переменные окружения", iEnvVars, "Данные без секретов, в формате КЛЮЧ=ЗНАЧЕНИЕ."), secretsField);
      if (existingSecretKeys.length) optional.append(secretChips);
      optional.append(checks);
      advanced.append(el("summary", "", "Дополнительные настройки"), optional);
      form.append(field("Название проекта", iName), field("HTTPS-ссылка на репозиторий", iRepoUrl),
        field("Ветка по умолчанию", iDefBranch), advanced);
      envEditorView.append(form);
      focusView(title);
    };

    // A provider is a separate step, with its account and repository actions in context.
    const openCloudProviderView = (provider) => {
      const label = providerName(provider);
      const conns = (gitCfg.connections || []).filter((c) => c.provider === provider);
      const oauthEnabled = provider === "github" ? gitCfg.github_oauth_enabled : gitCfg.gitlab_oauth_enabled;
      returnSource = provider;
      showRemotePage("provider");
      showHeading(conns.length ? `Репозитории ${label}` : `Подключить ${label}`, conns.length
        ? "Выберите репозиторий, чтобы создать проект."
        : "Подключите аккаунт для выбора репозитория или клонируйте его по ссылке.", providerIcon(provider), showRemoteHome);
      const wrap = el("div", "pm-provider-view");
      providerView.replaceChildren(wrap);
      const current = () => alive() && activeTab === "remote" && remotePage === "provider" && wrap.isConnected;
      const refreshed = async () => {
        await refreshGitConfig(true);
        if (current()) openCloudProviderView(provider);
      };
      const manualLink = () => {
        const manual = button("Клонировать по ссылке", "btn", "gitbranch");
        manual.addEventListener("click", () => openManualGitForm(provider, () => openCloudProviderView(provider)));
        return manual;
      };
      const renderConnectControls = (parent) => {
        const options = el("div", "pm-connect-options");
        if (oauthEnabled) {
          const oauth = el("a", "btn ink", `Войти через ${label}`);
          const next = encodeURIComponent(`/?open_git=${provider}`);
          oauth.href = `/api/v1/integrations/git/oauth/${provider}/start?next=${next}`;
          options.append(oauth);
        }
        options.append(manualLink());
        parent.append(options);

        const patForm = el("form", "pm-project-form");
        let hostInput = null;
        if (provider === "gitlab") {
          hostInput = textInput({ placeholder: "gitlab.com", value: gitCfg.self_hosted_gitlab_host || "gitlab.com" });
          patForm.append(field("Хост GitLab", hostInput, "Можно указать адрес своего сервера GitLab."));
        }
        const tokIn = textInput({ type: "password", required: true,
          placeholder: provider === "github" ? "ghp_… или github_pat_…" : "glpat-…" });
        const scopes = provider === "github" ? "repo, read:user" : "api, read_user";
        patForm.append(field("Персональный токен доступа", tokIn, `Права токена: ${scopes}. Umivo хранит токен в зашифрованном виде.`));
        const actions = el("div", "pm-project-actions");
        const submit = button("Подключить аккаунт", oauthEnabled ? "btn" : "btn ink");
        submit.type = "submit";
        actions.append(submit);
        patForm.append(actions);

        patForm.addEventListener("submit", (event) => {
          event.preventDefault();
          const token = tokIn.value.trim();
          if (!token) { tokIn.focus(); return; }
          void runAction({ controls: [submit], active: current,
            pending: `Проверяем доступ к ${label}…`, error: `Не удалось подключить ${label}.` }, async () => {
            await cloudApi("/api/v1/integrations/git/connections/pat", {
              body: { provider, host: hostInput ? hostInput.value.trim() : "github.com", token },
            });
            tokIn.value = "";
            if (current()) {
              await refreshed();
              if (alive() && remotePage === "provider") toast(`${label} подключён`);
            }
          });
        });
        if (oauthEnabled) {
          const details = el("details", "pm-advanced");
          patForm.classList.add("pm-advanced-body");
          details.append(el("summary", "", "Подключить по токену"), patForm);
          parent.append(details);
        } else {
          parent.append(patForm);
        }
      };

      if (!conns.length) {
        renderConnectControls(wrap);
      } else {
        let selectedConn = conns[0];
        const acctBar = el("div", "pm-account");
        const acctSelect = conns.length > 1 ? el("select", "pm-select") : null;
        if (acctSelect) {
          for (const c of conns) {
            const opt = el("option", "", `@${c.account_login} · ${c.host}`);
            opt.value = c.id;
            acctSelect.append(opt);
          }
          acctBar.append(field("Аккаунт", acctSelect));
        } else {
          const account = el("div", "pm-source-copy");
          account.append(el("strong", "pm-source-name", `@${selectedConn.account_login}`),
            el("span", "pm-source-meta", selectedConn.host));
          acctBar.append(account);
        }
        const acctBtns = el("div", "pm-card-actions");
        const addHostBtn = button(provider === "gitlab" ? "Другой хост" : "Переподключить", "quiet");
        const discBtn = button("Отключить", "quiet");
        addHostBtn.setAttribute("aria-expanded", "false");
        acctBtns.append(addHostBtn, discBtn);
        acctBar.append(acctBtns);
        wrap.append(acctBar);

        const connectBox = el("div", "pm-connect-box");
        connectBox.hidden = true;
        renderConnectControls(connectBox);
        wrap.append(connectBox);

        addHostBtn.addEventListener("click", () => {
          connectBox.hidden = !connectBox.hidden;
          addHostBtn.setAttribute("aria-expanded", String(!connectBox.hidden));
        });
        discBtn.addEventListener("click", () => void runAction({ controls: [discBtn], active: current,
          pending: "Отключаем аккаунт…", error: "Не удалось отключить аккаунт." }, async () => {
          await cloudApi(`/api/v1/integrations/git/connections/${encodeURIComponent(selectedConn.id)}`, { method: "DELETE" });
          if (current()) await refreshed();
        }));

        const searchRow = el("form", "pm-repo-search");
        searchRow.setAttribute("role", "search");
        const qInput = textInput({ type: "search", value: repoQueries.get(provider) || "", placeholder: "Поиск репозитория" });
        qInput.setAttribute("aria-label", qInput.placeholder);
        searchRow.append(icon("search"), qInput);
        wrap.append(searchRow);

        const repoList = el("div", "pm-repo-list");
        wrap.append(repoList);

        let searchTimer, inFlight;
        const cancelSearch = () => {
          clearTimeout(searchTimer);
          inFlight?.abort();
          inFlight = null;
        };
        closeProvider = cancelSearch;
        const listMessage = (words, cls = "") => {
          const note = el("p", `pm-repo-message ${cls}`, words);
          note.setAttribute("role", "status");
          repoList.replaceChildren(note);
          return note;
        };
        const loadRepos = async () => {
          if (!current()) return;
          cancelSearch();
          const { signal } = inFlight = new AbortController();
          const valid = () => current() && !signal.aborted;
          listMessage("Загружаем репозитории…");
          try {
            const qs = new URLSearchParams();
            if (qInput.value.trim()) qs.set("q", qInput.value.trim());
            const res = await cloudApi(`/api/v1/integrations/git/connections/${encodeURIComponent(selectedConn.id)}/repos?${qs.toString()}`, { signal });
            if (!valid()) return;
            const repos = Array.isArray(res.repos) ? res.repos : [];
            repoList.replaceChildren();
            if (!repos.length) {
              listMessage(qInput.value.trim() ? "Ничего не найдено. Попробуйте другое название." : "Нет доступных репозиториев.");
              return;
            }
            for (const r of repos) {
              const btn = el("button", "pm-repo-item");
              btn.type = "button";
              const main = el("span", "pm-repo-main");
              main.append(el("span", "pm-repo-name", r.full_name));
              if (r.description) main.append(el("span", "pm-repo-desc", r.description));
              const badges = el("span", "pm-repo-badges");
              badges.append(
                el("span", "pm-pill", r.default_branch || "main"),
                el("span", "pm-pill", r.private ? "Закрытый" : "Публичный"),
              );
              btn.append(icon("gitbranch"), main, badges, icon("chev"));
              btn.addEventListener("click", () => {
                openEnvEditor(
                  {
                    connection_id: selectedConn.id,
                    provider: selectedConn.provider,
                    name: r.name || r.full_name.split("/").pop(),
                    repo_full_name: r.full_name,
                    repo_url: r.clone_url,
                    default_branch: r.default_branch || "main",
                    setup_script: "",
                    env_vars: {},
                    secret_keys: [],
                    cache_enabled: true,
                    auto_pr: true,
                    notify_telegram: true,
                  },
                  () => openCloudProviderView(provider),
                );
              });
              repoList.append(btn);
            }
          } catch (err) {
            if (!valid()) return;
            const note = listMessage(err?.message || "Не удалось загрузить репозитории.", "is-err");
            const retry = button("Повторить", "btn");
            retry.addEventListener("click", () => void loadRepos());
            note.after(retry);
          }
        };

        acctSelect?.addEventListener("change", () => {
          selectedConn = conns.find((c) => c.id === acctSelect.value) || conns[0];
          void loadRepos();
        });
        searchRow.addEventListener("submit", (ev) => { ev.preventDefault(); void loadRepos(); });
        qInput.addEventListener("input", () => {
          repoQueries.set(provider, qInput.value);
          cancelSearch();
          searchTimer = setTimeout(loadRepos, 260);
        });
        const other = el("div", "pm-connect-options");
        other.append(manualLink());
        wrap.append(other);
        void loadRepos();
      }
      focusView(title);
    };

    const section = (label, content, cls = "pm-source-section") => {
      const group = el("section", cls);
      group.append(el("h3", "pm-section-title", label), content);
      return group;
    };
    const sourceRow = (id, glyph, label, description, onClick) => {
      const b = button("", "pm-source");
      b.dataset.source = id;
      const tile = el("span", "pm-source-mark");
      tile.append(glyph);
      const copy = el("span", "pm-source-copy");
      copy.append(el("strong", "pm-source-name", label), el("span", "pm-source-meta", description));
      b.append(tile, copy, icon("chev"));
      b.addEventListener("click", onClick);
      return b;
    };
    let providerPick = 0;
    const chooseProvider = (provider) => {
      if (!isCloud) { openManualGitForm(provider); return; }
      returnSource = provider;
      const pick = ++providerPick;
      setStatus(`Проверяем подключение ${providerName(provider)}…`);
      void refreshGitConfig().then(() => {
        if (pick === providerPick && alive() && activeTab === "remote" && remotePage === "home") openCloudProviderView(provider);
      });
    };

    const renderSources = () => {
      const focused = document.activeElement?.dataset.source;
      const providerRow = (provider, fallback) => {
        const connected = (gitCfg.connections || []).find(c => c.provider === provider);
        return sourceRow(provider, svgEl(providerIcon(provider)), providerName(provider),
          connected ? `Подключён · @${connected.account_login}` : fallback, () => chooseProvider(provider));
      };
      repositories.replaceChildren(providerRow("github", "Репозиторий на GitHub"),
        providerRow("gitlab", "gitlab.com или свой сервер"));
      if (focused && activeTab === "remote" && remotePage === "home") {
        [...repositories.children].find(b => b.dataset.source === focused)?.focus({ preventScroll: true });
      }
    };
    const renderEnvironments = () => {
      savedEnvsWrap.replaceChildren();
      savedEnvsWrap.hidden = !isCloud || !savedEnvs.length;
      if (!savedEnvsWrap.hidden) {
        savedEnvsWrap.append(el("h3", "pm-section-title", "Сохранённые окружения"));
        const list = el("div", "pm-env-list");
        for (const envItem of savedEnvs) {
          const card = el("div", "pm-card");
          const top = el("div", "pm-card-top");
          const info = el("div", "pm-repo-main");
          info.append(
            el("span", "pm-card-title", envItem.name),
            el("span", "pm-card-sub", `${envItem.repo_full_name || envItem.repo_url} · ${envItem.default_branch}`),
          );
          const pills = el("div", "pm-repo-badges");
          if (envItem.cache_enabled) pills.append(el("span", "pm-pill is-ok", "Кеш"));
          if (envItem.secret_keys?.length) pills.append(el("span", "pm-pill", `Секретов: ${envItem.secret_keys.length}`));
          if (envItem.auto_pr) pills.append(el("span", "pm-pill", "Авто-PR"));
          top.append(info, pills);

          const acts = el("div", "pm-card-actions");
          const btnOpen = button("Открыть");
          btnOpen.addEventListener("click", () => void runAction({ controls: [btnOpen],
            pending: `Подготавливаем ${envItem.name}…`, error: "Не удалось открыть пресет." }, async () => {
            finish({ path: (await api("/api/projects/connect-env", { environment_id: envItem.id, run_setup: true })).path });
          }));
          const btnBg = button("Фоновая задача");
          btnBg.addEventListener("click", () => finish({ openCloudTasks: true, environmentId: envItem.id }));
          const btnEdit = button("Настроить", "quiet");
          btnEdit.addEventListener("click", () => openEnvEditor(envItem, showRemoteHome));
          const btnDel = button("Удалить", "quiet");
          btnDel.addEventListener("click", () => void runAction({ controls: [btnDel], error: "Не удалось удалить пресет." }, async () => {
            await cloudApi(`/api/v1/cloud/environments/${encodeURIComponent(envItem.id)}`, { method: "DELETE" });
            if (alive()) await refreshEnvironments(true);
          }));
          acts.append(btnOpen, btnBg, btnEdit, btnDel);
          card.append(top, acts);
          list.append(card);
        }
        savedEnvsWrap.append(list);
      }
    };

    function panelData(path, apply) {
      let loaded = false, pending;
      return (force = false) => {
        if (!isCloud || lifetime.signal.aborted) return Promise.resolve();
        if (pending) return pending;
        if (loaded && !force) return Promise.resolve();
        pending = cloudApi(path, { signal: lifetime.signal }).then((data) => {
          if (lifetime.signal.aborted || !alive()) return;
          apply(data);
          loaded = true;
        }).catch(() => {
          // Retry on a subsequent visit. A failed section must not block other sources.
          loaded = false;
        }).finally(() => { pending = null; });
        return pending;
      };
    }
    const refreshGitConfig = panelData("/api/v1/integrations/git/config", (data) => {
      gitCfg = { ...data, connections: Array.isArray(data?.connections) ? data.connections : [] };
      renderSources();
    });
    const refreshEnvironments = panelData("/api/v1/cloud/environments", (data) => {
      savedEnvs = Array.isArray(data?.environments) ? data.environments : [];
      renderEnvironments();
    });
    const warmRemoteHome = () => {
      void refreshGitConfig();
      void refreshEnvironments();
    };

    homeView.className = "pm-source-home";
    homeView.append(section("Git-репозиторий", repositories), section("Другие источники", otherSources), savedEnvsWrap);
    remotePanel.append(homeView, providerView, envEditorView, subFormWrap, filesInput);
    otherSources.append(sourceRow("files", svgEl(icoUpload), "Загрузить файлы", "Добавить копию файлов", () => { setStatus(""); filesInput.click(); }),
      sourceRow("ssh", svgEl(icoSsh), "SSH-сервер", "Открыть папку на сервере", () => finish({ openSshSheet: true })));
    renderSources();
    renderEnvironments();

    const switchTab = (mode) => {
      ++providerPick;
      activeTab = mode;
      const local = mode === "local";
      for (const [tabButton, selected] of [[tabLocal, local], [tabRemote, !local]]) {
        tabButton.classList.toggle("on", selected);
        tabButton.setAttribute("aria-selected", String(selected));
        tabButton.tabIndex = selected ? 0 : -1;
      }
      localPanel.hidden = !local;
      remotePanel.hidden = local;
      showRemotePage("home");
      homeHeading();
      if (!local && alive()) warmRemoteHome();
    };
    tabLocal.addEventListener("click", () => switchTab("local"));
    tabRemote.addEventListener("click", () => switchTab("remote"));
    tabs.addEventListener("keydown", (ev) => {
      if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(ev.key)) return;
      ev.preventDefault();
      const local = ev.key === "Home" || (ev.key !== "End" && activeTab === "remote");
      switchTab(local ? "local" : "remote");
      (local ? tabLocal : tabRemote).focus();
    });

    body.append(localPanel, remotePanel);
    const foot = el("footer", "pm-dialog-footer");
    foot.append(status, footerActions);
    box.append(head, tabs, body, foot);
    switchTab(opts.initialTab === "remote" || opts.openProvider ? "remote" : "local");
    if (isCloud && activeTab === "remote") queueMicrotask(() => {
      if (!alive() || activeTab !== "remote") return;
      if (["github", "gitlab"].includes(opts.openProvider)) chooseProvider(opts.openProvider);
      else warmRemoteHome();
    });
  }, "project-modal").finally(() => dispose());
}
