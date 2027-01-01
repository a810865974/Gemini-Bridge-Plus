import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { runInNewContext } from "node:vm";

const window = { GeminiBridgeHud: {} };
const list = { innerHTML: "" };
const document = {
  querySelector: () => null,
  querySelectorAll: () => [],
  getElementById: (id) => id === "hud-ops-list" ? list : null,
};
const source = ["shared_labels", "model_label", "ui_common", "ops_chat", "hud_cards"]
  .map((name) => readFileSync(new URL(`../desktop_ui_v2/${name}.js`, import.meta.url), "utf8"))
  .join("\n");
runInNewContext(source, { window, document });

const blocked = { action: "plan_complete", status: "blocked" };
const ok = { action: "plan_complete", status: "ok" };

test("blocked reminders stay separate from successful calls in both directions", () => {
  const { classifyStepOutcome, displayEntries } = window.opsChat;
  assert.equal(classifyStepOutcome({ outcome: "blocked" }), "blocked");
  assert.equal(classifyStepOutcome({ status: "BLOCKED" }), "blocked");
  assert.equal(window.gbLabels.formatStepStatus("blocked", "zh-CN"), "流程提醒");
  const entries = displayEntries([ok, blocked, blocked, ok]);
  assert.equal(entries.length, 3);
  assert.equal(entries[1].items.length, 2);
});

test("HUD shows a reminder without an error badge or file change", () => {
  const group = { id: "turn", chatId: "chat", steps: [blocked], hasError: false };
  const state = {
    lang: "zh-CN",
    opsGroups: [group],
    opsChatExpansion: new Map(),
    opsCardExpansion: new Map([[group.id, true]]),
  };
  const cards = window.GeminiBridgeHud.createCards({ state, esc: String, t: (key) => key });
  cards.renderOpsGroups();
  assert.match(list.innerHTML, /ℹ️/);
  assert.doesNotMatch(list.innerHTML, /✅|⚠️|hud\.opsFailed|pill warn hud-steps-pill/);
  assert.equal(group.hasError, false);
  assert.equal(cards.hasGroupChanges({ steps: [{ ...blocked, action: "delete_file" }] }), false);
  assert.equal(cards.hasGroupChanges({ steps: [{ ...ok, action: "delete_file" }] }), true);
});
