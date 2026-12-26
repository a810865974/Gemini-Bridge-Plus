(() => {
  "use strict";

  function defaultEsc(str) {
    return String(str ?? "")
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;")
      .replaceAll("'", "&#39;");
  }

  function toIsoTime(ts) {
    if (ts == null || ts === "") return "";
    if (typeof ts === "string") {
      const parsed = Date.parse(ts);
      return Number.isNaN(parsed) ? "" : new Date(parsed).toISOString();
    }
    const num = Number(ts);
    if (!Number.isFinite(num) || num <= 0) return "";
    const ms = num < 1e12 ? num * 1000 : num;
    return new Date(ms).toISOString();
  }

  function formatShortClock(iso) {
    if (!iso) return "";
    const dt = new Date(iso);
    if (Number.isNaN(dt.getTime())) return "";
    return `${String(dt.getHours()).padStart(2, "0")}:${String(dt.getMinutes()).padStart(2, "0")}`;
  }

  function renderAvatarCol(avatarHtml, iso, { esc, formatTime }) {
    const shortT = formatShortClock(iso);
    const fullT = iso && typeof formatTime === "function" ? formatTime(iso) : iso;
    const timeHtml = shortT
      ? `<span class="td-avatar-time" title="${esc(fullT || shortT)}">${esc(shortT)}</span>`
      : "";
    return `<div class="td-chat-avatar-col">${avatarHtml}${timeHtml}</div>`;
  }

  const MEDIA_PATH_RE = /^chat_media\/[0-9a-f]{32}\.(?:webp|png|jpe?g)$/;
  const ATTACHMENT_PATH_RE = /^chat_media\/[0-9a-f]{32}\.(?:webp|png|jpe?g|html|md|txt|json|csv|css|svg|pdf|docx|xlsx|pptx|py|js|ts)$/;
  const AI_SPARKLE_SVG = '<svg viewBox="0 0 16 16" fill="currentColor" aria-hidden="true"><path d="M7.6 1.8l1.45 4.05L13.1 7.3l-4.05 1.45L7.6 12.8l-1.45-4.05L2.1 7.3l4.05-1.45L7.6 1.8z"/><path d="M12.6 1.4l.55 1.45L14.6 3.4l-1.45.55-.55 1.45-.55-1.45L10.6 3.4l1.45-.55.55-1.45z" opacity="0.72"/></svg>';
  const FOLD_CARET_HTML = '<span class="td-usage-chat-caret" aria-hidden="true"><svg viewBox="0 0 12 12" data-collapse-caret><path d="M3 1.8 L10 6 L3 10.2 Z" fill="currentColor"/></svg></span>';

  function renderMediaStrip(mediaList, role, esc, en) {
    if (!Array.isArray(mediaList) || !mediaList.length) return "";
    const items = [];
    for (const m of mediaList) {
      if (!m || m.role !== role) continue;
      const p = m.kind === "file" ? String(m.path || "") : String(m.path || "").trim();
      if (m.kind === "file") {
        if (!ATTACHMENT_PATH_RE.test(p)) continue;
        const ext = p.split(".").pop();
        const alt = String(m.alt || "").trim() || p.split("/").pop();
        items.push(
          `<button type="button" class="td-chat-file-chip" data-chat-file-path="${esc(p)}" title="${esc(alt)}"><span class="td-chat-file-ext">${esc(ext.toUpperCase())}</span><span class="td-chat-file-name">${esc(alt)}</span></button>`
        );
        continue;
      }
      if (!MEDIA_PATH_RE.test(p)) continue;
      const alt = String(m.alt || "").trim() || (en ? "Chat image" : "对话图片");
      items.push(
        `<button type="button" class="td-chat-media-thumb" data-chat-media-src="/${p}" data-chat-media-alt="${esc(alt)}" title="${esc(alt)}"><img src="/${p}" alt="${esc(alt)}" loading="lazy" /></button>`
      );
    }
    return items.length ? `<div class="td-host-chat-media">${items.join("")}</div>` : "";
  }

  function renderChatView(turns, options = {}) {
    const esc = typeof options.esc === "function" ? options.esc : defaultEsc;
    const formatTime = typeof options.formatTime === "function" ? options.formatTime : (v) => String(v || "");
    const en = options.lang === "en";
    const list = Array.isArray(turns) ? turns : [];

    const syncing = Boolean(options.syncing);
    const showLoadOlder = Boolean(options.hasMoreHistory && !syncing);
    const loadOlderTip = en ? "Earlier turns not yet recorded" : "前方还有更早的对话记录尚未收录";
    const loadOlderBtn = en ? "Continue recording" : "继续收录";
    const loadOlderHtml = showLoadOlder
      ? `<div class="td-chat-load-more td-chat-load-older" data-chat-load-older-bar="1"><span class="td-chat-load-more-tip">${esc(loadOlderTip)}</span><button type="button" class="td-chat-load-more-btn" data-chat-load-older="1">${esc(loadOlderBtn)}</button></div>`
      : "";
    const action = options.partial ? (en ? "Retry attachments" : "补抓附件") : (en ? "Catch up chat" : "补录对话");
    const catchUp = options.canCatchUp
      ? `<button type="button" class="td-chat-load-more-btn" data-chat-catch-up="1">${action}</button>`
      : "";
    const empty = () => {
      if (catchUp) return `<div class="td-empty td-host-chat-empty">${catchUp}</div>`;
      const msg = options.t?.("td.chatEmpty") || (en
        ? 'No conversation transcript yet. Enable recording under Host Browser Channel.'
        : '暂无本轮对话记录。可在主控浏览器通道开启「对话原文自动收集」。');
      return `<div class="td-empty td-host-chat-empty">${esc(msg)}</div>`;
    };

    const multi = list.length > 1;
    const fallbackTitle = String(options.chatTitle || "").trim();
    const parts = [];

    for (let idx = 0; idx < list.length; idx++) {
      const turn = list[idx] || {};
      const userText = String(turn.user_text ?? turn.user ?? "").trim();
      const assistantText = String(turn.assistant_text ?? turn.assistant ?? "").trim();
      const aiSummary = String(turn.ai_summary ?? "").trim();
      const titleStr = String(turn.chat_title || fallbackTitle || "").trim();
      const iso = toIsoTime(turn.created_ts ?? turn.createdAt);
      const turnBadge = multi ? `<span class="td-host-chat-idx">#${idx + 1}</span>` : "";
      const userMediaHtml = renderMediaStrip(turn.media, "user", esc, en);
      const assistantMediaHtml = renderMediaStrip(turn.media, "assistant", esc, en);

      const nodeKey = esc("chat_turn:" + (turn.id ?? ("idx_" + idx)));
      if (userText || userMediaHtml) {
        const userLabel = en ? "You" : "你";
        const userGlyph = en ? "U" : "你";
        const userAvatar = `<span class="td-chat-avatar td-host-user-avatar" title="${esc(userLabel)}">${esc(userGlyph)}</span>`;
        const userBubbleHtml = userText
          ? `<div class="td-chat-bubble" data-ctx-bubble="1" data-ctx-target="prompt">
              <div class="td-chat-head td-chat-meta"><strong>${esc(userLabel)}</strong>${turnBadge}</div>
              <div class="td-chat-text">${esc(userText)}</div>
            </div>`
          : "";
        parts.push(
          `<div class="td-chat-turn is-right td-host-chat-user" data-node-key="${nodeKey}:u">
            <div class="td-chat-message td-chat-request">
              <div class="td-host-chat-col">${userMediaHtml}${userBubbleHtml}</div>
              ${renderAvatarCol(userAvatar, iso, { esc, formatTime })}
            </div>
          </div>`
        );
      }

      if (assistantText || assistantMediaHtml) {
        const hasSummary = Boolean(aiSummary && assistantText);
        const turnId = turn.id != null && String(turn.id).trim() !== "" ? String(turn.id).trim() : "";
        const foldKey = turnId ? `chat_turn:${turnId}` : `chat_turn:idx_${idx}`;
        const ctxAttrs = `data-ctx-bubble="1" data-ctx-target="reply"${
          turnId ? ` data-ctx-job-id="chat_turn:${esc(turnId)}" data-ctx-summary-status="${hasSummary ? "ready" : ""}"` : ""
        }`;
        const geminiAvatar = `<span class="td-chat-avatar td-chat-avatar-gemini" title="Gemini"><img class="td-chat-avatar-img" src="icons/avatar-gemini.png" alt="Gemini" /></span>`;
        const titleHtml = titleStr
          ? `<span class="td-host-chat-title" title="${esc(titleStr)}">${esc(titleStr)}</span>`
          : "";
        const badgeHtml = hasSummary
          ? `<span class="td-chat-summary-badge"><span class="td-chat-pill-icon" aria-hidden="true">${AI_SPARKLE_SVG}</span><span>${esc(en ? "AI Summary" : "AI 总结")}</span></span>`
          : "";
        const bodyHtml = !assistantText
          ? ""
          : hasSummary
            ? `<div class="td-chat-summary-block">
                <div class="td-chat-text td-chat-summary-text">${esc(aiSummary)}</div>
              </div>
              <div class="td-chat-fold-pair">
                <div class="td-chat-fold-bar">
                  <button type="button" class="td-chat-raw-toggle" aria-expanded="false" data-reply-raw-key="${esc(foldKey)}">
                    ${FOLD_CARET_HTML}
                    <span class="td-chat-raw-label-closed">${esc(en ? "Expand original" : "展开原文")}</span>
                    <span class="td-chat-raw-label-open">${esc(en ? "Collapse original" : "收起原文")}</span>
                  </button>
                </div>
                <div class="td-chat-fold-panel" data-fold-panel-key="${esc(foldKey)}" hidden>
                  <div class="td-chat-text td-chat-raw-body">${esc(assistantText)}</div>
                </div>
              </div>`
            : `<div class="td-chat-text">${esc(assistantText)}</div>`;
        const assistantBubbleHtml = assistantText
          ? `<div class="td-chat-bubble" ${ctxAttrs}>
              <div class="td-chat-head td-chat-meta"><strong${titleStr ? ` title="${esc(titleStr)}"` : ""}>Gemini</strong>${titleHtml}${badgeHtml}</div>
              ${bodyHtml}
            </div>`
          : "";
        parts.push(
          `<div class="td-chat-turn is-left td-host-chat-assistant" data-node-key="${nodeKey}:a">
            <div class="td-chat-message">
              ${renderAvatarCol(geminiAvatar, iso, { esc, formatTime })}
              <div class="td-host-chat-col">${assistantMediaHtml}${assistantBubbleHtml}</div>
            </div>
          </div>`
        );
      }
    }

    if (!parts.length) return loadOlderHtml ? `<div class="td-unified-stream td-host-chat-stream">${loadOlderHtml}${empty()}</div>` : empty();
    const loadMoreHtml = catchUp ? `<div class="td-chat-load-more">${catchUp}</div>` : "";
    return `<div class="td-unified-stream td-host-chat-stream">${loadOlderHtml}${loadMoreHtml}${parts.join("")}</div>`;
  }

  function chatPill(turns, syncState, t) {
    const n = Array.isArray(turns) ? turns.length : 0;
    const status = syncState?.enabled === false ? "off" : syncState?.status;
    if (n) return {
      key: `saved:${n}`, className: "pill ok td-nav-pill", text: t("td.chatTurnCount", { count: n }),
      title: status === "partial" ? t("td.chatSyncPartial") : t("td.chatSyncSavedTip", { count: n }),
    };
    const key = ({ queued: "Syncing", syncing: "Syncing", waiting: "Waiting", retrying: "Retrying",
      error: "Error", off: "Off" })[status] || "Pending";
    const running = key === "Syncing" || key === "Retrying";
    const className = running ? "pill warn td-nav-pill td-status-running"
      : key === "Error" ? "pill danger td-nav-pill" : key === "Off" ? "pill td-nav-pill is-muted" : "pill td-nav-pill";
    const text = t("td.chatSync" + key);
    return { key, className, text, running, title: (key === "Error" && syncState.reason) || text };
  }

  function renderChatNavPill(chatSub, { turns, syncState, t, esc, spinSvg, pill = chatPill(turns, syncState, t) }) {
    if (!chatSub) return;
    chatSub.className = pill.className;
    if (pill.running) chatSub.innerHTML = `${spinSvg}<span>${esc(pill.text)}</span>`;
    else chatSub.textContent = pill.text;
    chatSub.title = pill.title;
  }

  function mergeChatPayload(state, data) {
    const revision = state.chatSyncState?.revision ?? 0;
    const incoming = data.chatSyncState?.revision ?? 0;
    if (incoming < revision) return false;
    if (Array.isArray(data.chatTurns) && (incoming > revision || data.chatTurns.length >= (state.chatTurns?.length || 0))) {
      state.chatTurns = data.chatTurns;
    }
    if (data.chatSyncState) state.chatSyncState = data.chatSyncState;
    return true;
  }

  function closeMediaLightbox() {
    document.getElementById("td-media-lightbox")?.remove?.();
  }

  function openMediaLightbox(src, alt, esc = defaultEsc) {
    if (typeof src !== "string" || !src.startsWith("/") || !MEDIA_PATH_RE.test(src.slice(1))) return;
    closeMediaLightbox();
    const box = document.createElement("div");
    box.id = "td-media-lightbox";
    box.className = "td-media-lightbox";
    box.innerHTML = `<img src="${esc(src)}" alt="${esc(alt || "")}" />`;
    box.addEventListener("click", closeMediaLightbox);
    document.body.appendChild(box);
  }

  const CHAT_POLL_MAX_MS = 285000;
  const CHAT_POLL_FAST_MS = 30000;

  function createChatPoller(state, dispatch, refresh, options = {}) {
    const readNow = typeof options.now === "function"
      ? options.now
      : () => (typeof performance !== "undefined" && typeof performance.now === "function" ? performance.now() : Date.now());
    let timer, generation = 0, active = "";
    function stop() {
      clearTimeout(timer);
      generation++;
      active = "";
    }
    function start() {
      const id = state.taskId, chatId = state.card?.chatId;
      const waiting = () => state.chatSyncState?.enabled && !state.chatTurns?.length &&
        state.chatSyncState?.status === "missing" && state.selectedView === "chat";
      const busy = () => state.chatSyncState?.enabled !== false &&
        ["waiting", "queued", "syncing", "retrying"].includes(state.chatSyncState?.status);
      if (!id || !chatId || !(waiting() || busy())) return stop();
      const key = `${id}:${chatId}`;
      if (active === key) return;
      stop();
      active = key;
      const startedAt = Number(readNow()) || 0;
      let virtualElapsed = 0;
      let lastDelay = 350;
      let grace = 8;
      const token = generation;
      const current = () => token === generation && id === state.taskId && chatId === state.card?.chatId;
      async function poll() {
        if (!current()) return;
        virtualElapsed += lastDelay;
        const card = state.card;
        try {
          const res = await dispatch("ops.detail", { groupId: id, chatId, chatOnly: true, includeDiffs: false });
          if (current() && card === state.card && res?.ok && Array.isArray(res.data?.chatTurns)) {
            if (mergeChatPayload(state, res.data)) refresh();
          }
        } catch { /* A transient bridge failure consumes one attempt. */ }
        if (!current()) return;
        const wallElapsed = Math.max(0, (Number(readNow()) || 0) - startedAt);
        const elapsed = Math.max(wallElapsed, virtualElapsed);
        if (elapsed <= CHAT_POLL_MAX_MS && (busy() || (waiting() && --grace > 0))) {
          const nextDelay = state.chatSyncState?.status === "waiting"
            ? 2000
            : (elapsed < CHAT_POLL_FAST_MS ? 500 : 1500);
          lastDelay = nextDelay;
          timer = setTimeout(poll, nextDelay);
        }
        else stop();
      }
      timer = setTimeout(poll, lastDelay);
    }
    return { start, stop };
  }

  function syncChatNav(state, animBaseline, { t, esc, spinSvg, pulseAnim }) {
    const chatBtn = document.getElementById("nav-chat");
    const chatSub = document.getElementById("nav-chat-sub");
    if (!chatBtn) return;
    const isOps = Boolean(state.card && state.card.kind === "ops");
    chatBtn.classList.toggle("hidden", !isOps);
    chatBtn.classList.toggle("active", isOps && state.selectedView === "chat");
    const pill = chatPill(state.chatTurns, state.chatSyncState, t);
    const pillKey = pill.key;
    if (animBaseline.chatPill !== pillKey || chatSub?.lang !== state.lang || chatSub?.title !== pill.title) {
      if (chatSub) chatSub.lang = state.lang;
      renderChatNavPill(chatSub, { pill, esc, spinSvg });
    }
    if (isOps && animBaseline.chatPill !== null && animBaseline.chatPill !== pillKey) pulseAnim(chatSub, "td-pill-morph");
    animBaseline.chatPill = pillKey;
  }

  const api = { createChatPoller, mergeChatPayload, renderChatView, renderChatNavPill, syncChatNav, openMediaLightbox, closeMediaLightbox };
  if (typeof window !== "undefined") window.taskDetailChat = api;
  if (typeof globalThis !== "undefined") globalThis.taskDetailChat = api;
  if (typeof module !== "undefined" && module.exports) module.exports = api;
})();
