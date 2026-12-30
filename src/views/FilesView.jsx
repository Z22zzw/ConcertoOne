import { useCallback, useEffect, useRef, useState } from "react";
import { apiFetch } from "../utils/api";
import { fmtCSTDateTime, fmtIEC, isPreviewableFile } from "../utils/format";

export default function FilesView({ active, onFilesCountChange, showToast }) {
  const [currentDir, setCurrentDir] = useState("");
  const [filesData, setFilesData] = useState(null);
  const [loaded, setLoaded] = useState(false);
  const [error, setError] = useState("");
  const [filter, setFilter] = useState("");

  const [mkdirOpen, setMkdirOpen] = useState(false);
  const [mkdirName, setMkdirName] = useState("");
  const [confirmDeletePath, setConfirmDeletePath] = useState(null);
  const [dragOver, setDragOver] = useState(false);

  const [uploadState, setUploadState] = useState(null); // { label, pct }
  const [preview, setPreview] = useState(null); // { name, dlUrl, isImage, text, loading, error }

  const fileInputRef = useRef(null);
  const mkdirInputRef = useRef(null);
  const didInitRef = useRef(false);

  const loadFiles = useCallback(
    async (dir = currentDir) => {
      try {
        const q = dir ? `?path=${encodeURIComponent(dir)}` : "";
        const data = await apiFetch(`/api/files${q}`);
        setLoaded(true);
        setError("");
        setCurrentDir(data.path || "");
        setFilesData(data);
        setConfirmDeletePath(null);
        if ((data.path || "") === "") {
          onFilesCountChange?.((data.entries || []).length);
        }
      } catch (err) {
        setError(err.message);
      }
    },
    [currentDir, onFilesCountChange]
  );

  useEffect(() => {
    if (!active) return;
    if (!didInitRef.current) {
      didInitRef.current = true;
      loadFiles(currentDir);
      return;
    }
    if (confirmDeletePath === null) {
      loadFiles(currentDir);
    }
  }, [active]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (mkdirOpen) mkdirInputRef.current?.focus();
  }, [mkdirOpen]);

  useEffect(() => {
    const onKey = e => {
      if (e.key === "Escape") setPreview(null);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  const createFolder = async () => {
    const name = mkdirName.trim();
    if (!name) {
      showToast("请输入文件夹名称", true);
      return;
    }
    try {
      await apiFetch("/api/files/mkdir", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ dir: currentDir, name })
      });
      setMkdirName("");
      setMkdirOpen(false);
      showToast(`已创建文件夹：${name}`);
      await loadFiles(currentDir);
    } catch (err) {
      showToast(`创建失败：${err.message}`, true);
    }
  };

  const uploadFiles = async fileList => {
    const files = Array.from(fileList || []);
    if (!files.length) return;
    for (let i = 0; i < files.length; i += 1) {
      const f = files[i];
      setUploadState({ label: `正在上传 (${i + 1}/${files.length})：${f.name}`, pct: 0 });
      try {
        await new Promise((resolve, reject) => {
          const xhr = new XMLHttpRequest();
          xhr.open("POST", `/api/files/upload?dir=${encodeURIComponent(currentDir)}&name=${encodeURIComponent(f.name)}`);
          xhr.upload.onprogress = ev => {
            if (ev.lengthComputable) {
              setUploadState({
                label: `正在上传 (${i + 1}/${files.length})：${f.name}`,
                pct: Math.round((100 * ev.loaded) / ev.total)
              });
            }
          };
          xhr.onload = () => {
            if (xhr.status >= 200 && xhr.status < 300) resolve();
            else {
              let msg = `HTTP ${xhr.status}`;
              try {
                msg = JSON.parse(xhr.responseText).error || msg;
              } catch {
                // ignore
              }
              reject(new Error(msg));
            }
          };
          xhr.onerror = () => reject(new Error("网络异常"));
          xhr.send(f);
        });
        showToast(`已上传：${f.name}`);
      } catch (err) {
        showToast(`上传 ${f.name} 失败：${err.message}`, true);
      }
    }
    setUploadState(null);
    if (fileInputRef.current) fileInputRef.current.value = "";
    await loadFiles(currentDir);
  };

  const openPreview = async entry => {
    const dlUrl = `/api/files/download?path=${encodeURIComponent(entry.path)}`;
    const isImage = Boolean(entry.mime && entry.mime.startsWith("image/"));
    if (isImage) {
      setPreview({ name: entry.name, dlUrl, isImage: true, text: "", loading: false, error: "" });
      return;
    }
    setPreview({ name: entry.name, dlUrl, isImage: false, text: "", loading: true, error: "" });
    try {
      const res = await fetch(`${dlUrl}&inline=1`, { cache: "no-store" });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const txt = await res.text();
      setPreview({ name: entry.name, dlUrl, isImage: false, text: txt.slice(0, 200000), loading: false, error: "" });
    } catch (err) {
      setPreview({ name: entry.name, dlUrl, isImage: false, text: "", loading: false, error: err.message });
    }
  };

  const deleteEntry = async targetPath => {
    try {
      await apiFetch(`/api/files?path=${encodeURIComponent(targetPath)}`, { method: "DELETE" });
      setConfirmDeletePath(null);
      showToast(`已删除：${targetPath.split("/").pop()}`);
      await loadFiles(currentDir);
    } catch (err) {
      showToast(`删除失败：${err.message}`, true);
    }
  };

  const disk = filesData?.disk || {};
  const parts = currentDir ? currentDir.split("/") : [];
  const entries = (filesData?.entries || []).filter(
    e => !filter.trim() || e.name.toLowerCase().includes(filter.trim().toLowerCase())
  );

  return (
    <section className="view-pane" aria-label="文件">
      <div className="view-head">
        <div>
          <h1 className="view-title">共享文件</h1>
          <p className="view-sub">
            原生浏览、上传、新建目录与安全下载 · 根目录 <span className="mono-code">/srv/share</span>
          </p>
        </div>
        <div className="view-controls">
          <span className="chart-meta-pill">
            {disk.free != null && disk.total != null ? `剩余 ${fmtIEC(disk.free)} / ${fmtIEC(disk.total)}` : "—"}
          </span>
          <input
            ref={fileInputRef}
            type="file"
            multiple
            hidden
            onChange={e => uploadFiles(e.target.files)}
          />
          <button type="button" className="pill-primary" onClick={() => fileInputRef.current?.click()}>
            上传文件
          </button>
          <button type="button" className="pill-chip" onClick={() => setMkdirOpen(v => !v)}>
            新建文件夹
          </button>
          <button type="button" className="pill-chip" onClick={() => loadFiles(currentDir)}>
            刷新
          </button>
        </div>
      </div>

      {mkdirOpen ? (
        <div className="inline-drawer">
          <input
            ref={mkdirInputRef}
            className="pill-input"
            type="text"
            placeholder="输入新文件夹名称…"
            aria-label="新文件夹名称"
            value={mkdirName}
            onChange={e => setMkdirName(e.target.value)}
            onKeyDown={e => {
              if (e.key === "Enter") createFolder();
            }}
          />
          <button type="button" className="pill-primary" onClick={createFolder}>
            创建
          </button>
          <button
            type="button"
            className="pill-chip"
            onClick={() => {
              setMkdirOpen(false);
              setMkdirName("");
            }}
          >
            取消
          </button>
        </div>
      ) : null}

      {uploadState ? (
        <div className="upload-status">
          <div className="card-head">
            <span className="card-title">{uploadState.label}</span>
            <span className="badge sky">{uploadState.pct}%</span>
          </div>
          <div className="progress-track">
            <div className="progress-fill" style={{ width: `${uploadState.pct}%` }} />
          </div>
        </div>
      ) : null}

      <div className="files-bar">
        <nav className="breadcrumbs" aria-label="目录路径">
          <button
            type="button"
            className={`crumb-btn${parts.length === 0 ? " active" : ""}`}
            onClick={() => loadFiles("")}
          >
            /srv/share
          </button>
          {parts.map((p, idx) => {
            const target = parts.slice(0, idx + 1).join("/");
            return (
              <span key={target} style={{ display: "inline-flex", alignItems: "center", gap: 4 }}>
                <span className="crumb-sep">/</span>
                <button
                  type="button"
                  className={`crumb-btn${idx === parts.length - 1 ? " active" : ""}`}
                  onClick={() => loadFiles(target)}
                >
                  {p}
                </button>
              </span>
            );
          })}
        </nav>

        <div className="search-pill">
          <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8">
            <circle cx="11" cy="11" r="7" />
            <line x1="16.5" y1="16.5" x2="21" y2="21" />
          </svg>
          <input
            type="search"
            placeholder="筛选当前目录…"
            aria-label="筛选文件"
            value={filter}
            onChange={e => setFilter(e.target.value)}
          />
        </div>
      </div>

      <div
        className={`files-tray${dragOver ? " drag-over" : ""}`}
        onDragEnter={e => {
          e.preventDefault();
          setDragOver(true);
        }}
        onDragOver={e => {
          e.preventDefault();
          setDragOver(true);
        }}
        onDragLeave={e => {
          e.preventDefault();
          setDragOver(false);
        }}
        onDrop={e => {
          e.preventDefault();
          setDragOver(false);
          if (e.dataTransfer?.files?.length) uploadFiles(e.dataTransfer.files);
        }}
      >
        <div className="files-list">
          {error ? (
            <div className="empty-state">目录读取失败：{error}</div>
          ) : !loaded ? (
            <div className="empty-state">正在读取文件列表…</div>
          ) : !entries.length ? (
            <div className="empty-state">
              {filter.trim()
                ? "当前目录没有匹配筛选条件的文件。"
                : "当前目录为空 · 点击「上传文件」或直接拖拽文件到此区域。"}
            </div>
          ) : (
            entries.map(entry => {
              const isDel = confirmDeletePath === entry.path;
              const previewable = isPreviewableFile(entry);
              const dlUrl = `/api/files/download?path=${encodeURIComponent(entry.path)}`;
              const meta = entry.is_dir
                ? `文件夹 · ${fmtCSTDateTime(entry.mtime)}`
                : `${fmtIEC(entry.size)} · ${fmtCSTDateTime(entry.mtime)}`;

              return (
                <div className="file-row" key={entry.path}>
                  <button
                    type="button"
                    className="file-main"
                    onClick={() => {
                      if (entry.is_dir) loadFiles(entry.path);
                      else if (previewable) openPreview(entry);
                      else window.location.href = dlUrl;
                    }}
                  >
                    <span className={`file-ico${entry.is_dir ? " dir" : ""}`}>
                      {entry.is_dir ? (
                        <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8">
                          <path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z" />
                        </svg>
                      ) : (
                        <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8">
                          <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" />
                          <polyline points="14 2 14 8 20 8" />
                        </svg>
                      )}
                    </span>
                    <span className="file-info">
                      <div className="file-name">{entry.name}</div>
                      <div className="file-meta mono-num">{meta}</div>
                    </span>
                  </button>

                  <div className="file-actions">
                    {entry.is_dir ? (
                      <button type="button" className="pill-chip sm" onClick={() => loadFiles(entry.path)}>
                        打开
                      </button>
                    ) : (
                      <>
                        {previewable ? (
                          <button type="button" className="pill-chip sm" onClick={() => openPreview(entry)}>
                            预览
                          </button>
                        ) : null}
                        <a className="pill-chip sm" href={dlUrl}>
                          下载
                        </a>
                      </>
                    )}
                    {isDel ? (
                      <>
                        <button
                          type="button"
                          className="pill-chip sm danger"
                          style={{ background: "var(--err-bg)", color: "var(--err)" }}
                          onClick={() => deleteEntry(entry.path)}
                        >
                          确认删除
                        </button>
                        <button
                          type="button"
                          className="pill-chip sm"
                          onClick={() => setConfirmDeletePath(null)}
                        >
                          取消
                        </button>
                      </>
                    ) : (
                      <button
                        type="button"
                        className="pill-chip sm danger"
                        onClick={() => setConfirmDeletePath(entry.path)}
                      >
                        删除
                      </button>
                    )}
                  </div>
                </div>
              );
            })
          )}
        </div>
      </div>

      {/* Preview Modal */}
      {preview ? (
        <div
          className="modal-back"
          role="dialog"
          aria-modal="true"
          aria-labelledby="preview-title"
          onClick={e => {
            if (e.target === e.currentTarget) setPreview(null);
          }}
        >
          <div className="modal-card">
            <div className="modal-head">
              <strong id="preview-title" style={{ fontWeight: 540, fontSize: 15 }}>
                {preview.name}
              </strong>
              <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
                <a className="pill-primary" href={preview.dlUrl} style={{ height: 32, padding: "0 14px", fontSize: 13 }}>
                  下载
                </a>
                <button className="pill-chip sm" type="button" onClick={() => setPreview(null)}>
                  关闭
                </button>
              </div>
            </div>
            <div className="modal-body">
              {preview.loading ? (
                <div className="empty-state">加载预览中…</div>
              ) : preview.error ? (
                <div className="empty-state">无法预览：{preview.error}</div>
              ) : preview.isImage ? (
                <img src={`${preview.dlUrl}&inline=1`} alt={preview.name} />
              ) : (
                <pre>{preview.text}</pre>
              )}
            </div>
          </div>
        </div>
      ) : null}
    </section>
  );
}
