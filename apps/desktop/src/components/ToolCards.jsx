import { useState } from "react";
import { renderMarkdown } from "../lib/markdown.js";

function summarizeArgs(args) {
  if (!args || typeof args !== "object") return "";
  return String(args.command || args.path || args.query || args.url || args.pattern || "").slice(0, 56);
}

export function ToolRail({ tools, live = false }) {
  const [openIndex, setOpenIndex] = useState(null);
  if (!tools?.length) return null;

  return (
    <div className="tool-block">
      <div className="tool-rail">
        {tools.map((t, i) => {
          const summary = summarizeArgs(t.args) || (t.preview ? t.preview.slice(0, 42) : "");
          const expandable = Boolean(t.output || (t.args && Object.keys(t.args).length));
          const isOpen = openIndex === i;
          return (
            <button
              type="button"
              key={`${t.name}-${t.state || "done"}-${i}`}
              className={`tool-chip ${live ? t.state : "done"} ${isOpen ? "open" : ""}`}
              onClick={() => expandable && setOpenIndex(isOpen ? null : i)}
              title={t.preview || t.name}
            >
              <span className={`tool-dot ${live && t.state === "running" ? "spin" : ""}`} />
              <span>{t.name}</span>
              {summary ? <em className="tool-preview">{summary}{summary.length >= 42 ? "…" : ""}</em> : null}
              {expandable ? <span className="tool-caret">{isOpen ? "▾" : "▸"}</span> : null}
            </button>
          );
        })}
      </div>
      {openIndex !== null && tools[openIndex] ? (
        <div className="tool-detail">
          {tools[openIndex].args && Object.keys(tools[openIndex].args).length ? (
            <div className="tool-detail-sec">
              <div className="tool-detail-label">参数</div>
              <pre>{JSON.stringify(tools[openIndex].args, null, 2)}</pre>
            </div>
          ) : null}
          {tools[openIndex].output ? (
            <div className="tool-detail-sec">
              <div className="tool-detail-label">输出 / 变更</div>
              {tools[openIndex].output.includes("```diff") ? (
                <div className="md" dangerouslySetInnerHTML={{ __html: renderMarkdown(tools[openIndex].output) }} />
              ) : (
                <pre>{tools[openIndex].output}</pre>
              )}
            </div>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}

export function ApprovalList({ approvals, stopping, onResolve }) {
  if (!approvals?.length) return null;
  return approvals.map((a) => (
    <section className="approval" key={a.approvalId} aria-label="操作确认">
      <div className="approval-head">
        <strong>{a.title || (a.kind === "shell" ? "确认终端命令" : "确认文件修改")}</strong>
        <span className="badge">{a.kind === "protected_file" ? "敏感配置" : "需确认"}</span>
      </div>
      <pre>{typeof a.detail === "string" ? a.detail : JSON.stringify(a.detail, null, 2)}</pre>
      <div className="send-group approval-actions">
        <button type="button" className="btn primary" disabled={a.resolving || stopping} onClick={() => onResolve(a.approvalId, true, "once")}>
          {a.resolving ? "提交中…" : "允许一次"}
        </button>
        {a.canAllowSession ? (
          <button type="button" className="btn" disabled={a.resolving || stopping} onClick={() => onResolve(a.approvalId, true, "session")}>
            本会话允许同类
          </button>
        ) : null}
        <button type="button" className="btn" disabled={a.resolving || stopping} onClick={() => onResolve(a.approvalId, false, "once")}>
          拒绝
        </button>
      </div>
    </section>
  ));
}
