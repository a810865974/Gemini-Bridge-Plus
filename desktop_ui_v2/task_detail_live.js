(() => {
  "use strict";

  function runningJobIds(card) {
    if (card?.kind !== "ops") return [];
    const ids = new Set();
    for (const step of card.steps || []) {
      const id = step.jobId || step.jobRef?.jobId;
      const status = step.jobStatus || step.jobRef?.status;
      if (id && status === "running") ids.add(id);
    }
    return [...ids];
  }

  const hasGeminiWebJob = (jobs) =>
    Array.isArray(jobs) && jobs.some((job) => job?.status === "running" && /^(?:gemini_web(?:_\d+)?|copilot_web)$/i.test(String(job.engine || "")));

  function create({ getTaskId, getRunningJobIds, hasLiveFiles = () => false, loadFull, dispatch, applyLive }) {
    let generation = 0;
    let inFlight = null;
    let pendingRefresh = false;
    let lastDetailAt = 0;
    let queuedFull = null;
    let finalizing = new Set();
    const settled = new Set();
    let pushTimer = null;
    let pollTimer = null;
    let lastRefreshAt = 0;
    let lastGwDetailAt = 0;

    function clearPush() {
      clearTimeout(pushTimer);
      pushTimer = null;
    }

    function run(refresh) {
      clearPush();
      lastRefreshAt = performance.now();
      let current;
      current = Promise.resolve().then(refresh).finally(() => {
        if (inFlight !== current) return;
        inFlight = null;
        if (queuedFull) {
          const next = queuedFull;
          queuedFull = null;
          run(next.refresh).then(next.resolve, next.reject);
        } else if (pendingRefresh) {
          pendingRefresh = false;
          refreshVisible();
        }
      });
      inFlight = current;
      return current;
    }

    function clearQueued() {
      if (!queuedFull) return;
      const stale = queuedFull;
      queuedFull = null;
      stale.resolve();
    }

    function reset() {
      clearPush();
      generation++;
      pendingRefresh = false;
      inFlight = null;
      clearQueued();
      finalizing.clear();
      settled.clear();
      lastGwDetailAt = 0;
    }

    function loadTask(taskId, { keepSelection = false } = {}) {
      if (!keepSelection) {
        generation++;
        pendingRefresh = false;
        clearQueued();
        finalizing.clear();
        settled.clear();
        lastGwDetailAt = 0;
      }
      const version = generation;
      const isCurrent = () => version === generation;
      const refresh = () => {
        lastDetailAt = performance.now();
        return loadFull(keepSelection ? getTaskId() : taskId || getTaskId(), { keepSelection, isCurrent, finalizing: finalizing.size > 0 });
      };
      if (!keepSelection || !inFlight) return run(refresh);
      if (queuedFull) {
        return queuedFull.promise;
      }
      const next = { refresh };
      next.promise = new Promise((resolve, reject) => Object.assign(next, { resolve, reject }));
      queuedFull = next;
      return next.promise;
    }

    function refreshVisible(poll = false) {
      const groupId = getTaskId();
      if (!groupId || document.hidden) return;
      if (inFlight) {
        if (!poll) pendingRefresh = true;
        return;
      }
      const jobIds = [...new Set([...getRunningJobIds(), ...finalizing])].filter((id) => !settled.has(id));
      if (!jobIds.length && !hasLiveFiles()) {
        if (!poll || performance.now() - lastRefreshAt >= 10000) {
          return loadTask(groupId, { keepSelection: true });
        }
        return;
      }

      const version = generation;
      const isCurrent = () => version === generation;
      return run(async () => {
        const res = await dispatch("ops.live", { groupId, jobIds });
        if (!isCurrent() || document.hidden || !res.ok || !res.data) return;
        const jobs = res.data.jobs || [];
        const byId = new Map(jobs.map((job) => [job.jobId, job]));
        // A worker can publish its terminal status before saving its checkpoint and usage.
        const pending = new Set(jobs.filter((job) => job.status !== "running" && job.finishedTs === 0)
          .map((job) => job.jobId));
        const hostOnly = !jobIds.length;
        const hostDone = hostOnly && !res.data.filesActive;
        let needsDetail = res.data.filesNeedDetail || (hostOnly &&
          (!res.data.filesActive || performance.now() - lastDetailAt >= (poll ? 4000 : 1000)));
        if (res.data.needsFullRefresh) {
          for (const id of jobIds) {
            const job = byId.get(id);
            if (job?.status === "running" && !job.finishedTs) continue;
            if (!pending.has(id)) settled.add(id);
            if (!finalizing.has(id) || settled.has(id)) needsDetail = true;
          }
        }
        finalizing = pending;
        applyLive(jobs, res.data, pending.size > 0 || hostDone || Boolean(res.data.needsFullRefresh || res.data.filesNeedDetail));
        if (!needsDetail && !queuedFull && hasGeminiWebJob(jobs)) {
          const elapsed = performance.now() - lastGwDetailAt;
          if ((!poll && elapsed >= 800) || (poll && elapsed >= 2500)) {
            needsDetail = true;
          }
        }
        if (needsDetail && !queuedFull) {
          lastDetailAt = lastGwDetailAt = performance.now();
          await loadFull(groupId, { keepSelection: true, isCurrent, finalizing: pending.size > 0 });
        }
      });
    }

    function onStateChanged() {
      if (!getTaskId() || document.hidden || pushTimer !== null) return;
      pushTimer = setTimeout(() => {
        pushTimer = null;
        refreshVisible();
      }, 220);
    }

    function onVisibilityChange() {
      if (document.hidden) clearPush();
      else refreshVisible();
    }

    function start() {
      if (pollTimer !== null) return;
      document.addEventListener("visibilitychange", onVisibilityChange);
      pollTimer = setInterval(() => refreshVisible(true), 1000);
    }

    function stop() {
      if (pollTimer !== null) {
        clearInterval(pollTimer);
        pollTimer = null;
      }
      document.removeEventListener("visibilitychange", onVisibilityChange);
      reset();
    }

    function dispose() {
      stop();
    }

    return { loadTask, onStateChanged, start, stop, dispose, reset };
  }

  function applyLiveFilesPayload(state, payload, handoff, { collectLiveChangedFiles, sameFilePath, mapLiveSelectionToDiffs }) {
    const card = state.card;
    if (!card) return false;
    if (handoff) {
      card.pendingFiles = collectLiveChangedFiles(card);
      if (!card.pendingFiles.length) delete card.pendingFiles;
      return false;
    }
    if (!Array.isArray(payload?.liveChangedFiles)) return false;
    delete card.pendingFiles;
    const changed = JSON.stringify(card.liveChangedFiles) !== JSON.stringify(payload.liveChangedFiles);
    if (changed && !state.diffsLoading) {
      // A restored file must not reappear via a stale checkpoint from the previous detail.
      const removed = (card.liveChangedFiles || []).filter((old) =>
        !payload.liveChangedFiles.some((next) => sameFilePath(old.path, next.path)));
      if (removed.length) {
        const selected = state.diffs[parseInt(state.selectedView.slice(5), 10)];
        state.diffs = state.diffs.filter((d) => !removed.some((old) => sameFilePath(old.path, d.path)));
        if (selected && state.selectedView.startsWith("file:")) {
          const idx = state.diffs.indexOf(selected);
          state.selectedView = idx < 0 ? "overview" : "file:" + idx;
        }
      }
    }
    card.liveChangedFiles = payload.liveChangedFiles;
    card.filesRev = payload.filesRev;
    card.filesActive = payload.filesActive;
    if (changed) {
      if (state.selectedView.startsWith("file:")) {
        const selected = state.diffs[parseInt(state.selectedView.slice(5), 10)];
        const idx = selected ? card.liveChangedFiles.findIndex((f) => sameFilePath(f.path, selected.path)) : -1;
        if (idx >= 0) {
          state.selectedView = "livefile:" + idx;
          state.selectedLivePath = card.liveChangedFiles[idx].path;
        }
      }
      mapLiveSelectionToDiffs();
    }
    return changed;
  }

  window.taskDetailLive = { create, runningJobIds, applyLiveFilesPayload };
})();
