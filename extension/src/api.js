// 跨浏览器 Native Messaging v1 + 独立桌面伴侣同进程桥接客户端
// 兼容 Firefox browser.*、Chrome / Edge / Brave chrome.* 以及 pywebview 桌面伴侣

export const HOST = "com.geminibridge.host";

export function isDesktopApp() {
  try {
    const proto = globalThis.location?.protocol ?? "";
    if (proto === "moz-extension:" || proto === "chrome-extension:") return false;
    if (globalThis.__GEMINI_BRIDGE_DESKTOP__ === true) return true;
    if (typeof globalThis.pywebview?.api?.dispatch === "function") return true;
    const search = globalThis.location?.search ?? "";
    return new URLSearchParams(search).get("desktop") === "1";
  } catch {
    return false;
  }
}

function waitForDesktopApi(timeoutMs = 5000) {
  if (typeof globalThis.pywebview?.api?.dispatch === "function") {
    return Promise.resolve(globalThis.pywebview.api);
  }
  return new Promise((resolve, reject) => {
    let settled = false;
    const finish = (ok, val) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      globalThis.removeEventListener?.("pywebviewready", onReady);
      if (ok) resolve(val);
      else reject(val);
    };
    const onReady = () => {
      if (typeof globalThis.pywebview?.api?.dispatch === "function") {
        finish(true, globalThis.pywebview.api);
      }
    };
    const timer = setTimeout(() => {
      if (typeof globalThis.pywebview?.api?.dispatch === "function") {
        finish(true, globalThis.pywebview.api);
      } else {
        finish(
          false,
          Object.assign(new Error("桌面伴侣桥接尚未就绪，请稍后刷新重试。"), {
            code: "desktop_not_ready",
          })
        );
      }
    }, timeoutMs);
    globalThis.addEventListener?.("pywebviewready", onReady, { once: true });
  });
}

function classifyNativeError(rawMessage) {
  const text = String(rawMessage ?? "");
  const lower = text.toLowerCase();
  if (lower.includes("extension context invalidated")) {
    return {
      code: "context_invalidated",
      message: "扩展上下文已失效，请刷新当前页面后重试。",
    };
  }
  if (
    lower.includes("specified native messaging host not found") ||
    lower.includes("no such native application") ||
    lower.includes("native host has exited") ||
    lower.includes("access to the specified native messaging host is forbidden")
  ) {
    return {
      code: "host_not_installed",
      message: "未检测到本机 Gemini Bridge 通信助手（请先运行安装脚本并注册当前浏览器）。",
    };
  }
  return {
    code: "native_disconnected",
    message: text || "无法连接到本机 Gemini Bridge 助手。",
  };
}

const NATIVE_TIMEOUT_MS = 10000;
// 持久化 Native Messaging 长连接管道（单次启动 native_host，避免每次轮询冷启造成延迟与抖动）
const NATIVE_IDLE_DISCONNECT_MS = 60000;
const NATIVE_DEFAULT_TIMEOUT_MS = 18000;
const NATIVE_LONG_OPS = new Set(["repo.apply_update", "repo.check_update", "approvals.decide"]);

const nativePool = {
  host: null,
  port: null,
  usedCount: 0,
  active: null,
  queue: [],
  idleTimer: null,
};

function getConnectNativeFn() {
  if (typeof globalThis.browser?.runtime?.connectNative === "function") {
    return (host) => globalThis.browser.runtime.connectNative(host);
  }
  if (typeof globalThis.chrome?.runtime?.connectNative === "function") {
    return (host) => globalThis.chrome.runtime.connectNative(host);
  }
  return null;
}

function hasSendNativeMessageFn() {
  return (
    typeof globalThis.browser?.runtime?.sendNativeMessage === "function" ||
    typeof globalThis.chrome?.runtime?.sendNativeMessage === "function"
  );
}

function clearNativeIdleTimer() {
  if (nativePool.idleTimer !== null) {
    clearTimeout(nativePool.idleTimer);
    nativePool.idleTimer = null;
  }
}

