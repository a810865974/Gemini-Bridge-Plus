(() => {
  "use strict";

  function countDiffLines(diffText) {
    let added = 0;
    let removed = 0;
    for (const line of String(diffText || "").split(/\r?\n/)) {
      if (line.startsWith("+++") || line.startsWith("---")) continue;
      if (line.startsWith("+")) added++;
      else if (line.startsWith("-")) removed++;
    }
    return { added, removed };
  }

  function statusLabel(st, t) {
    const s = String(st || "modified").toLowerCase();
    if (s === "created" || s === "new" || s === "added") return t("td.statusNew");
    if (s === "deleted" || s === "removed") return t("td.statusDeleted");
    return t("td.statusModified");
  }

  function renderDiffStatBar(added, removed) {
    const a = Math.max(0, Number(added) || 0);
    const r = Math.max(0, Number(removed) || 0);
    const total = a + r;
    let green = 0;
    let red = 0;
    if (total > 0 && total <= 5) {
      green = a;
      red = r;
    } else if (total > 5) {
      green = Math.round((a / total) * 5);
      red = 5 - green;
      if (a > 0 && green === 0) {
        green = 1;
        red = 4;
      } else if (r > 0 && red === 0) {
        red = 1;
        green = 4;
      }
    }
    const neutral = Math.max(0, 5 - green - red);
    const squares = [];
    for (let i = 0; i < green; i++) squares.push(`<span class="gh-stat-sq gh-stat-add"></span>`);
    for (let i = 0; i < red; i++) squares.push(`<span class="gh-stat-sq gh-stat-del"></span>`);
    for (let i = 0; i < neutral; i++) squares.push(`<span class="gh-stat-sq gh-stat-neu"></span>`);
    return `<span class="gh-stat-blocks" aria-hidden="true">${squares.join("")}</span>`;
  }

  function tokenizeInline(str) {
    return str.match(/[A-Za-z0-9_]+|\s+|[^\sA-Za-z0-9_]/g) || [];
  }

  function renderMarkedSegments(segments, markCls, esc) {
    let out = "";
    let markedBuf = "";
    const flushMarked = () => {
      if (markedBuf) {
        out += `<mark class="${markCls}">${esc(markedBuf)}</mark>`;
        markedBuf = "";
      }
    };
    for (const seg of segments) {
      if (seg.changed) {
        markedBuf += seg.text;
      } else {
        flushMarked();
        out += esc(seg.text);
      }
    }
    flushMarked();
    return out;
  }

  function computeInlineDiff(oldStr, newStr, esc) {
    const a = String(oldStr ?? "");
    const b = String(newStr ?? "");
    if (a === b) {
      return { oldHtml: esc(a), newHtml: esc(b) };
    }
    const maxLen = Math.max(a.length, b.length);
    if (maxLen === 0) {
      return { oldHtml: "", newHtml: "" };
    }

    let prefix = 0;
    const minLen = Math.min(a.length, b.length);
    while (prefix < minLen && a.charCodeAt(prefix) === b.charCodeAt(prefix)) {
      prefix++;
    }
    let suffix = 0;
    while (
      suffix < minLen - prefix &&
      a.charCodeAt(a.length - 1 - suffix) === b.charCodeAt(b.length - 1 - suffix)
    ) {
      suffix++;
    }

    const oldMid = a.slice(prefix, a.length - suffix);
    const newMid = b.slice(prefix, b.length - suffix);
    const preText = a.slice(0, prefix);
    const sufText = suffix > 0 ? a.slice(a.length - suffix) : "";

    if (!oldMid || !newMid) {
      const unchangedRatio = (prefix + suffix) / maxLen;
      if (unchangedRatio < 0.2) {
        return { oldHtml: esc(a), newHtml: esc(b) };
      }
      return {
        oldHtml: esc(preText) + (oldMid ? `<mark class="diff-hl-del">${esc(oldMid)}</mark>` : "") + esc(sufText),
        newHtml: esc(preText) + (newMid ? `<mark class="diff-hl-add">${esc(newMid)}</mark>` : "") + esc(sufText),
      };
    }

    const oldToks = tokenizeInline(oldMid);
    const newToks = tokenizeInline(newMid);
    const m = oldToks.length;
    const n = newToks.length;

    if (m * n > 25600) {
      const unchangedRatio = (prefix + suffix) / maxLen;
      if (unchangedRatio < 0.25) {
        return { oldHtml: esc(a), newHtml: esc(b) };
      }
      return {
        oldHtml: `${esc(preText)}<mark class="diff-hl-del">${esc(oldMid)}</mark>${esc(sufText)}`,
        newHtml: `${esc(preText)}<mark class="diff-hl-add">${esc(newMid)}</mark>${esc(sufText)}`,
      };
    }

    const cols = n + 1;
    const dp = new Uint16Array((m + 1) * cols);
    for (let i = m - 1; i >= 0; i--) {
      const rowOff = i * cols;
      const nextRowOff = (i + 1) * cols;
      const tokA = oldToks[i];
      for (let j = n - 1; j >= 0; j--) {
        if (tokA === newToks[j]) {
          dp[rowOff + j] = dp[nextRowOff + j + 1] + 1;
        } else {
          const down = dp[nextRowOff + j];
          const right = dp[rowOff + j + 1];
          dp[rowOff + j] = down >= right ? down : right;
        }
      }
    }

    const oldSegs = [];
    const newSegs = [];
    let commonChars = prefix + suffix;
    let i = 0;
    let j = 0;
    while (i < m && j < n) {
      if (oldToks[i] === newToks[j]) {
        oldSegs.push({ text: oldToks[i], changed: false });
        newSegs.push({ text: newToks[j], changed: false });
        commonChars += oldToks[i].length;
        i++;
        j++;
      } else if (dp[(i + 1) * cols + j] >= dp[i * cols + (j + 1)]) {
        oldSegs.push({ text: oldToks[i], changed: true });
        i++;
      } else {
        newSegs.push({ text: newToks[j], changed: true });
        j++;
      }
    }
    while (i < m) {
      oldSegs.push({ text: oldToks[i++], changed: true });
    }
    while (j < n) {
      newSegs.push({ text: newToks[j++], changed: true });
    }

    if (commonChars / maxLen < 0.25) {
      return { oldHtml: esc(a), newHtml: esc(b) };
    }

    return {
      oldHtml: esc(preText) + renderMarkedSegments(oldSegs, "diff-hl-del", esc) + esc(sufText),
      newHtml: esc(preText) + renderMarkedSegments(newSegs, "diff-hl-add", esc) + esc(sufText),
    };
  }

  function inlineSimilarity(a, b) {
    const words = (text) => text.match(/[\p{L}\p{N}_]+/gu)?.filter((word) => /[\p{L}\p{N}]/u.test(word)) || [];
    const left = words(a);
    const right = words(b);
    const counts = new Map();
    for (const word of left) counts.set(word, (counts.get(word) || 0) + 1);
    let common = 0;
    for (const word of right) {
      const count = counts.get(word);
      if (!count) continue;
      common += word.length;
      counts.set(word, count - 1);
    }
    const size = (tokens) => tokens.reduce((sum, word) => sum + word.length, 0);
    return common / (Math.max(size(left), size(right)) || 1);
  }

  function parseDiffOps(raw, esc) {
    const lines = String(raw || "").split(/\r?\n/);
    let leftNo = 0;
    let rightNo = 0;
    const ops = [];
    let delBuf = [];
    let addBuf = [];

    const flushBuf = () => {
      if (!delBuf.length && !addBuf.length) return;
      const pairCount = delBuf.length === 1 && addBuf.length === 1 ? 1 : 0;
      for (let i = 0; i < pairCount; i++) {
        const oldText = delBuf[i].text;
        const newText = addBuf[i].text;
        const oldCore = oldText.trim();
        const newCore = newText.trim();
        if (oldCore === newCore || inlineSimilarity(oldCore, newCore) < 0.60) {
          delBuf[i].html = esc(oldText);
          addBuf[i].html = esc(newText);
          continue;
        }
        const inline = computeInlineDiff(oldCore, newCore, esc);
        inline.oldHtml = esc(oldText.match(/^\s*/)[0]) + inline.oldHtml + esc(oldText.match(/\s*$/)[0]);
        inline.newHtml = esc(newText.match(/^\s*/)[0]) + inline.newHtml + esc(newText.match(/\s*$/)[0]);
        delBuf[i].html = inline.oldHtml;
        addBuf[i].html = inline.newHtml;
      }
      for (let i = pairCount; i < delBuf.length; i++) {
        delBuf[i].html = esc(delBuf[i].text);
      }
      for (let i = pairCount; i < addBuf.length; i++) {
        addBuf[i].html = esc(addBuf[i].text);
      }
      ops.push({ type: "change", dels: delBuf, adds: addBuf });
      delBuf = [];
      addBuf = [];
    };

    for (const line of lines) {
      if (line.startsWith("---") || line.startsWith("+++") || line.startsWith("\\ No newline")) continue;
      const hunk = line.match(/^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/);
      if (hunk) {
        flushBuf();
        leftNo = parseInt(hunk[1], 10);
        rightNo = parseInt(hunk[2], 10);
        ops.push({ type: "hunk", text: line });
        continue;
      }
      if (line.startsWith("-")) {
        delBuf.push({ ln: leftNo++, text: line.slice(1) });
      } else if (line.startsWith("+")) {
        addBuf.push({ ln: rightNo++, text: line.slice(1) });
      } else if (line.startsWith(" ")) {
        flushBuf();
        const text = line.slice(1);
        ops.push({ type: "ctx", leftNo: leftNo++, rightNo: rightNo++, text, html: esc(text) });
      }
    }
    flushBuf();
    return ops;
  }

  function renderUnifiedTable(entry, { t, esc }) {
    const raw = entry.diff || "";
    if (!raw.trim()) {
      return `<div class="td-empty">${esc(t("td.diffEmpty"))}</div>`;
    }
    const ops = parseDiffOps(raw, esc);
    const rows = [];

    for (const op of ops) {
      if (op.type === "hunk") {
        rows.push(
          `<tr class="gh-hunk-row">` +
            `<td colspan="2" class="gh-hunk-gutter" aria-hidden="true">···</td>` +
            `<td colspan="2" class="gh-hunk-code">${esc(op.text)}</td>` +
          `</tr>`
        );
      } else if (op.type === "ctx") {
        rows.push(
          `<tr class="gh-row-ctx">` +
            `<td class="gh-ln">${op.leftNo}</td>` +
            `<td class="gh-ln">${op.rightNo}</td>` +
            `<td class="gh-sign"></td>` +
            `<td class="gh-code">${op.html}</td>` +
          `</tr>`
        );
      } else if (op.type === "change") {
        for (const d of op.dels) {
          rows.push(
            `<tr class="gh-row-del">` +
              `<td class="gh-ln gh-ln-del">${d.ln}</td>` +
              `<td class="gh-ln gh-ln-del"></td>` +
              `<td class="gh-sign gh-sign-del">-</td>` +
              `<td class="gh-code gh-code-del">${d.html}</td>` +
            `</tr>`
          );
        }
        for (const a of op.adds) {
          rows.push(
            `<tr class="gh-row-add">` +
              `<td class="gh-ln gh-ln-add"></td>` +
              `<td class="gh-ln gh-ln-add">${a.ln}</td>` +
              `<td class="gh-sign gh-sign-add">+</td>` +
              `<td class="gh-code gh-code-add">${a.html}</td>` +
            `</tr>`
          );
        }
      }
    }
    return `
      <table class="gh-diff-table">
        <colgroup>
          <col class="gh-col-ln" />
          <col class="gh-col-ln" />
          <col class="gh-col-sign" />
          <col class="gh-col-code" />
        </colgroup>
        <tbody>
          ${rows.join("") || `<tr><td colspan="4" class="muted" style="padding:12px;">${esc(t("td.diffNoText"))}</td></tr>`}
        </tbody>
      </table>
      ${entry.truncated ? `<div class="muted" style="padding:8px 12px;font-size:11.5px;">${esc(t("td.diffTruncated"))}</div>` : ""}
    `;
  }

  function renderSideBySideTable(entry, { t, esc }) {
    const raw = entry.diff || "";
    if (!raw.trim()) {
      return `<div class="td-empty">${esc(t("td.diffEmpty"))}</div>`;
    }
    const ops = parseDiffOps(raw, esc);
    const rows = [];

    const renderCodeCell = (item, kind) => {
      if (!item) return `<td class="sbs-code"></td>`;
      const txt = String(item.text ?? "");
      const html = item.html !== undefined ? item.html : esc(txt);
      const isLong = txt.length > 90;
      const cls = kind === "del" ? "sbs-del" : kind === "add" ? "sbs-add" : "";
      const sign = kind === "del" ? `<span class="sbs-sign sbs-sign-del">-</span>` : kind === "add" ? `<span class="sbs-sign sbs-sign-add">+</span>` : `<span class="sbs-sign"></span>`;
      const tipAttr = isLong ? ` title="${esc(txt)}"` : "";
      return `<td class="sbs-code ${cls}"${tipAttr}><div class="sbs-line-inner">${sign}<span class="sbs-line-text${isLong ? " sbs-long" : ""}">${html}</span></div></td>`;
    };

    for (const op of ops) {
      if (op.type === "hunk") {
        rows.push(`<tr><td colspan="4" class="sbs-hunk">${esc(op.text)}</td></tr>`);
      } else if (op.type === "ctx") {
        const ctx = { text: op.text, html: op.html };
        rows.push(
          `<tr>` +
            `<td class="sbs-ln">${op.leftNo}</td>${renderCodeCell(ctx, "ctx")}` +
            `<td class="sbs-ln">${op.rightNo}</td>${renderCodeCell(ctx, "ctx")}` +
          `</tr>`
        );
      } else if (op.type === "change") {
        const maxLen = Math.max(op.dels.length, op.adds.length);
        for (let i = 0; i < maxLen; i++) {
          const l = op.dels[i];
          const r = op.adds[i];
          rows.push(
            `<tr>` +
              `<td class="sbs-ln${l ? " sbs-ln-del" : ""}">${l ? l.ln : ""}</td>` +
              renderCodeCell(l, "del") +
              `<td class="sbs-ln${r ? " sbs-ln-add" : ""}">${r ? r.ln : ""}</td>` +
              renderCodeCell(r, "add") +
            `</tr>`
          );
        }
      }
    }
    return `
      <table class="sbs-table">
        <thead>
          <tr>
            <th class="sbs-ln">${esc(t("td.diffOld"))}</th>
            <th>${esc(t("td.diffBefore"))}</th>
            <th class="sbs-ln">${esc(t("td.diffNew"))}</th>
            <th>${esc(t("td.diffCurrent"))}</th>
          </tr>
        </thead>
        <tbody>
          ${rows.join("") || `<tr><td colspan="4" class="muted">${esc(t("td.diffNoText"))}</td></tr>`}
        </tbody>
      </table>
      ${entry.truncated ? `<div class="muted" style="padding:8px 12px;font-size:11.5px;">${esc(t("td.diffTruncated"))}</div>` : ""}
    `;
  }

  function renderDiffTable(entry, opts) {
    return opts && opts.mode === "split"
      ? renderSideBySideTable(entry, opts)
      : renderUnifiedTable(entry, opts);
  }

  window.taskDetailDiff = {
    parseDiffOps,
    countDiffLines,
    statusLabel,
    renderDiffStatBar,
    computeInlineDiff,
    renderUnifiedTable,
    renderSideBySideTable,
    renderDiffTable,
  };
})();
