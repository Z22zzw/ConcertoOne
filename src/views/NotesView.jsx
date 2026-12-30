import { useCallback, useEffect, useRef, useState } from "react";
import { apiFetch } from "../utils/api";
import { fmtCSTDateTime } from "../utils/format";

const TAG_OPTIONS = ["", "待办", "灵感", "运维", "记录"];

export default function NotesView({ active, onNotesCountChange, showToast }) {
  const [notes, setNotes] = useState([]);
  const [tags, setTags] = useState([]);
  const [total, setTotal] = useState(0);
  const [loaded, setLoaded] = useState(false);
  const [error, setError] = useState("");

  const [content, setContent] = useState("");
  const [composeTag, setComposeTag] = useState("");
  const [saving, setSaving] = useState(false);

  const [search, setSearch] = useState("");
  const [filterTag, setFilterTag] = useState("");
  const [editingId, setEditingId] = useState(null);
  const [editText, setEditText] = useState("");
  const [confirmDeleteId, setConfirmDeleteId] = useState(null);

  const textareaRef = useRef(null);
  const didInitRef = useRef(false);

  const loadNotes = useCallback(
    async (q = search, t = filterTag) => {
      try {
        const params = new URLSearchParams();
        if (q.trim()) params.set("q", q.trim());
        if (t) params.set("tag", t);
        const data = await apiFetch("/api/notes" + (params.toString() ? `?${params.toString()}` : ""));
        setLoaded(true);
        setError("");
        setNotes(data.notes || []);
        setTags(data.tags || []);
        const nextTotal = data.total ?? (data.notes || []).length;
        setTotal(nextTotal);
        onNotesCountChange?.(nextTotal);
      } catch (err) {
        setError(err.message);
      }
    },
    [filterTag, onNotesCountChange, search]
  );

  useEffect(() => {
    if (!active) return;
    if (!didInitRef.current) {
      didInitRef.current = true;
      loadNotes(search, filterTag);
      return;
    }
    if (editingId === null && confirmDeleteId === null) {
      loadNotes(search, filterTag);
    }
  }, [active]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (!didInitRef.current) return;
    const timer = setTimeout(() => {
      loadNotes(search, filterTag);
    }, 180);
    return () => clearTimeout(timer);
  }, [search, filterTag]); // eslint-disable-line react-hooks/exhaustive-deps

  const submitNote = async () => {
    const text = content.trim();
    if (!text) {
      showToast("先写点内容再保存", true);
      textareaRef.current?.focus();
      return;
    }
    setSaving(true);
    try {
      await apiFetch("/api/notes", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ content: text, tag: composeTag })
      });
      setContent("");
      if (textareaRef.current) textareaRef.current.style.height = "";
      showToast("闪念已保存");
      await loadNotes(search, filterTag);
    } catch (err) {
      showToast(`保存失败：${err.message}`, true);
    } finally {
      setSaving(false);
    }
  };

  const togglePin = async n => {
    try {
      await apiFetch(`/api/notes/${n.id}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ pinned: !n.pinned })
      });
      await loadNotes(search, filterTag);
    } catch (err) {
      showToast(`操作失败：${err.message}`, true);
    }
  };

  const saveEdit = async id => {
    const val = editText.trim();
    if (!val) {
      showToast("内容不能为空", true);
      return;
    }
    try {
      await apiFetch(`/api/notes/${id}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ content: val })
      });
      setEditingId(null);
      showToast("笔记已更新");
      await loadNotes(search, filterTag);
    } catch (err) {
      showToast(`更新失败：${err.message}`, true);
    }
  };

  const deleteNote = async id => {
    try {
      await apiFetch(`/api/notes/${id}`, { method: "DELETE" });
      setConfirmDeleteId(null);
      showToast("已删除笔记");
      await loadNotes(search, filterTag);
    } catch (err) {
      showToast(`删除失败：${err.message}`, true);
    }
  };

  return (
    <section className="view-pane" aria-label="闪念笔记">
      <div className="view-head">
        <div>
          <h1 className="view-title">闪念笔记</h1>
          <p className="view-sub">轻量本地 SQLite 闪念流 · 写完即存，实时检索</p>
        </div>
        <div className="view-controls">
          <div className="search-pill">
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8">
              <circle cx="11" cy="11" r="7" />
              <line x1="16.5" y1="16.5" x2="21" y2="21" />
            </svg>
            <input
              type="search"
              placeholder="搜索笔记内容…"
              aria-label="搜索笔记"
              value={search}
              onChange={e => setSearch(e.target.value)}
            />
          </div>
          <span className="chart-meta-pill">{total} 条</span>
        </div>
      </div>

      {/* DESIGN_2.md floating white prompt pill composer */}
      <div className="note-composer">
        <textarea
          ref={textareaRef}
          id="note-input"
          placeholder="记一条闪念、待办或命令… (Ctrl / ⌘ + Enter 发送)"
          value={content}
          onChange={e => {
            setContent(e.target.value);
            const el = e.target;
            el.style.height = "auto";
            el.style.height = `${Math.min(280, Math.max(68, el.scrollHeight))}px`;
          }}
          onKeyDown={e => {
            if ((e.metaKey || e.ctrlKey) && e.key === "Enter") {
              e.preventDefault();
              submitNote();
            }
          }}
        />
        <div className="note-composer-foot">
          <div className="tag-pills" role="group" aria-label="选择标签">
            {TAG_OPTIONS.map(t => (
              <button
                key={t || "none"}
                type="button"
                className={`tag-btn${composeTag === t ? " active" : ""}`}
                onClick={() => setComposeTag(t)}
              >
                {t || "无标签"}
              </button>
            ))}
          </div>
          <button type="button" className="pill-primary" id="btn-note-save" disabled={saving} onClick={submitNote}>
            {saving ? "保存中…" : "记下来"}
          </button>
        </div>
      </div>

      {tags.length ? (
        <div className="note-filter-bar">
          <div className="tag-pills">
            <button
              type="button"
              className={`tag-btn${filterTag === "" ? " active" : ""}`}
              onClick={() => setFilterTag("")}
            >
              全部 ({total})
            </button>
            {tags.map(t => (
              <button
                key={t}
                type="button"
                className={`tag-btn${filterTag === t ? " active" : ""}`}
                onClick={() => setFilterTag(t)}
              >
                # {t}
              </button>
            ))}
          </div>
        </div>
      ) : null}

      <div className="notes-stream">
        {error ? (
          <div className="empty-state">笔记加载失败：{error}</div>
        ) : !loaded ? (
          <div className="empty-state">正在读取笔记…</div>
        ) : !notes.length ? (
          <div className="empty-state">
            {search.trim() || filterTag
              ? "没有匹配当前筛选条件的笔记。"
              : "暂无闪念笔记 · 在上方输入框写下第一条想法，直接持久化到服务器数据库。"}
          </div>
        ) : (
          notes.map(n => {
            const isEdit = editingId === n.id;
            const isDel = confirmDeleteId === n.id;
            return (
              <article className={`note-card${n.pinned ? " is-pinned" : ""}`} key={n.id}>
                <div className="note-card-head">
                  <div className="note-meta-l">
                    {n.pinned ? (
                      <span className="badge sky" style={{ padding: "2px 9px", fontSize: 11.5 }}>
                        置顶
                      </span>
                    ) : null}
                    {n.tag ? (
                      <span className="badge" style={{ padding: "2px 9px", fontSize: 11.5 }}>
                        # {n.tag}
                      </span>
                    ) : null}
                    <span className="mono-num">{fmtCSTDateTime(n.created_at)} CST</span>
                  </div>
                  <div className="note-actions">
                    <button type="button" className="pill-chip sm" onClick={() => togglePin(n)}>
                      {n.pinned ? "取消置顶" : "置顶"}
                    </button>
                    <button
                      type="button"
                      className="pill-chip sm"
                      onClick={async () => {
                        try {
                          await navigator.clipboard.writeText(n.content);
                          showToast("已复制笔记内容");
                        } catch {
                          showToast("请手动复制", true);
                        }
                      }}
                    >
                      复制
                    </button>
                    <button
                      type="button"
                      className="pill-chip sm"
                      onClick={() => {
                        if (isEdit) {
                          setEditingId(null);
                        } else {
                          setEditingId(n.id);
                          setEditText(n.content);
                          setConfirmDeleteId(null);
                        }
                      }}
                    >
                      {isEdit ? "取消编辑" : "编辑"}
                    </button>
                    {isDel ? (
                      <>
                        <button
                          type="button"
                          className="pill-chip sm danger"
                          style={{ background: "var(--err-bg)", color: "var(--err)" }}
                          onClick={() => deleteNote(n.id)}
                        >
                          确认删除
                        </button>
                        <button type="button" className="pill-chip sm" onClick={() => setConfirmDeleteId(null)}>
                          取消
                        </button>
                      </>
                    ) : (
                      <button
                        type="button"
                        className="pill-chip sm danger"
                        onClick={() => setConfirmDeleteId(n.id)}
                      >
                        删除
                      </button>
                    )}
                  </div>
                </div>
                {isEdit ? (
                  <>
                    <textarea className="note-edit-area" value={editText} onChange={e => setEditText(e.target.value)} />
                    <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
                      <button
                        type="button"
                        className="pill-primary"
                        style={{ height: 32, padding: "0 14px", fontSize: 13 }}
                        onClick={() => saveEdit(n.id)}
                      >
                        保存修改
                      </button>
                    </div>
                  </>
                ) : (
                  <div className="note-body">{n.content}</div>
                )}
              </article>
            );
          })
        )}
      </div>
    </section>
  );
}