function scheduleNativeIdleClose() {
  clearNativeIdleTimer();
  if (!nativePool.port || nativePool.active || nativePool.queue.length > 0) return;
  nativePool.idleTimer = setTimeout(() => {
    nativePool.idleTimer = null;
    if (!nativePool.active && nativePool.queue.length === 0 && nativePool.port) {
      const stale = nativePool.port;
      nativePool.port = null;
      nativePool.host = null;
      nativePool.usedCount = 0;
      try {
        stale.disconnect();
      } catch {}
    }
  }, NATIVE_IDLE_DISCONNECT_MS);
  nativePool.idleTimer?.unref?.();
}

function withNativeTimeout(promise, ms = NATIVE_TIMEOUT_MS) {
  let timer = null;
  return Promise.race([
    promise,
    new Promise((_, reject) => {
      timer = setTimeout(() => {
        reject(Object.assign(new Error("本机通信请求超时，请稍后重试。"), { code: "native_timeout" }));
      }, ms);
    }),
  ]).finally(() => {
    if (timer) clearTimeout(timer);
  });
}

function sendNativeMessageFallback(host, payload) {
  if (globalThis.browser?.runtime?.sendNativeMessage) {
    return withNativeTimeout(
      globalThis.browser.runtime.sendNativeMessage(host, payload).catch((err) => {
        const info = classifyNativeError(err?.message ?? err);
        throw Object.assign(new Error(info.message), { code: info.code });
      })
    );
  }
  if (globalThis.chrome?.runtime?.sendNativeMessage) {
    return withNativeTimeout(
      new Promise((resolve, reject) => {
        try {
          globalThis.chrome.runtime.sendNativeMessage(host, payload, (reply) => {
            const lastErr = globalThis.chrome.runtime.lastError;
            if (lastErr) {
              const info = classifyNativeError(lastErr.message);
              reject(Object.assign(new Error(info.message), { code: info.code }));
              return;
            }
            resolve(reply);
          });
        } catch (err) {
          const info = classifyNativeError(err?.message ?? err);
          reject(Object.assign(new Error(info.message), { code: info.code }));
        }
      })
    );
  }
  return Promise.reject(
    Object.assign(new Error("当前浏览器环境未提供本机通信接口（nativeMessaging）。"), {
      code: "unavailable",
    })
  );
}

function detachNativePort(port, reasonMessage = "") {
  if (nativePool.port === port) {
    nativePool.port = null;
    nativePool.host = null;
    nativePool.usedCount = 0;
  }
  clearNativeIdleTimer();
  try {
    port?.disconnect?.();
  } catch {}
  const active = nativePool.active;
  if (active && active.port === port) {
    nativePool.active = null;
    clearTimeout(active.timer);
    const info = classifyNativeError(reasonMessage || "Native host has exited.");
    if (info.code === "context_invalidated") {
      const ctxErr = Object.assign(new Error(info.message), { code: info.code });
      active.reject(ctxErr);
      while (nativePool.queue.length > 0) {
        const queued = nativePool.queue.shift();
        queued?.reject?.(ctxErr);
      }
      return;
    }
    if (active.wasReused && !active.retried) {
      // 长连接被系统/空闲回收时静默重连重试 1 次
      active.retried = true;
      nativePool.queue.unshift(active);
      pumpNativeQueue();
      return;
    }
    if (hasSendNativeMessageFn()) {
      // 持久管道不可用或重连仍失败时，降级回退至单次 sendNativeMessage
      sendNativeMessageFallback(active.host, active.payload).then(active.resolve, active.reject);
      if (nativePool.queue.length > 0) {
        pumpNativeQueue();
      }
      return;
    }
    active.reject(Object.assign(new Error(info.message), { code: info.code }));
  }
  if (nativePool.queue.length > 0) {
    pumpNativeQueue();
  }
}

