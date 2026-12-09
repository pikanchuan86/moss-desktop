import { useCallback, useEffect, useState } from "react";
import { renderMarkdown } from "../lib/markdown.js";

export function WorkspacePanel({ client, workingDir, skills, onPickDir, onInsertSkill, onClose }) {
  const [tab, setTab] = useState("files");
  const [tree, setTree] = useState(null);
  const [selectedFile, setSelectedFile] = useState(null);
  const [diffData, setDiffData] = useState(null);
  const [loading, setLoading] = useState(false);
  const [err, setErr] = useState("");

  const refresh = useCallback(async () => {
    if (!client || !workingDir) return;
    setLoading(true);
    setErr("");
    try {
      if (tab === "files") setTree(await client.workspaceTree(workingDir));
      else if (tab === "diff") setDiffData(await client.workspaceDiff(workingDir));
    } catch (e) {
      setErr(String(e.message || e));
    } finally {
      setLoading(false);
    }
  }, [client, workingDir, tab]);

  useEffect(() => {
    setSelectedFile(null);
    void refresh();
  }, [refresh]);

  async function openFile(path) {
    if (!client) return;
    setLoading(true);
    setErr("");
    try {
      setSelectedFile(await client.workspaceFile(path));
    } catch (e) {
      setErr(String(e.message || e));
    } finally {
      setLoading(false);
    }
  }

  return (
    <aside className="workspace-panel">
      <div className="wp-head">
        <div className="wp-tabs">
          <button type="button" className={tab === "files" ? "active" : ""} onClick={() => setTab("files")}>文件</button>
          <button type="button" className={tab === "diff" ? "active" : ""} onClick={() => setTab("diff")}>Git 改动</button>
          <button type="button" className={tab === "skills" ? "active" : ""} onClick={() => setTab("skills")}>技能 ({skills.length})</button>
        </div>
        <div className="wp-actions">
          <button type="button" className="icon-btn" onClick={refresh} title="刷新">↻</button>
          <button type="button" className="icon-btn" onClick={onClose} title="收起面板">×</button>
        </div>
      </div>

      {tab === "skills" ? (
        <div className="wp-body">
          {skills.length === 0 ? (
            <div className="wp-empty">暂无本地技能。可在 <code>~/.moss/skills/技能名/SKILL.md</code> 添加。</div>
          ) : (
            skills.map((s) => (
              <div className="wp-skill" key={s.name} onClick={() => onInsertSkill(s.name)}>
                <div className="wp-skill-name">/{s.name} <span className="badge">{s.source}</span></div>
                <div className="wp-skill-desc">{s.description || "点击填入指令"}</div>
              </div>
            ))
          )}
        </div>
      ) : !workingDir ? (
        <div className="wp-empty">
          <p>当前任务还没有绑定工作目录。</p>
          <button type="button" className="btn primary" onClick={onPickDir}>选择工作目录</button>
        </div>
      ) : (
        <div className="wp-body">
          <div className="wp-path" title={workingDir}>{workingDir}</div>
          {err ? <div className="error">{err}</div> : null}
          {loading ? <div className="wp-empty">加载中…</div> : null}

          {tab === "files" && !loading ? (
            selectedFile ? (
              <div className="wp-file-view">
                <div className="wp-file-bar">
                  <button type="button" className="link-btn" onClick={() => setSelectedFile(null)}>← 返回目录</button>
                  <span title={selectedFile.path}>{selectedFile.path.split("/").pop()}</span>
                </div>
                <pre className="wp-code">{selectedFile.content}</pre>
              </div>
            ) : (
              <div className="wp-tree">
                {(tree?.entries || []).map((e) => (
                  <div
                    key={e.path}
                    className={`wp-entry ${e.kind}`}
                    style={{ paddingLeft: `${8 + e.depth * 14}px` }}
                    onClick={() => e.kind === "file" && void openFile(e.path)}
                  >
                    <span>{e.kind === "dir" ? "▸" : "·"}</span>
                    <span>{e.name}</span>
                  </div>
                ))}
              </div>
            )
          ) : null}

          {tab === "diff" && !loading && diffData ? (
            !diffData.isGit ? (
              <div className="wp-empty">当前目录不是 Git 仓库。</div>
            ) : (
              <div className="wp-diff">
                <div className="wp-branch">分支：{diffData.branch || "HEAD"} · 改动 {diffData.status.length} 项</div>
                {diffData.status.length ? (
                  <pre className="wp-status">{diffData.status.join("\n")}</pre>
                ) : (
                  <div className="wp-empty">工作区干净，暂无未提交改动。</div>
                )}
                {diffData.diff ? (
                  <div className="md" dangerouslySetInnerHTML={{ __html: renderMarkdown(`\`\`\`diff\n${diffData.diff}\n\`\`\``) }} />
                ) : null}
              </div>
            )
          ) : null}
        </div>
      )}
    </aside>
  );
}
