/** 轻量 Markdown → 安全 HTML(覆盖对话常用子集)。 */
const escapeHtml = (s) =>
  String(s).replace(/[&<>"]/g, (ch) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[ch]));

function inline(line) {
  return escapeHtml(line)
    .replace(/`([^`]+)`/g, '<code class="md-inline">$1</code>')
    .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
    .replace(/\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)/g, '<a href="$2" target="_blank" rel="noreferrer">$1</a>')
    .replace(/(https?:\/\/[^\s<]+)/g, '<a href="$1" target="_blank" rel="noreferrer">$1</a>');
}

function renderText(text) {
  return text.split(/\n{2,}/).map((para) => {
    if (/^[-*] /.test(para)) {
      const items = para.split("\n").filter((l) => /^[-*] /.test(l)).map((l) => `<li>${inline(l.slice(2))}</li>`).join("");
      return `<ul class="md-list">${items}</ul>`;
    }
    const heading = para.match(/^(#{1,3}) (.+)/);
    if (heading) return `<h${heading[1].length} class="md-h">${inline(heading[2])}</h${heading[1].length}>`;
    return `<p class="md-p">${para.split("\n").map(inline).join("<br/>")}</p>`;
  }).join("");
}

export function renderMarkdown(src) {
  const text = String(src || "");
  const out = [];
  const fence = /```([\w-]*)\n?([\s\S]*?)```/g;
  let last = 0;
  for (let m; (m = fence.exec(text)); last = m.index + m[0].length) {
    if (m.index > last) out.push(renderText(text.slice(last, m.index)));
    const lang = m[1] ? `<span class="md-lang">${escapeHtml(m[1])}</span>` : "";
    out.push(
      `<div class="md-code-wrap"><div class="md-code-bar">${lang}<button type="button" class="md-copy">复制</button></div>` +
      `<pre class="md-code"><code>${escapeHtml(m[2].replace(/\n$/, ""))}</code></pre></div>`
    );
  }
  if (last < text.length) out.push(renderText(text.slice(last)));
  return out.join("");
}