function ensureNativePort(host) {
  if (nativePool.port && nativePool.host === host) {
    return { port: nativePool.port, wasReused: nativePool.usedCount > 0 };
  }
  if (nativePool.port) {
    const oldPort = nativePool.port;
    nativePool.port = null;
    nativePool.host = null;
    nativePool.usedCount = 0;
    try {
      oldPort.disconnect();
    } catch {}
  }
  const connectFn = getConnectNativeFn();
  if (!connectFn) return null;
  const port = connectFn(host);
  nativePool.port = port;
  nativePool.host = host;
  nativePool.usedCount = 0;
  supportsDashboardChatPath = true;

  port.onMessage?.addListener?.((reply) => {
    const active = nativePool.active;
    if (!active || active.port !== port) return;
    nativePool.active = null;
    clearTimeout(active.timer);
    nativePool.usedCount += 1;
    active.resolve(reply);
    pumpNativeQueue();
  });

  port.onDisconnect?.addListener?.(() => {
    const errMsg =
      port.error?.message ||
      globalThis.chrome?.runtime?.lastError?.message ||
      globalThis.browser?.runtime?.lastError?.message ||
      "Native host has exited.";
    detachNativePort(port, errMsg);
  });

  return { port, wasReused: false };
}

function pumpNativeQueue() {
  if (nativePool.active) return;
  const next = nativePool.queue.shift();
  if (!next) {
    scheduleNativeIdleClose();
    return;
  }
  clearNativeIdleTimer();
  let conn = null;
  try {
    conn = ensureNativePort(next.host);
  } catch (err) {
    const info = classifyNativeError(err?.message ?? err);
    if (info.code !== "context_invalidated" && hasSendNativeMessageFn()) {
      sendNativeMessageFallback(next.host, next.payload).then(next.resolve, next.reject);
    } else {
      next.reject(Object.assign(new Error(info.message), { code: info.code }));
    }
    pumpNativeQueue();
    return;
  }
  if (!conn?.port) {
    if (hasSendNativeMessageFn()) {
      sendNativeMessageFallback(next.host, next.payload).then(next.resolve, next.reject);
    } else {
      next.reject(
        Object.assign(new Error("当前浏览器环境未提供本机通信接口（nativeMessaging）。"), {
          code: "unavailable",
        })
      );
    }
    pumpNativeQueue();
    return;
  }
  next.port = conn.port;
  next.wasReused = conn.wasReused;
  const timeoutMs = NATIVE_LONG_OPS.has(next.payload?.op) ? 120000 : NATIVE_DEFAULT_TIMEOUT_MS;
  next.timer = setTimeout(() => {
    if (nativePool.active === next) {
      nativePool.active = null;
      const stale = next.port;
      if (nativePool.port === stale) {
        nativePool.port = null;
        nativePool.host = null;
        nativePool.usedCount = 0;
      }
      try {
        stale?.disconnect?.();
      } catch {}
      next.reject(Object.assign(new Error("本机助手响应超时，请稍后重试。"), { code: "native_timeout" }));
      pumpNativeQueue();
    }
  }, timeoutMs);
  nativePool.active = next;
  try {
    conn.port.postMessage(next.payload);
  } catch (err) {
    detachNativePort(conn.port, err?.message ?? String(err));
  }
}

async function sendNativeRaw(host, payload) {
  if (isDesktopApp()) {
    const api = await waitForDesktopApi();
    return api.dispatch(payload);
  }
  if (getConnectNativeFn()) {
    return new Promise((resolve, reject) => {
      nativePool.queue.push({ host, payload, resolve, reject, retried: false, port: null, wasReused: false, timer: null });
      pumpNativeQueue();
    });
  }
  return sendNativeMessageFallback(host, payload);
}

async function request(op, fields = {}) {
  const reply = await sendNativeRaw(HOST, { v: 1, op, ...fields });
  if (reply?.v !== 1 || reply.ok !== true) {
    throw Object.assign(new Error(reply?.error?.message ?? "本机消息协议不匹配"), {
      code: reply?.error?.code ?? "protocol",
    });
  }
  return reply.data;
}

let supportsDashboardChatPath = true;
let supportsDashboardChatState = true;
export function resetDashboardChatPathSupport() {
  supportsDashboardChatPath = true;
  supportsDashboardChatState = true;
}
export async function getDashboard(options = null) {
  const chatPath =
    typeof options === "string"
      ? options
      : typeof options?.chatPath === "string"
        ? options.chatPath
        : "";
  const chatState =
    options && typeof options === "object" && options.chatState && typeof options.chatState === "object"
      ? options.chatState
      : null;
  if (chatPath && supportsDashboardChatPath) {
    const sendState = Boolean(chatState && supportsDashboardChatState);
    try {
      return await request("dashboard.get", {
        chatPath,
        ...(sendState ? { chatState } : {}),
      });
    } catch (error) {
      if (error?.code !== "invalid_request") throw error;
      if (sendState) {
        try {
          const fallbackData = await request("dashboard.get", { chatPath });
          supportsDashboardChatState = false;
          return fallbackData;
        } catch (err2) {
          if (err2?.code !== "invalid_request") throw err2;
        }
      }
      supportsDashboardChatPath = false;
    }
  }
  return request("dashboard.get");
}

