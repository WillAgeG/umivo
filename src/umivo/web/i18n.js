// UI chrome only. Messages, code, paths, terminal output and model/provider diagnostics are never translated.
(() => {
  const zh = {
    "Could not load the project dialog. Please try again.": "无法打开项目窗口，请重试。",
    "Allow this command?": "允许执行此命令吗？",
    "The agent is waiting for you before it runs this command.": "代理会等待你的决定，然后才执行此命令。",
    "Why approval is needed": "需要批准的原因",
    "Remote Git operation": "远程 Git 操作",
    "Network access": "网络访问",
    "Outside the workspace": "工作区之外",
    "Irreversible changes": "不可逆更改",
    "Elevated permissions": "提升权限",
    "File changes": "文件改动",
    "Allow once": "仅允许一次",
    "Allow for this session": "在本次会话中允许",
    "Deny command": "拒绝命令",
    "Allowing for this session lets similar commands run without asking again in this conversation.": "在本次会话中允许后，类似命令无需再次确认。",
    "Sending decision\u2026": "正在发送决定…",
    "Could not send the decision.": "无法发送决定。",
    "Show command": "查看命令",
    "Command copied": "命令已复制",
    "Allowed once": "已允许一次",
    "Allowed for this session": "已在本次会话中允许",
    "Command denied": "命令已拒绝",
    "Command cancelled": "命令已取消",
    "Decision recorded": "决定已记录",
    "Plan ready for review": "计划已就绪，等待审核",
    "If you approve, the agent will leave read-only mode and start making changes with the current permissions.": "批准后，代理将退出只读模式，并按当前权限开始修改。",
    "Approve and start": "批准并开始",
    "Refine plan": "完善计划",
    "Starting the plan\u2026": "正在启动计划…",
    "Could not start the plan.": "无法启动计划。",
    "Plan approved \u00b7 implementation started": "计划已批准 · 已开始执行",
    "Describe what to change in the plan below. Read-only mode stays on.": "请在下方说明要调整的计划内容。只读模式保持开启。",
    "Copy command": "复制命令",
    "(empty command)": "（空命令）",
    "Command": "命令",
    "Read-only": "只读",
    "Saved connections": "已保存的连接", "Connection name": "连接名称", "Service preset": "服务预设",
    "Context window": "上下文窗口", "Output token limit": "输出 Token 上限",
    "Override model ID": "覆盖模型 ID", "Override reasoning_effort": "覆盖推理强度",
    "Override context_window": "覆盖上下文窗口", "Override max_output_tokens": "覆盖输出 Token 上限",
    "Override request_extra": "覆盖请求参数", "Custom compatible service": "自定义兼容服务",
    "ChatGPT sign-in": "ChatGPT 登录", "Ollama (local)": "Ollama（本地）", "LM Studio (local)": "LM Studio（本地）",
    "Current connection": "当前连接", "Gateway": "网关",
    "Through your gateway": "通过你的网关", "Authentication": "认证方式",
    "Endpoint key": "接口密钥", "Available models": "可用模型",
    "Collapse queued message": "收起排队消息",
    "Waiting messages": "待发送消息", "Queued for after this turn": "排队中，当前轮结束后发送",
    "Waiting to be sent": "等待发送",
    ["This running service cannot queue a separate turn. Your message has not been sent. "
      + "Wait for running tasks to finish, then restart the local service; reloading the window is not enough."]:
      "当前本地服务不支持排队到下一轮，消息尚未发送。请等待正在运行的任务结束后重启本地服务；仅刷新窗口不够。",
    "Confirm Undo": "确认回退", "Confirm": "确认", "Revert file changes": "同时回退文件改动",
    "The conversation will go back to before this message.": "对话将回退到这条消息发送之前。",
    "No file changes to revert.": "没有需要回退的文件改动。",
    "No saved file checkpoint for this message.": "这条消息没有保存文件检查点，仅回退对话。",
    "The file checkpoint is still being saved. Only the conversation will be undone.":
      "文件检查点仍在保存中，本次仅回退对话。",
    "File preview unavailable. Your selection has not changed.": "暂时无法预览文件改动，已保留你的回退选项。",
    "Files are checked again when you confirm.": "确认时会再次检查文件是否可以安全回退。",
    "Some file changes may not be listed. Files are checked again when you confirm.":
      "部分文件改动可能未列出，确认时会再次检查文件是否可以安全回退。",
    "The service returned an invalid file preview.": "本地服务返回的文件预览格式不正确。",
    ["This running service cannot preview this message. You can still choose whether to revert files; "
      + "they will be checked when you confirm."]: "当前本地服务不支持预览这条消息。你仍可选择是否回退文件，确认时会检查。",
    "Another conversation is working in this folder. Only the conversation will be undone.":
      "另一个会话正在使用此目录，本次仅回退对话。",
    "Search": "搜索", "Filter sessions": "筛选会话", "Navigation": "导航",
    "More actions…": "更多操作…", "Export…": "导出…", "Loading changes…": "正在加载改动…",
    "Copy transcript path": "复制会话记录路径", "Copy session folder path": "复制会话文件夹路径",
    "Archived conversations": "已归档会话", "Search in the sidebar": "在侧栏中搜索",
    "Welcome to Umivo": "欢迎使用 Umivo",
    "Sign in to Umivo": "登录 Umivo",
    "Sign in with your umivo.pro account to use your plan's models and 5h/7d quotas.":
      "使用你的 umivo.pro 账号登录，即可使用套餐模型与 5 小时 / 7 天额度。",
    "Sign in with Google": "使用 Google 登录",
    "or by phone": "或使用手机号",
    "Phone number": "手机号",
    "Continue in Telegram": "通过 Telegram 继续",
    "Use an API key or another provider…": "使用 API 密钥或其他服务商…",
    "What shall we work on?": "今天想做什么？",
    "Umivo connects directly to your account or API key.": "Umivo 直接连接你的账号或 API 密钥。",
    "Give the model a umivo.": "让模型放手去做。",
    "Your model. Your files. Room to get things done.": "用你选择的模型，在你的文件里，把想法变成成果。",
    "Local file": "本地文件", "Attached file": "已附加文件", "Attached files": "附件",
    "Add images or files (or paste, or drop them here)": "添加图片或文件（也可以粘贴或拖入）",
    "Ask anything, or describe a task": "问个问题，或描述你想完成的任务",
    "Each conversation has its own local folder": "每个会话都有自己的本地工作目录",
    "General": "通用", "Tools & connections": "工具与连接", "Workspace & data": "工作区与数据",
    "Application": "应用", "Settings sections": "设置分类", "Settings section": "设置分类",
    "Close settings": "关闭设置", "Workspace": "工作区", "Workspace tools": "工作区工具",
    "Workspace overview": "工作区总览", "Hide terminal": "隐藏终端",
    "Language": "语言", "Font": "字体", "Density": "密度", "Keyboard shortcuts": "快捷键",
    "Settings": "设置", "Account": "账户", "Defaults": "默认选项", "MCP servers": "MCP 服务",
    "Skills": "技能", "About": "关于", "Close": "关闭", "Cancel": "取消", "OK": "确定", "Save": "保存",
    "Remove": "移除", "Delete": "删除", "Replace": "替换", "Continue": "继续", "Open": "打开",
    "Copy path": "复制路径", "Refresh": "刷新", "Copy": "复制", "Download": "下载", "Preview": "预览",
    "Open in app": "用应用打开", "File preview": "文件预览", "Rendered": "预览", "Source": "源码",
    "Show in Finder": "在 Finder 中显示", "Show in folder": "显示所在文件夹",
    "Show rendered HTML": "显示 HTML 渲染结果", "Show HTML source": "显示 HTML 源码",
    "Show rendered Markdown": "显示 Markdown 渲染结果", "Show Markdown source": "显示 Markdown 源码",
    "No project": "无项目", "New conversation": "新建会话", "Projects": "项目",
    "Conversations": "会话", "Go anywhere": "快速跳转", "Search sessions": "搜索会话", "Quick switcher": "快速切换",
    "Files": "文件", "Git": "Git", "Terminal": "终端", "Activity": "活动", "More…": "更多…",
    "Loading…": "加载中…", "Try again": "重试", "Workbench": "工作台", "Working files": "工作文件",
    "Conversation data": "会话数据", "All files": "全部文件", "Changed files": "改动文件",
    "Recently modified": "最近修改", "Folder": "文件夹", "Editor": "编辑器", "Save as…": "另存为…",
    "Feedback": "反馈", "Review feedback": "评审反馈", "Comment / feedback": "评论 / 反馈",
    "Changes": "改动", "History": "历史", "Branches": "分支", "Worktrees": "工作树", "Remotes": "远程仓库",
    "Stage selected": "暂存所选文件", "Unstage": "取消暂存", "Discard unstaged…": "丢弃未暂存改动…",
    "Commit message": "提交说明", "Commit staged": "提交暂存改动", "Staged": "已暂存", "Stashes": "贮藏",
    "Working tree clean": "工作目录干净", "No commits yet.": "还没有提交。", "No stashes": "没有贮藏",
    "Fetch": "获取", "Pull": "拉取", "Push": "推送", "Merge…": "合并…",
    "Remove…": "移除…", "Create & switch branch…": "新建并切换分支…", "Add remote…": "添加远程仓库…",
    "New isolated worktree…": "新建隔离工作树…",
    "Stash (including untracked)": "贮藏（含未跟踪文件）", "Pop stash": "恢复最近的贮藏",
    "New terminal": "新建终端", "Interrupt": "中断", "Clear screen": "清屏", "Close terminal…": "关闭终端…",
    "Terminal input": "终端输入", "Connect / reload": "连接 / 重载", "Open in browser": "在浏览器中打开",
    "Desktop": "桌面", "Mobile": "手机", "Local development server": "本地开发服务器",
    "Running": "运行中", "Failed / interrupted": "失败 / 中断", "Needs review": "待查看", "All": "全部",
    "Mark reviewed": "标记已查看", "Stop": "停止", "Clean up…": "清理…", "Restore": "恢复",
    "Delete permanently…": "永久删除…", "Trash is empty.": "废纸篓为空。",
    "Protocol": "协议", "Default model": "默认模型",
    "Reasoning effort": "推理强度", "Save defaults": "保存默认配置",
    "On": "开启", "Waiting for network": "正在等待网络恢复", "Retrying request": "正在重试请求",
    "Retrying empty reply": "正在重试空回复", "Reconnecting": "正在重新连接", "Retrying now": "正在重试",
    "Falling back from WebSockets to HTTPS transport.": "正在从 WebSocket 切换到 HTTPS 连接。",
    "Connection interrupted — reconnecting…": "连接中断，正在重新连接…",
    "Extra request parameters (JSON)": "额外请求参数（JSON）",
    "Skill name": "技能名称", "New skill": "新建技能", "Save skill": "保存技能", "Edit": "编辑",
    "Import SKILL.md": "导入 SKILL.md",
    "System": "跟随系统", "Monospace": "等宽字体", "Serif": "衬线字体",
    "Comfortable": "舒适", "Compact": "紧凑", "Font size": "字号",
    "Press keys…": "按下快捷键…",
    "Copy diagnostics": "复制诊断信息", "Flush drafts": "立即保存草稿", "Export current draft": "导出当前草稿",
    "Restart service…": "重启服务…", "Check for updates": "检查更新",
    "Theme": "主题", "Light": "浅色", "Dark": "深色",
    "Notifications": "通知", "Off": "关闭", "Full": "完整", "Titles": "仅标题", "Model": "模型",
    "Sign out": "退出登录", "Sign in": "登录", "Add a server": "添加服务",
    "Environment (or headers, for an address): NAME=VALUE, separated by spaces": "环境变量（或 HTTP 请求头）：NAME=VALUE，空格分隔",
    "The command that starts it, or its address": "启动命令或服务地址", "Add": "添加",
    "Export": "导出",
    "Undo these": "撤销这些改动",
    "Local session estimates, not a provider bill or remaining subscription quota.":
      "本机会话的估算用量，不是服务商账单或订阅剩余额度。",
    "Read only · first 1,000 rows / 100 columns": "只读预览 · 最多显示 1,000 行、100 列",
    "Sent while the model worked": "在模型工作时发送",
    "Send": "发送",
    "Stopped": "已停止",
    "Loading file…": "正在加载文件…",
    "Could not load this image.": "无法加载此图片。",
    "Show fewer": "收起",
    "No projects yet": "还没有项目",
    "Give the model a umivo!": "放手让模型去做！",
    "Connect a model": "连接模型",
    "One loop, one bash tool, and a transcript the model edits itself.": "一个循环，一个 bash 工具，一份模型自己编辑的记录。",
    "Work in": "工作于",
    "Keys and commands": "快捷键与命令",
    "Revert this file…": "还原此文件…",
    "The diff is long; only its beginning is shown.": "差异较长，仅显示开头部分。",
    "Copy the file's path": "复制文件路径",
    "Use": "使用",
    "Save & use": "保存并使用",
    "Credentials": "凭据",
    "Open the sign-in page": "打开登录页面",
    "Appearance": "外观",
    "Check": "检查",
    "None yet.": "暂无。",
    "File path copied": "已复制文件路径", "Folder path copied": "已复制文件夹路径",
    "This document type has no inline preview. Download it or open it with an app instead.":
      "暂不支持预览此类文件，可以下载或使用默认应用打开。",
    "This is a binary file or not UTF-8 text. Download it or open it with an app instead.":
      "此文件是二进制文件或不是 UTF-8 文本，可以下载后查看。",
    "Preview in sidebar": "在侧栏预览", "Browse files": "浏览文件", "Preview unavailable": "暂时无法预览",
    "Previewed files": "已打开的文件",
    "Show PDF controls": "显示 PDF 工具栏", "Hide PDF controls": "隐藏 PDF 工具栏",
    "Open with default app": "用默认应用打开",
    "Open in Preview": "在预览中打开",
    "New session here": "在此新建会话",
    "Copy its path": "复制路径",
    "Remove from the sidebar": "从侧栏移除",
    "Export as a web page": "导出为网页",
    "Export as Markdown": "导出为 Markdown",
    "Add a project…": "添加项目…",
    "Add project": "添加项目", "Existing": "已有", "New folder": "新建文件夹",
    "Search folders or enter a path": "搜索文件夹或输入路径",
    "Search folders": "搜索文件夹", "Browse": "浏览",
    "Up one level": "上一级", "Show its folders": "查看里面的文件夹", "Browse…": "浏览…",
    "Only the first 500 folders are shown. Type more of the name to narrow them.":
      "只显示前 500 个文件夹。多输入几个字可以缩小范围。",
    "Open the system's folder window": "打开系统的文件夹窗口",
    "Open project": "打开项目", "Open this path": "打开这个路径",
    "Searching…": "正在搜索…", "No matching folders": "没有匹配的文件夹",
    "No folders yet": "还没有文件夹",
    "Name": "名称", "Location": "位置", "Use this folder": "使用这个文件夹",
    "Create project": "创建项目", "Enter a folder name": "请输入文件夹名",
    "Use a name without slashes": "名称里不能有斜杠",
    "Use a name without a drive letter": "名称里不能有盘符",
    "Move": "移动", "Switch": "切换",
    "Host": "主机", "This computer": "这台电脑",
    "Add SSH host…": "添加 SSH 主机…", "SSH host": "SSH 主机",
    "my-server or user@192.168.1.10": "my-server 或 user@192.168.1.10",
    ["An alias from ~/.ssh/config, or user@host. It must accept your SSH key without a password prompt. "
      + "Nothing is installed there."]:
      ("~/.ssh/config 里的别名，或 user@host。它要能用你的 SSH 密钥免密码登录。"
        + "那台电脑上不会安装任何东西。"),
    "Connect": "连接", "Connecting…": "正在连接…", "Folder not found": "找不到这个文件夹",
    "What the files changed": "文件改动",
    "Undo those changes": "撤销这些改动",
    "Go back to an earlier message": "回到更早的消息",
    "Look inside the model's context": "查看模型上下文",
    "Copy the last reply": "复制最后一条回复",
    "Copy working directory": "复制工作目录",
    "Copied": "已复制",
    "Copy image": "复制图片", "Download image": "下载图片", "Save image as…": "图片另存为…",
    "Image copied": "图片已复制", "Could not save this image.": "无法保存此图片。",
    "Copy reply": "复制回复",
    "Show it whole": "完整显示", "Image preview": "图片预览", "Preview image": "预览图片",
    "Previous image": "上一张", "Next image": "下一张",
    "Zoom in": "放大", "Zoom out": "缩小", "Zoom level": "缩放比例", "Actual size": "原始大小",
    "Fit": "适应", "Fit to window": "适应窗口", "Scroll to zoom · Drag to pan · Double-click to fit":
      "滚动缩放 · 拖动查看 · 双击适应窗口",
    "Could not reach the clipboard": "无法访问剪贴板",
    "Nothing to copy yet": "还没有可复制的内容",
    "Moved to the trash": "已移到废纸篓",
    "Key removed": "密钥已移除",
    "Branched into a new chat": "已分支为新会话",
    "Nothing to go back to yet": "还没有可回退的内容",
    "There is no session yet": "还没有会话",
    "No session yet": "还没有会话",
    "No file has changed since your last message": "自你上一条消息以来没有文件改动",
    "Finish signing in in your browser": "请在浏览器中完成登录",
    "Each new session gets its own local work folder. Files stay when you close the app.":
      "每个新会话都有自己的本地工作目录，关闭应用后文件仍会保留。",
    "/ commands · @ files · ! your own shell": "/ 命令 · @ 文件 · ! 你自己的 shell",
    "Enter steers · ⌘Enter queues · Esc stops": "Enter 引导 · ⌘Enter 排队 · Esc 停止",
    "Enter steers · Ctrl+Enter queues · Esc stops": "Enter 引导 · Ctrl+Enter 排队 · Esc 停止",
    "Enter sends for the next step · ⌘Enter queues · Esc stops": "Enter 下一步读入 · ⌘Enter 排队 · Esc 停止",
    "Enter sends for the next step · Ctrl+Enter queues · Esc stops": "Enter 下一步读入 · Ctrl+Enter 排队 · Esc 停止",
    "Enter sends · ⌘Enter queues · Shift+Enter new line": "Enter 发送 · ⌘Enter 排队 · Shift+Enter 换行",
    "Enter sends · Ctrl+Enter queues · Shift+Enter new line": "Enter 发送 · Ctrl+Enter 排队 · Shift+Enter 换行",
    "Queued messages were not sent; they are back in the input.": "排队消息未发送，已放回输入框。",
    "Steer (Enter)": "引导（Enter）",
    "send; while working, steer": "发送；工作时引导",
    "queue until the current turn finishes": "排队，当前任务完成后发送",
    "Esc stops the model · Enter steers it as it works": "Esc 停止模型 · Enter 在其工作时引导它",
    "Esc stops the model · Enter queues a message for its next step": "Esc 停止模型 · Enter 为下一步排队一条消息",
    "Working in another Umivo window or terminal: followed here as it goes": "正在另一个 Umivo 窗口或终端中工作：这里同步显示",
    "Stopping…": "正在停止…",
    "Run command": "运行命令",
    "Read file": "读取文件",
    "Write file": "写入文件",
    "Edit file": "编辑文件",
    "Working": "工作中",
    "Worked": "已完成",
    "Back to latest ↓": "回到最新 ↓",
    "What should the model do?": "希望模型做些什么？",
    "Message to the model": "发给模型的消息",
    "Model and reasoning effort": "模型与推理强度",
    "Attach images or files": "附加图片或文件",
    "Session menu": "会话菜单",
    "Rename (Enter or F2)": "重命名（Enter 或 F2）",
    "Find in this conversation": "在此会话中查找",
    "Appearance & keys": "外观与快捷键",
    "Connections": "连接与参数",
    "Usage": "用量",
    "Workspaces": "工作空间",
    "Trash": "废纸篓",
    "Service health": "服务健康",
    "Install & edit skills": "安装与编辑技能",
    "Activity: running, failed and unread conversations": "活动：运行中、失败和未读的会话",
    "Pinned": "已置顶",
    "New session": "新建会话",
    "Split": "并排",
    "Wrap": "换行",
    "Added": "新增",
    "Changed": "修改",
    "Removed": "删除",
    "Rewind": "回退",
    "Branch": "分支",
    "Pin": "置顶",
    "Unpin": "取消置顶",
    "Archive": "归档",
    "Rename": "重命名",
    "Rename…": "重命名…",
    "Archive…": "归档…",
    "Delete…": "删除…",
    "Show more": "显示更多",
    "Sessions, projects and actions": "会话、项目与操作",
    "Search sessions, projects and actions…": "搜索会话、项目和操作…",
    "Actions": "操作",
    "No title": "无标题",
    "(no title)": "（无标题）",
  };
  // strings with a number or a name in them
  const patterns = [
    [new RegExp("^(?:The files could not be restored: )?Cannot restore files: nested Git repository at "
      + "([\\s\\S]+)\\. The checkpoint does not contain its files or history\\. "
      + "No files were changed; checkpoints were kept\\. "
      + "Restore other files individually or use Git for this repository\\.$"),
    "无法还原文件：此操作会影响内嵌 Git 仓库「$1」。检查点未备份该仓库的文件和历史。"
      + "未改动任何文件，检查点已保留。请单独还原其他文件，或使用 Git 处理此仓库。"],
    [/^Read only · (.+)$/, "只读 · $1"],
    [/^Retrying in (\d+)s$/, "$1 秒后重试"],
    [/^Reconnecting (\d+\/\d+)$/, "正在重新连接 $1"],
    [/^Retrying request (\d+\/\d+)$/, "正在重试请求 $1"],
    [/^Retrying empty reply (\d+\/\d+)$/, "正在重试空回复 $1"],
    [/^Changes since “(.+)”$/, "自“$1”以来的改动"],
    [/^Worked for (.+)$/, "已工作 $1"], [/^(\d+) commands?$/, "$1 条命令"], [/^(\d+) failed$/, "$1 条失败"],
    [/^(\d+) stopped$/, "$1 条已停止"], [/^Ran (\d+) commands?$/, "运行了 $1 条命令"], [/^· (\d+) failed$/, "· $1 条失败"],
    [/^(\d+) files? changed$/, "$1 个文件有改动"], [/^(\d+) files?$/, "$1 个文件"],
    [/^Show (\d+) more$/, "再显示 $1 个"], [/^(\d+)m$/, "$1 分钟"], [/^(\d+)h$/, "$1 小时"],
  ];
  const cache = { ru: new Map(), zh: new Map() };
  const MAX_CACHE = 4000;
  const translate = (source, lang = language) => {
    if (lang === "en") return null;
    const key = source.trim();
    if (!key) return null;
    const dictionary = lang === "ru" ? ru : zh;
    const exact = dictionary[key];
    if (exact !== undefined) return exact;
    const memo = cache[lang];
    if (memo && memo.has(key)) return memo.get(key);
    const list = lang === "ru" ? ruPatterns : patterns;
    let out = null;
    for (let i = 0; i < list.length; i++) {
      const [re, to] = list[i];
      if (re.test(key)) {
        out = key.replace(re, to);
        break;
      }
    }
    if (memo) {
      if (memo.size >= MAX_CACHE) memo.clear();
      memo.set(key, out);
    }
    return out;
  };
  // workbench.js and panels.js ask this before falling back to their inline English/Chinese text.
  window.umivoTranslate = (source) => translate(source, language);
  Object.assign(zh, { "No conversations yet": "还没有会话", "No sessions yet": "还没有会话", "High": "高",
    "Medium": "中", "Low": "低", "Minimal": "最低", "Max": "最高", "Extra high": "极高" });
  // What a walk through every page in Chinese still found in English: page bodies, tooltips, the pickers.
  Object.assign(zh, {
    "Context": "上下文", "Hide the sidebar": "隐藏侧栏", "Close the sidebar": "关闭侧栏",
    "Show the sidebar": "显示侧栏", "New conversation without a project": "新建不属于项目的会话",
    "Add a project": "添加项目", "Add a project: a folder to work in": "添加项目：选择一个工作文件夹",
    "Resize sessions sidebar": "调整侧栏宽度", "Resize details panel": "调整侧边面板宽度",
    "The branch the work is on": "当前工作所在的分支", "Send (Enter)": "发送（Enter）", "Stop (Esc)": "停止（Esc）",
    "Send to the model as it works (Enter)": "在模型工作时发送（Enter）",
    "The model works on this session elsewhere; send once it is done": "模型正在别处处理此会话，完成后再发送",
    "Search models, connections or sources": "搜索模型、连接或来源",
    "Pin to the top": "置顶", "Search models": "搜索模型", "Models": "模型", "Favorites": "收藏",
    "Recent": "最近使用", "All models": "全部模型", "Loading models…": "正在加载模型…",
    "Loading connections…": "正在加载连接…",
    "No saved connections.": "没有已保存的连接。",
    "Switch this session's connection": "切换当前会话的连接",
    "Switch…": "切换…",
    "Switching connection after this turn": "将在本轮结束后切换连接",
    "Switch connection (/connection)": "切换连接（/connection）",
    "Connection switching is unavailable in cloud mode.": "云端模式不支持切换连接。",
    "Start a conversation or pick a connection in the model picker": "请先开始会话，或在模型选择器中选择连接",
    "switch this session's connection": "切换当前会话的连接",
    "Browser tab title prefix": "标签页标题前缀",
    "Optional name before the conversation title": "显示在会话标题前的可选名称",
    "Save browser tab title prefix": "保存标签页标题前缀",
    "For example: Work": "例如：工作",
    "Other connections' models": "其他连接的模型",
    "This connection lists no models.": "该连接没有提供模型列表。",
    "Add a key or sign in under Settings → Models.": "请前往 设置 → 模型 添加密钥或登录。",
    "This service does not list its models. Type a model's name to use it.":
      "该服务没有提供模型列表。输入模型名称即可使用。",
    "Your ChatGPT plan": "你的 ChatGPT 订阅", "Continue with ChatGPT": "使用 ChatGPT 登录",
    "Add a key": "添加密钥", "saved": "已保存",
    "The model's thinking": "模型的思考过程",
    "Text": "正文", "Hidden": "隐藏", "Conversation": "对话",
    "Quiet": "静默", "Notify": "通知",
    "This browser cannot show notifications.": "这个浏览器无法显示通知。",
    "Open in editor": "在编辑器中打开",
    "Terminal drawer": "终端抽屉", "Side panel": "侧边面板",
    "Side-by-side diff": "并排显示差异", "Wrap diff lines": "差异自动换行",
    "↑ ↓ to choose · Enter to open · Esc to close": "↑ ↓ 选择 · Enter 打开 · Esc 关闭",
    "Quick switcher results": "快速切换结果", "Clear": "清屏", "Send Ctrl-C": "发送 Ctrl-C",
    "Clear the screen": "清屏", "Hide the terminal": "隐藏终端", "Dismiss": "关闭提示",
    "Previous match": "上一个匹配", "Next match": "下一个匹配", "Sessions": "会话", "Suggestions": "建议",
    "Details": "详情", "Conversation turns": "会话轮次", "Conversation preview": "会话预览", "Undo": "撤销",
    "Only archived sessions": "只有已归档的会话", "Unarchive": "取消归档",
    "Archived": "已归档", "Unarchived": "已取消归档", "Pinned to the top": "已置顶", "Unpinned": "已取消置顶",
  });
  // the first things a new person meets: connecting a model, and whether a folder is trusted
  Object.assign(zh, {
    "Umivo talks to the model service you choose, with your own account or key.":
      "Umivo 直接连接你选择的模型服务，使用你自己的账户或密钥。",
    "Connect a model to send this. Your message stays here until you do.": "连接一个模型后才能发送，消息会一直留在这里。",
    "Use your ChatGPT plan": "使用你的 ChatGPT 订阅", "Paste an OpenAI API key": "粘贴 OpenAI API 密钥",
    "Billed to your API account": "按你的 API 账户计费", "Paste an Anthropic API key": "粘贴 Anthropic API 密钥",
    "Claude models": "Claude 系列模型", "Other providers": "其他服务商", "More services": "更多服务", "API key": "API 密钥",
    "Pick the service you have an account with to start.": "选择一个你有账户的服务开始。",
    "Umivo talks to the service directly, with your own account or key.":
      "Umivo 直接连接服务，使用你自己的账户或密钥。",
    "DeepSeek, OpenRouter, Gemini, Kimi, Qwen…": "DeepSeek、OpenRouter、Gemini、Kimi、通义千问…",
    "Do you trust the files in this folder?": "你信任这个文件夹里的文件吗？",
    "Yes, I trust this folder": "是，我信任这个文件夹", "No": "否",
    "Its AGENTS.md and project skills are loaded": "会加载其中的 AGENTS.md 和项目技能",
    "Its AGENTS.md and project skills are left out": "不会加载其中的 AGENTS.md 和项目技能",
    ["Either way, commands run with your permissions: Umivo has no sandbox. Use a container for code you do not "
      + "trust."]: "无论如何选择，命令都以你的权限运行：Umivo 没有沙箱。不信任的代码请放在容器中运行。",
    "Delete this session?": "删除这个会话？", "A title for this session.": "为这个会话起个标题。",
  });
  patterns.push(
    [new RegExp("^(.+)\\nEither way, commands run with your permissions: Umivo has no sandbox\\. "
      + "Use a container for code you do not trust\\.$"),
     "$1\n无论如何选择，命令都以你的权限运行：Umivo 没有沙箱。不信任的代码请放在容器中运行。"],
    [new RegExp("^“(.+)”\\nIt is moved to the trash folder in Umivo's home, not erased\\. "
      + "The files it changed stay as they are\\.$"),
     "“$1”\n它会被移到 Umivo 主目录的废纸篓，而不是被抹除。它改动过的文件保持原样。"],
  );
  // what the foot of the page says after an action (said with a capital)
  Object.assign(zh, {
    "Archived: out of the list, and found by search": "已归档：不再显示在列表中，仍可通过搜索找到",
    "Back in the list": "已回到列表", "Pinned to the top of the list": "已置顶", "Restored": "已恢复",
    "Rewound": "已回退", "Nothing to revert": "没有可还原的改动", "Copy saved": "副本已保存",
    "Skill saved": "技能已保存", "Sent in place of the earlier message": "已替换之前的消息并发送",
    "This waits until the model is done": "请等模型完成当前工作", "Open a session to use this file.": "请先打开一个会话再使用此文件。",
    "Still stopping — try again in a moment": "仍在停止中，请稍后再试",
    "Wait for the attached files to finish reading": "请等待附件读取完成",
    "Some attachments could not be added. Remove or reattach the failed files before sending.":
      "部分附件添加失败。请先移除或重新添加失败的文件，再发送消息。",
    "Requires a local file path": "需要本地文件路径",
    "Paths inserted only — file contents are not attached": "仅插入了路径，文件内容没有作为附件",
    "This is the folder Umivo was opened in: it stays": "这是 Umivo 启动时所在的文件夹，会一直保留",
    "This session was deleted (moved to Umivo's trash folder)": "该会话已删除（已移入 Umivo 的废纸篓）",
    "The sign-in could not start": "无法开始登录",
    "Choose a unique modified shortcut. Editing and system shortcuts are reserved.":
      "请选择一个未被占用、带修饰键的快捷键。编辑类和系统快捷键已被保留。",
    "Native shortcut settings could not be updated.": "无法更新系统菜单中的快捷键。",
    "Worktree created. New conversations here have an isolated working folder.":
      "工作树已创建，在这里新建的会话会使用独立的工作文件夹。",
  });
  patterns.push(
    [/^(\d+) files? restored$/, "已恢复 $1 个文件"], [/^Reverted (\d+) files?$/, "已还原 $1 个文件"],
    [/^Model: (.+), for this new session$/, "模型：$1，用于这个新会话"],
    [/^Model: (.+), from your next message$/, "模型：$1，从下一条消息起生效"],
    [/^“(.+)” is done$/, "“$1”已完成"],
    [/^Add to favorites \((.+)\)$/, "加入收藏（$1）"], [/^Remove from favorites \((.+)\)$/, "取消收藏（$1）"],
    [/^Hide the sidebar \((.+)\)$/, "隐藏侧栏（$1）"], [/^Show the sidebar \((.+)\)$/, "显示侧栏（$1）"],
    [/^Sessions, projects and actions \((.+)\)$/, "会话、项目与操作（$1）"],
    // by name: a session called "Rotate the API key" keeps its title
    [new RegExp("^((?:OpenAI|Anthropic|OpenRouter|Google Gemini|DeepSeek|Moonshot Kimi|Alibaba Qwen|Z\\.ai GLM"
      + "|Zhipu GLM|MiniMax|xAI|Groq|Mistral)(?: \\(CN\\))?) API key$"), "$1 API 密钥"],
    [/^More providers \((\d+)\)…$/, "更多服务商（$1）…"],
    [/^No file has changed since “(.+)”\.$/, "自“$1”以来没有文件改动。"],
  );
  // the settings window and the side panel, as redrawn: pages of grouped rows, a panel with tabs in its header
  Object.assign(zh, {
    "Shortcuts": "快捷键", "Advanced": "高级", "Tools": "工具", "Data": "数据",
    "Progress updates": "进度汇报",
    ["Restart the local service to use progress updates. Reloading the window only refreshes "
      + "the interface."]: "重启本地服务后即可使用进度汇报，仅重新加载窗口不会更新后端服务。",
    ["Restart the local service to use progress updates. Reloading the window only refreshes "
      + "the interface. Stop and restart umivo web, then reopen its address."]:
      "重启本地服务后即可使用进度汇报。请停止并重新启动 umivo web，然后打开新的地址；仅刷新页面不会更新后端。",
    "Restart required": "需要重启服务",
    "Progress updates saved": "进度汇报设置已保存",
    "Apply progress updates to": "进度汇报应用于",
    "Remind the model to share progress during long stretches of silent work. Off by default.":
      "当模型长时间没有汇报进度时，提醒它简要说明工作进展。默认关闭。",
    "Next question": "下一问建议", "Enable next-question suggestions?": "开启下一问建议？",
    "Enable suggestions": "开启建议", "Next-question suggestions saved": "下一问建议设置已保存",
    "Apply next-question suggestions to": "下一问建议应用于", "Suggested next message": "下一条消息建议",
    ["A suggested next message after a reply. Tab or → accepts; nothing is sent automatically. Off by default."]:
      "回复后显示一条下一问建议。按 Tab、→ 或点击采用，不会自动发送。默认关闭。",
    ["This may increase your costs. Each suggestion sends recent conversation text to this conversation's "
      + "model in a separate request, not included in its cost counter. Cancelling cannot undo tokens already "
      + "billed. Suggestions never send themselves."]:
      "这可能会增加您的费用。每条建议会通过独立请求，将近期对话文字发给当前会话所用的模型，"
      + "不计入会话内的费用统计。取消无法撤销已计费的 tokens。建议绝不会自动发送。",
    ["Restart the local service to use next-question suggestions. Reloading the window only refreshes "
      + "the interface."]: "重启本地服务后即可使用下一问建议，仅重新加载窗口不会更新后端服务。",
    ["Restart the local service to use next-question suggestions. Reloading the window only refreshes "
      + "the interface. Stop and restart umivo web, then reopen its address."]:
      "重启本地服务后即可使用下一问建议。请停止并重新启动 umivo web，然后打开新的地址；仅刷新页面不会更新后端。",
    "Applies after the current turn": "将在当前轮次结束后生效",
    "This conversation and new ones": "当前会话及新会话",
    "How conversations behave, and when Umivo asks for your attention.": "会话如何运作，以及 Umivo 何时提醒你。",
    "Theme, type and spacing. The theme follows you to every window.": "主题、文字与间距。主题会同步到每个窗口。",
    "Keys for what you do most. Choose one and press the new keys.": "常用操作的快捷键。点击后按下新的组合键。",
    "The services that run your models. Keys stay on this computer.": "运行模型的服务。密钥只保存在这台电脑上。",
    "How Umivo keeps a long conversation inside the model's context window.":
      "Umivo 如何让长对话保持在模型上下文窗口内。",
    "Tools from MCP servers. The model reaches them from bash with umivo mcp.":
      "来自 MCP 服务器的工具。模型通过 bash 中的 umivo mcp 使用它们。",
    "Instructions you keep for particular kinds of task, read by the model when one matches.":
      "为特定任务准备的说明，任务匹配时模型会读取。",
    "Type / followed by a skill name to include its instructions in your message.":
      "输入 / 和技能名称，即可在消息中包含该技能的说明。",
    "Shared personal skills (read-only)": "共享的个人技能（只读）",
    "Folders Umivo made so a conversation could work apart from your checkout.":
      "Umivo 为会话单独创建的工作目录，与你的检出互不干扰。",
    "Deleted conversations, with their history, until you delete them for good.": "已删除的会话及其记录，直到你永久删除。",
    "Defaults for new conversations: protocol, endpoint and limits.": "新会话的默认设置：协议、地址与限制。",
    "The model new conversations use, and how Umivo reaches it. Open conversations keep theirs.":
      "新会话使用的模型，以及 Umivo 如何连接它。已打开的会话保持不变。",
    "Sign in or save a key once; every connection to that service uses it. Keys stay on this computer.":
      "登录或保存一次密钥，连接该服务的所有连接都会使用它。密钥保存在本机。",
    "Accounts and keys": "账户与密钥", "More providers": "更多服务商", "Fewer providers": "收起服务商",
    "New conversations": "新会话", "Service": "服务", "Change…": "更改…", "From environment": "来自环境变量",
    "Saved": "已保存", "Signed in": "已登录",
    "New conversations use": "新会话使用", "Default": "默认", "Make default": "设为默认",
    "Save and make default": "保存并设为默认", "Advanced…": "高级…", "Custom endpoint": "自定义地址",
    "Your gateway": "你的网关", "Protocol, endpoint and limits": "协议、地址与限制",
    "New conversations use this service": "新会话使用这个服务",
    "New conversations will use this service": "新会话将使用这个服务",
    "Remove the saved key?": "移除已保存的密钥？", "key removed": "密钥已移除",
    "Pick another service below with Make default. Conversations already open keep the one they started with.":
      "可在下方用“设为默认”换一个服务。已打开的会话继续使用它开始时的服务。",
    "Keys are kept in auth.json in Umivo's home, readable by your account only, and never shown again once saved.":
      "密钥保存在 Umivo 目录的 auth.json 中，仅你的账户可读，保存后不会再显示。",
    "As text, as a title you can open, or not at all":
      "显示为文字、可展开的标题，或不显示",
    "Open files in": "打开文件方式", "The editor that Open in editor uses": "“在编辑器中打开”使用的编辑器",
    "When a reply is ready": "回复完成时",
    "A notification, while you are in another window or conversation": "当你在其他窗口或会话中时发送通知",
    "Notify when a reply is ready": "回复完成时通知",
    ["Notifications are blocked for this page: allow them in the browser's settings for this site, then turn "
      + "this on again."]: "此页面的通知已被阻止：请在浏览器的站点设置中允许通知，然后再次开启。",
    "Servers": "服务器", "No MCP servers yet.": "还没有 MCP 服务器。",
    "How the model refers to it": "模型如何称呼它", "Command or address": "命令或地址",
    "What starts it, or its http(s) address": "启动它的命令，或它的 http(s) 地址", "Environment": "环境变量",
    "NAME=VALUE pairs (headers, for an address)": "NAME=VALUE 形式（地址则为请求头）", "Add server": "添加服务器",
    "Ask the server which tools it offers": "询问服务器提供哪些工具", "Asking…": "正在询问…",
    "It answers, and offers no tools.": "它有响应，但没有提供工具。",
    "From this project": "来自此项目", "Instructions for every conversation": "每个会话的说明",
    "Where things are": "文件位置",
    "The terminal has the same conversations: umivo -c continues the latest one here, umivo --resume picks one.":
      "终端里是同样的会话：umivo -c 继续最近的一个，umivo --resume 选择一个。",
    "No changes yet": "还没有改动", "Nothing changed": "没有改动", "Changes are not tracked here": "这里不跟踪改动",
    "Side by side": "左右对比", "Wrap long lines": "长行换行",
    "Its own folder": "独立目录", "Search projects": "搜索项目", "Choose a project": "选择项目",
    "No project matches": "没有匹配的项目", "New conversation here": "在这里新建会话",
    "Preview a local site": "预览本地网站", "Open a terminal": "打开终端",
    "Load again": "重新加载", "Open in your browser": "在浏览器中打开", "As wide as the panel": "与面板同宽",
    "As wide as a phone": "手机宽度", "Development server URL": "开发服务器地址",
    "Nothing to commit": "没有可提交的内容", "Git actions": "Git 操作",
    "Close (Esc)": "关闭（Esc）", "Show": "显示", "Sort by": "排序",
    "View options and actions": "显示选项与操作", "Folder actions": "文件夹操作", "Filter this folder": "筛选当前文件夹",
    "The model's context": "模型上下文", "Copy the file's path": "复制文件路径", "path copied": "路径已复制",
    "You": "你", "The model": "模型", "Thinking": "思考", "Commands": "命令", "Output": "输出", "Notes": "备注",
    "The model is editing its context": "模型正在整理上下文", "Compacting context…": "正在压缩上下文…",
    "You edited the context": "你已编辑上下文", "The model edited its context": "模型已整理上下文",
    "The conversation no longer fits the model's context window.": "对话已超出模型的上下文窗口。",
    "The request failed.": "请求失败。", "Something went wrong.": "出现了一些问题。",
    "could not reach the clipboard": "无法访问剪贴板", "diagnostics copied": "诊断信息已复制",
    "message copied": "消息已复制", "reply copied": "回复已复制", "code copied": "代码已复制",
    "working directory copied": "工作目录已复制", "Generating image…": "正在生成图片…",
    "Searching web": "正在联网搜索", "Searching web…": "正在联网搜索…", "Search query": "搜索关键词",
    "Image prompt": "生图提示词", "Browser action": "浏览器操作", "Bash command": "Bash 命令",
    "Command output": "命令输出", "Work details": "执行详情",
    "Usage limit reached.": "已达到使用限额。",
    "Stopped at the limit of model calls for one turn.": "已达到单轮模型调用上限并停止。",
    "Stopped at this session's cost limit.": "已达到本会话费用上限并停止。",
    "Go back to before this message": "回退到此消息之前", "Branch in new chat": "在新会话中分支",
    "branched into a new chat": "已分支到新会话", "nothing to go back to yet": "暂时没有可回退的内容",
    "this session was deleted (moved to Umivo's trash folder)": "此会话已删除（移至 Umivo 回收站）",
    "moved to the trash": "已移至回收站", "Shared with the model: ": "已共享给模型：",
    "The model sees this with your next message": "模型将在你的下一条消息中看到此内容",
    "Not shared with the model": "未共享给模型", "another Umivo window or terminal": "另一个 Umivo 窗口或终端",
    "The model is done.": "模型已完成回复。",
    "Stopped mid-reply: the model has what it wrote so far.": "中途已停止：模型已保留目前写出的内容。",
    "Stopped mid-reply: the model does not keep this part, and it is gone on a reload.": "中途已停止：模型不会保留这部分内容，刷新后会消失。",
    "Rewind the conversation to before your last message and send it again": "回退到你上一条消息之前并重新发送",
    "Not sent: ": "未发送：", " · back in the input": " · 已放回输入框",
    "take back": "撤回编辑", "Back into the input, before the model reads it": "趁模型尚未读取放回输入框",
    "File actions": "文件操作", "More rows available in the downloaded file.": "更多行请在下载的文件中查看。",
    "Start without a project": "不选项目直接开始", "No matches": "无匹配项",
    "Searching conversations…": "正在搜索会话…", "No session matches.": "没有匹配的会话。",
    "Project menu": "项目菜单", "draft in its input": "输入框中有草稿",
    "Open one, then Unarchive it from its menu to list it again.": "打开会话后，可在其菜单中选择取消归档以重新显示在列表中。",
    "pinned to the top of the list": "已置顶", "archived: out of the list, and found by search": "已归档：已移出列表，可通过搜索找到",
    "back in the list": "已放回列表",
    "Could not read this file": "无法读取此文件", "Could not read this image": "无法读取此图片",
    "Could not resize this image": "无法缩放此图片",
    "Too large after resizing": "缩放后仍然过大",
    "This image could not be read back": "无法重新读取此图片",
    "Write a command after ! to run it in your shell (!! keeps its output from the model).": "在 ! 后输入命令可在终端运行（!! 不会将输出发给模型）。",
    "start a new session in this folder": "在此文件夹开始新会话", "switch the model": "切换模型",
    "what the files changed since your last message": "查看自上次消息以来的文件改动",
    "put the files back as they were before your last message": "将文件恢复到上次消息之前",
    "go back to before one of your messages": "回退到某条消息之前",
    "look inside the model's context": "查看模型上下文", "give this session a title": "为此会话命名",
    "there is no session yet": "当前还没有会话", "no session yet": "还没有会话",
    "save this session as a web page": "将此会话保存为网页", "copy the model's last reply": "复制模型最后一条回复",
    "pin this session to the top of its project, or unpin it": "置顶或取消置顶此会话",
    "archive this session (search still finds it)": "归档此会话（仍可搜索到）",
    "the skills a session here is told about": "此会话可用的技能", "sign in, or add an API key": "登录或添加 API 密钥",
    "nothing to copy yet": "暂无可复制内容",
    "new session": "新建会话", "show or hide the sidebar": "显示或隐藏侧边栏",
    "rename this session": "重命名会话", "find in this conversation": "在当前会话中查找",
    "Remove from favorites": "取消收藏", "Add to favorites": "添加到收藏",
    "Set by the model": "由模型决定", "Current": "当前", "Connection": "连接", "Custom": "自定义",
    "Override service_tier": "覆盖 service_tier",
    "Revert": "还原", "Revert anyway": "仍然还原", "Put them back": "恢复文件",
    "No file has changed": "没有文件改动", "Diff not shown": "未显示差异",
    "What that turn changed": "本轮文件改动", "this waits until the model is done": "请等待模型完成",
    "This waits until the model is done.": "请等待模型完成。",
    "no file has changed since your last message": "自上次消息以来没有文件改动",
    "The model is told with your next message.": "将在你的下一条消息中告知模型。",
    "Undo these changes?": "撤销这些改动？", "Yes, restore these files": "是的，恢复这些文件",
    "There is no such message to go back to.": "找不到可回退的消息。",
    "Overwrites your changes": "将覆盖你的改动", "Keeps your changes": "保留你的改动",
    "still stopping — try again in a moment": "正在停止，请稍后再试",
    "Restart local service?": "重启本地服务？",
    "Running agent tasks block restart. Local terminals will be closed. Conversations and saved drafts are kept.": "运行中的任务会阻止重启。本地终端将被关闭。会话与草稿会保留。",
    "Restart": "重启", "Unwrap lines": "取消换行", "Wrap lines": "自动换行",
    "Could not load the dialog. Please try again.": "无法打开窗口，请重试。",
    "this is the folder Umivo was opened in: it stays": "这是启动 Umivo 的目录，无法移除",
    "removed from the sidebar; its sessions are kept": "已从侧边栏移除，会话已保留",
    "Double limit ×2": "额度翻倍 ×2", "2× boost": "×2 翻倍", "Free limit reached": "免费额度已用完",
    "All 3 models and much higher limits": "全部 3 款模型与更高额度",
    "Upgrade to Umivo Plus for all 3 models and much higher limits.": "升级至 Umivo Plus，解锁全部 3 款模型与更高额度。",
    "Auto-renewal failed · renew in account": "自动续费失败 · 请在账户中续费",
    "Updating limits…": "正在更新额度…", "Could not refresh. Showing last known limits.": "刷新失败，显示上次已知额度。",
    "Limits are temporarily unavailable.": "额度信息暂时不可用。",
    "Showing the last known limits. Refresh is still unavailable.": "显示上次已知额度，暂时无法刷新。",
    "Retry loading limits": "重试加载额度", "Refresh limits": "刷新额度",
    "Web preview": "网页预览", "Panel": "面板", "Preview width": "预览宽度", "Actual: —": "实际：—",
    "Use a different local development port, not Umivo's own service. Example: http://localhost:3000": "请使用其他本地开发端口，不要填 Umivo 自身端口。例如：http://localhost:3000",
    "Connection check timed out. Try again later.": "连接检查超时，请稍后再试。",
    "Save a copy": "另存副本",
    "Absolute destination path, including the new name. Existing files are never overwritten.": "目标绝对路径（含新文件名）。不会覆盖已有文件。",
    "Move to project": "移至项目",
    "Choose a new absolute project folder. Files will be copied or moved there. You will choose how to preserve the original files next.": "选择新的项目绝对路径。文件将被复制或移动到那里，下一步可选择如何保留原文件。",
    "Copy or move working files?": "复制还是移动工作文件？",
    "Copy (keep original)": "复制（保留原文件）", "Move files": "移动文件",
    "Project ready. Start a new conversation there; the original conversation history is preserved.": "项目已就绪。可在其中开启新会话，原会话记录已保留。",
    "Set upstream": "设置上游分支", "Remote name for this branch": "此分支的远程仓库名",
    "Working tree": "工作区", "Select files first.": "请先选择文件。",
    "Discard unstaged changes?": "放弃未暂存的改动？", "Commit staged files?": "提交已暂存的文件？",
    "Git hooks and signing run as configured. Only the index is committed.": "将按配置运行 Git 钩子与签名，仅提交暂存区内容。",
    "Commit": "提交", "Resolve conflicting files in your editor, then stage.": "请先在编辑器中解决冲突文件，然后再暂存。",
    "Delete branch?": "删除分支？", "Only merged branches can be deleted here. Worktrees are kept.": "此处仅可删除已合并的分支，工作树会保留。",
    "Merge branch?": "合并分支？", "Branch name": "分支名称",
    "Git uses its own credentials. Do not put passwords in remote URLs.": "Git 使用自身凭据，请勿在远程地址中填写密码。",
    "Local branches and commits are kept.": "本地分支与提交会保留。",
    "Remote name": "远程仓库名", "For example: origin": "例如：origin", "Remote URL": "远程仓库地址",
    "Parallel conversations sharing a folder can overlap. A worktree isolates files and the Git index while sharing repository history.": "并行会话共用同一文件夹可能互相覆盖。工作树可隔离文件与 Git 索引，同时共享仓库历史。",
    "Only a clean worktree without active conversations can be removed. Git refuses dirty trees. The branch and history are kept.": "只能移除干净且无活跃会话的工作树。分支与历史记录会保留。",
    "New branch name. The folder is managed under Umivo worktrees.": "新分支名称。目录将由 Umivo 工作树管理。",
    "Skill files are limited to 1 MB.": "技能文件大小上限为 1 MB。",
    "Replace skill?": "替换技能？", "New conversations can discover these instructions.": "新会话将能发现这些说明。",
    "Reset invalid configuration?": "重置无效配置？",
    "The original file is backed up, never discarded.": "原文件会自动备份，不会丢失。",
    "Back up & reset": "备份并重置",
    "Add script…": "添加脚本…", "Commit, push & PR": "提交、推送并创建 PR",
    "Push & create PR": "推送并创建 PR", "View PR": "查看 PR", "Create PR": "创建 PR", "Sync": "同步",
    "Finalizing…": "正在整理…",
    "Voice input requires HTTPS or localhost.": "语音输入需要 HTTPS 或 localhost。",
    "Audio capture is not supported in this browser.": "当前浏览器不支持音频采集。",
    "Microphone access denied — allow microphone permission in your browser.": "麦克风权限被拒绝，请在浏览器中允许访问麦克风。",
    "No microphone detected.": "未检测到麦克风。", "Could not start microphone.": "无法启动麦克风。",
    "Voice recognition failed.": "语音识别失败。",
    "Account & cloud": "账户与云端",
    "Background tasks, personal account, Umivo desktop app and sign-out.": "后台任务、个人账户、Umivo 桌面端与退出登录。",
    "Cloud background tasks": "云端后台任务", "Checking container isolation…": "正在检查容器隔离…",
    "Connect a new repository": "连接新仓库", "Repository": "仓库", "Environment": "环境",
    "Task for the agent": "代理任务",
    "Describe the task — the container will finish it in the background even if you close the tab or laptop.": "描述任务——即使关闭标签页或合上电脑，容器也会在后台完成。",
    "optional": "可选", "Auto: umivo/task-...": "自动：umivo/task-...",
    "Create PR / MR": "创建 PR / MR", "Pushes the branch and opens a pull/merge request": "推送分支并创建合并请求",
    "Notify in Telegram": "Telegram 通知", "Sends the summary and PR link via @umivoai": "通过 @umivoai 发送总结与 PR 链接",
    "Run in background": "在后台运行", "Tasks": "任务",
    "Done": "已完成", "Failed": "失败", "Running": "运行中", "Preparing": "准备中", "Queued": "排队中",
    "Isolated worker · protected from idle shutdown while running": "隔离工作节点 · 运行期间不会因空闲停止",
    "Umivo cloud worker": "Umivo 云端工作节点",
    "Connect a repository first": "请先连接仓库", "Could not load environment presets.": "无法加载环境预设。",
    "Empty": "空", "No background tasks yet": "暂无后台任务",
    "Start a task on the left — the container will build, edit and deliver the result.": "在左侧发起任务——容器会自动构建、修改并交付结果。",
    "Cloud task": "云端任务", "Open session": "打开会话", "Open PR / MR": "打开 PR / MR",
    "Select or connect a repository.": "请选择或连接一个仓库。", "Starting container…": "正在启动容器…",
    "Task started in the background.": "任务已在后台启动。", "Could not start background task.": "无法启动后台任务。",
    "Update": "更新", "Downloading": "正在下载", "Installing": "正在安装", "Update failed": "更新失败",
    "Dismiss update notification": "隐藏更新提示", "Hide": "隐藏", "Background download": "后台下载",
    "Could not download the update.": "无法下载更新。", "Update and restart": "更新并重启",
    "Install": "安装", "Restarting…": "正在重启…",
    "Commands run with your permissions unless Command sandbox is enabled in Settings → General. Destructive command protection stays active.":
      "除非在“设置 → 通用”中开启命令沙箱，否则命令会以你的权限运行。危险命令保护始终开启。",
    "Designs, frames and components via Figma MCP": "通过 Figma MCP 访问设计稿、画板与组件",
    "Open sign-in page": "打开登录页面", "Opening browser to sign in…": "正在打开浏览器以登录…",
    "Quick connect": "快速连接", "Reset zoom": "重置缩放",
    "Local command permissions": "本地命令权限", "Local permissions": "本地权限",
    "Ask for approval": "逐条确认", "Every command requires approval.": "每条命令都需要确认。",
    "Ask for approval before risky actions.": "在执行高风险操作前请求确认。",
    "Decide automatically whether a command can run.": "自动判断命令是否可以直接执行。",
    "Run all commands without restrictions.": "不加限制地执行所有命令。",
    "From settings": "来自设置", "Plan": "计划",
    "Default command permissions": "默认命令权限",
    "By default, asks for confirmation before network access, git push, deletions, or edits outside the project.":
      "默认在联网、git push、删除或项目外修改前请求确认。",
    "Plan mode (read-only)": "计划模式（只读）",
    "The agent only reads code and writes a step-by-step plan first. File edits and risky commands stay blocked until you approve the plan (also available via /plan).":
      "代理先只读代码并制定分步计划；在您批准计划前禁止修改文件（也支持 /plan 命令）。",
    "Plan mode enabled (read-only until plan approval)": "已开启计划模式（批准计划前仅可只读）",
    "Plan mode disabled — edits are now allowed": "已关闭计划模式 — 现在可以修改文件",
    "toggle plan mode (read-only → approve plan)": "切换计划模式（只读 → 批准计划）",
    "Sandbox: read-only (Plan)": "沙箱：只读（计划）",
    "Sandbox: read-only (Plan mode)": "沙箱：只读（计划模式）",
    "Sandbox: off (Turbo)": "沙箱：关闭（Turbo）",
    "Sandbox: workspace": "沙箱：工作区",
    "Sandbox: workspace (default)": "沙箱：默认工作区",
    "Cloud & tasks": "云端与任务", "Open tasks": "打开任务",
    "Isolated Docker containers, environment presets, and automatic PRs/MRs in GitHub and GitLab.":
      "隔离的 Docker 容器、环境预设以及自动创建 GitHub / GitLab PR/MR。",
    "Umivo account": "Umivo 账户", "Personal account": "个人中心", "Open account": "打开账户",
    "Plans, billing, remaining quotas, API keys, and linked Google & Telegram accounts.":
      "订阅方案、账单、剩余额度、API 密钥以及绑定的 Google 与 Telegram 账户。",
    "Sign out of account": "退出当前账户",
    "End the current session in this browser and clear local cache.": "结束当前浏览器会话并清理本地缓存。",
    "Umivo app": "Umivo 桌面端", "Your OS": "当前系统", "First launch on macOS": "macOS 首次启动",
    "If macOS blocks the app: click": "如果 macOS 阻止打开：点击 ",
    "“Done”": "“完成”",
    "→ System Settings → Privacy & Security →": " → 系统设置 → 隐私与安全性 → ",
    "“Open Anyway”": "“仍要打开”",
  });
  patterns.push(
    [/^(\d+)% left$/, "剩余 $1%"], [/^Resets in (.+)$/, "$1 后重置"], [/^(\d+)h limit$/, "$1 小时限额"],
    [/^(\d+)-day limit$/, "$1 天限额"], [/^Weekly limit$/, "每周限额"],
    [/^Monthly limit$/, "每月限额"], [/^Limit$/, "限额"],
    [/^New conversation in (.+)$/, "在 $1 中新建会话"],
    // a picker group pick, with the connection's name and the model both captured
    [/^New conversations will use (.+) with (.+)$/, "新会话将使用 $1 的 $2"],
    [/^Saved (.+) as (.+)'s default; new conversations will use (.+)$/,
      "$1 已保存为 $2 的默认模型；新会话将使用 $3"],
    [/^New conversations will use (.+)$/, "新会话将使用 $1"], [/^Paste ([A-Z][A-Z0-9_]*)…$/, "粘贴 $1…"],
    [/^(.+) saved; new conversations will use it$/, "$1 已保存，新会话将使用它"],
    [/^Remove (.+)\?$/, "移除 $1？"], [/^(.+) removed$/, "已移除 $1"], [/^(.+) added$/, "已添加 $1"],
    [/^no folder (.+) on (.+)$/, "$2 上没有文件夹 $1"],
    [/^folder (.+) on (.+) cannot be read$/, "$2 上的文件夹 $1 无法读取"],
    [/^no answer from (.+) within (.+)s$/, "$1 在 $2 秒内没有响应"],
    [/^(.+) does not exist\.$/, "$1 不存在。"], [/^(.+) is not a folder\.$/, "$1 不是文件夹。"],
    [/^(.+) already exists\.$/, "$1 已经存在。"],
    [/^(.+) cannot be created: (.+)\.$/, "$1 无法创建：$2。"],
    [/^(.+) cannot be read\.$/, "$1 无法读取。"],
    [new RegExp("^([\\s\\S]*\\n)Umivo connects with `ssh -o BatchMode=yes`: the host must accept a key "
      + "from ssh-agent or a key without a passphrase, and its host key must already be known "
      + "\\(run `ssh HOST` once in a terminal\\)\\.$"),
      "$1Umivo 用 `ssh -o BatchMode=yes` 连接：这台主机要能接受 ssh-agent 里的密钥"
      + "或没有口令的密钥，而且它的主机密钥要已经在本机登记过"
      + "（先在终端里运行一次 `ssh HOST`）。"],
    [/^… and (.+) more: type to narrow$/, "……还有 $1 个：继续输入来缩小范围"],
    [/^(.+) of (.+) tokens in context · look inside$/, "上下文已用 $1 / $2 tokens · 查看详情"],
    [/^(.+) of (.+) tokens in context$/, "上下文已用 $1 / $2 tokens"],
    [/^Connection: (.+)$/, "连接：$1"],
    [/^connection: (.+), from your next message$/, "连接：$1，将在下一条消息生效"],
    [/^connection: (.+)$/, "连接：$1"],
    [/^Put every file back as it was since “(.+)”$/, "把所有文件恢复到“$1”之前"],
    [/^No file has changed since “(.+)”\. What the model edits shows up here, to review before you keep it\.$/,
      "自“$1”以来没有文件改动。模型编辑的内容会显示在这里，供你检查后保留。"],
    [/^(.+), given to the model at the start of every conversation$/, "$1，在每个会话开始时交给模型"],
    [/^Not written yet\. Write (.+) and the model reads it at the start of every conversation\.$/,
      "尚未创建。写好 $1 后，模型会在每个会话开始时读取。"],
    [/^(\d+) items?, about ([^\s]+) tokens(?: of ([^\s]+))?\. This is the transcript the model reads on every step and edits itself: when something is no longer needed, it cuts it out\. Nothing here changes it\.$/,
      (m, n, used, win) => `${n} 项，约 ${used} tokens${win ? ` / ${win}` : ""}。这是模型每一步都会读取并自行整理的上下文记录：不再需要的内容会被它裁剪掉。此页面仅作查看，不会改动内容。`],
    [/^(You|The model|Thinking|Commands|Output|Notes) ([\d.]+[kM]?)$/,
      (m, kind, val) => `${({ You: "你", "The model": "模型", Thinking: "思考", Commands: "命令", Output: "输出", Notes: "备注" })[kind] || kind} ${val}`],
    [/^(You|The model|Thinking|Commands|Output|Notes) · ([\d.]+[kM]?)$/,
      (m, kind, val) => `${({ You: "你", "The model": "模型", Thinking: "思考", Commands: "命令", Output: "输出", Notes: "备注" })[kind] || kind} · ${val}`],
    [/^Docker · ([\d.]+) GB RAM · (\d+) vCPU · dependency cache$/, "Docker · $1 GB 内存 · $2 vCPU · 依赖缓存"],
    [/^(\d+) active · (\d+) total$/, "$1 进行中 · 共 $2"],
    [/^(\d+) total$/, "共 $1"],
    [/^Update (.+)$/, "更新 $1"],
    [/^Downloading (.+)$/, "正在下载 $1"],
    [/^Installing (.+)$/, "正在安装 $1"],
    [/^Open tasks \((\d+)\)$/, "打开任务（$1）"],
    [/^(.+) · Plan$/, (m, label) => `${translate(label, "zh") || label} · 计划`],
    [/^Permissions: (.+)$/, (m, label) => `权限：${translate(label, "zh") || label}`],
    [/^Sandbox: (.+) · (.+)$/, "沙箱：$1 · $2"],
    [/^Sandbox: (.+) \((.+)\)$/, "沙箱：$1（$2）"],
    [/^Not sent: (.+) · back in the input$/, "未发送：$1 · 已放回输入框"],
    [/^Not sent: (.+)$/, "未发送：$1"],
    [/^Shared with the model: (.+)$/, "已分享给模型：$1"],
    [/^Git connection error: (.+)$/, "Git 连接失败：$1"],
    [/^(GitHub|GitLab) connected — choose a repository\.$/, "$1 已连接 — 请选择仓库。"],
  );
  const ru = window.UMIVO_RU || {};
  const ruPatterns = window.UMIVO_RU_PATTERNS || [];
  const originals = new WeakMap();
  const lastApplied = new WeakMap();
  const lastAppliedAttr = new WeakMap();
  const detectDefaultLanguage = () => {
    try {
      const m = /(?:^|;\s*)umivo_lang=(en|ru)(?:;|$)/i.exec(document.cookie || "");
      if (m) return m[1].toLowerCase();
    } catch { /* ignore */ }
    if (document.querySelector('meta[name="umivo-cloud"]')) {
      try {
        const raw = (Array.isArray(navigator.languages) && navigator.languages[0]) || navigator.language || "";
        const tag = String(raw).trim().toLowerCase();
        if (/^(ru|be|kk)(?:$|-|_)/.test(tag)) return "ru";
        if (/^zh(?:$|-|_)/.test(tag)) return "zh";
        return "en";
      } catch {
        return "en";
      }
    }
    return "ru";
  };
  window.umivoDetectLanguage = detectDefaultLanguage;
  const readInitialLanguage = () => {
    try {
      const raw = localStorage.getItem("umivo.appearance");
      if (raw) {
        const parsed = JSON.parse(raw);
        if (parsed && parsed.languageChosen && (parsed.language === "en" || parsed.language === "zh" || parsed.language === "ru")) {
          return parsed.language;
        }
      }
    } catch { /* fallback below */ }
    return detectDefaultLanguage();
  };
  let language = readInitialLanguage();
  document.documentElement.lang = language === "zh" ? "zh-CN" : language === "ru" ? "ru-RU" : "en";
  let scheduled = false;
  const dirtyRoots = new Set();
  // the conversation itself is never translated, only the chrome around it (the welcome page, the folded work's
  // summaries, the footers of replies)
  const excluded = "#log .say,#log .you,#log .step,code,pre,.math,textarea,.file-name,.commit-row,"
    + ".palette-option,#title,.terminal-screen,.d-body,.items .prev,.diagnostic,.model-status,.model-badge,#next-question-text,#voice-mirror,.raw";
  const roots = "#side,#head,#drawer,dialog,.pop,.perm-menu,#renewal-banner,#findbar,#dock,#toasts,.termdock,#log .welcome,"
    + "#log details.work > summary,#log .turn > summary,#log .retry-status,#log .transport-warning,"
    + "#log .foot,#log .ctx,#log .tag,#log .chip,#log .approval-card,#log .plan-approve-card";
  const ATTRS = ["placeholder", "aria-label", "title"];
  const ATTR_SEL = "[placeholder],[aria-label],[title]";
  const walkerFilter = {
    acceptNode(n) {
      if (n.nodeType === 1) {
        if (n.tagName === "TEXTAREA") {
          // Never translate user drafts inside <textarea>, but do translate its placeholder/title/aria-label.
          if (n.matches(ATTR_SEL)) translateAttrs(n);
          return NodeFilter.FILTER_REJECT;
        }
        if (n.matches(excluded)) return NodeFilter.FILTER_REJECT;
      }
      return NodeFilter.FILTER_ACCEPT;
    },
  };

  function translateTextNode(node) {
    const val = node.nodeValue;
    if (!val || !val.trim()) return;
    const prev = lastApplied.get(node);
    if (prev && prev.lang === language && prev.value === val) return;
    const parent = node.parentElement;
    let source = originals.get(node);
    if (source === undefined) {
      const seeded = parent?.dataset?.i18nSrc;
      const matchesSeed = seeded && parent.childNodes.length === 1
        && (val === seeded || val === translate(seeded, "ru") || val === translate(seeded, "zh"));
      source = matchesSeed ? seeded : val;
    } else if (val !== source) {
      const isKnown = translate(source, "ru") === val || translate(source, "zh") === val;
      if (!isKnown) source = val;
    }
    const translated = translate(source, language);
    if (language !== "en" && !translated) {
      lastApplied.set(node, { lang: language, value: val });
      return;
    }
    originals.set(node, source);
    const next = language === "en" ? source : translated;
    if (val !== next) node.nodeValue = next;
    lastApplied.set(node, { lang: language, value: next });
  }

  function translateAttrs(elNode) {
    let cached = lastAppliedAttr.get(elNode);
    const sameLang = cached && cached.lang === language;
    for (let i = 0; i < ATTRS.length; i++) {
      const key = ATTRS[i];
      const now = elNode.getAttribute(key);
      if (now === null) continue;
      if (sameLang && cached[key] === now) continue;
      const originalKey = "data-i18n-" + key;
      let original = elNode.getAttribute(originalKey) || now;
      if (now !== original && translate(original, "ru") !== now && translate(original, "zh") !== now) {
        original = now;
      }
      const to = translate(original, language);
      let next = now;
      if (!to) {
        if (language === "en" && now !== original) {
          elNode.setAttribute(key, original);
          next = original;
        }
        if (language === "en" && elNode.hasAttribute(originalKey)) elNode.removeAttribute(originalKey);
      } else {
        if (elNode.getAttribute(originalKey) !== original) elNode.setAttribute(originalKey, original);
        next = language === "en" ? original : to;
        if (now !== next) elNode.setAttribute(key, next);
      }
      if (!cached || cached.lang !== language) {
        cached = { lang: language };
        lastAppliedAttr.set(elNode, cached);
      }
      cached[key] = next;
    }
  }

  function updateRoot(root) {
    if (!root || !root.isConnected) return;
    if (root.tagName === "TEXTAREA") {
      if (!root.parentElement?.closest(excluded) && root.matches(ATTR_SEL)) translateAttrs(root);
      return;
    }
    if (root.closest(excluded)) return;
    if (root.matches(ATTR_SEL)) translateAttrs(root);
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT, walkerFilter);
    while (walker.nextNode()) {
      const cur = walker.currentNode;
      if (cur.nodeType === 3) translateTextNode(cur);
      else if (cur.matches(ATTR_SEL)) translateAttrs(cur);
    }
  }

  function collectRecords(records) {
    for (let i = 0; i < records.length; i++) {
      const rec = records[i];
      if (rec.type === "characterData") {
        const p = rec.target.parentElement;
        if (!p || !p.isConnected || p.closest(excluded)) continue;
        const r = p.closest(roots);
        if (r) dirtyRoots.add(r);
        continue;
      }
      const t = rec.target;
      if (!t || t.nodeType !== 1 || !t.isConnected || t.closest(excluded)) continue;
      const matchedRoot = t.closest(roots);
      if (matchedRoot) {
        dirtyRoots.add(matchedRoot);
        continue;
      }
      const added = rec.addedNodes;
      for (let j = 0; j < added.length; j++) {
        const n = added[j];
        if (n.nodeType !== 1 || !n.isConnected || n.matches(excluded)) continue;
        if (n.matches(roots)) {
          dirtyRoots.add(n);
        } else if (n.childElementCount) {
          const nested = n.querySelectorAll(roots);
          for (let k = 0; k < nested.length; k++) dirtyRoots.add(nested[k]);
        }
      }
    }
  }

  function update(full = false) {
    scheduled = false;
    // Capture external mutations queued before our microtask ran so takeRecords() below never drops them.
    collectRecords(observer.takeRecords());
    const targets = full ? document.querySelectorAll(roots) : Array.from(dirtyRoots);
    dirtyRoots.clear();
    for (let i = 0; i < targets.length; i++) updateRoot(targets[i]);
    // Drain self-inflicted mutations so we never schedule a redundant animation frame.
    observer.takeRecords();
  }

  const observer = new MutationObserver((records) => {
    collectRecords(records);
    if (!scheduled && dirtyRoots.size) {
      scheduled = true;
      // Coalesce rapid DOM updates to 1 translation pass per animation frame (with timer fallback in hidden tabs).
      if (document.hidden) setTimeout(() => update(false), 50);
      else requestAnimationFrame(() => update(false));
    }
  });
  observer.observe(document.body, { childList: true, subtree: true, characterData: true });
  // Decision cards can be inserted alongside Markdown renders during one turn; localize them immediately.
  window.umivoLocalize = updateRoot;
  // Run one synchronous initial pass before app.js starts (translates static shell if user chose en/zh).
  update(true);
  window.umivoLanguage = (value) => {
    language = value;
    document.documentElement.lang = value === "zh" ? "zh-CN" : value === "ru" ? "ru-RU" : "en";
    update(true);
  };
})();
