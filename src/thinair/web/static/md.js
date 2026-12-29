// A small Markdown subset for agent messages: headings, lists, fenced code, `code`, **bold** and
// https links. Plain script, no build step. Builds DOM nodes and only ever sets text, so nothing in
// a message can become HTML. parseMarkdown is pure (tested under Node).
"use strict";

const MD_INLINE = /(`[^`\n]+`)|(\*\*[^*\n]+\*\*)|\[([^\]\n]+)\]\((https:\/\/[^\s)]+)\)/g;

function parseInline(text) {
  const out = [];
  let last = 0;
  for (const m of text.matchAll(MD_INLINE)) {
    if (m.index > last) out.push({ t: "text", text: text.slice(last, m.index) });
    if (m[1]) out.push({ t: "code", text: m[1].slice(1, -1) });
    else if (m[2]) out.push({ t: "strong", text: m[2].slice(2, -2) });
    else out.push({ t: "link", text: m[3], href: m[4] });
    last = m.index + m[0].length;
  }
  if (last < text.length) out.push({ t: "text", text: text.slice(last) });
  return out;
}

function parseMarkdown(source) {
  const blocks = [];
  let para = [];
  let list = null;
  let code = null;
  const flush = () => {
    if (para.length) blocks.push({ t: "p", inline: parseInline(para.join("\n")) });
    para = [];
    list = null;
  };
  for (const line of String(source || "").split(/\r?\n/)) {
    if (code) {
      if (/^\s*```/.test(line)) code = null;
      else code.lines.push(line);
      continue;
    }
    const heading = line.match(/^#{1,6}\s+(.*)$/);
    const item = line.match(/^\s*(?:([-*+])|\d{1,3}[.)])\s+(.*)$/);
    if (/^\s*```/.test(line)) {
      flush();
      code = { t: "pre", lines: [] };
      blocks.push(code);
    } else if (heading) {
      flush();
      blocks.push({ t: "h", inline: parseInline(heading[1]) });
    } else if (item) {
      const ordered = !item[1];
      if (!list || list.ordered !== ordered) {
        flush();
        list = { t: "list", ordered, items: [] };
        blocks.push(list);
      }
      list.items.push(parseInline(item[2]));
    } else if (!line.trim()) {
      flush();
    } else {
      list = null;
      para.push(line);
    }
  }
  flush();
  return blocks;
}

function mdInline(parts) {
  return parts.map((p) => {
    if (p.t === "code") return el("code", { text: p.text });
    if (p.t === "strong") return el("strong", { text: p.text });
    if (p.t === "link") return el("a", { href: p.href, target: "_blank", rel: "noopener noreferrer", text: p.text });
    return p.text;
  });
}

// The message as a <div class="md">.
function markdown(source) {
  const box = el("div", { class: "md" });
  for (const b of parseMarkdown(source)) {
    if (b.t === "pre") box.append(el("pre", { text: b.lines.join("\n") }));
    else if (b.t === "h") box.append(el("h3", {}, ...mdInline(b.inline)));
    else if (b.t === "p") box.append(el("p", {}, ...mdInline(b.inline)));
    else box.append(el(b.ordered ? "ol" : "ul", {}, ...b.items.map((i) => el("li", {}, ...mdInline(i)))));
  }
  return box;
}

if (typeof module !== "undefined") module.exports = { parseMarkdown };
