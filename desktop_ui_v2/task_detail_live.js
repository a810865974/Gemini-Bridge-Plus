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

  function create({ getTaskId, getRunningJobIds, loadFull, dispatch, applyLive }) {
    let generation = 0;
    let inFlight = null;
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
      inFlight = null;
      clearQueued();
      finalizing.clear();
      settled.clear();
      lastGwDetailAt = 0;
    }

    function loadTask(taskId, { keepSelection = false } = {}) {
      if (!keepSelection) {
        generation++;
        clearQueued();
        finalizing.clear();
        settled.clear();
        lastGwDetailAt = 0;
      }
      const version = generation;
      const isCurrent = () => version === generation;
      const refresh = () => loadFull(keepSelection ? getTaskId() : taskId || getTaskId(), { keepSelection, isCurrent });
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
      if (!groupId || document.hidden || inFlight) return;
      const jobIds = [...new Set([...getRunningJobIds(), ...finalizing])].filter((id) => !settled.has(id));
      if (!jobIds.length) {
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
        let needsDetail = false;
        if (res.data.needsFullRefresh) {
          for (const id of jobIds) {
            const job = byId.get(id);
            if (job?.status === "running" && !job.finishedTs) continue;
            if (!pending.has(id)) settled.add(id);
            if (!finalizing.has(id) || settled.has(id)) needsDetail = true;
          }
        }
        finalizing = pending;
        applyLive(jobs);
        if (!needsDetail && !queuedFull && hasGeminiWebJob(jobs)) {
          const elapsed = performance.now() - lastGwDetailAt;
          if ((!poll && elapsed >= 800) || (poll && elapsed >= 2500)) {
            needsDetail = true;
          }
        }
        if (needsDetail && !queuedFull) {
          lastGwDetailAt = performance.now();
          await loadFull(groupId, { keepSelection: true, isCurrent });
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

  window.taskDetailLive = { create, runningJobIds };
})();
