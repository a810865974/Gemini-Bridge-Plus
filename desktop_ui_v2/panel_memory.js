const UNASSIGNED = "__unassigned__";
const PAGE = 50;


export function createMemoryPanel({ state, api, dispatch, t, toast, esc }) {
  const root = document.getElementById("view-memory");
  const tr = (k, vars) => t("memory." + k, vars);
  const pad2 = n => String(n).padStart(2, "0");
  const dateOf = ts => {
    if (ts == null) return "";
    const d = new Date(ts * 1000);
    return `${d.getFullYear()}/${pad2(d.getMonth() + 1)}/${pad2(d.getDate())}`;
  };
  const hhmm = ts => {
    if (ts == null) return "—";
    const d = new Date(ts * 1000);
    return `${pad2(d.getHours())}:${pad2(d.getMinutes())}`;
  };
  const time = ts => ts == null ? "—" : `${dateOf(ts)} ${hhmm(ts)}`;
  const button = (action, label = tr(action)) =>
    `<button type="button" class="btn btn-secondary btn-xs" data-action="${action}">${esc(label)}</button>`;
  const option = (value, name, selected) =>
    `<option value="${esc(value)}" ${selected ? "selected" : ""}>${esc(name)}</option>`;
  const editable = () => projectId !== UNASSIGNED;
  const cache = new Map();
  let projectId, overview, nodes, loadingTree, revision = 0;
  let renderedProject, renderedLang, timelineLang;
  let filter, items, offset, lastSig, request = 0;
  let view = "list", activeCardId, listSubject, listScroll = 0, hasMore = false;
  let treeRequest = 0, treePending = false, feedPending = false, feedDirty = false;
  const projectName = id => id === UNASSIGNED ? tr("unassigned") :
    state.dashboard?.projects?.find(p => p.id === id)?.name || id;

  function showDialog(dialog) {
    dialog._closeSeq = (dialog._closeSeq || 0) + 1;
    dialog.inert = false;
    if (!dialog.open) dialog.showModal();
    requestAnimationFrame(() => { if (dialog.open && !dialog.inert) dialog.classList.add("is-open"); });
  }

  function closeDialog(dialog, value = "") {
    if (!dialog.open || dialog.inert) return;
    const closeSeq = (dialog._closeSeq = (dialog._closeSeq || 0) + 1);
    dialog.classList.remove("is-open");
    dialog.inert = true;
    const finish = () => {
      if (!dialog.inert || dialog._closeSeq !== closeSeq) return;
      dialog.close(value);
      dialog.inert = false;
    };
    const transitions = dialog.getAnimations().filter(a => a.transitionProperty);
    if (transitions.length) Promise.allSettled(transitions.map(a => a.finished)).then(finish);
    else finish();
  }

  function leaveTimeline(dialog) {
    if (view !== "list") return renderFeed(dialog, "list");
    request++;
    feedPending = feedDirty = false;
    closeDialog(dialog);
  }

  const flatten = tree => tree.flatMap(parent => [parent, ...(parent.children || []).map(child => ({
    ...child, parent_id: parent.module_id, label: parent.name + " / " + child.name,
  }))]);

  function resetDialogs() {
    request++;
    feedDirty = feedPending = false;
    root.querySelectorAll("dialog").forEach(d => {
      d._closeSeq = (d._closeSeq || 0) + 1;
      d.classList.remove("is-open");
      d.inert = false;
      if (d.open) d.close();
    });
  }

  function selectProject(id) {
    const nextId = id || state.selectedProjectId || state.dashboard?.projects?.[0]?.id || UNASSIGNED;
    if (nextId === projectId) return;
    projectId = nextId;
    lastSig = null;
    revision++;
    resetDialogs();
    renderedProject = null;
    loadingTree = null;
  }

  async function call(op, params = {}) {
    const res = await dispatch("memory." + op, { projectId, ...params });
    if (!res.ok || !res.data?.ok) {
      throw new Error(res.data?.error?.message || res.error?.message || tr("failed"));
    }
    return res.data;
  }

  function toolbar(ids, query) {
    return `<header class="view-head mem-row"><h1>${t("nav.memory")}</h1>
      <select class="input" name="project" aria-label="${tr("project")}">${ids.map(id =>
        option(id, projectName(id), projectId === id)).join("")}</select>
      <form class="mem-row" role="search">
        <input class="input" name="query" type="search" value="${esc(query)}" placeholder="${tr("query")}" aria-label="${tr("query")}">
        <button class="btn btn-secondary btn-xs">${tr("search")}</button>
      </form>${editable() ? button("domain", "+ " + tr("domain")) : ""}</header>`;
  }

  function branch(node) {
    const { module_id: id, name, card_count, starred_count, children = [] } = node;
    return `<div class="mem-branch"><button class="mem-node" data-module="${esc(id)}">
      <strong>${esc(name)}</strong><span class="mem-pill">${card_count}</span>
      ${starred_count ? `<span class="mem-star">★ ${starred_count}</span>` : ""}</button>
      ${children.length ? `<div class="mem-children">${children.map(branch).join("")}</div>` : ""}</div>`;
  }

  function treeHtml() {
    if (!overview.tree.length) return `<p class="mem-guide">${tr("guide")}</p>`;
    return branch({ module_id: "", name: projectName(projectId),
      card_count: overview.stats.totalCards, children: overview.tree });
  }

  async function readTree() {
    const seq = revision;
    const id = ++treeRequest;
    const data = await call("overview", { summarizedOnly: true });
    if (seq !== revision || id !== treeRequest) return false;
    cache.set(projectId, data);
    overview = data;
    nodes = flatten(data.tree);
    return true;
  }

  function refresh() {
    if (!projectId) selectProject();
    if (renderedProject === projectId && root.querySelector(".mem-map")) return refreshLive();
    if (loadingTree && renderedProject === projectId) return loadingTree;
    const seq = revision;
    const query = renderedProject === projectId ? root.querySelector('[name="query"]')?.value || "" : "";
    renderedProject = projectId;
    treePending = false;
    const cached = cache.get(projectId);
    let done = false;
    const task = (async () => {
      try {
        if (cached) {
          overview = cached;
          nodes = flatten(cached.tree);
        } else {
          root.innerHTML = `<p class="mem-loading">${tr("loading")}</p>`;
          if (!await readTree()) return;
        }
        renderedLang = state.lang;
        root.innerHTML = toolbar(overview.projects, query) +
          `<div class="mem-map mem-enter">${treeHtml()}</div><div class="mem-menu" popover></div>
          <dialog class="card mem-dialog mem-timeline" aria-labelledby="mem-heading">
            <header class="card-head"></header>
            <div class="mem-feed" aria-live="polite"></div></dialog>`;
        const tlDialog = root.querySelector(".mem-timeline");
        tlDialog.addEventListener("cancel", event => {
          event.preventDefault();
          leaveTimeline(tlDialog);
        });
        tlDialog.querySelector(".mem-feed").addEventListener("scroll", () => syncHeaderDay(tlDialog), { passive: true });
        if (cached || treePending) refreshLive();
      } catch (err) {
        if (seq !== revision) return;
        const ids = (state.dashboard?.projects || []).map(p => p.id);
        root.innerHTML = toolbar([...new Set([projectId, ...ids, UNASSIGNED])], query) + esc(err.message);
        root.querySelector("form").remove();
        root.querySelector('[data-action="domain"]')?.remove();
      } finally {
        done = true;
        if (loadingTree === task) loadingTree = null;
      }
    })();
    if (!done) loadingTree = task;
    return task;
  }

  async function refreshLive() {
    const map = root.querySelector(".mem-map");
    if (!map || renderedProject !== projectId) {
      treePending = true;
      return;
    }
    if (feedPending || root.querySelector(".mem-timeline.is-open")) timeline(null, null, true);
    const previous = treeHtml();
    const projects = overview.projects;
    try {
      if (!await readTree()) return;
      const next = treeHtml();
      if (next !== previous || renderedLang !== state.lang) map.innerHTML = next;
      if (renderedLang !== state.lang || JSON.stringify(projects) !== JSON.stringify(overview.projects)) {
        root.querySelector(".view-head").outerHTML = toolbar(overview.projects, root.querySelector('[name="query"]').value);
        renderedLang = state.lang;
      }
      const owner = root.querySelector(".mem-owner");
      const current = items?.find(x => cardId(x) === activeCardId);
      if (owner && current) owner.innerHTML = ownerHtml(current);
    } catch (err) {
      console.warn("memory.overview", err);
    }
  }

  function bullets(lines) {
    return lines?.length ? `<ul>${lines.map(s => `<li>${esc(s)}</li>`).join("")}</ul>` : "";
  }

  const cardId = item => JSON.stringify([item.chat_id, item.card_key ?? item.cycle_id]);

  const discussionOf = item => item.hasDiscussionSummary && item.digest.digest.discussion;
  const timestamp = item => `<time>${esc(time(item.occurred_at))}</time>`;

  const FILE_ICON = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><path d="M14 2v6h6"/></svg>';

  function badges(item) {
    const tags = (item.digest.digest.tags || []).map(tag => tag.trim().replace(/^#+\s*/, "")).filter(Boolean);
    return tags.map(tag => `<span class="mem-pill" data-tag="${esc(tag)}">${esc(tag)}</span>`).join("") +
      (item.starred ? '<span class="mem-star">★</span>' : "");
  }

  function fileTooltip(item, hasThinking) {
    const n = item.changed_files?.length || 0;
    const fc = item.file_counts || {};
    const modified = Number(fc.modified || 0);
    const added = Number(fc.added || 0);
    const deleted = Number(fc.deleted || 0);
    const parts = [];
    if (modified > 0) parts.push(tr("filesModified", { n: modified }));
    if (added > 0) parts.push(tr("filesAdded", { n: added }));
    if (deleted > 0) parts.push(tr("filesDeleted", { n: deleted }));
    const filePart = parts.length
      ? parts.join(state.lang === "en" ? ", " : "、")
      : (n > 0 ? tr("filesModified", { n }) : tr("noChangedFiles"));
    return filePart + " · " + tr(hasThinking ? "clickDetailThinking" : "clickDetail");
  }

  function actionPill(item) {
    const n = item.changed_files?.length || 0;
    const hasThinking = Boolean(discussionOf(item));
    const tip = fileTooltip(item, hasThinking);
    const cls = "btn btn-secondary btn-xs mem-detail-btn" + (hasThinking ? " has-thinking" : "");
    return `<button type="button" class="${cls}" data-action="detail" title="${esc(tip)}" aria-label="${esc(tip)}">${FILE_ICON}<span>${n}</span></button>`;
  }

  function card(item, index) {
    const title = esc(item.digest.digest.title);
    const badgeHtml = badges(item);
    return `<article class="mem-card mem-entry" data-index="${index}">
      <div class="mem-row mem-main"><strong title="${title}">${title}</strong>
        ${badgeHtml ? `<span class="mem-row">${badgeHtml}</span>` : ""}</div>
      <div class="mem-row mem-actions">${actionPill(item)}
        <time title="${esc(time(item.occurred_at))}">${esc(hhmm(item.occurred_at))}</time></div></article>`;
  }

  const isSearching = () => Boolean(filter?.query?.trim());

  function groupedListHtml() {
    if (!items.length) return tr("empty");
    if (isSearching()) return items.map((item, i) => card(item, i)).join("");
    const groups = [];
    for (let i = 0; i < items.length; i++) {
      const day = dateOf(items[i].occurred_at) || "—";
      if (!groups.length || groups[groups.length - 1].day !== day) groups.push({ day, html: [] });
      groups[groups.length - 1].html.push(card(items[i], i));
    }
    return groups.map(g => `<section class="mem-day-group">
      <div class="mem-day-sep" data-day="${esc(g.day)}">${esc(g.day)}</div>${g.html.join("")}</section>`).join("");
  }

  function syncHeaderDay(dialog) {
    const badge = dialog?.querySelector(".mem-head-day");
    const feed = dialog?.querySelector(".mem-feed");
    if (!badge || !feed) return;
    const seps = [...feed.querySelectorAll(".mem-day-sep")];
    if (!seps.length) {
      badge.textContent = "";
      badge.hidden = true;
      return;
    }
    const top = feed.getBoundingClientRect().top + 4;
    let active = seps[0].dataset.day;
    for (const sep of seps) {
      if (sep.getBoundingClientRect().top <= top) active = sep.dataset.day;
      else break;
    }
    badge.textContent = active;
    badge.hidden = !active;
  }

  function ownerHtml(item) {
    const assigned = nodes.filter(n => item.module_ids?.includes(n.module_id));
    const parents = new Set(assigned.map(n => n.parent_id));
    const labels = assigned.filter(n => !parents.has(n.module_id)).map(n => n.label || n.name);
    return `<b>${tr("owner")}</b>` + (labels.length ? labels : [tr("noOwner")])
      .map(name => `<span class="mem-pill">${esc(name)}</span>`).join("");
  }

  function page(item, index) {
    const d = item.digest.digest;
    const discussion = discussionOf(item);
    const files = item.changed_files || [];
    return `<article class="mem-card mem-body" data-index="${index}">
      <strong>${esc(d.title)}</strong>
      <div class="mem-row">${view === "detail" ? badges(item) : ""}${timestamp(item)}</div>
      ${view === "thinking" ? `
        <section class="mem-discussion"><b>${tr("discussion")}</b>
          <div>${esc(discussion.summary)}</div>${bullets(discussion.points)}</section>` : `
        <div class="mem-row mem-owner">${ownerHtml(item)}</div>
        ${item.note ? `<strong>${esc(item.note)}</strong>` : ""}
        <section><b>${tr("summary")}</b><div>${esc(d.conclusion)}</div>
          ${d.decisions?.length ? `<b>${tr("decisions")}</b>${bullets(d.decisions)}` : ""}</section>
        ${files.length ? `<div class="mem-row">${files.map(f =>
          `<button class="mem-pill" data-file="${esc(f)}">${esc(f)}</button>`).join("")}</div>` : ""}
        <div class="mem-row">${button("regenerate")}${editable() ? button("assign") : ""}
          ${item.detailTaskId ? button("openDetail") : ""}</div>`}
      </article>`;
  }

  function renderFeed(dialog, target = view, loading = false) {
    const feed = dialog.querySelector(".mem-feed");
    const scroll = feed.scrollTop;
    if (loading) listScroll = 0;
    else if (view === "list") listScroll = scroll;
    const index = target === "list" ? -1 : items.findIndex(x => cardId(x) === activeCardId);
    const item = items[index];
    const discussion = item && discussionOf(item);
    const previous = view;
    view = !item ? "list" : target === "thinking" && discussion ? "thinking" : "detail";
    if (!item) activeCardId = null;
    const heading = item
      ? tr(view === "thinking" ? "discussion" : "detail") + " · " + item.digest.digest.title
      : tr("timeline") + " · " + (listSubject ?? projectName(projectId));
    const shortcut = view === "thinking" ? button("detail", tr("viewDetail")) : button("thinking", tr("viewThinking"));
    dialog.querySelector("header").innerHTML = `<div class="mem-head-title">
      <h2 id="mem-heading" title="${esc(heading)}">${esc(heading)}</h2>
      ${!item ? '<span class="mem-head-day" hidden></span>' : ""}</div>
      ${discussion ? shortcut : ""}
      <button type="button" class="btn btn-ghost btn-xs mem-close-btn" data-action="close" aria-label="${esc(tr("close"))}" data-gb-tip="${esc(tr("close"))}">
        <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><path d="M18 6 6 18M6 6l12 12"/></svg>
      </button>`;
    if (loading) feed.textContent = tr("loading");
    else {
      timelineLang = state.lang;
      const content = item ? page(item, index) : groupedListHtml() + (hasMore ? button("more") : "");
      feed.innerHTML = previous === view ? content : `<div class="mem-feed-enter">${content}</div>`;
    }
    feed.scrollTop = view === "list" ? listScroll : previous === view ? scroll : 0;
    if (!item && !loading) syncHeaderDay(dialog);
  }

  async function locate(target) {
    if (!projectId) selectProject();
    const seq = revision;
    if (renderedProject !== projectId || !root.querySelector(".mem-map")) await refresh();
    if (seq !== revision || !root.querySelector(".mem-timeline")) return;
    let node = target?.moduleId ? nodes.find(n => n.module_id === target.moduleId) : null;
    if (target?.moduleId && !node) {
      await refreshLive();
      if (seq !== revision || !root.querySelector(".mem-timeline")) return;
      node = nodes.find(n => n.module_id === target.moduleId);
    }
    return timeline(node ? { moduleId: node.module_id } : {}, node?.name, false, target);
  }

  function highlightEntry(dialog, index) {
    const el = dialog.querySelector(`.mem-entry[data-index="${index}"]`);
    if (!el) return;
    const reduced = matchMedia("(prefers-reduced-motion: reduce)").matches;
    el.scrollIntoView({ block: "center", behavior: reduced ? "instant" : "smooth" });
    syncHeaderDay(dialog);
    el.classList.add("is-located");
    const clear = () => el.classList.remove("is-located");
    if (reduced) setTimeout(clear, 2200);
    else el.addEventListener("animationend", clear, { once: true });
  }

  async function timeline(params, title, live = false, locateTarget = null) {
    if (live && feedPending) {
      feedDirty = true;
      return;
    }
    feedDirty = false;
    const dialog = root.querySelector(".mem-timeline");
    const id = ++request;
    let timer;
    if (params) {
      dialog._closeSeq = (dialog._closeSeq || 0) + 1;
      dialog.inert = false;
      filter = params;
      lastSig = null;
      items = [];
      offset = 0;
      listSubject = (params.moduleId || params.pathPrefix || params.query) ? title : null;
      timelineLang = null;
      view = "list";
      activeCardId = null;
      listScroll = 0;
      hasMore = false;
    }
    const current = () => id === request && dialog.isConnected && (!live || !dialog.inert);
    if (params) {
      const showLoading = () => {
        if (!current()) return;
        renderFeed(dialog, "list", true);
        showDialog(dialog);
      };
      if (dialog.open) showLoading();
      else {
        const delay = parseFloat(getComputedStyle(dialog).getPropertyValue("--anim-load-delay"));
        timer = setTimeout(showLoading, Number.isFinite(delay) ? delay : 150);
      }
    }
    const feed = dialog.querySelector(".mem-feed");
    feedPending = true;
    try {
      let start = live ? 0 : offset, more;
      const next = live ? [] : items.slice();
      const keys = [locateTarget?.cardKey, locateTarget?.cardId, locateTarget?.turnId].filter(Boolean);
      const matches = item => (keys.includes(item.card_key) || keys.includes(item.cycle_id))
        && (!locateTarget.chatId || !item.chat_id || item.chat_id === locateTarget.chatId);
      let found;
      do {
        const prevStart = start;
        const data = await call("timeline", {
          ...filter, view: "timeline", summarizedOnly: true, groupByCard: true, limit: PAGE, offset: start
        });
        if (!current()) return;
        start = data.nextOffset ?? (start + data.items.length);
        more = data.hasMore ?? (data.items.length === PAGE);
        const batch = data.items.filter(x => x.digest?.status === "ready" && x.digest.digest);
        next.push(...batch);
        if (keys.length) found = batch.find(matches);
        if (start <= prevStart) {
          more = false;
          break;
        }
      } while (more && (keys.length ? !found && start < PAGE * 20
        : start < offset || (live && activeCardId && !next.some(x => cardId(x) === activeCardId))));
      if (!isSearching()) {
        const pinned = x => Number(Boolean(x.starred || x.note));
        next.sort((a, b) => pinned(b) - pinned(a) || b.occurred_at - a.occurred_at);
      }
      const sig = JSON.stringify(next);
      if (live && timelineLang === state.lang && offset > 0 && start === offset && more === hasMore
          && sig === lastSig) return;
      lastSig = sig;
      offset = start;
      hasMore = more;
      items = next;
      if (params) feed.scrollTop = 0;
      renderFeed(dialog);
      if (!dialog.open || !dialog.classList.contains("is-open")) {
        showDialog(dialog);
        syncHeaderDay(dialog);
      }
      if (found) highlightEntry(dialog, items.indexOf(found));
      else if (keys.length && more && start >= PAGE * 20) {
        toast(state.lang === "en" ? "Target entry not found within first 20 pages" : "未在前 20 页记录中找到目标条目");
      }
    } catch (err) {
      if (!current()) return;
      if (live) return console.warn("memory.timeline", err);
      if (offset) toast(err.message, true);
      else {
        renderFeed(dialog, "list");
        feed.textContent = err.message;
        showDialog(dialog);
      }
    } finally {
      clearTimeout(timer);
      if (id === request) {
        feedPending = false;
        if (feedDirty && dialog.open && !dialog.inert) timeline(null, null, true);
      }
    }
  }

  function assignmentFields(item, choices) {
    const selected = new Set(item.module_ids);
    for (const node of choices) {
      if (selected.has(node.module_id)) selected.delete(node.parent_id);
    }
    const names = new Set((item.digest?.digest?.modules || []).map(m =>
      [m.domain?.trim(), m.feature?.trim()].filter(Boolean).join(" / ")).filter(Boolean));
    return `<strong>${tr("assign")}</strong>
      <nav class="mem-row">${choices.map(n => `<button type="button" class="mem-pill" name="match"
        value="${esc(n.module_id)}" aria-pressed="${selected.has(n.module_id)}">${esc(n.label || n.name)}</button>`).join("")}</nav>
      <div class="mem-row">${[...names].map(name => `<button type="button" class="mem-pill" name="suggest"
        value="${esc(name)}">${esc(tr("suggested", { name }))}</button>`).join("")}</div>
      <label>${tr("createFeature")}<input class="input" autofocus></label>`;
  }

  function ask(action, choices, node) {
    const assign = action === "assign", remove = action === "remove";
    if (!assign && choices && !choices.length) {
      toast(tr("noTarget"), true);
      return null;
    }
    const dialog = document.createElement("dialog");
    dialog.className = "card mem-dialog" + (assign ? " mem-assign" : "");
    let content;
    if (assign) content = assignmentFields(node, choices);
    else if (remove) content = `<p>${esc(tr("confirmRemove", { name: node.name }))}</p>`;
    else {
      const field = choices ? `<select class="input" required>${choices.map(n =>
        option(n.module_id, n.label || n.name, false)).join("")}</select>` :
        `<input class="input" required autofocus value="${action === "rename" ? esc(node.name) : ""}">`;
      content = `<label>${tr(action)} ${field}</label>`;
    }
    dialog.innerHTML = `<form>${content}
      <div class="mem-row"><button class="btn btn-primary" type="submit">${tr(remove ? "remove" : "save")}</button>
      ${assign ? `<button type="button" class="btn btn-secondary" name="doc">${tr("docs")}</button>` : ""}
      <button type="button" class="btn btn-secondary" name="cancel" ${remove ? "autofocus" : ""}>${tr("cancel")}</button></div></form>`;
    root.append(dialog);
    return new Promise(resolve => {
      const input = dialog.querySelector(".input");
      const submit = dialog.querySelector('[type="submit"]');
      const selected = () => [...dialog.querySelectorAll('[name="match"][aria-pressed="true"]')].map(b => b.value);
      const names = () => input.value.split(/[,，、]/).map(n => n.trim()).filter(Boolean);
      const validate = () => { submit.disabled = !selected().length && !names().length; };
      if (assign) {
        dialog.oninput = validate;
        validate();
      }
      let result;
      const save = value => {
        result = value;
        closeDialog(dialog, "save");
      };
      dialog.oncancel = event => {
        event.preventDefault();
        closeDialog(dialog);
      };
      dialog.onclick = event => {
        const btn = event.target.closest("button");
        if (!btn) return;
        if (btn.name === "cancel") closeDialog(dialog);
        if (btn.name === "match") {
          btn.setAttribute("aria-pressed", btn.getAttribute("aria-pressed") !== "true");
          validate();
        }
        if (btn.name === "doc") save({ action: "doc" });
        if (btn.name === "suggest") {
          const current = names();
          if (!current.includes(btn.value)) input.value = [...current, btn.value].join(state.lang === "en" ? ", " : "、");
          validate();
          input.focus();
        }
      };
      dialog.onsubmit = event => {
        event.preventDefault();
        if (remove) return save(true);
        if (assign) {
          if (!submit.disabled) save({ action: "set", moduleIds: selected(), names: names() });
          return;
        }
        const name = input.value.trim();
        if (name) save(name);
      };
      dialog.onclose = () => {
        dialog.remove();
        resolve(dialog.returnValue === "save" ? result : null);
      };
      showDialog(dialog);
    });
  }

  async function act(btn) {
    const action = btn.dataset.action;
    const dialog = root.querySelector(".mem-timeline");
    if (action === "close") return leaveTimeline(dialog);
    if (action === "more") return timeline();
    const seq = revision;
    const row = btn.closest(".mem-card");
    if (action === "detail" || action === "thinking") {
      if (row) activeCardId = cardId(items[row.dataset.index]);
      return renderFeed(dialog, action);
    }
    if (row) {
      const item = items[row.dataset.index];
      const key = { cardKey: item.card_key, chatId: item.chat_id };
      if (action === "openDetail") {
        if (!item.detailTaskId) return;
        const result = await api()?.open_task_detail?.(item.detailTaskId);
        if (!result?.ok) toast(result?.error?.message || result?.error || tr("detailFailed"), true);
        return;
      }
      if (action === "assign") {
        const data = await call("overview", { summarizedOnly: false });
        if (seq !== revision || !dialog.classList.contains("is-open") || view !== "detail" ||
            activeCardId !== cardId(item)) return;
        const target = await ask(action, flatten(data.tree), item);
        if (!target || seq !== revision) return;
        await call("card.confirm_module", { ...key, ...target });
      } else {
        await call("card.distill", { ...key, mode: "regenerate", force: true });
      }
      if (seq === revision) await refreshLive();
      return;
    }
    const menu = btn.closest(".mem-menu");
    const moduleId = menu?.dataset.id;
    menu?.hidePopover();
    const node = nodes.find(n => n.module_id === moduleId);
    if (action === "merge") {
      const targetId = await ask(action, nodes.filter(n =>
        n.module_id !== moduleId && n.parent_id === node.parent_id));
      if (!targetId || seq !== revision) return;
      await call("module.merge", { sourceId: moduleId, targetId });
    } else if (action === "remove") {
      if (!await ask(action, null, node) || seq !== revision) return;
      await call("module.remove", { moduleId });
    } else {
      const name = await ask(action, null, node);
      if (!name || seq !== revision) return;
      if (action === "rename") await call("module.rename", { moduleId, name });
      else await call("module.create", { name, parentId: moduleId || null, status: "active" });
    }
    if (seq === revision) await refresh();
  }

  root.addEventListener("contextmenu", event => {
    const id = event.target.closest(".mem-node")?.dataset.module;
    if (!id || !editable()) return;
    const node = nodes.find(n => n.module_id === id);
    if (!node) return;
    event.preventDefault();
    const menu = root.querySelector(".mem-menu");
    menu.dataset.id = id;
    menu.innerHTML = button("rename") + button("merge") + button("remove") +
      (node.parent_id ? "" : button("feature"));
    menu.showPopover();
    menu.style.left = Math.max(0, Math.min(event.clientX, innerWidth - menu.offsetWidth)) + "px";
    menu.style.top = Math.max(0, Math.min(event.clientY, innerHeight - menu.offsetHeight)) + "px";
  });

  root.addEventListener("click", async event => {
    if (event.target.matches(".mem-timeline")) {
      const { left, right, top, bottom } = event.target.getBoundingClientRect();
      if (event.clientX < left || event.clientX > right || event.clientY < top || event.clientY > bottom)
        leaveTimeline(event.target);
      return;
    }
    const btn = event.target.closest("button");
    if (!btn) return;
    const { module: moduleId, file, action } = btn.dataset;
    if (moduleId !== undefined) return timeline(moduleId ? { moduleId } : {}, btn.querySelector("strong").textContent);
    if (file !== undefined) return timeline({ pathPrefix: file, exactPath: true }, file);
    if (!action) return;
    if (action === "detail" || action === "thinking" || action === "close") return act(btn);
    btn.disabled = true;
    try {
      await act(btn);
    } catch (err) {
      toast(err.message, true);
    } finally {
      btn.disabled = false;
    }
  });

  root.addEventListener("submit", event => {
    if (!event.target.matches('[role="search"]')) return;
    event.preventDefault();
    const query = event.target.elements.query.value.trim();
    if (query) timeline({ query }, query);
  });
  root.addEventListener("change", ({ target }) => {
    if (target.name !== "project") return;
    selectProject(target.value);
    refresh();
  });
  return { refresh, refreshLive, selectProject, locate };
}
