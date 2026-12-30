import { Preview, addFiles } from "../components/ChatMedia";
import { STATES } from "../components/Workboard";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import AgentAvatar from "../components/AgentAvatar";
import { apiFetch, apiPost } from "../utils/api";
import { fmtCST } from "../utils/format";

function highlightMentions(text) {
  const parts = String(text || "").split(/(@[A-Za-z0-9\u4e00-\u9fff_.-]{1,32})/g);
  return parts.map((part, idx) =>
    part.startsWith("@") && part.length > 1 ? (
      <span className="ens-mention" key={idx}>
        {part}
      </span>
    ) : (
      <span key={idx}>{part}</span>
    )
  );
}

const STATUS_DOT = {
  待派: "idle",
  已派单: "idle",
  已接单: "idle",
  运行中: "ok live",
  已完成待验收: "warn",
  已完成已验: "ok",
  卡点: "err"
};

export default function EnsembleView({
  initialChannel, tasksData,
  agentsList,
  chatTick,
  onSelectView,
  onTasksChanged,
  showToast
}) {
  const [channels, setChannels] = useState([
    { channel: "lobby", kind: "lobby", title: "合奏大厅", message_count: 0 }
  ]);
  const [activeChannel, setActiveChannel] = useState(initialChannel || "lobby");
  const [files, setFiles] = useState([]);
  const [broadcast, setBroadcast] = useState(false);
  const [feedError, setFeedError] = useState("");
  const requestId = useRef(0);
  const attachmentInput = useRef(null);
  const [messages, setMessages] = useState([]);
  const [loadingMsgs, setLoadingMsgs] = useState(false);
  const [draft, setDraft] = useState("");
  const [sending, setSending] = useState(false);
  const [assignAgentId, setAssignAgentId] = useState("");
  const [assigning, setAssigning] = useState(false);
  const [projectBrief, setProjectBrief] = useState("");
  const [mobileDrawer, setMobileDrawer] = useState(null); // "channels" | "task" | null
  const [mentionQuery, setMentionQuery] = useState(null);

  const lastMsgIdRef = useRef(0);
  const feedEndRef = useRef(null);
  const inputRef = useRef(null);

  const assignable = (agentsList || []).filter(a => a.status === "active" && !a.private && a.scopes.includes("tasks:read"));
  const activeAgents = useMemo(
    () => (agentsList || []).filter(a => a.can_chat),
    [agentsList]
  );

  const agentById = useMemo(() => {
    const map = new Map();
    for (const a of agentsList || []) {
      map.set(a.id, a);
      map.set(String(a.name || "").toLowerCase(), a);
    }
    return map;
  }, [agentsList]);

  const loadChannels = useCallback(async () => {
    try {
      const res = await apiFetch("/api/chat/channels");
      if (Array.isArray(res.channels) && res.channels.length) {
        setChannels(res.channels);
      }
    } catch {
      // keep existing channels
    }
  }, []);

  const loadMessages = useCallback(async (ch, incremental = false) => {
    const seq = ++requestId.current;
    const sinceId = incremental ? lastMsgIdRef.current : 0;
    if (!incremental) setLoadingMsgs(true);
    try {
      const res = await apiFetch(
        `/api/chat/messages?channel=${encodeURIComponent(ch)}&since_id=${sinceId}&limit=120`
      );
      if (seq !== requestId.current) return;
      setFeedError("");
      const list = Array.isArray(res.messages) ? res.messages : [];
      if (incremental) {
        if (list.length > 0) {
          setMessages(prev => {
            const seen = new Set(prev.map(m => m.id));
            const merged = [...prev];
            for (const m of list) {
              if (!seen.has(m.id)) merged.push(m);
            }
            return merged;
          });
          lastMsgIdRef.current = Math.max(lastMsgIdRef.current, list[list.length - 1].id);
        }
      } else {
        setMessages(list);
        lastMsgIdRef.current = list.length ? list[list.length - 1].id : 0;
      }
    } catch (err) {
      if (seq === requestId.current) setFeedError(err.message);
    } finally {
      if (seq === requestId.current) setLoadingMsgs(false);
    }
  }, [showToast]);

  useEffect(() => {
    loadChannels();
    apiFetch("/api/settings/project-brief")
      .then(r => setProjectBrief(r.project_brief || ""))
      .catch(() => {});
  }, [loadChannels]);

  useEffect(() => {
    lastMsgIdRef.current = 0;
    setMessages([]);
    setDraft("");
    setFiles([]);
    setBroadcast(false);
    setMentionQuery(null);
    loadMessages(activeChannel, false);
  }, [activeChannel, loadMessages]);

  // Incremental refresh on SSE chat events
  useEffect(() => {
    if (chatTick > 0 && !loadingMsgs) {
      loadMessages(activeChannel, true);
      loadChannels();
    }
  }, [chatTick, activeChannel, loadingMsgs, loadMessages, loadChannels]);

  useEffect(() => {
    const feed = feedEndRef.current?.parentElement;
    if (feed) feed.scrollTop = feed.scrollHeight;
  }, [messages.length, activeChannel]);

  const currentTask = useMemo(() => {
    if (!activeChannel.startsWith("task:")) return null;
    const tid = activeChannel.slice(5);
    const list = Array.isArray(tasksData?.tasks) ? tasksData.tasks : [];
    return list.find(t => String(t.id) === tid) || { id: tid, title: tid, status: "未知", assignee: "" };
  }, [activeChannel, tasksData]);

  useEffect(() => {
    if (!currentTask) {
      setAssignAgentId("");
      return;
    }
    const matched = assignable.find(
      a => a.name.toLowerCase() === String(currentTask.assignee || "").toLowerCase()
    );
    setAssignAgentId(matched?.id || "");
  }, [currentTask?.id, currentTask?.assignee]);

  const mentionCandidates = useMemo(() => {
    if (mentionQuery === null) return [];
    const q = mentionQuery.toLowerCase();
    const base = [
      { id: "all", name: "all", role: "全体成员" },
      ...activeAgents
    ];
    return base.filter(a => a.name.toLowerCase().includes(q)).slice(0, 6);
  }, [mentionQuery, activeAgents]);

  const handleDraftChange = val => {
    setDraft(val);
    const m = val.match(/(?:^|\s)@([^\s@]{0,24})$/);
    setMentionQuery(m ? m[1] : null);
  };

  const insertMention = name => {
    const next = draft.replace(/(^|\s)@([^\s@]{0,24})$/, `$1@${name} `);
    setDraft(next);
    setMentionQuery(null);
    inputRef.current?.focus();
  };

  const handleSend = async e => {
    e?.preventDefault();
    const text = draft.trim();
    if ((!text && !files.length) || sending) return;
    if ((broadcast || /(^|\s)@all\b/i.test(text)) && !activeAgents.length) {
      showToast("当前没有可群发的成员", true);
      return;
    }
    setSending(true);
    try {
      const attachments = [];
      for (const file of files) {
        const uploaded = await apiFetch("/api/chat/media", { method: "POST", body: file });
        attachments.push(uploaded.id);
      }
      const res = await apiPost("/api/chat/messages", {
        channel: activeChannel,
        attachments,
        body: (broadcast ? "@all " : "") + text
      });
      setFiles([]);
      setBroadcast(false);
      setDraft("");
      setMentionQuery(null);
      if (res.message) {
        setMessages(prev => (prev.some(m => m.id === res.message.id) ? prev : [...prev, res.message]));
        lastMsgIdRef.current = Math.max(lastMsgIdRef.current, res.message.id);
      }
      if (Array.isArray(res.woken) && res.woken.length > 0) {
        showToast?.(`已入队 · ${res.woken.map(w => w.name).join("、")}`);
      }
      loadChannels();
    } catch (err) {
      showToast?.(err.message || "发送失败", true);
    } finally {
      setSending(false);
    }
  };

  const draftReview = () => {
    const t = currentTask;
    // Quoted task data must not add recipients to Owner's draft.
    const quote = value => String(value).replaceAll("@", "＠");
    const gaps = t.muse_review?.unchecked || [];
    const criteria = t.acceptance_criteria || [];
    const lastRejection = t.rejections?.at(-1);
    const parts = [
      `请复核「${quote(t.title)}」的交付。`,
      criteria.length && `验收标准：${criteria.map(quote).join("、")}`,
      gaps.length && `尚未核对：${gaps.map(quote).join("、")}`,
      t.blocker?.message && `当前卡点：${quote(t.blocker.message)}`,
      lastRejection?.note && `上次打回：${quote(lastRejection.note)}`,
      "请逐项列出证据、缺口和建议的下一条指令，等 Owner 决定。"
    ];
    setDraft(parts.filter(Boolean).join("\n"));
    setBroadcast(false);
    setMobileDrawer(null);
    inputRef.current?.focus();
  };

  const handleAssign = async () => {
    if (!currentTask || !assignAgentId || assigning) return;
    setAssigning(true);
    try {
      await apiPost(`/api/tasks/${encodeURIComponent(currentTask.id)}/assign`, {
        agent_id: assignAgentId,
        title: currentTask.title
      });
      const ag = activeAgents.find(a => a.id === assignAgentId);
      showToast?.(`已派给 ${ag?.name || assignAgentId}`);
      onTasksChanged?.();
      loadMessages(activeChannel, true);
    } catch (err) {
      showToast?.(err.message || "指派失败", true);
    } finally {
      setAssigning(false);
    }
  };

  return (
    <section className="view-pane ensemble-pane" aria-label="合奏群聊与调度台">
      <div className="view-head">
        <div>
          <h1 className="view-title">合奏</h1>
          <p className="view-sub">直接发言或点名讨论。只有 Owner 的消息会唤醒成员。</p>
        </div>
        <div className="view-controls">
          <button
            type="button"
            className="pill-chip sm ens-mob-btn"
            onClick={() => setMobileDrawer(d => (d === "channels" ? null : "channels"))}
          >
            频道 ({channels.length})
          </button>
          <button
            type="button"
            className="pill-chip sm ens-mob-btn"
            onClick={() => setMobileDrawer(d => (d === "task" ? null : "task"))}
          >
            {currentTask ? "任务卡" : "Brief"}
          </button>
          <button
            type="button"
            className="pill-chip sm"
            onClick={() => onSelectView?.("members")}
          >
            管理成员 ({activeAgents.length})
          </button>
        </div>
      </div>

      <div className={`ens-layout${mobileDrawer ? ` drawer-${mobileDrawer}` : ""}`}>
        {/* Left: Channels & Online Agents */}
        <aside className="ens-col ens-left" aria-label="频道与成员">
          <div className="ens-sec-title">频道</div>
          <div className="ens-chan-list">
            {channels.map(ch => {
              const active = activeChannel === ch.channel;
              const dot = ch.kind === "lobby" ? "ok live" : STATUS_DOT[ch.status] || "idle";
              return (
                <button
                  key={ch.channel}
                  type="button"
                  className={`ens-chan-item${active ? " active" : ""}`}
                  onClick={() => {
                    if (sending || ((draft || files.length) && !window.confirm("切换频道会清空草稿，继续吗？"))) return;
                    setActiveChannel(ch.channel);
                    setMobileDrawer(null);
                  }}
                >
                  <span className={`dot sm ${dot}`} />
                  <span className="ens-chan-name" title={ch.title}>
                    {ch.kind === "lobby" ? "# 合奏大厅" : `# ${ch.title}`}
                  </span>
                  {ch.message_count > 0 ? (
                    <span className="ens-chan-cnt mono-num">{ch.message_count}</span>
                  ) : null}
                </button>
              );
            })}
          </div>

          <div className="ens-sec-title" style={{ marginTop: 18 }}>
            可讨论成员 ({activeAgents.length})
          </div>
          <div className="ens-member-mini-list">
            {activeAgents.length === 0 ? (
              <div className="ens-empty-mini">
                暂无已激活成员 ·{" "}
                <button type="button" className="pill-link" style={{ padding: 0, height: "auto" }} onClick={() => onSelectView?.("members")}>
                  去邀请
                </button>
              </div>
            ) : (
              activeAgents.map(ag => (
                <button
                  key={ag.id}
                  type="button"
                  className="ens-member-mini"
                  title={`点击 @${ag.name}`}
                  onClick={() => {
                    setDraft(prev => (prev ? `${prev} @${ag.name} ` : `@${ag.name} `));
                    setMobileDrawer(null);
                    inputRef.current?.focus();
                  }}
                >
                  <AgentAvatar agent={ag} imgClass="ens-mini-av" fallbackClass="ens-mini-av-fb" />
                  <div className="ens-mini-meta">
                    <span className="ens-mini-name">{ag.name}</span>
                    <span className="ens-mini-role">{ag.role || ag.kind} · {ag.wake_method}</span>
                  </div>
                  <span className="ens-mini-role">{STATES[ag.activity?.state] || "未知"}</span>
                </button>
              ))
            )}
          </div>
        </aside>

        {/* Center: Message Feed + @Mention Composer */}
        <div className="ens-col ens-center">
          <div className="ens-feed-head">
            <div className="ens-feed-title">
              {currentTask ? `# ${currentTask.title}` : "# 合奏大厅"}
            </div>
            <span className="ens-feed-sub mono-code">{activeChannel}</span>
          </div>

          <div className="ens-feed" role="log" aria-live="polite">
            {feedError && <div className="banner-err">{feedError}</div>}
            {loadingMsgs ? (
              <div className="empty-state">加载频道消息…</div>
            ) : messages.length === 0 ? (
              <div className="empty-state">
                频道尚无消息。输入 <code>@成员名</code> 即可唤醒对应 Agent 协作。
              </div>
            ) : (
              messages.map(m => {
                if (m.author_kind === "system") {
                  return (
                    <div className="ens-msg-sys" key={m.id}>
                      <span>{m.body}</span>
                      <span className="ens-msg-time mono-num">{fmtCST(m.created_at, true)}</span>
                    </div>
                  );
                }
                const isOwner = m.author_kind === "owner";
                const ag = isOwner
                  ? { name: "Owner", avatar: "" }
                  : agentById.get(m.author_id) || agentById.get(String(m.author_name || "").toLowerCase()) || { name: m.author_name };
                return (
                  <article className={`ens-msg${isOwner ? " is-self" : ""}`} key={m.id}>
                    <div className="ens-msg-av-wrap">
                      {isOwner ? (
                        <span className="ens-mini-av-fb is-owner">W</span>
                      ) : (
                        <AgentAvatar agent={ag} imgClass="ens-mini-av" fallbackClass="ens-mini-av-fb" />
                      )}
                    </div>
                    <div className="ens-msg-body-wrap">
                      <div className="ens-msg-meta">
                        <span className="ens-msg-author">{m.author_name}</span>
                        {!isOwner && ag.role ? <span className="ens-msg-role">{ag.role}</span> : null}
                        <span className="ens-msg-time mono-num">{fmtCST(m.created_at, true)}</span>
                      </div>
                      <div className="ens-msg-text">{highlightMentions(m.body)}</div>
                      {m.meta?.attachments?.length > 0 && <div className="cc-media">
                        {m.meta.attachments.map(item => <Preview key={item.id} media={item} />)}
                      </div>}
                    </div>
                  </article>
                );
              })
            )}
            <div ref={feedEndRef} />
          </div>

          <form className="ens-composer" onSubmit={handleSend}>
            {mentionCandidates.length > 0 ? (
              <div className="ens-mention-pop" role="listbox">
                {mentionCandidates.map(c => (
                  <button
                    key={c.id}
                    type="button"
                    className="ens-mention-opt"
                    onClick={() => insertMention(c.name)}
                  >
                    <strong>@{c.name}</strong>
                    <span>{c.role || c.kind || ""}</span>
                  </button>
                ))}
              </div>
            ) : null}
            {files.length > 0 && <div className="cc-media cc-drafts">
              {files.map((file, i) => <Preview file={file} key={i} remove={sending ? null : () => setFiles(old => old.filter((_, idx) => idx !== i))} />)}
            </div>}
            <input hidden type="file" multiple ref={attachmentInput} accept="image/jpeg,image/png,image/webp,image/gif,video/mp4,video/webm,video/quicktime"
              onChange={e => { setFiles(addFiles(files, e.target.files, showToast)); e.target.value = ""; }} />
            <textarea
              aria-label="合奏消息"
              ref={inputRef}
              maxLength={7900}
              disabled={sending}
              onPaste={e => {
                if (!e.clipboardData.files.length) return;
                e.preventDefault();
                setFiles(addFiles(files, e.clipboardData.files, showToast));
              }}
              className="ens-input"
              rows={2}
              placeholder="输入消息，@ 成员，或粘贴图片和视频…"
              value={draft}
              onChange={e => handleDraftChange(e.target.value)}
              onKeyDown={e => {
                if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
                  e.preventDefault();
                  handleSend();
                } else if (e.key === "Escape") {
                  setMentionQuery(null);
                }
              }}
            />
            <div className="ens-composer-bar">
              <button type="button" className="pill-chip sm" disabled={sending || files.length >= 4}
                title="最多 4 个附件，每个 24 MiB" onClick={() => attachmentInput.current.click()}>＋ 附件</button>
              <button type="button" className="pill-chip sm" aria-pressed={broadcast}
                disabled={sending || !activeAgents.length} onClick={() => setBroadcast(v => !v)}>
                {broadcast ? "取消群发" : "群发"} · {activeAgents.length}
              </button>
              <button type="submit" className="pill-primary sm" disabled={sending || (!draft.trim() && !files.length)}>
                {sending ? "发送中…" : broadcast ? "发送给全体" : "发送"}
              </button>
            </div>
          </form>
        </div>

        {/* Right: Task Dispatch Card or Project Brief */}
        <aside className="ens-col ens-right" aria-label="任务调度与上下文">
          {currentTask ? (
            <div className="ens-task-panel">
              <div className="ens-sec-title">任务调度卡</div>
              <h3 className="ens-task-title">{currentTask.title}</h3>
              <div className="ens-task-meta-row">
                <span className="pill-chip sm">{currentTask.status || "待派"}</span>
                <span className="mono-code ens-task-id">{currentTask.id}</span>
              </div>
              {currentTask.summary ? <p className="ens-task-sum">{currentTask.summary}</p> : null}

              {["已派单", "待派"].includes(currentTask.status) ? (
                <div className="ens-field">
                <label className="ens-label" htmlFor="ens-assign-select">指派 / 改派执行者</label>
                <div className="ens-assign-row">
                  <select
                    id="ens-assign-select"
                    className="ens-select"
                    value={assignAgentId}
                    onChange={e => setAssignAgentId(e.target.value)}
                  >
                    <option value="">选择成员</option>
                    {assignable.map(ag => (
                      <option key={ag.id} value={ag.id}>
                        {ag.name} ({ag.role || ag.kind})
                      </option>
                    ))}
                  </select>
                  <button
                    type="button"
                    className="pill-primary sm"
                    disabled={!assignAgentId || assigning}
                    onClick={handleAssign}
                  >
                    {assigning ? "派单中" : "派给 TA"}
                  </button>
                </div>
              </div>

              ) : <div className="ens-task-sum">执行者 · {currentTask.assignee || "未知"}</div>}

              {Array.isArray(currentTask.acceptance_criteria) && currentTask.acceptance_criteria.length > 0 ? (
                <div className="ens-field">
                  <div className="ens-label">验收标准</div>
                  <ul className="ens-crit-list">
                    {currentTask.acceptance_criteria.map((c, i) => (
                      <li key={i}>{c}</li>
                    ))}
                  </ul>
                </div>
              ) : null}

              <div className="ens-task-foot">
                <button type="button" className="pill-chip sm" disabled={Boolean(draft.trim()) || sending}
                  title="写入输入框，点名和发送由你决定" onClick={draftReview}>起草复核指令</button>
                <button
                  type="button"
                  className="pill-chip sm"
                  onClick={() => onSelectView?.("agents")}
                >
                  前往任务推进验收 →
                </button>
              </div>
            </div>
          ) : (
            <div className="ens-task-panel">
              <div className="ens-sec-title">项目全局 Brief</div>
              <p className="ens-task-sum">
                {projectBrief
                  ? projectBrief
                  : "尚未填写项目 Brief。记忆模式设为 project 的强模型成员将在每次唤醒时自动读取此处内容。"}
              </p>
              <div className="ens-task-foot">
                <button type="button" className="pill-chip sm" disabled={Boolean(draft.trim()) || sending}
                  title="写入输入框，点名和发送由你决定" onClick={draftReview}>起草复核指令</button>
                <button
                  type="button"
                  className="pill-chip sm"
                  onClick={() => onSelectView?.("members")}
                >
                  去成员页编辑 Brief
                </button>
              </div>
            </div>
          )}
        </aside>
      </div>
    </section>
  );
}
