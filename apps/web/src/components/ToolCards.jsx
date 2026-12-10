import { useState } from "react";

export function ToolRail({ tools, live = false }) {
  const [openIndex, setOpenIndex] = useState(null);
  if (!tools?.length) return null;

  return (
    <div className="tool-block">
      <div className="tool-rail">
        {tools.map((t, i) => {
          const argSummary = String(t.args?.query || t.args?.name || t.args?.url || t.args?.title || t.preview || "").slice(0, 42);
          const expandable = Boolean(t.output || (t.args && Object.keys(t.args).length));
          const isOpen = openIndex === i;
          return (
            <button
              type="button"
              key={`${t.name}-${t.state || "done"}-${i}`}
              className={`tool-chip ${live ? t.state : "done"} ${isOpen ? "open" : ""}`}
              onClick={() => expandable && setOpenIndex(isOpen ? null : i)}
            >
              <span className={`tool-dot ${live && t.state === "running" ? "spin" : ""}`} />
              <span>{t.name}</span>
              {argSummary ? <em className="tool-preview">{argSummary}</em> : null}
              {expandable ? <span className="tool-caret">{isOpen ? "▾" : "▸"}</span> : null}
            </button>
          );
        })}
      </div>
      {openIndex !== null && tools[openIndex] ? (
        <div className="tool-detail">
          {tools[openIndex].args && Object.keys(tools[openIndex].args).length ? (
            <div><div className="tool-detail-label">参数</div><pre>{JSON.stringify(tools[openIndex].args, null, 2)}</pre></div>
          ) : null}
          {tools[openIndex].output ? (
            <div><div className="tool-detail-label">返回结果</div><pre>{tools[openIndex].output}</pre></div>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}

export function CitationBar({ citations }) {
  if (!citations?.length) return null;
  return (
    <div className="citation-bar">
      <span className="citation-label">引用溯源：</span>
      {citations.map((c, i) =>
        c.url ? (
          <a key={i} className="citation-chip" href={c.url} target="_blank" rel="noreferrer">{c.title || c.url}</a>
        ) : (
          <span key={i} className="citation-chip">{c.source ? `${c.source} · ` : ""}{c.title}</span>
        )
      )}
    </div>
  );
}