export const saveProjectPolicy = (projectId, policy, revision) =>
  request("policy.save", { projectId, policy, revision });

export async function listApprovals() {
  const items = [];
  let cursor = null;
  do {
    const page = await request("approvals.list", cursor ? { cursor } : {});
    items.push(...(page?.items ?? []));
    cursor = page?.nextCursor ?? null;
  } while (cursor);
  return { items };
}

export const decideApproval = (id, decision) => request("approvals.decide", { id, decision });

export const listActivity = (cursor = null) => request("activity.list", { cursor });

export const revealPath = (path, projectId = null) => request("path.reveal", { path, projectId });

export const resolveFileCard = (fileRef, chatPath) =>
  request("fileCards.resolve", { fileRef, chatPath });

export const revealFileCard = (fileRef, chatPath) =>
  request("fileCards.reveal", { fileRef, chatPath });

export const addWorkspace = (path, name = "", makeDefault = false) =>
  request("projects.add", { path, name, makeDefault });

export async function removeWorkspace(projectId) {
  const pid = String(projectId ?? "").trim();
  if (isDesktopApp()) {
    const api = await waitForDesktopApi();
    if (typeof api.remove_project === "function") {
      const reply = await api.remove_project(pid);
      if (!reply?.ok) {
        throw Object.assign(new Error(reply?.error || "移除工作区失败。"), {
          code: reply?.code || "remove_failed",
        });
      }
      return reply;
    }
  }
  return request("projects.remove", { projectId: pid });
}

export const stopCall = (id) => request("calls.stop", { id });

export const enqueueNote = (text, mode = "note", cid = "*", options = {}) =>
  request("notes.enqueue", {
    text,
    mode,
    cid,
    ...(options?.sessionPath ? { sessionPath: options.sessionPath } : {}),
    ...(options?.scope ? { scope: options.scope } : {}),
    ...(options?.from ? { from: options.from } : {}),
  });

export const cancelNote = (id) => request("notes.cancel", { id });

export const chatTicket = (cid, path, draftToken, lookupOnly = false) =>
  request("session.ticket", { cid, path, lookupOnly, ...(draftToken ? { draftToken } : {}) });

export const setSessionMode = (cid, path, mode) =>
  request("session.mode", { cid, path, mode });

export const setSessionProject = (cid, path, project) =>
  request("session.project", { cid, path, project });

export const setLanguage = (lang) =>
  request("prefs.setLanguage", { lang: String(lang ?? "auto") });

// 以下为独立桌面伴侣专属桥接调用（浏览器扩展环境不使用）
export async function getDesktopInfo() {
  const api = await waitForDesktopApi();
  return api.get_desktop_info();
}

export async function approveLink(rawCode) {
  const api = await waitForDesktopApi();
  return api.approve_link(String(rawCode ?? ""));
}

export async function pickFolderAndAdd() {
  const api = await waitForDesktopApi();
  return api.pick_folder_and_add();
}

export async function copyDesktopText(text) {
  const api = await waitForDesktopApi();
  return api.copy_text(String(text ?? ""));
}

export async function setAlwaysOnTop(enabled) {
  const api = await waitForDesktopApi();
  return api.set_always_on_top(Boolean(enabled));
}

export async function openSkillFolder() {
  const api = await waitForDesktopApi();
  return api.open_skill_folder();
}

export async function startDesktopService(config) {
  const api = await waitForDesktopApi();
  return api.start_service(config ?? null);
}

export async function stopDesktopService() {
  const api = await waitForDesktopApi();
  return api.stop_service();
}

export async function restartDesktopService(config) {
  const api = await waitForDesktopApi();
  return api.restart_service(config ?? null);
}

export async function rotateSecretUrl() {
  const api = await waitForDesktopApi();
  return api.rotate_secret_url();
}
