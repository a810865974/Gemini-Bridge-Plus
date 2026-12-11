import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { runInNewContext } from "node:vm";

const source = readFileSync(new URL("../desktop_ui_v2/ops_chat.js", import.meta.url), "utf8");

function createScroller(clientHeight, scrollHeight, top, maxTop, minTop = 0) {
  return {
    clientHeight,
    scrollHeight,
    dataset: {},
    get scrollTop() { return top; },
    set scrollTop(value) { top = Math.max(minTop, Math.min(maxTop, value)); },
    addEventListener() {},
  };
}

function fixture({ innerTop = 99.2, innerMin = 0, outerTop = 50, cardOffset = 20 } = {}) {
  const frames = new Map();
  let frameId = 0;
  let wheel;
  const target = {};
  const inner = createScroller(100, 200, innerTop, 99.2, innerMin);
  const outer = createScroller(400, 800, outerTop, 400);
  inner.contains = (element) => element === target;
  inner.closest = () => card;
  const card = {
    open: true,
    querySelector: () => inner,
    querySelectorAll: () => [],
    addEventListener() {},
    getBoundingClientRect() {
      const top = cardOffset + outerTop - outer.scrollTop;
      return { top, bottom: top + 150, height: 150 };
    },
  };
  Object.assign(outer, {
    clientTop: 0,
    contains: (element) => element === target,
    querySelector: () => card,
    getBoundingClientRect: () => ({ top: 0 }),
    addEventListener(type, handler) { if (type === "wheel") wheel = handler; },
  });
  const window = {
    requestAnimationFrame(callback) {
      frames.set(++frameId, callback);
      return frameId;
    },
    cancelAnimationFrame(id) { frames.delete(id); },
  };
  runInNewContext(source, {
    window,
    document: { elementFromPoint: () => target },
    getComputedStyle: () => ({ paddingTop: "0", paddingBottom: "0" }),
    performance: { now: () => 0 },
  });
  window.opsChat.replaceCard(outer, "task", "");
  return {
    inner,
    outer,
    scroll(deltaY) {
      let prevented = false;
      wheel({ target, deltaMode: 0, deltaX: 0, deltaY, cancelable: true,
        preventDefault() { prevented = true; },
      });
      assert.equal(prevented, true);
      for (let i = 0; i < 32 && frames.size; i++) {
        const callbacks = [...frames.values()];
        frames.clear();
        callbacks.forEach((callback) => callback());
      }
      assert.equal(frames.size, 0, "wheel animation settles");
    },
  };
}

test("downward wheel hands off at Chromium's fractional maximum", () => {
  const { inner, outer, scroll } = fixture({ innerTop: 98.2 });
  scroll(12);
  assert.equal(inner.scrollTop, 99.2);
  assert.equal(outer.scrollTop, 61);
});

test("upward wheel hands off when the inner scroller cannot move", () => {
  const { inner, outer, scroll } = fixture({ innerTop: 0.8, innerMin: 0.8 });
  scroll(-12);
  assert.equal(inner.scrollTop, 0.8);
  assert.equal(outer.scrollTop, 38);
});

test("an upward reveal blocked by the outer edge still scrolls the chat", () => {
  const { inner, outer, scroll } = fixture({ innerTop: 40, outerTop: 0, cardOffset: -10 });
  scroll(-12);
  assert.equal(outer.scrollTop, 0);
  assert.equal(inner.scrollTop, 28);
});

test("a fractional reveal does not steal travel from the chat", () => {
  const { inner, outer, scroll } = fixture({ innerTop: 40, cardOffset: -0.3 });
  scroll(-12);
  assert.equal(outer.scrollTop, 50);
  assert.equal(inner.scrollTop, 28);
});

test("rounding does not cap the inner range below Chromium's actual maximum", () => {
  const { inner, outer, scroll } = fixture();
  inner.scrollHeight = 199;
  scroll(12);
  assert.equal(inner.scrollTop, 99.2);
  assert.equal(outer.scrollTop, 62);
});
