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
    if (st === "created" || st === "new") return t("td.statusNew");
    if (st === "deleted") return t("td.statusDeleted");
    return t("td.statusModified");
  }

  function renderSideBySideTable(entry, { t, esc }) {
    const raw = entry.diff || "";
    if (!raw.trim()) {
      return `<div class="td-empty">${esc(t("td.diffEmpty"))}</div>`;
    }
    const lines = raw.split(/\r?\n/);
    let leftNo = 0;
    let rightNo = 0;
    const rows = [];
    let delBuf = [];
    let addBuf = [];

    const renderCodeCell = (item, kind) => {
      if (!item) return `<td class="sbs-code"></td>`;
      const txt = String(item.text ?? "");
      const isLong = txt.length > 90;
      const cls = kind === "del" ? "sbs-del" : kind === "add" ? "sbs-add" : "";
      const sign = kind === "del" ? `<span class="sbs-sign sbs-sign-del">-</span>` : kind === "add" ? `<span class="sbs-sign sbs-sign-add">+</span>` : `<span class="sbs-sign"></span>`;
      const tipAttr = isLong ? ` title="${esc(txt)}"` : "";
      return `<td class="sbs-code ${cls}"${tipAttr}><div class="sbs-line-inner">${sign}<span class="sbs-line-text${isLong ? " sbs-long" : ""}">${esc(txt)}</span></div></td>`;
    };

    const flushBuf = () => {
      const maxLen = Math.max(delBuf.length, addBuf.length);
      for (let i = 0; i < maxLen; i++) {
        const l = delBuf[i];
        const r = addBuf[i];
        rows.push(
          `<tr>` +
            `<td class="sbs-ln${l ? " sbs-ln-del" : ""}">${l ? l.ln : ""}</td>` +
            renderCodeCell(l, "del") +
            `<td class="sbs-ln${r ? " sbs-ln-add" : ""}">${r ? r.ln : ""}</td>` +
            renderCodeCell(r, "add") +
          `</tr>`
        );
      }
      delBuf = [];
      addBuf = [];
    };

    for (const line of lines) {
      if (line.startsWith("---") || line.startsWith("+++")) continue;
      const hunk = line.match(/^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/);
      if (hunk) {
        flushBuf();
        leftNo = parseInt(hunk[1], 10);
        rightNo = parseInt(hunk[2], 10);
        rows.push(`<tr><td colspan="4" class="sbs-hunk">${esc(line)}</td></tr>`);
        continue;
      }
      if (line.startsWith("-")) {
        delBuf.push({ ln: leftNo++, text: line.slice(1) });
      } else if (line.startsWith("+")) {
        addBuf.push({ ln: rightNo++, text: line.slice(1) });
      } else if (line.startsWith(" ")) {
        flushBuf();
        const ctx = { text: line.slice(1) };
        rows.push(
          `<tr>` +
            `<td class="sbs-ln">${leftNo++}</td>${renderCodeCell(ctx, "ctx")}` +
            `<td class="sbs-ln">${rightNo++}</td>${renderCodeCell(ctx, "ctx")}` +
          `</tr>`
        );
      }
    }
    flushBuf();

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

  window.taskDetailDiff = { countDiffLines, statusLabel, renderSideBySideTable };
})();
