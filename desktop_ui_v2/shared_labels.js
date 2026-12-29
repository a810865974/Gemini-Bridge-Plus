(() => {
  "use strict";

  const APP_NAME = "Gemini Bridge Plus";
  const APP_SHORT_NAME = "LocalPilot";

  const ACTION_ZH = Object.freeze({
    file_access_scope: "查看项目范围",
    list_directory: "列出项目目录",
    search_files: "搜索项目文件",
    read_file: "读取本地文件",
    read_lines: "按行读取代码",
    read_project_files: "批量读取代码",
    apply_patch: "精准修改文件",
    patch_project_files: "批量修改文件",
    write_file: "写入本地文件",
    write_project_files: "批量写入文件",
    delete_file: "删除文件到回收站",
    move_file: "移动/重命名文件",
    git_read: "查看 Git 状态",
    git_exec: "执行 Git 操作",
    git_ship: "发布 Git 提交",
    run_command: "运行本地命令",
    run_checks: "并发验证",
    run_task: "运行项目任务",
    project_inspect: "复合项目探针",
    project_scout: "小模型项目侦察",
    permission_confirm: "权限确认",
    parse_doc: "解析本地文档",
    inspect_visual: "视觉精读图片/图纸",
    browser_list_tabs: "列出浏览器标签页",
    browser_read_tab: "读取浏览器网页",
    chat_log_search: "搜索对话记录",
    mcp_hub_search: "检索本地 MCP",
    mcp_hub_call: "调用本地 MCP",
    workspace_memory_read: "读取工作区记忆",
    project_memory: "读取项目记忆",
    workspace_memory_update: "更新工作区记忆",
    ctl_todo: "更新任务清单",
    ctl_report: "上报任务进度",
    checkpoints_list: "查看时光机快照",
    checkpoints_restore: "回滚时光机快照",
    list_windows: "列出桌面窗口",
    window_screenshot: "截取窗口画面",
    read_image: "查看本地图片",
    create_directory: "创建本地目录",
    create_download_url: "生成下载链接",
    create_download_urls: "批量生成下载链接",
    create_upload_url: "生成上传链接",
    approval_status: "查询审批状态",
    cancel_approval: "取消审批请求",
    command_status: "查看命令状态",
    stop_command: "停止本地命令",
    task_status: "查看任务状态",
    cancel_task: "取消项目任务",
    agent_consult: "多模型只读协同",
    agent_delegate: "多模型代码执行",
    agent_job_status: "查询协同任务",
    agent_job_cancel: "中止协同任务",
  });

  const STEP_STATUS_ZH = Object.freeze({
    succeeded: "成功",
    success: "成功",
    ok: "成功",
    completed: "已完成",
    done: "已完成",
    failed: "失败",
    error: "出错",
    running: "执行中",
    in_progress: "执行中",
    pending: "等待审批",
    approved: "已批准",
    allow_once: "已允许",
    allowed: "已允许",
    denied: "已拒绝",
    rejected: "已拒绝",
    cancelled: "已取消",
    canceled: "已取消",
    timed_out: "已超时",
    timeout: "已超时",
    expired: "已过期",
    interrupted: "已中断",
  });

  function formatActionLabel(act, lang) {
    if (act === "permission_confirm" && lang === "en") return "Permission confirmation";
    const key = String(act || "").trim();
    if (lang === "en") return key || "tool";
    return (Object.hasOwn(ACTION_ZH, key) ? ACTION_ZH[key] : key) || "本地操作";
  }

  function formatStepStatus(status, lang) {
    const raw = String(status || "ok").trim();
    if (lang === "en") return raw || "ok";
    const key = raw.toLowerCase();
    return (Object.hasOwn(STEP_STATUS_ZH, key) ? STEP_STATUS_ZH[key] : raw) || "成功";
  }

  const ENGINE_META = Object.freeze({
    codex: Object.freeze({
      name: "Codex", shortName: "Codex", cli: "codex", avatar: "icons/avatar-gpt.png",
      color: "#0f8a6a", background: "rgba(16, 163, 127, 0.14)",
    }),
    agy: Object.freeze({
      name: "Antigravity", shortName: "AGY", cli: "agy", avatar: "icons/avatar-agy.png",
      color: "#2563eb", background: "rgba(59, 130, 246, 0.14)",
    }),
    gemini_web: Object.freeze({
      name: "Gemini Web", shortName: "Gemini Web", readonly: true, avatar: "icons/avatar-gemini.png",
      color: "#7c3aed", background: "rgba(124, 58, 237, 0.14)",
    }),
    gemini_web_2: Object.freeze({
      name: "Gemini Web 2", shortName: "Gemini Web 2", readonly: true, avatar: "icons/avatar-gemini.png",
      color: "#7c3aed", background: "rgba(124, 58, 237, 0.14)",
    }),
    copilot_web: Object.freeze({
      name: "Copilot Web", shortName: "Copilot Web", readonly: true, avatar: "icons/avatar-copilot.png",
      color: "#0284c7", background: "rgba(2, 132, 199, 0.14)",
    }),
  });

  const DEFAULT_COLLAB_ROUNDS = "2";
  const COLLAB_ROUND_OPTIONS = Object.freeze([
    Object.freeze({ value: "1", zh: "1 轮（省额度）", en: "1 round (save quota)", promptZh: "1 轮", promptEn: "1 round" }),
    Object.freeze({ value: DEFAULT_COLLAB_ROUNDS, zh: "2 轮（默认）", en: "2 rounds (default)", promptZh: "2 轮", promptEn: "2 rounds" }),
    Object.freeze({ value: "5", zh: "5 轮", en: "5 rounds", promptZh: "5 轮", promptEn: "5 rounds" }),
    Object.freeze({ value: "unlimited", zh: "无限（直至收敛/通过）", en: "Unlimited (until agreement or verification passes)", promptZh: "无限（直至收敛或验证通过）", promptEn: "Unlimited (until agreement or verification passes)" }),
  ]);

  const collabChatZh = "多模型协作对话";
  const PLUGIN_LABELS = Object.freeze({
    multiEngineName: Object.freeze({ zh: "多模型协作", en: "Multi-model collaboration" }),
    hubName: Object.freeze({ zh: "本地 MCP 聚合", en: "Local MCP Aggregation" }),
    collabChatTitle: Object.freeze({ zh: collabChatZh, en: "Multi-model collaboration" }),
    collabChatDialog: Object.freeze({ zh: collabChatZh, en: "Multi-model collaboration dialog" }),
  });

  const CHAT_SYNC_BUSY_STATUSES = Object.freeze(["waiting", "queued", "syncing", "retrying"]);

  function normalizeAiTimeoutSeconds(seconds) {
    const n = Number(seconds);
    if (!Number.isFinite(n) || n <= 0) return 0;
    return Math.round(Math.max(3, Math.min(300, n)));
  }

  window.gbLabels = Object.freeze({
    APP_NAME, APP_SHORT_NAME, formatActionLabel, formatStepStatus,
    ENGINE_META, COLLAB_ROUND_OPTIONS, DEFAULT_COLLAB_ROUNDS, PLUGIN_LABELS,
    CHAT_SYNC_BUSY_STATUSES, normalizeAiTimeoutSeconds,
  });

  if (typeof document === "undefined") return;
  const title = document.querySelector("title[data-app-title]");
  if (title) document.title = [APP_NAME, title.textContent].filter(Boolean).join(" · ");
  document.querySelectorAll("[data-app-name]").forEach((el) => { el.textContent = APP_NAME; });
})();
