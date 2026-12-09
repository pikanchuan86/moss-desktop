/** 轻量 Markdown → 安全 HTML(支持代码块/Diff 高亮/表格/引用/列表/链接)。 */
const escapeHtml = (s) =>
  String(s).replace(/[&<>"]/g, (ch) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[ch]));

function inline(line) {
  return escapeHtml(line)
    .replace(/`([^`]+)`/g, '<code class="md-inline">$1</code>')
    .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
    .replace(/\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)/g, '<a href="$2" target="_blank" rel="noreferrer">$1</a>')
    .replace(/(^|[\s(])(https?:\/\/[^\s<)]+)/g, '$1<a href="$2" target="_blank" rel="noreferrer">$2</a>');
}

function renderTable(lines) {
  const rows = lines.map((l) => l.trim().replace(/^\||\|$/g, "").split("|").map((c) => c.trim()));
  if (rows.length < 2 || !rows[1].every((c) => /^:?-{2,}:?$/.test(c))) return null;
  const head = rows[0].map((c) => `<th>${inline(c)}</th>`).join("");
  const body = rows.slice(2).map((r) => `<tr>${r.map((c) => `<td>${inline(c)}</td>`).join("")}</tr>`).join("");
  return `<div class="md-table-wrap"><table class="md-table"><thead><tr>${head}</tr></thead><tbody>${body}</tbody></table></div>`;
}

function renderDiffLines(code) {
  return code.split("\n").map((line) => {
    const escaped = escapeHtml(line);
    if (line.startsWith("+") && !line.startsWith("+++")) return `<span class="diff-add">${escaped}</span>`;
    if (line.startsWith("-") && !line.startsWith("---")) return `<span class="diff-del">${escaped}</span>`;
    if (line.startsWith("@@")) return `<span class="diff-hunk">${escaped}</span>`;
    return escaped;
  }).join("\n");
}

function renderText(text) {
  return text.split(/\n{2,}/).map((para) => {
    const trimmed = para.trim();
    if (!trimmed) return "";
    const lines = trimmed.split("\n");
    if (lines.length >= 2 && lines[0].includes("|") && lines[1].includes("-")) {
      const tbl = renderTable(lines);
      if (tbl) return tbl;
    }
    if (lines.every((l) => /^[-*] /.test(l))) {
      return `<ul class="md-list">${lines.map((l) => `<li>${inline(l.slice(2))}</li>`).join("")}</ul>`;
    }
    if (lines.every((l) => /^\d+\.\s+/.test(l))) {
      return `<ol class="md-list">${lines.map((l) => `<li>${inline(l.replace(/^\d+\.\s+/, ""))}</li>`).join("")}</ol>`;
    }
    if (lines.every((l) => /^>\s?/.test(l))) {
      return `<blockquote class="md-quote">${lines.map((l) => inline(l.replace(/^>\s?/, ""))).join("<br/>")}</blockquote>`;
    }
    const heading = trimmed.match(/^(#{1,3}) (.+)/);
    if (heading && lines.length === 1) return `<h${heading[1].length} class="md-h">${inline(heading[2])}</h${heading[1].length}>`;
    return `<p class="md-p">${lines.map(inline).join("<br/>")}</p>`;
  }).join("");
}

export function renderMarkdown(src) {
  const text = String(src || "");
  const out = [];
  const fence = /```([\w-]*)\n?([\s\S]*?)```/g;
  let last = 0;
  for (let m; (m = fence.exec(text)); last = m.index + m[0].length) {
    if (m.index > last) out.push(renderText(text.slice(last, m.index)));
    const langName = m[1] || "";
    const lang = langName ? `<span class="md-lang">${escapeHtml(langName)}</span>` : "";
    const rawCode = m[2].replace(/\n$/, "");
    const body = langName.toLowerCase() === "diff" ? renderDiffLines(rawCode) : escapeHtml(rawCode);
    out.push(
      `<div class="md-code-wrap"><div class="md-code-bar">${lang}<button type="button" class="md-copy">复制</button></div>` +
      `<pre class="md-code"><code>${body}</code></pre></div>`
    );
  }
  if (last < text.length) out.push(renderText(text.slice(last)));
  return out.join("");
}
