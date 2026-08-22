/** 轻量 Markdown → 安全 HTML(覆盖对话常用子集)。 */
export function renderMarkdown(src) {
  const text = String(src || "");
  const blocks = [];
  const fence = /```([\w-]*)\n?([\s\S]*?)```/g;
  let last = 0;
  let m;
  while ((m = fence.exec(text))) {
    if (m.index > last) blocks.push({ type: "text", value: text.slice(last, m.index) });
    blocks.push({ type: "code", lang: m[1] || "", value: m[2].replace(/\n$/, "") });
    last = m.index + m[0].length;
  }
  if (last < text.length) blocks.push({ type: "text", value: text.slice(last) });

  return blocks
    .map((b) => {
      if (b.type === "code") {
        const lang = b.lang ? `<span class="md-lang">${escapeHtml(b.lang)}</span>` : "";
        return (
          `<div class="md-code-wrap">` +
          `<div class="md-code-bar">${lang}<button type="button" class="md-copy">复制</button></div>` +
          `<pre class="md-code"><code>${escapeHtml(b.value)}</code></pre>` +
          `</div>`
        );
      }
      return b.value
        .split(/\n{2,}/)
        .map((para) => {
          const lines = para.split("\n").map((line) => inline(line)).join("<br/>");
          if (/^[-*] /.test(para)) {
            const items = para
              .split("\n")
              .filter((l) => /^[-*] /.test(l))
              .map((l) => `<li>${inline(l.replace(/^[-*] /, ""))}</li>`)
              .join("");
            return `<ul class="md-list">${items}</ul>`;
          }
          if (/^### /.test(para)) return `<h3 class="md-h">${inline(para.slice(4))}</h3>`;
          if (/^## /.test(para)) return `<h2 class="md-h">${inline(para.slice(3))}</h2>`;
          if (/^# /.test(para)) return `<h1 class="md-h">${inline(para.slice(2))}</h1>`;
          return `<p class="md-p">${lines}</p>`;
        })
        .join("");
    })
    .join("");
}

function inline(line) {
  let s = escapeHtml(line);
  s = s.replace(/`([^`]+)`/g, '<code class="md-inline">$1</code>');
  s = s.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
  s = s.replace(
    /\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)/g,
    '<a href="$2" target="_blank" rel="noreferrer">$1</a>'
  );
  s = s.replace(/(https?:\/\/[^\s<]+)/g, '<a href="$1" target="_blank" rel="noreferrer">$1</a>');
  return s;
}

function escapeHtml(s) {
  return String(s)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}
