export const OVERLAY_CSS = `
:host {
  all: initial;
  display: block;
  width: 100%;
  font: 13px/1.5 "Google Sans", "Inter", "Noto Sans CJK SC", "PingFang SC", "Microsoft YaHei", system-ui, -apple-system, sans-serif;
  color: var(--ink);
  -webkit-font-smoothing: antialiased;
}

@keyframes gb-enter {
  from {
    opacity: 0;
    transform: translateY(5px);
  }
  to {
    opacity: 1;
    transform: translateY(0);
  }
}

@keyframes gb-spin {
  to { transform: rotate(360deg); }
}

@keyframes gb-orbit {
  from { transform: translate(-50%, -50%) rotate(0deg); }
  to { transform: translate(-50%, -50%) rotate(360deg); }
}

.gb-root {
  --bg: #17191f;
  --bg-grad: linear-gradient(180deg, rgba(28, 30, 38, 0.96) 0%, rgba(20, 22, 27, 0.98) 100%);
  --bg-deep: #101217;
  --bg-elev: #22252e;
  --bg-hover: #2b2f3a;
  --border: rgba(255, 255, 255, 0.075);
  --border-strong: rgba(255, 255, 255, 0.145);
  --inner-highlight: inset 0 1px 0 rgba(255, 255, 255, 0.065);
  --ink: #f1f3f8;
  --ink-sec: #b9c0ce;
  --ink-muted: #7f8798;
  --cobalt: #3b71f3;
  --cobalt-grad: linear-gradient(180deg, #4b80ff 0%, #3164e3 100%);
  --cobalt-hover: linear-gradient(180deg, #5a8bff 0%, #3d70f0 100%);
  --cobalt-soft: rgba(75, 128, 255, 0.14);
  --cobalt-soft-grad: linear-gradient(155deg, rgba(75, 128, 255, 0.19) 0%, rgba(51, 103, 232, 0.08) 100%);
  --cobalt-ink: #a4c6ff;
  --ok: #6fd8a0;
  --ok-soft: rgba(111, 216, 160, 0.14);
  --warn: #f5c96e;
  --warn-soft: rgba(245, 201, 110, 0.14);
  --auto: #e6b76c;
  --auto-ink: #f3d299;
  --auto-soft: rgba(230, 183, 108, 0.12);
  --auto-border: rgba(230, 183, 108, 0.30);
  --auto-glow: rgba(230, 183, 108, 0.24);
  --danger: #f48c84;
  --danger-soft: rgba(244, 140, 132, 0.13);
  --danger-soft-grad: linear-gradient(155deg, rgba(238, 96, 86, 0.19) 0%, rgba(217, 48, 37, 0.08) 100%);
  --danger-solid: linear-gradient(180deg, #e5493f 0%, #c92d23 100%);
  --code-accent: #f4cd78;
  --diff-add-bg: rgba(111, 216, 160, 0.11);
  --diff-add-ink: #82e3af;
  --diff-del-bg: rgba(244, 140, 132, 0.12);
  --diff-del-ink: #f89f97;
  --diff-hunk-bg: rgba(138, 180, 248, 0.1);
  --diff-hunk-ink: #a4c6ff;
  --shadow: 0 18px 44px -12px rgba(0, 0, 0, 0.62), 0 2px 8px rgba(0, 0, 0, 0.28);
  --shadow-bar: 0 6px 20px -8px rgba(0, 0, 0, 0.45);
  --mono: "JetBrains Mono", "Roboto Mono", ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;

  color: var(--ink);
  width: 100%;
  box-sizing: border-box;
}

.gb-root[data-theme="light"] {
  --bg: #ffffff;
  --bg-grad: linear-gradient(180deg, #ffffff 0%, #f9fafd 100%);
  --bg-deep: #f3f6fb;
  --bg-elev: #ebf0f8;
  --bg-hover: #e1e8f3;
  --border: rgba(15, 23, 42, 0.085);
  --border-strong: rgba(15, 23, 42, 0.16);
  --inner-highlight: inset 0 1px 0 rgba(255, 255, 255, 0.9);
  --ink: #11141c;
  --ink-sec: #485060;
  --ink-muted: #727b8e;
  --cobalt: #3367e8;
  --cobalt-grad: linear-gradient(180deg, #4276f5 0%, #2a5cd9 100%);
  --cobalt-hover: linear-gradient(180deg, #4f81fa 0%, #3466e5 100%);
  --cobalt-soft: rgba(51, 103, 232, 0.1);
  --cobalt-soft-grad: linear-gradient(155deg, rgba(51, 103, 232, 0.12) 0%, rgba(51, 103, 232, 0.04) 100%);
  --cobalt-ink: #1f4ec7;
  --ok: #1d7a4a;
  --ok-soft: rgba(29, 122, 74, 0.11);
  --warn: #9f5900;
  --warn-soft: rgba(217, 130, 14, 0.13);
  --auto: #9c6a18;
  --auto-ink: #7d530e;
  --auto-soft: rgba(168, 114, 24, 0.10);
  --auto-border: rgba(168, 114, 24, 0.28);
  --auto-glow: rgba(168, 114, 24, 0.18);
  --danger: #c6352e;
  --danger-soft: rgba(198, 53, 46, 0.1);
  --danger-soft-grad: linear-gradient(155deg, rgba(217, 48, 37, 0.12) 0%, rgba(217, 48, 37, 0.04) 100%);
  --danger-solid: linear-gradient(180deg, #df3f35 0%, #c1281e 100%);
  --code-accent: #8f4f00;
  --diff-add-bg: rgba(29, 122, 74, 0.1);
  --diff-add-ink: #17603b;
  --diff-del-bg: rgba(198, 53, 46, 0.1);
  --diff-del-ink: #a5241e;
  --diff-hunk-bg: rgba(51, 103, 232, 0.08);
  --diff-hunk-ink: #2758d4;
  --shadow: 0 14px 36px -10px rgba(15, 23, 42, 0.15), 0 2px 8px rgba(15, 23, 42, 0.06);
  --shadow-bar: 0 4px 14px -6px rgba(15, 23, 42, 0.1);
}

*, *::before, *::after { box-sizing: border-box; }
button, select, input { font: inherit; color: inherit; }
button { cursor: pointer; }
button:disabled { cursor: not-allowed; opacity: 0.42; }
:focus-visible { outline: 2px solid var(--cobalt); outline-offset: 2px; }

.gb-stack {
  width: 100%;
  display: flex;
  flex-direction: column;
  gap: 9px;
}

.gb-stack > * {
  pointer-events: auto;
}

/* ========================================================
 * 1. 精致待审批卡（钴蓝 / 珊瑚红流光旋转光晕 + 丝滑边框）
 * ======================================================== */
.gb-approval {
  --orbit-dur: 5.6s;
  --orbit-grad: conic-gradient(
    from 0deg,
    rgba(62, 118, 255, 0.14) 0deg,
    rgba(62, 118, 255, 0.16) 195deg,
    rgba(59, 113, 243, 0.56) 248deg,
    rgba(104, 162, 255, 0.88) 286deg,
    rgba(168, 208, 255, 0.98) 312deg,
    rgba(68, 126, 255, 0.62) 338deg,
    rgba(62, 118, 255, 0.14) 360deg
  );
  position: relative;
  isolation: isolate;
  border-radius: 18px;
  padding: 1.5px;
  box-shadow: var(--shadow);
}

.gb-approval[data-animate="true"] {
  animation: gb-enter 160ms cubic-bezier(0.2, 0.85, 0.25, 1);
}

.gb-approval[data-status="running"] {
  --orbit-dur: 3.4s;
}

.gb-approval[data-risk="high"] {
  --orbit-grad: conic-gradient(
    from 0deg,
    rgba(235, 92, 82, 0.14) 0deg,
    rgba(235, 92, 82, 0.16) 195deg,
    rgba(229, 73, 63, 0.58) 248deg,
    rgba(244, 128, 118, 0.88) 286deg,
    rgba(255, 184, 176, 0.96) 312deg,
    rgba(235, 92, 82, 0.62) 338deg,
    rgba(235, 92, 82, 0.14) 360deg
  );
}

.gb-approval-halo,
.gb-approval-ring {
  position: absolute;
  pointer-events: none;
  overflow: hidden;
}

.gb-approval-halo {
  inset: -2px;
  border-radius: 20px;
  filter: blur(10px);
  opacity: 0.48;
  z-index: -2;
}

.gb-root[data-theme="light"] .gb-approval-halo {
  opacity: 0.34;
}

.gb-approval-ring {
  inset: 0;
  border-radius: 18px;
  z-index: -1;
}

.gb-approval-orbit {
  position: absolute;
  left: 50%;
  top: 50%;
  width: 150%;
  min-width: 960px;
  min-height: 960px;
  aspect-ratio: 1;
  background: var(--orbit-grad);
  transform: translate(-50%, -50%) rotate(0deg);
  animation: gb-orbit var(--orbit-dur) linear infinite;
  will-change: transform;
}

.gb-approval-body {
  position: relative;
  border-radius: 16.5px;
  background: var(--bg);
  padding: 13px 15px;
}

@media (prefers-reduced-motion: reduce) {
  .gb-approval-orbit {
    animation: none;
    background: color-mix(in srgb, var(--cobalt) 42%, transparent);
  }
  .gb-approval[data-risk="high"] .gb-approval-orbit {
    background: color-mix(in srgb, var(--danger) 46%, transparent);
  }
}

.gb-apr-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  margin-bottom: 9px;
}

.gb-apr-title-wrap {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.gb-icon-badge {
  width: 24px;
  height: 24px;
  border-radius: 8px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex: none;
  background: var(--cobalt-soft);
  color: var(--cobalt-ink);
}
.gb-icon-badge[data-tone="auto"] { background: var(--auto-soft); color: var(--auto-ink); }
.gb-icon-badge[data-tone="danger"] { background: var(--danger-soft); color: var(--danger); }
.gb-icon-badge[data-tone="neutral"] { background: var(--bg-elev); color: var(--ink-sec); }

.gb-apr-title {
  margin: 0;
  font-size: 13.5px;
  font-weight: 560;
  letter-spacing: -0.01em;
  color: var(--ink);
  min-width: 0;
}

.gb-apr-right {
  display: flex;
  align-items: center;
  gap: 3px;
  flex: none;
}

.gb-pager {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  padding: 1px 4px;
  border-radius: 999px;
  background: var(--bg-elev);
  border: 1px solid var(--border);
  margin-right: 2px;
}

.gb-pager-num {
  font-size: 11px;
  font-variant-numeric: tabular-nums;
  color: var(--ink-sec);
  padding: 0 2px;
}

.gb-mini-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 24px;
  height: 24px;
  padding: 0;
  border: 0;
  border-radius: 999px;
  background: transparent;
  color: var(--ink-muted);
  transition: background-color 0.14s ease, color 0.14s ease;
}
.gb-mini-btn:hover:not(:disabled) { background: var(--bg-elev); color: var(--ink); }

.gb-chip {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 2px 8px;
  border-radius: 999px;
  font-size: 11px;
  font-weight: 560;
  background: var(--bg-elev);
  color: var(--ink-sec);
  white-space: nowrap;
}
.gb-chip[data-tone="cobalt"] { background: var(--cobalt-soft); color: var(--cobalt-ink); }
.gb-chip[data-tone="ok"] { background: var(--ok-soft); color: var(--ok); }
.gb-chip[data-tone="warn"] { background: var(--warn-soft); color: var(--warn); }
.gb-chip[data-tone="auto"] { background: var(--auto-soft); color: var(--auto-ink); }
.gb-chip[data-tone="danger"] { background: var(--danger-soft); color: var(--danger); }

.gb-chip-dot {
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background: currentColor;
  flex: none;
}

.gb-cmd-box {
  position: relative;
  background: var(--bg-deep);
  border: 1px solid var(--border);
  border-left: 2.5px solid color-mix(in srgb, var(--cobalt) 70%, transparent);
  border-radius: 11px;
  padding: 8px 12px;
  margin-bottom: 10px;
}
.gb-approval[data-risk="high"] .gb-cmd-box {
  border-left-color: color-mix(in srgb, var(--danger) 75%, transparent);
}

.gb-cmd-path {
  font-family: var(--mono);
  font-size: 12px;
  font-weight: 500;
  color: var(--code-accent);
  overflow-wrap: anywhere;
  line-height: 1.45;
}

.gb-cmd-code {
  display: flex;
  align-items: baseline;
  gap: 7px;
  font-family: var(--mono);
  font-size: 12.5px;
  font-weight: 520;
  color: var(--ink);
  overflow-wrap: anywhere;
  white-space: pre-wrap;
  line-height: 1.5;
}
.gb-cmd-prompt {
  color: var(--cobalt-ink);
  font-weight: 650;
  user-select: none;
  flex: none;
}
.gb-approval[data-risk="high"] .gb-cmd-prompt {
  color: var(--danger);
}
.gb-cmd-cwd {
  margin-top: 4px;
  font-family: var(--mono);
  font-size: 11px;
  color: var(--ink-muted);
  overflow-wrap: anywhere;
}

.gb-cmd-impact {
  margin: 4px 0 0;
  font-size: 12px;
  color: var(--ink-sec);
  line-height: 1.45;
  overflow-wrap: anywhere;
}

.gb-diff-box {
  margin-bottom: 10px;
  border-radius: 11px;
  overflow: hidden;
  background: var(--bg-deep);
  border: 1px solid var(--border);
}

.gb-diff-pre {
  margin: 0;
  padding: 7px 0;
  max-height: 164px;
  overflow: auto;
  font-family: var(--mono);
  font-size: 11px;
  line-height: 1.5;
  tab-size: 2;
  scrollbar-width: thin;
}

.gb-diff-line { display: block; padding: 0 11px; white-space: pre; }
.gb-diff-line[data-kind="add"] { background: var(--diff-add-bg); color: var(--diff-add-ink); }
.gb-diff-line[data-kind="del"] { background: var(--diff-del-bg); color: var(--diff-del-ink); }
.gb-diff-line[data-kind="hunk"] { background: var(--diff-hunk-bg); color: var(--diff-hunk-ink); }

.gb-apr-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
}

.gb-apr-left {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.gb-apr-actions {
  display: flex;
  align-items: center;
  gap: 7px;
  margin-left: auto;
}

.gb-chev {
  transition: transform 0.16s ease;
  flex: none;
}
.gb-chev[data-open="true"] { transform: rotate(90deg); }

.gb-link-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  height: 28px;
  padding: 0 10px;
  border: 1px solid var(--border);
  border-radius: 999px;
  background: rgba(255, 255, 255, 0.02);
  color: var(--ink-sec);
  font-size: 11.5px;
  font-weight: 500;
  transition: background-color 0.14s ease, border-color 0.14s ease, color 0.14s ease;
}
.gb-link-btn:hover { background: var(--bg-elev); border-color: var(--border-strong); color: var(--ink); }

.gb-btn-primary,
.gb-btn-tonal,
.gb-btn-danger,
.gb-btn-danger-solid,
.gb-btn-ghost {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 5px;
  height: 30px;
  border-radius: 999px;
  font-size: 12.5px;
  line-height: 1;
  transition: transform 0.1s ease, filter 0.15s ease, background-color 0.15s ease, border-color 0.15s ease, box-shadow 0.15s ease;
}
.gb-btn-primary:active:not(:disabled),
.gb-btn-tonal:active:not(:disabled),
.gb-btn-danger:active:not(:disabled),
.gb-btn-danger-solid:active:not(:disabled) {
  transform: scale(0.975);
}

.gb-btn-primary {
  padding: 0 16px;
  border: 0;
  background: var(--cobalt-grad);
  color: #ffffff;
  font-weight: 580;
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.22), 0 4px 12px -4px rgba(51, 103, 232, 0.55);
}
.gb-btn-primary:hover:not(:disabled) {
  background: var(--cobalt-hover);
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.28), 0 6px 16px -4px rgba(51, 103, 232, 0.65);
}

.gb-btn-tonal {
  padding: 0 14px;
  border: 1px solid var(--border-strong);
  background: var(--bg-elev);
  color: var(--ink);
  font-weight: 520;
}
.gb-btn-tonal:hover:not(:disabled) { background: var(--bg-hover); border-color: rgba(255, 255, 255, 0.22); }

/* 极简分裂放行按钮：左半直接放行，右半小箭头切换「允许同类」↔「允许所有命令」 */
.gb-split-wrap {
  position: relative;
  display: inline-flex;
  align-items: center;
}
.gb-split-btn {
  display: inline-flex;
  align-items: stretch;
  height: 30px;
  border-radius: 999px;
  border: 1px solid var(--border-strong);
  background: var(--bg-elev);
  overflow: hidden;
  transition: border-color 0.15s ease, background-color 0.15s ease;
}
.gb-split-btn:hover {
  border-color: rgba(255, 255, 255, 0.24);
}
.gb-root[data-theme="light"] .gb-split-btn:hover {
  border-color: rgba(18, 22, 31, 0.24);
}
.gb-split-main,
.gb-split-caret {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border: 0;
  background: transparent;
  color: var(--ink);
  font-size: 12.5px;
  line-height: 1;
  transition: background-color 0.14s ease, color 0.14s ease;
}
.gb-split-main {
  padding: 0 10px 0 13px;
  font-weight: 520;
  white-space: nowrap;
}
.gb-split-caret {
  width: 26px;
  padding: 0 2px 0 0;
  border-left: 1px solid var(--border);
  color: var(--ink-sec);
}
.gb-split-main:hover:not(:disabled),
.gb-split-caret:hover:not(:disabled),
.gb-split-caret[aria-expanded="true"] {
  background: var(--bg-hover);
  color: var(--ink);
}
.gb-split-caret svg {
  transition: transform 0.16s ease;
  transform: rotate(90deg);
}
.gb-split-caret[aria-expanded="true"] svg {
  transform: rotate(-90deg);
}
.gb-split-menu {
  position: absolute;
  bottom: calc(100% + 7px);
  right: 0;
  min-width: 204px;
  padding: 5px;
  border-radius: 13px;
  background: var(--bg);
  border: 1px solid var(--border-strong);
  box-shadow: 0 14px 32px rgba(0, 0, 0, 0.44), 0 0 0 1px rgba(255, 255, 255, 0.04);
  display: flex;
  flex-direction: column;
  gap: 2px;
  z-index: 40;
  animation: gb-enter 0.14s ease both;
}
.gb-root[data-theme="light"] .gb-split-menu {
  box-shadow: 0 12px 28px rgba(18, 22, 31, 0.16);
}
.gb-split-opt {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 10px;
  width: 100%;
  padding: 7px 9px;
  border: 0;
  border-radius: 9px;
  background: transparent;
  color: var(--ink);
  text-align: left;
  transition: background-color 0.12s ease;
}
.gb-split-opt:hover {
  background: var(--bg-elev);
}
.gb-split-opt[aria-checked="true"] {
  background: var(--cobalt-soft);
}
.gb-split-opt-body {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}
.gb-split-opt-title {
  font-size: 12px;
  font-weight: 560;
  color: var(--ink);
}
.gb-split-opt[aria-checked="true"] .gb-split-opt-title {
  color: var(--cobalt-ink);
}
.gb-split-opt-hint {
  font-size: 10.5px;
  color: var(--ink-muted);
  line-height: 1.35;
}
.gb-split-check {
  font-size: 11px;
  color: var(--cobalt-ink);
  font-weight: 650;
  padding-top: 1px;
  flex: none;
}

/* 设置抽屉内已放行同类命令前缀小标签 */
.gb-prefix-bar {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 5px;
  padding: 2px 0 6px;
}
.gb-prefix-label {
  font-size: 11px;
  color: var(--ink-muted);
}
.gb-prefix-chip {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 2px 7px 2px 8px;
  border-radius: 999px;
  background: var(--cobalt-soft);
  color: var(--cobalt-ink);
  font-family: var(--mono);
  font-size: 11px;
  line-height: 1.3;
}
.gb-prefix-del {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 14px;
  height: 14px;
  padding: 0;
  border: 0;
  border-radius: 50%;
  background: transparent;
  color: inherit;
  font-size: 12px;
  line-height: 1;
  opacity: 0.72;
}
.gb-prefix-del:hover:not(:disabled) {
  opacity: 1;
  background: rgba(255, 255, 255, 0.14);
}

.gb-btn-danger {
  padding: 0 14px;
  border: 1px solid color-mix(in srgb, var(--danger) 24%, transparent);
  background: var(--danger-soft);
  color: var(--danger);
  font-weight: 560;
}
.gb-btn-danger:hover:not(:disabled) {
  background: color-mix(in srgb, var(--danger) 22%, transparent);
  border-color: color-mix(in srgb, var(--danger) 42%, transparent);
}

.gb-btn-danger-solid {
  padding: 0 18px;
  border: 0;
  background: var(--danger-solid);
  color: #ffffff;
  font-weight: 580;
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.2), 0 4px 14px -4px rgba(217, 48, 37, 0.55);
}
.gb-btn-danger-solid:hover:not(:disabled) { filter: brightness(1.08); }
.gb-btn-danger-solid:disabled { box-shadow: none; }

.gb-btn-ghost {
  padding: 0 12px;
  border: 0;
  background: transparent;
  color: var(--ink-muted);
  font-size: 12px;
  font-weight: 500;
}
.gb-btn-ghost:hover:not(:disabled) { background: var(--bg-elev); color: var(--ink); }

.gb-running-inline {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  height: 30px;
  padding: 0 4px;
  color: var(--ink-sec);
  font-size: 12.5px;
  font-weight: 500;
}

.gb-spinner {
  width: 14px;
  height: 14px;
  border-radius: 50%;
  border: 1.75px solid var(--border-strong);
  border-top-color: var(--ink);
  animation: gb-spin 0.78s linear infinite;
  flex: none;
}

@media (prefers-reduced-motion: reduce) {
  .gb-spinner { animation: none; }
}

/* ========================================================
 * 2. 轻量弹出抽屉（权限设置 / 最近记录）+ 统一勾选确认框
 * ======================================================== */
.gb-drawer {
  background: var(--bg);
  border: 1px solid var(--border-strong);
  border-radius: 18px;
  box-shadow:
    0 0 26px -8px rgba(75, 128, 255, 0.18),
    var(--shadow);
  overflow: visible;
  display: flex;
  flex-direction: column;
  max-height: var(--gb-top-max-h, 468px);
}

.gb-drawer[data-animate="true"] {
  animation: gb-enter 160ms cubic-bezier(0.2, 0.85, 0.25, 1);
}

.gb-drawer-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 10px 14px 10px 15px;
  border-bottom: 1px solid var(--border);
}

.gb-drawer-title {
  font-size: 13px;
  font-weight: 580;
  letter-spacing: -0.01em;
  color: var(--ink);
  display: flex;
  align-items: center;
  gap: 8px;
}

.gb-drawer-body {
  padding: 14px 15px;
  overflow: auto;
  scrollbar-width: thin;
}

.gb-select-wrap {
  position: relative;
  display: inline-flex;
  align-items: center;
}

.gb-proj-trigger {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  height: 24px;
  padding: 0 9px 0 10px;
  border-radius: 999px;
  border: 1px solid var(--border-strong);
  background: var(--bg-elev);
  color: var(--ink);
  font-size: 11.5px;
  font-weight: 560;
  transition: background-color 0.14s ease, border-color 0.14s ease;
}
.gb-proj-trigger:hover { background: var(--bg-hover); }
.gb-proj-trigger[data-accent="cobalt"] {
  background: var(--cobalt-soft);
  border-color: color-mix(in srgb, var(--cobalt) 42%, var(--border));
  color: var(--cobalt-ink);
}
.gb-proj-trigger[data-accent="cobalt"]:hover {
  background: color-mix(in srgb, var(--cobalt) 22%, transparent);
}

.gb-proj-menu {
  position: absolute;
  top: calc(100% + 6px);
  left: 0;
  min-width: 212px;
  max-width: 300px;
  padding: 4px;
  border-radius: 12px;
  background: var(--bg);
  border: 1px solid var(--border-strong);
  box-shadow: var(--inner-highlight), var(--shadow);
  z-index: 40;
  display: flex;
  flex-direction: column;
  gap: 2px;
  animation: gb-enter 120ms cubic-bezier(0.2, 0.85, 0.25, 1);
}

.gb-proj-row {
  display: flex;
  align-items: center;
  gap: 4px;
  width: 100%;
}

.gb-proj-row > .gb-proj-item {
  flex: 1;
  min-width: 0;
}

.gb-proj-del-btn {
  flex: none;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 24px;
  height: 24px;
  padding: 0;
  border: 0;
  border-radius: 7px;
  background: transparent;
  color: var(--ink-muted);
  opacity: 0.68;
  transition: background-color 0.12s ease, color 0.12s ease, opacity 0.12s ease;
}
.gb-proj-row:hover .gb-proj-del-btn,
.gb-proj-del-btn:focus-visible {
  opacity: 1;
}
.gb-proj-del-btn:hover:not(:disabled) {
  background: var(--danger-soft);
  color: var(--danger);
  opacity: 1;
}
.gb-proj-del-btn:disabled {
  opacity: 0.38;
  cursor: wait;
}

.gb-proj-confirm-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  width: 100%;
  padding: 5px 8px;
  border-radius: 8px;
  background: var(--danger-soft);
  border: 1px solid color-mix(in srgb, var(--danger) 28%, transparent);
}
.gb-proj-confirm-text {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 11px;
  font-weight: 560;
  color: var(--danger);
}
.gb-proj-confirm-acts {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  flex: none;
}
.gb-proj-confirm-ok,
.gb-proj-confirm-cancel {
  height: 22px;
  padding: 0 7px;
  border-radius: 6px;
  font-size: 11px;
  font-weight: 560;
  line-height: 1;
}
.gb-proj-confirm-ok {
  border: 0;
  background: var(--danger-solid);
  color: #fff;
}
.gb-proj-confirm-ok:hover:not(:disabled) { filter: brightness(1.08); }
.gb-proj-confirm-ok:disabled { opacity: 0.55; cursor: wait; }
.gb-proj-confirm-cancel {
  border: 1px solid var(--border-strong);
  background: var(--bg-elev);
  color: var(--ink-sec);
}
.gb-proj-confirm-cancel:hover:not(:disabled) {
  background: var(--bg-hover);
  color: var(--ink);
}

.gb-proj-item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  width: 100%;
  padding: 6px 10px;
  border: 0;
  border-radius: 8px;
  background: transparent;
  color: var(--ink-sec);
  font-size: 12px;
  font-weight: 500;
  text-align: left;
  transition: background-color 0.12s ease, color 0.12s ease;
}
.gb-proj-item:hover { background: var(--bg-elev); color: var(--ink); }
.gb-proj-item[aria-selected="true"] {
  background: var(--cobalt-soft);
  color: var(--cobalt-ink);
  font-weight: 580;
}
.gb-proj-item-main {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  overflow: hidden;
}
.gb-proj-item-name {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.gb-proj-default {
  flex: none;
  padding: 1px 5px;
  border-radius: 999px;
  background: var(--bg-elev);
  border: 1px solid var(--border);
  font-size: 10px;
  font-weight: 550;
  color: var(--ink-muted);
}
.gb-proj-sep {
  height: 1px;
  margin: 3px 6px;
  background: var(--border);
}
.gb-proj-add {
  color: var(--cobalt-ink);
  font-weight: 560;
  justify-content: flex-start;
  gap: 6px;
}
.gb-proj-add:hover {
  background: var(--cobalt-soft);
  color: var(--cobalt-ink);
}

.gb-select {
  padding: 4px 10px;
  border-radius: 999px;
  border: 1px solid var(--border-strong);
  background: var(--bg-elev);
  color: var(--ink);
  font-size: 11.5px;
  font-weight: 550;
  cursor: pointer;
}
.gb-select option { background: var(--bg); color: var(--ink); }

.gb-mode-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
  margin-bottom: 10px;
}
@media (max-width: 520px) {
  .gb-mode-grid { grid-template-columns: 1fr; }
}

.gb-mode-card {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 6px;
  padding: 12px 13px;
  border-radius: 14px;
  border: 1px solid var(--border);
  background: var(--bg-deep);
  text-align: left;
  transition: border-color 0.16s ease, background-color 0.16s ease, transform 0.14s ease, box-shadow 0.16s ease;
}
.gb-mode-card:hover:not(:disabled) {
  background: var(--bg-elev);
  border-color: var(--border-strong);
  transform: translateY(-1px);
}
.gb-mode-card[aria-checked="true"] {
  background: var(--cobalt-soft);
  border-color: color-mix(in srgb, var(--cobalt) 52%, transparent);
  box-shadow: 0 0 18px -6px rgba(59, 113, 243, 0.34);
}
.gb-mode-card[data-auto="true"][aria-checked="true"] {
  background: var(--auto-soft);
  border-color: color-mix(in srgb, var(--auto) 48%, transparent);
  box-shadow: 0 0 18px -6px var(--auto-glow);
}
.gb-mode-card[data-danger="true"][aria-checked="true"] {
  background: var(--danger-soft);
  border-color: color-mix(in srgb, var(--danger) 50%, transparent);
  box-shadow: 0 0 18px -6px rgba(229, 73, 63, 0.32);
}

.gb-mode-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  width: 100%;
}

.gb-mode-title {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  font-size: 13px;
  font-weight: 580;
  color: var(--ink);
}
.gb-mode-desc {
  font-size: 11.5px;
  color: var(--ink-muted);
  line-height: 1.48;
}
.gb-mode-card[aria-checked="true"] .gb-mode-desc { color: var(--ink-sec); }

.gb-custom-summary {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 8px 12px;
  margin-bottom: 10px;
  border-radius: 11px;
  background: var(--bg-deep);
  border: 1px solid var(--border-strong);
  font-size: 12px;
  color: var(--ink-sec);
  line-height: 1.45;
}
.gb-custom-summary[data-elevated="true"] {
  background: var(--auto-soft);
  border-color: var(--auto-border);
  color: var(--auto-ink);
}

/* 摘要区单行开关：自动跳过网页权限确认 */
.gb-switch-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 10px 13px;
  margin-bottom: 10px;
  border-radius: 13px;
  background: var(--bg-deep);
  border: 1px solid var(--border);
  transition: border-color 0.15s ease;
}
.gb-switch-row[data-on="true"] {
  border-color: color-mix(in srgb, var(--cobalt) 36%, var(--border));
}

.gb-switch-left {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
}

.gb-switch-info { min-width: 0; }
.gb-switch-title { font-size: 12.5px; font-weight: 540; color: var(--ink); }

.gb-risk-tip {
  padding: 10px 12px;
  border-radius: 11px;
  background: color-mix(in srgb, var(--cobalt) 10%, var(--bg-elev));
  border: 1px solid color-mix(in srgb, var(--cobalt) 22%, var(--border));
  color: var(--ink);
  font-size: 12px;
  line-height: 1.55;
}
.gb-risk-tip strong {
  display: block;
  margin-bottom: 3px;
  font-size: 12px;
  font-weight: 600;
  color: var(--cobalt-ink);
}
.gb-risk-tip p {
  margin: 0;
  color: var(--ink);
}

.gb-risk-warning {
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 12px;
  line-height: 1.6;
  color: var(--ink-muted);
}
.gb-risk-warning strong {
  display: block;
  font-size: 12px;
  font-weight: 600;
  color: var(--danger);
}
.gb-risk-warning p {
  margin: 0;
}
.gb-risk-warning a {
  color: var(--cobalt-ink);
  font-weight: 500;
  text-decoration: none;
  white-space: nowrap;
}
.gb-risk-warning a:hover {
  text-decoration: underline;
}

.gb-toggle-pill {
  position: relative;
  width: 40px;
  height: 22px;
  flex: none;
  border-radius: 999px;
  border: 1px solid var(--border-strong);
  background: var(--bg-elev);
  padding: 0;
  transition: background-color 0.18s ease, border-color 0.18s ease, box-shadow 0.18s ease;
}
.gb-toggle-pill::after {
  content: "";
  position: absolute;
  top: 2px;
  left: 2px;
  width: 16px;
  height: 16px;
  border-radius: 50%;
  background: var(--ink-muted);
  box-shadow: 0 1px 3px rgba(0, 0, 0, 0.35);
  transition: transform 0.2s cubic-bezier(0.22, 1, 0.36, 1), background-color 0.18s ease;
}
.gb-toggle-pill[aria-checked="true"] {
  background: var(--cobalt-grad);
  border-color: transparent;
  box-shadow: 0 0 0 3px color-mix(in srgb, var(--cobalt) 18%, transparent);
}
.gb-toggle-pill[aria-checked="true"]::after {
  transform: translateX(18px);
  background: #ffffff;
}

/* 统一风险勾选确认盒（精致暗黑自定义复选框 + 均匀柔红光晕，未勾选不可点确认） */
.gb-risk-confirm {
  background: var(--bg-deep);
  border: 1px solid color-mix(in srgb, var(--danger) 44%, var(--border));
  border-radius: 14px;
  padding: 15px 16px;
  box-shadow: 0 0 22px -6px rgba(229, 73, 63, 0.24);
  display: flex;
  flex-direction: column;
  gap: 12px;
  animation: gb-enter 150ms cubic-bezier(0.2, 0.85, 0.25, 1);
}

.gb-risk-head {
  display: flex;
  align-items: center;
  gap: 9px;
}

.gb-risk-title {
  margin: 0;
  font-size: 13.5px;
  font-weight: 600;
  letter-spacing: -0.01em;
  color: var(--danger);
}

.gb-risk-msg {
  margin: 0;
  font-size: 13px;
  color: var(--ink);
  line-height: 1.58;
}

.gb-risk-check {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 10px 12px;
  border-radius: 11px;
  background: var(--bg);
  border: 1px solid var(--border);
  font-size: 12.5px;
  color: var(--ink-sec);
  cursor: pointer;
  user-select: none;
  transition: border-color 0.15s ease, background-color 0.15s ease, color 0.15s ease;
}
.gb-risk-check:hover {
  border-color: var(--border-strong);
  color: var(--ink);
}
.gb-risk-check[data-checked="true"] {
  border-color: color-mix(in srgb, var(--danger) 48%, transparent);
  background: color-mix(in srgb, var(--danger) 8%, var(--bg));
  color: var(--ink);
}

.gb-risk-check input[type="checkbox"] {
  appearance: none;
  -webkit-appearance: none;
  position: relative;
  width: 17px;
  height: 17px;
  margin: 0;
  flex: none;
  border-radius: 5px;
  border: 1.5px solid var(--border-strong);
  background: var(--bg-deep);
  cursor: pointer;
  transition: background-color 0.14s ease, border-color 0.14s ease, box-shadow 0.14s ease;
}
.gb-risk-check:hover input[type="checkbox"] {
  border-color: color-mix(in srgb, var(--danger) 65%, var(--border-strong));
}
.gb-risk-check input[type="checkbox"]:checked {
  border-color: #df3f35;
  background: #df3f35;
  box-shadow: 0 0 0 3px rgba(223, 63, 53, 0.2);
}
.gb-risk-check input[type="checkbox"]:checked::after {
  content: "";
  position: absolute;
  left: 5px;
  top: 2px;
  width: 4.5px;
  height: 8.5px;
  border: solid #ffffff;
  border-width: 0 2px 2px 0;
  transform: rotate(42deg);
}

.gb-risk-foot {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 8px;
}

/* 添加工作区表单 & 空状态卡片 */
.gb-empty-box {
  background: var(--bg-deep);
  border: 1px solid var(--border);
  border-radius: 14px;
  padding: 18px 16px;
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 8px;
}
.gb-empty-title {
  font-size: 13.5px;
  font-weight: 600;
  color: var(--ink);
}
.gb-empty-sub {
  margin: 0 0 4px;
  font-size: 12px;
  color: var(--ink-muted);
  line-height: 1.55;
}

.gb-ws-box {
  background: var(--bg-deep);
  border: 1px solid color-mix(in srgb, var(--cobalt) 36%, var(--border));
  border-radius: 14px;
  padding: 15px 16px;
  display: flex;
  flex-direction: column;
  gap: 11px;
  animation: gb-enter 150ms cubic-bezier(0.2, 0.85, 0.25, 1);
}
.gb-ws-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
.gb-ws-head-main {
  display: flex;
  align-items: center;
  gap: 9px;
}
.gb-ws-title {
  margin: 0;
  font-size: 13.5px;
  font-weight: 600;
  letter-spacing: -0.01em;
  color: var(--ink);
}
.gb-ws-hint {
  margin: 0;
  font-size: 11.5px;
  color: var(--ink-muted);
  line-height: 1.48;
}
.gb-ws-field {
  display: flex;
  flex-direction: column;
  gap: 5px;
}
.gb-ws-label {
  font-size: 11.5px;
  font-weight: 560;
  color: var(--ink-sec);
}
.gb-ws-input {
  width: 100%;
  box-sizing: border-box;
  height: 34px;
  padding: 0 11px;
  border-radius: 9px;
  border: 1px solid var(--border-strong);
  background: var(--bg);
  color: var(--ink);
  font: 12.5px/1.4 var(--mono);
  outline: none;
  transition: border-color 0.14s ease, box-shadow 0.14s ease;
}
.gb-ws-input::placeholder {
  color: var(--ink-muted);
  font-family: inherit;
}
.gb-ws-input:focus {
  border-color: var(--cobalt);
  box-shadow: 0 0 0 3px var(--cobalt-soft);
}
.gb-ws-input:disabled {
  opacity: 0.6;
  cursor: not-allowed;
}
.gb-ws-check {
  display: flex;
  align-items: center;
  gap: 9px;
  padding: 8px 11px;
  border-radius: 10px;
  background: var(--bg);
  border: 1px solid var(--border);
  font-size: 12px;
  color: var(--ink-sec);
  cursor: pointer;
  user-select: none;
  transition: border-color 0.14s ease, background-color 0.14s ease, color 0.14s ease;
}
.gb-ws-check:hover {
  border-color: var(--border-strong);
  color: var(--ink);
}
.gb-ws-check[data-checked="true"] {
  border-color: color-mix(in srgb, var(--cobalt) 46%, transparent);
  background: color-mix(in srgb, var(--cobalt) 8%, var(--bg));
  color: var(--ink);
}
.gb-ws-check input[type="checkbox"] {
  appearance: none;
  -webkit-appearance: none;
  position: relative;
  width: 16px;
  height: 16px;
  margin: 0;
  flex: none;
  border-radius: 5px;
  border: 1.5px solid var(--border-strong);
  background: var(--bg-deep);
  cursor: pointer;
  transition: background-color 0.14s ease, border-color 0.14s ease, box-shadow 0.14s ease;
}
.gb-ws-check input[type="checkbox"]:checked {
  border-color: var(--cobalt);
  background: var(--cobalt);
  box-shadow: 0 0 0 3px var(--cobalt-soft);
}
.gb-ws-check input[type="checkbox"]:checked::after {
  content: "";
  position: absolute;
  left: 4.5px;
  top: 1.5px;
  width: 4px;
  height: 8px;
  border: solid #ffffff;
  border-width: 0 2px 2px 0;
  transform: rotate(42deg);
}
.gb-ws-error {
  padding: 8px 10px;
  border-radius: 9px;
  background: var(--danger-soft);
  border: 1px solid color-mix(in srgb, var(--danger) 35%, transparent);
  color: var(--danger);
  font-size: 12px;
  line-height: 1.48;
}
.gb-ws-foot {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 8px;
}

.gb-more-toggle {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 4px 8px 4px 4px;
  border: 0;
  border-radius: 999px;
  background: transparent;
  color: var(--ink-muted);
  font-size: 12px;
  font-weight: 500;
  transition: color 0.14s ease, background-color 0.14s ease;
}
.gb-more-toggle:hover { color: var(--ink); background: var(--bg-elev); }

.gb-advanced-wrap {
  margin-top: 10px;
  padding-top: 11px;
  border-top: 1px solid var(--border);
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.gb-perm-cols {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
}
@media (max-width: 620px) {
  .gb-perm-cols { grid-template-columns: 1fr; }
}

.gb-box {
  background: var(--bg-deep);
  border: 1px solid var(--border);
  border-radius: 13px;
  padding: 11px 13px;
}
.gb-box-danger { border-color: color-mix(in srgb, var(--danger) 30%, var(--border)); }

.gb-box-title {
  margin: 0 0 8px;
  font-size: 11.5px;
  font-weight: 600;
  color: var(--ink-muted);
}
.gb-box-danger .gb-box-title { color: var(--danger); }

.gb-prow {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 6px 0;
}
.gb-prow + .gb-prow { border-top: 1px solid var(--border); }
.gb-prow-info { min-width: 0; }
.gb-prow-name { font-size: 12.5px; font-weight: 520; color: var(--ink); }
.gb-prow-sub { font-size: 11px; color: var(--ink-muted); line-height: 1.35; }
.gb-prow-sub.warn { color: var(--danger); }

.gb-tri {
  display: inline-grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 2px;
  padding: 2px;
  border-radius: 999px;
  background: var(--bg);
  border: 1px solid var(--border);
  flex: none;
}

.gb-tri-btn {
  padding: 3px 8px;
  border: 0;
  border-radius: 999px;
  background: transparent;
  color: var(--ink-muted);
  font-size: 11px;
  font-weight: 500;
  transition: background-color 0.14s ease, color 0.14s ease;
}
.gb-tri-btn:hover:not(:disabled) { color: var(--ink); }
.gb-tri-btn[aria-checked="true"][data-v="allow"] { background: var(--ok-soft); color: var(--ok); font-weight: 600; }
.gb-tri-btn[aria-checked="true"][data-v="ask"] { background: var(--cobalt-soft); color: var(--cobalt-ink); font-weight: 600; }
.gb-tri-btn[aria-checked="true"][data-v="deny"] { background: var(--danger-soft); color: var(--danger); font-weight: 600; }

.gb-perm-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
}

.gb-list-row {
  background: var(--bg-deep);
  border: 1px solid var(--border);
  border-radius: 12px;
  padding: 10px 12px;
  margin-bottom: 8px;
}
.gb-list-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 3px;
}
.gb-log-details { margin-top: 6px; padding-top: 6px; border-top: 1px solid var(--border); }
.gb-log-details summary { cursor: pointer; font-size: 11.5px; color: var(--cobalt-ink); }
.gb-log-pre {
  margin: 6px 0 0;
  padding: 7px 9px;
  border-radius: 9px;
  background: var(--bg);
  border: 1px solid var(--border);
  font-family: var(--mono);
  font-size: 11px;
  max-height: 130px;
  overflow: auto;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.gb-empty {
  text-align: center;
  padding: 20px 12px;
  color: var(--ink-muted);
  font-size: 12.5px;
}

/* ========================================================
 * 3. 输入框下方精致浮岛单行控制条 + 同款旋转流光光晕（调用 MCP 时亮起）
 * ======================================================== */
.gb-bar-shell {
  --bar-orbit-dur: 3.4s;
  --bar-orbit-grad: conic-gradient(
    from 0deg,
    rgba(62, 118, 255, 0.14) 0deg,
    rgba(62, 118, 255, 0.16) 195deg,
    rgba(59, 113, 243, 0.56) 248deg,
    rgba(104, 162, 255, 0.88) 286deg,
    rgba(168, 208, 255, 0.98) 312deg,
    rgba(68, 126, 255, 0.62) 338deg,
    rgba(62, 118, 255, 0.14) 360deg
  );
  position: relative;
  isolation: isolate;
  width: 100%;
  border-radius: 999px;
  padding: 1.5px;
}

.gb-bar-shell[data-call-mode="pending"] {
  --bar-orbit-dur: 5.6s;
}

.gb-bar-shell[data-risk="high"] {
  --bar-orbit-grad: conic-gradient(
    from 0deg,
    rgba(235, 92, 82, 0.14) 0deg,
    rgba(235, 92, 82, 0.16) 195deg,
    rgba(229, 73, 63, 0.58) 248deg,
    rgba(244, 128, 118, 0.88) 286deg,
    rgba(255, 184, 176, 0.96) 312deg,
    rgba(235, 92, 82, 0.62) 338deg,
    rgba(235, 92, 82, 0.14) 360deg
  );
}

.gb-bar-halo,
.gb-bar-ring {
  --glow-op: 1;
  position: absolute;
  pointer-events: none;
  overflow: hidden;
  border-radius: 999px;
  opacity: var(--glow-op);
}

.gb-bar-halo {
  --glow-op: 0.54;
  inset: -2px;
  filter: blur(10px);
  z-index: -2;
}

.gb-root[data-theme="light"] .gb-bar-halo {
  --glow-op: 0.36;
}

.gb-bar-ring {
  inset: 0;
  z-index: -1;
}

.gb-bar-shell[data-glow="on"] .gb-bar-halo,
.gb-bar-shell[data-glow="on"] .gb-bar-ring {
  animation: gb-bar-glow-in 340ms ease-out both;
}

.gb-bar-shell[data-glow="fading"] .gb-bar-halo,
.gb-bar-shell[data-glow="fading"] .gb-bar-ring {
  animation: gb-bar-glow-out 1100ms cubic-bezier(0.22, 1, 0.36, 1) forwards;
}

/* 上方弹出卡片时，下方灵动岛/控制条光晕暂停旋转，转为柔和对称的静止光环 */
.gb-bar-shell[data-glow-paused="true"] .gb-bar-orbit {
  left: 0;
  top: 0;
  width: 100%;
  height: 100%;
  min-width: 0;
  min-height: 0;
  aspect-ratio: auto;
  transform: none;
  animation: none;
  background: linear-gradient(
    90deg,
    rgba(62, 118, 255, 0.24) 0%,
    rgba(104, 162, 255, 0.68) 32%,
    rgba(168, 208, 255, 0.84) 50%,
    rgba(104, 162, 255, 0.68) 68%,
    rgba(62, 118, 255, 0.24) 100%
  );
}
.gb-bar-shell[data-glow-paused="true"][data-risk="high"] .gb-bar-orbit {
  background: linear-gradient(
    90deg,
    rgba(235, 92, 82, 0.24) 0%,
    rgba(244, 128, 118, 0.68) 32%,
    rgba(255, 184, 176, 0.84) 50%,
    rgba(244, 128, 118, 0.68) 68%,
    rgba(235, 92, 82, 0.24) 100%
  );
}
.gb-bar-shell[data-glow-paused="true"] .gb-bar-halo {
  --glow-op: 0.34;
}
.gb-bar-shell[data-glow-paused="true"] .gb-bar-live-dot {
  animation: none;
}
.gb-root[data-theme="light"] .gb-bar-shell[data-glow-paused="true"] .gb-bar-halo {
  --glow-op: 0.22;
}

.gb-bar-orbit {
  position: absolute;
  left: 50%;
  top: 50%;
  width: 150%;
  min-width: 960px;
  min-height: 960px;
  aspect-ratio: 1;
  background: var(--bar-orbit-grad);
  transform: translate(-50%, -50%) rotate(0deg);
  animation: gb-orbit var(--bar-orbit-dur) linear infinite;
  will-change: transform;
}

@keyframes gb-bar-glow-in {
  from { opacity: 0; }
  to { opacity: var(--glow-op, 1); }
}

@keyframes gb-bar-glow-out {
  from { opacity: var(--glow-op, 1); }
  to { opacity: 0; }
}

@keyframes gb-bar-border-return {
  from { border-color: transparent; }
  to { border-color: var(--border-strong); }
}

@keyframes gb-bar-island-border-return {
  from { border-color: transparent; }
  to { border-color: var(--island-border, rgba(255, 255, 255, 0.26)); }
}

@keyframes gb-live-pulse {
  0% { box-shadow: 0 0 0 0 rgba(104, 162, 255, 0.65); }
  70% { box-shadow: 0 0 0 5px rgba(104, 162, 255, 0); }
  100% { box-shadow: 0 0 0 0 rgba(104, 162, 255, 0); }
}

@media (prefers-reduced-motion: reduce) {
  .gb-bar-orbit {
    animation: none;
    background: color-mix(in srgb, var(--cobalt) 44%, transparent);
  }
  .gb-bar-shell[data-risk="high"] .gb-bar-orbit {
    background: color-mix(in srgb, var(--danger) 48%, transparent);
  }
}

.gb-bar {
  position: relative;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 5px 8px 5px 13px;
  border-radius: 999px;
  background: var(--bg);
  border: 1px solid var(--border-strong);
  box-shadow: 0 0 18px -8px rgba(75, 128, 255, 0.16), var(--shadow-bar);
  font-size: 11.5px;
  color: var(--ink-sec);
  white-space: nowrap;
  overflow: hidden;
  transition: background-color 260ms ease, border-color 720ms ease, box-shadow 780ms ease, padding 260ms ease;
}

/* 旋转光晕亮起时隐藏静态描边，让 1.5px 流动光环无缝充当机身发光边框；熄灭淡出期间柔和接回原边框 */
.gb-bar-shell[data-glow="on"] .gb-bar {
  border-color: transparent;
  box-shadow: none;
}

.gb-bar-shell[data-glow="on"] .gb-bar[data-island="true"] {
  border-color: transparent;
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.08);
}

.gb-bar-shell[data-glow="fading"] .gb-bar {
  animation: gb-bar-border-return 980ms ease both;
}

.gb-bar-shell[data-glow="fading"] .gb-bar[data-island="true"] {
  animation: gb-bar-island-border-return 980ms ease both;
}

.gb-bar-live-group {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 22px;
  border: 0;
  background: transparent;
  max-width: 100%;
  min-width: 0;
  flex: 0 1 auto;
  animation: gb-enter 160ms cubic-bezier(0.2, 0.85, 0.25, 1);
}

.gb-bar-live-group[data-risk="high"] {
  background: transparent;
  border: 0;
}

.gb-bar-live {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  height: 22px;
  padding: 0 2px;
  border-radius: 0;
  background: transparent;
  border: 0;
  color: var(--ink-sec);
  font-size: 11.5px;
  font-weight: 480;
  white-space: nowrap;
  max-width: 100%;
  min-width: 0;
  flex: 0 1 auto;
  overflow: hidden;
  text-overflow: ellipsis;
  animation: gb-enter 160ms cubic-bezier(0.2, 0.85, 0.25, 1);
}

.gb-bar-live-group .gb-bar-live {
  height: 100%;
  border: 0;
  border-radius: 0;
  background: transparent;
  padding: 0 2px;
  animation: none;
}

.gb-bar-live-text {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

@keyframes gb-live-fade-out {
  from {
    opacity: 1;
    transform: translateY(0);
  }
  to {
    opacity: 0;
    transform: translateY(1px);
  }
}

.gb-bar-live[data-fading="true"] {
  animation: gb-live-fade-out 1200ms cubic-bezier(0.22, 1, 0.36, 1) forwards;
}

.gb-bar-live[data-risk="high"] {
  background: transparent;
  border: 0;
  color: var(--danger);
  font-weight: 540;
}

.gb-bar-live-group[data-risk="high"] .gb-bar-live {
  background: transparent;
}

.gb-bar-live-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  flex: none;
  background: var(--cobalt);
  animation: gb-live-pulse 1.5s ease-out infinite;
}

.gb-bar-live[data-risk="high"] .gb-bar-live-dot {
  background: var(--danger);
}

.gb-stop-pill {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 3px;
  height: 20px;
  padding: 0 6px;
  border: 1px solid color-mix(in srgb, var(--danger) 32%, transparent);
  border-radius: 999px;
  background: var(--danger-soft);
  color: var(--danger);
  font-size: 11px;
  font-weight: 580;
  white-space: nowrap;
  flex: none;
  cursor: pointer;
  transition: background-color 0.14s ease, color 0.14s ease, transform 0.1s ease;
}
.gb-stop-pill:hover:not(:disabled) {
  background: color-mix(in srgb, var(--danger) 24%, transparent);
}
.gb-stop-pill:active:not(:disabled) { transform: scale(0.94); }
.gb-stop-pill:disabled { opacity: 0.6; cursor: default; }
.gb-stop-sq {
  width: 6.5px;
  height: 6.5px;
  border-radius: 1.5px;
  background: currentColor;
  flex: none;
}

/* 顶部灵动岛形态（首页停泊）：同节点单结构，紧凑态与展开态通过外框宽 + 内部抽屉区双向对称过渡 */
.gb-bar[data-island="true"] {
  --island-border: rgba(255, 255, 255, 0.26);
  justify-content: flex-start;
  background: #090a0e;
  border-color: var(--island-border);
  padding: 5px 10px 5px 14px;
  gap: 0;
  box-shadow: 0 2px 10px rgba(0, 0, 0, 0.36);
}

.gb-root[data-theme="light"] .gb-bar[data-island="true"] {
  --island-border: rgba(15, 23, 42, 0.24);
  background: #ffffff;
  border-color: var(--island-border);
  box-shadow: 0 2px 8px rgba(15, 23, 42, 0.1);
}

.gb-bar[data-island="true"] .gb-brand-pill {
  gap: 7px;
  margin-right: 0;
  font-size: 12px;
  line-height: 20px;
  flex: none;
}
.gb-bar[data-island="true"] .gb-brand-pill img,
.gb-bar[data-island="true"] .gb-brand-pill svg {
  width: 15px;
  height: 15px;
  flex: none;
}

/* 顶部灵动岛右侧抽屉区：展开时向外滑出显露，收回时留在 DOM 内向内滑回并淡出，绝不瞬间消失 */
.gb-bar[data-island="true"] .gb-island-extra {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  flex: none;
  white-space: nowrap;
  padding-left: 7px;
  opacity: 1;
  transform: translateX(0);
  visibility: visible;
  transition:
    opacity 220ms ease 45ms,
    transform 340ms cubic-bezier(0.22, 1, 0.36, 1),
    visibility 0ms linear 0ms;
}

/* 顶部灵动岛默认收拢态：左右严格对称（左 14px + 图标与名称 + 右 14px），悬停/点击/有活动时双向抽屉展开/收回 */
.gb-bar[data-island="true"][data-island-compact="true"] {
  padding: 5px 14px;
  cursor: pointer;
}
.gb-bar[data-island="true"][data-island-compact="true"]:hover {
  background: #101219;
  border-color: rgba(255, 255, 255, 0.42);
}
.gb-root[data-theme="light"] .gb-bar[data-island="true"][data-island-compact="true"]:hover {
  background: #f8fafd;
  border-color: rgba(15, 23, 42, 0.38);
}
.gb-bar[data-island="true"][data-island-compact="true"] .gb-island-extra {
  opacity: 0;
  transform: translateX(-10px);
  visibility: hidden;
  pointer-events: none;
  transition:
    opacity 210ms ease 25ms,
    transform 300ms cubic-bezier(0.32, 0.94, 0.54, 1),
    visibility 0ms linear 250ms;
}
.gb-bar-btn-text-cap {
  display: inline-block;
  max-width: 148px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.gb-bar[data-island="true"] .gb-bar-btn-text-cap {
  max-width: 164px;
}

/* 返程飞回顶部灵动岛前半程：平滑淡出右侧扩展抽屉，随后自然切回居中紧凑小药丸 */
.gb-bar[data-shuttle-returning="true"] .gb-island-extra,
.gb-bar[data-shuttle-returning="true"] .gb-bar-right,
.gb-bar[data-shuttle-returning="true"] .gb-island-sep,
.gb-bar[data-shuttle-returning="true"] .gb-dot {
  opacity: 0;
  transform: translateX(-8px);
  transition: opacity 150ms ease, transform 200ms ease;
  pointer-events: none;
}

.gb-bar-left {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: nowrap;
  flex: 1 1 auto;
  min-width: 0;
  overflow: visible;
}

.gb-bar-left[data-records-trigger="true"] {
  height: 25px;
  padding: 0 8px 0 5px;
  margin-left: -5px;
  border-radius: 999px;
  cursor: pointer;
  transition: background-color 0.14s ease;
}

.gb-bar-left[data-records-trigger="true"]:hover {
  background: color-mix(in srgb, var(--bg-elev) 72%, transparent);
}

.gb-bar-left[data-records-trigger="true"][data-active="true"] {
  background: var(--bg-elev);
}

.gb-bar-left[data-records-trigger="true"]:hover .gb-bar-live {
  color: var(--ink);
}

.gb-bar-records-hint {
  font-size: 11px;
  font-weight: 450;
  color: var(--ink-muted);
  opacity: 0;
  transition: opacity 0.16s ease;
  pointer-events: none;
  user-select: none;
  white-space: nowrap;
}

.gb-bar-left[data-records-trigger="true"]:hover .gb-bar-records-hint,
.gb-bar-left[data-records-trigger="true"]:focus-visible .gb-bar-records-hint {
  opacity: 0.72;
}

.gb-bar-left[data-records-trigger="true"][data-active="true"] .gb-bar-records-hint {
  opacity: 0.88;
  color: var(--ink-sec);
}

.gb-bar-right {
  display: flex;
  align-items: center;
  gap: 4px;
  flex-wrap: nowrap;
  flex: 0 0 auto;
}

.gb-island-sep {
  display: none;
  width: 1px;
  height: 14px;
  background: var(--border-strong);
  flex: none;
}

.gb-bar[data-island="true"] .gb-island-sep {
  display: inline-block;
}

.gb-brand-pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-weight: 560;
  letter-spacing: -0.01em;
  color: var(--ink);
  margin-right: 2px;
}

.gb-bar-sep {
  width: 1px;
  height: 12px;
  background: var(--border-strong);
  margin: 0 2px;
  flex: none;
}

.gb-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--ink-muted);
  flex: none;
}
.gb-dot[data-s="ready"] {
  background: var(--ok);
  box-shadow: 0 0 0 3px color-mix(in srgb, var(--ok) 20%, transparent);
}
.gb-dot[data-s="calling"] {
  background: var(--cobalt);
  animation: gb-live-pulse 1.5s ease-out infinite;
}
.gb-dot[data-s="calling-paused"] {
  background: var(--cobalt);
  box-shadow: 0 0 0 3px color-mix(in srgb, var(--cobalt) 22%, transparent);
}
.gb-dot[data-s="calling-high"] {
  background: var(--danger);
  box-shadow: 0 0 0 3px color-mix(in srgb, var(--danger) 24%, transparent);
}
.gb-dot[data-s="offline"] { background: var(--warn); }
.gb-dot[data-s="error"] { background: var(--danger); }
.gb-dot[data-absorb="true"] {
  animation: gb-dot-absorb 620ms cubic-bezier(0.22, 1, 0.36, 1) both !important;
}

@keyframes gb-dot-absorb {
  0% {
    transform: scale(1);
    box-shadow: 0 0 0 2px color-mix(in srgb, var(--cobalt) 32%, transparent);
  }
  42% {
    transform: scale(1.65);
    box-shadow: 0 0 12px 3px color-mix(in srgb, var(--cobalt) 72%, transparent);
  }
  100% {
    transform: scale(1);
    box-shadow: 0 0 0 3px color-mix(in srgb, var(--ok) 20%, transparent);
  }
}

.gb-bar-btn {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  height: 25px;
  padding: 0 9px;
  border: 1px solid transparent;
  border-radius: 999px;
  background: transparent;
  color: var(--ink-muted);
  font-size: 11.5px;
  font-weight: 520;
  white-space: nowrap;
  flex: none;
  transition: background-color 0.14s ease, border-color 0.14s ease, color 0.14s ease;
}
.gb-bar-icon-btn {
  padding: 0 6px;
  min-width: 25px;
  justify-content: center;
  gap: 3px;
}
.gb-bar-count {
  display: inline-block;
  font-size: 10.5px;
  font-weight: 620;
  line-height: 1;
  font-variant-numeric: tabular-nums;
}
.gb-bar-count[data-tick="true"] {
  animation: gb-count-step 250ms cubic-bezier(0.22, 1, 0.36, 1) both;
}
@keyframes gb-count-step {
  0% { opacity: 0.35; transform: translateY(-4px) scale(1.22); }
  100% { opacity: 1; transform: translateY(0) scale(1); }
}

/* 激活按钮形态变换：插头旋转融合成小点 -> 变色为绿 -> 展开成对号 */
.gb-bar-btn[data-morphing="true"] {
  animation: gb-act-btn-morph 1150ms cubic-bezier(0.22, 1, 0.36, 1) both;
}
@keyframes gb-act-btn-morph {
  0%, 36% {
    background: var(--cobalt-soft);
    border-color: color-mix(in srgb, var(--cobalt) 30%, transparent);
    color: var(--cobalt-ink);
  }
  64%, 100% {
    background: var(--ok-soft);
    border-color: color-mix(in srgb, var(--ok) 32%, transparent);
    color: var(--ok);
  }
}
.gb-act-morph {
  position: relative;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 13px;
  height: 13px;
}
.gb-act-plug,
.gb-act-check,
.gb-act-dot {
  position: absolute;
  inset: 0;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  pointer-events: none;
}
.gb-act-plug {
  color: var(--cobalt-ink);
  animation: gb-act-plug-spin 1150ms cubic-bezier(0.4, 0, 0.2, 1) both;
}
@keyframes gb-act-plug-spin {
  0% { opacity: 1; transform: rotate(0deg) scale(1); }
  34% { opacity: 0; transform: rotate(240deg) scale(0.12); }
  100% { opacity: 0; transform: rotate(240deg) scale(0); }
}
.gb-act-dot {
  width: 6px;
  height: 6px;
  margin: auto;
  border-radius: 50%;
  background: var(--cobalt);
  box-shadow: 0 0 8px color-mix(in srgb, var(--cobalt) 60%, transparent);
  animation: gb-act-dot-morph 1150ms cubic-bezier(0.22, 1, 0.36, 1) both;
}
@keyframes gb-act-dot-morph {
  0%, 18% { opacity: 0; transform: scale(0.2); background: var(--cobalt); }
  36% {
    opacity: 1;
    transform: scale(1.15);
    background: var(--cobalt);
    box-shadow: 0 0 8px color-mix(in srgb, var(--cobalt) 65%, transparent);
  }
  58% {
    opacity: 1;
    transform: scale(1.3);
    background: var(--ok);
    box-shadow: 0 0 12px color-mix(in srgb, var(--ok) 78%, transparent);
  }
  72%, 100% {
    opacity: 0;
    transform: scale(0.25);
    background: var(--ok);
    box-shadow: 0 0 0 transparent;
  }
}
.gb-act-check {
  color: var(--ok);
  animation: gb-act-check-expand 1150ms cubic-bezier(0.22, 1, 0.36, 1) both;
}
.gb-act-check svg path {
  stroke-dasharray: 28;
  stroke-dashoffset: 28;
  animation: gb-act-check-draw 1150ms cubic-bezier(0.22, 1, 0.36, 1) both;
}
@keyframes gb-act-check-expand {
  0%, 58% { opacity: 0; transform: scale(0.3) rotate(-26deg); }
  82% { opacity: 1; transform: scale(1.12) rotate(4deg); }
  100% { opacity: 1; transform: scale(1) rotate(0deg); }
}
@keyframes gb-act-check-draw {
  0%, 60% { stroke-dashoffset: 28; }
  94%, 100% { stroke-dashoffset: 0; }
}

/* 消息归零粒子飞向最左侧光点层 */
.gb-particle-layer {
  position: absolute;
  inset: 0;
  pointer-events: none;
  overflow: visible;
  z-index: 8;
}
.gb-note-particle {
  position: absolute;
  left: 0;
  top: 0;
  border-radius: 50%;
  background: var(--cobalt);
  box-shadow: 0 0 7px color-mix(in srgb, var(--cobalt) 85%, transparent);
  will-change: transform, opacity;
  animation: gb-particle-fly var(--dur, 580ms) cubic-bezier(0.32, 0.08, 0.24, 1) var(--delay, 0ms) forwards;
}
.gb-note-particle[data-tone="warn"] {
  background: var(--warn);
  box-shadow: 0 0 7px color-mix(in srgb, var(--warn) 85%, transparent);
}
@keyframes gb-particle-fly {
  0% {
    opacity: 0;
    transform: translate3d(var(--sx), var(--sy), 0) scale(0.4);
  }
  18% {
    opacity: 1;
    transform: translate3d(var(--bx), var(--by), 0) scale(1.15);
  }
  62% {
    opacity: 0.95;
    transform: translate3d(var(--mx), var(--my), 0) scale(0.9);
  }
  92% {
    opacity: 0.85;
    transform: translate3d(var(--tx), var(--ty), 0) scale(0.55);
  }
  100% {
    opacity: 0;
    transform: translate3d(var(--tx), var(--ty), 0) scale(0.15);
  }
}

@media (prefers-reduced-motion: reduce) {
  .gb-bar-btn[data-morphing="true"],
  .gb-act-plug,
  .gb-act-dot,
  .gb-act-check,
  .gb-act-check svg path,
  .gb-bar-count[data-tick="true"],
  .gb-dot[data-absorb="true"],
  .gb-note-particle {
    animation: none !important;
  }
}
.gb-bar-btn:hover { background: var(--bg-elev); color: var(--ink); }
.gb-bar-btn[data-active="true"] {
  background: var(--bg-elev);
  border-color: var(--border-strong);
  color: var(--ink);
}
.gb-bar-btn[data-tone="cobalt"] {
  background: var(--cobalt-soft);
  border-color: color-mix(in srgb, var(--cobalt) 26%, transparent);
  color: var(--cobalt-ink);
  font-weight: 580;
}
.gb-bar-btn[data-tone="cobalt"]:hover {
  background: color-mix(in srgb, var(--cobalt) 24%, transparent);
}
.gb-bar-btn[data-tone="warn"] {
  background: var(--warn-soft);
  border-color: color-mix(in srgb, var(--warn) 26%, transparent);
  color: var(--warn);
  font-weight: 560;
}
.gb-bar-btn[data-tone="auto"] {
  background: var(--auto-soft);
  border-color: var(--auto-border);
  color: var(--auto-ink);
  font-weight: 560;
}
.gb-bar-btn[data-tone="auto"]:hover {
  background: color-mix(in srgb, var(--auto) 20%, transparent);
  border-color: color-mix(in srgb, var(--auto) 44%, transparent);
}
.gb-bar-btn[data-tone="danger"] {
  background: var(--danger-soft);
  border-color: color-mix(in srgb, var(--danger) 28%, transparent);
  color: var(--danger);
  font-weight: 560;
}
.gb-bar-btn[data-tone="ok"] {
  background: var(--ok-soft);
  border-color: color-mix(in srgb, var(--ok) 32%, transparent);
  color: var(--ok);
  font-weight: 580;
}

.gb-connector-picker {
  width: 100%;
  max-width: 460px;
  align-self: center;
  padding: 13px 15px;
  border-radius: 16px;
  background: var(--bg-grad);
  border: 1px solid var(--border-strong);
  box-shadow: var(--inner-highlight), var(--shadow);
  display: flex;
  flex-direction: column;
  gap: 10px;
  animation: gb-enter 160ms cubic-bezier(0.2, 0.85, 0.25, 1);
}
.gb-connector-picker-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}
.gb-connector-picker-title {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  font-size: 13px;
  font-weight: 600;
  color: var(--ink);
}
.gb-connector-picker-sub {
  margin: 0;
  font-size: 12px;
  line-height: 1.5;
  color: var(--ink-sec);
}
.gb-connector-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 7px;
}
.gb-connector-chip {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 30px;
  padding: 0 12px;
  border-radius: 999px;
  border: 1px solid color-mix(in srgb, var(--cobalt) 34%, var(--border-strong));
  background: var(--cobalt-soft);
  color: var(--cobalt-ink);
  font-size: 12px;
  font-weight: 560;
  transition: background-color 0.14s ease, border-color 0.14s ease;
}
.gb-connector-chip:hover {
  background: color-mix(in srgb, var(--cobalt) 24%, transparent);
  border-color: color-mix(in srgb, var(--cobalt) 55%, transparent);
}
.gb-connector-inline-form {
  display: flex;
  align-items: center;
  gap: 8px;
}
.gb-connector-inline-form .gb-ws-input {
  flex: 1 1 auto;
  min-width: 0;
}
.gb-connector-inline-form .gb-btn-primary {
  flex: none;
  white-space: nowrap;
}

.gb-toast {
  display: inline-flex;
  align-items: center;
  align-self: center;
  max-width: 100%;
  gap: 6px;
  padding: 7px 13px;
  border-radius: 999px;
  background: var(--bg-elev);
  border: 1px solid var(--border-strong);
  color: var(--ink);
  font-size: 12px;
  font-weight: 500;
  box-shadow: var(--inner-highlight), var(--shadow);
  animation: gb-enter 150ms cubic-bezier(0.2, 0.85, 0.25, 1);
}
.gb-toast[data-tone="ok"] {
  background: color-mix(in srgb, var(--ok) 18%, var(--bg-elev));
  border-color: color-mix(in srgb, var(--ok) 38%, var(--border-strong));
  color: var(--ok);
}
.gb-toast[data-tone="error"] {
  background: var(--danger-solid);
  border-color: transparent;
  color: #ffffff;
}

/* ========================================================
 * 4. 首次未安装 / 服务离线 3 步新手引导卡片
 * ======================================================== */
.gb-setup {
  display: flex;
  flex-direction: column;
  gap: 11px;
}

.gb-setup-intro {
  margin: 0;
  font-size: 12.5px;
  color: var(--ink-sec);
  line-height: 1.55;
}

.gb-setup-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.gb-setup-step {
  background: var(--bg-deep);
  border: 1px solid var(--border);
  border-radius: 12px;
  padding: 9px 11px;
}

.gb-setup-head {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 6px;
}

.gb-setup-num {
  width: 19px;
  height: 19px;
  border-radius: 50%;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  background: var(--cobalt-soft);
  color: var(--cobalt-ink);
  font-size: 11px;
  font-weight: 600;
  flex: none;
}

.gb-setup-title {
  font-size: 12.5px;
  font-weight: 560;
  color: var(--ink);
}

.gb-setup-cmd-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 6px 8px;
  border-radius: 8px;
  background: var(--bg);
  border: 1px solid var(--border);
}

.gb-setup-cmd {
  font-family: var(--mono);
  font-size: 11.5px;
  color: var(--code-accent);
  overflow-wrap: anywhere;
  line-height: 1.4;
}

.gb-copy-btn {
  flex: none;
  height: 24px;
  padding: 0 10px;
  border-radius: 999px;
  border: 1px solid var(--border-strong);
  background: var(--bg-elev);
  color: var(--ink);
  font-size: 11px;
  font-weight: 540;
}
.gb-copy-btn:hover { background: var(--bg-hover); }

.gb-setup-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
}

/* ========================================================
 * 5. 中途插话（owner_notes）抽屉样式
 * ======================================================== */
.gb-notes-wrap {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.gb-notes-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
}

.gb-notes-seg {
  display: inline-flex;
  padding: 2px;
  border-radius: 999px;
  background: var(--bg-deep);
  border: 1px solid var(--border);
  gap: 2px;
}

.gb-notes-seg-btn {
  border: 0;
  background: transparent;
  color: var(--ink-muted);
  border-radius: 999px;
  padding: 3px 10px;
  font-size: 11.5px;
  font-weight: 520;
  cursor: pointer;
  transition: background-color 0.14s ease, color 0.14s ease;
}

.gb-notes-seg-btn[aria-pressed="true"][data-mode="note"] {
  background: var(--cobalt-soft);
  color: var(--cobalt-ink);
  font-weight: 600;
}

.gb-notes-seg-btn[aria-pressed="true"][data-mode="steer"] {
  background: var(--danger-soft);
  color: var(--danger);
  font-weight: 600;
}

.gb-notes-hint {
  margin: 0;
  font-size: 11.5px;
  color: var(--ink-muted);
  line-height: 1.45;
}

.gb-notes-hint[data-mode="steer"] {
  color: var(--danger);
}

.gb-notes-select {
  width: 100%;
  height: 30px;
  padding: 0 9px;
  border-radius: 9px;
  border: 1px solid var(--border-strong);
  background: var(--bg-deep);
  color: var(--ink);
  font: inherit;
  font-size: 12px;
}

.gb-notes-composer {
  display: flex;
  flex-direction: column;
  gap: 7px;
}

.gb-notes-textarea {
  width: 100%;
  box-sizing: border-box;
  min-height: 54px;
  resize: vertical;
  padding: 8px 10px;
  border-radius: 10px;
  border: 1px solid var(--border-strong);
  background: var(--bg-deep);
  color: var(--ink);
  font: inherit;
  font-size: 12.5px;
  line-height: 1.45;
}

.gb-notes-textarea:focus {
  outline: none;
  border-color: var(--cobalt);
}

.gb-notes-actions {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 8px;
}

.gb-notes-list {
  display: flex;
  flex-direction: column;
  gap: 7px;
}

.gb-note-row {
  background: var(--bg-deep);
  border: 1px solid var(--border);
  border-radius: 11px;
  padding: 8px 10px;
  display: flex;
  flex-direction: column;
  gap: 5px;
}

.gb-note-row[data-status="queued"][data-mode="steer"] {
  border-color: color-mix(in srgb, var(--danger) 40%, var(--border));
}

.gb-note-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
}

.gb-note-tags {
  display: inline-flex;
  align-items: center;
  gap: 5px;
}

.gb-note-time {
  font-size: 11px;
  color: var(--ink-muted);
}

.gb-note-text {
  margin: 0;
  font-size: 12.5px;
  color: var(--ink);
  line-height: 1.45;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.gb-note-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.gb-note-meta {
  font-size: 11px;
  color: var(--ink-muted);
  overflow-wrap: anywhere;
}

/* ========================================================
 * 6. 当前会话权限（session.mode）
 * ======================================================== */
.gb-session-box {
  background: var(--bg-deep);
  border: 1px solid var(--border);
  border-radius: 12px;
  padding: 10px 11px;
  margin-bottom: 10px;
  display: flex;
  flex-direction: column;
  gap: 7px;
}

.gb-session-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.gb-session-title {
  margin: 0;
  font-size: 12px;
  font-weight: 600;
  color: var(--ink);
}

.gb-session-seg {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 2px;
  padding: 2px;
  border-radius: 999px;
  background: var(--bg);
  border: 1px solid var(--border);
}

.gb-session-seg-btn {
  border: 0;
  background: transparent;
  color: var(--ink-muted);
  border-radius: 999px;
  padding: 4px 4px;
  font-size: 11px;
  font-weight: 520;
  cursor: pointer;
  transition: background-color 0.14s ease, color 0.14s ease;
}

.gb-session-seg-btn:disabled {
  opacity: 0.45;
  cursor: default;
}

.gb-session-seg-btn[aria-pressed="true"] {
  background: var(--cobalt-soft);
  color: var(--cobalt-ink);
  font-weight: 600;
}

.gb-session-seg-btn[aria-pressed="true"][data-mode="disabled"] {
  background: var(--danger-soft);
  color: var(--danger);
}

.gb-session-hint {
  margin: 0;
  font-size: 11px;
  color: var(--ink-muted);
  line-height: 1.45;
}

/* ========================================================
 * 7. 仓库版本更新提醒（克制角标 + 设置抽屉横幅 + 底部版本行）
 * ======================================================== */
.gb-update-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--cobalt);
  box-shadow: 0 0 0 2px color-mix(in srgb, var(--cobalt) 26%, transparent);
  flex: none;
  margin-left: 1px;
}

.gb-update-banner {
  display: flex;
  flex-direction: column;
  gap: 7px;
  padding: 10px 11px;
  margin-bottom: 10px;
  border-radius: 12px;
  background: var(--cobalt-soft);
  border: 1px solid color-mix(in srgb, var(--cobalt) 30%, transparent);
}

.gb-update-banner-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.gb-update-banner-title {
  margin: 0;
  font-size: 12.5px;
  font-weight: 620;
  color: var(--cobalt-ink);
}

.gb-update-banner-ver {
  font-size: 11px;
  color: var(--ink-muted);
  font-family: var(--mono);
}

.gb-update-banner-sub {
  margin: 0;
  font-size: 11.5px;
  color: var(--ink-sec);
  line-height: 1.45;
}

.gb-update-banner-actions {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.gb-update-link-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  height: 26px;
  padding: 0 11px;
  border-radius: 8px;
  background: var(--cobalt-grad);
  color: #fff;
  font-size: 11.5px;
  font-weight: 580;
  text-decoration: none;
  transition: filter 0.14s ease;
}

.gb-update-link-btn:hover {
  filter: brightness(1.06);
}

.gb-version-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-top: 10px;
  padding-top: 9px;
  border-top: 1px solid var(--border);
  font-size: 11px;
  color: var(--ink-muted);
}

.gb-version-meta {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.gb-version-actions {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  flex: none;
}

.gb-version-link {
  border: 0;
  padding: 0;
  background: transparent;
  color: var(--cobalt-ink);
  font-size: 11px;
  font-weight: 540;
  text-decoration: none;
  cursor: pointer;
}

.gb-version-link:hover:not(:disabled) {
  text-decoration: underline;
}

.gb-version-link:disabled {
  opacity: 0.5;
  cursor: default;
}
`;
