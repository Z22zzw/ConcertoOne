import { Activity } from "../components/Workboard";
import { useCallback, useEffect, useMemo, useState } from "react";
import AgentAvatar from "../components/AgentAvatar";
import { apiFetch, apiPost } from "../utils/api";
import { fmtCSTDateTime, fmtRel } from "../utils/format";

const ALL_SCOPES = [
  { id: "tasks:read", label: "读取任务" },
  { id: "tasks:claim", label: "接单 (claim)" },
  { id: "tasks:progress", label: "汇报进度" },
  { id: "tasks:complete", label: "提交交付" },
  { id: "chat:read", label: "接收讨论与附件" },
  { id: "chat:post", label: "频道发言" }
];

const CAP_PRESETS = ["代码", "架构", "前端", "生图", "抢标", "交付", "监督"];

const INVITE_PRESETS = [
  { value: "codex-cli", label: "codex-cli（代码 / 执行）" },
  { value: "antigravity-cli", label: "antigravity-cli（Worker / 设计）" },
  { value: "marketplace-bot", label: "marketplace-bot（销售 / 成交自动脚本）" },
  { value: "generic", label: "通用 HTTP / ACP Bot" }
];

export default function MembersView({ watcher, agentsList, onAgentsChanged, showToast }) {
  const [invites, setInvites] = useState([]);
  const [brief, setBrief] = useState("");
  const [briefSaving, setBriefSaving] = useState(false);

  // Invite modal state
  const [inviteOpen, setInviteOpen] = useState(false);
  const [invLabel, setInvLabel] = useState("");
  const [invPreset, setInvPreset] = useState("codex-cli");
  const [invTtl, setInvTtl] = useState(24);
  const [invBusy, setInvBusy] = useState(false);
  const [createdInv, setCreatedInv] = useState(null);

  // Edit / Approve drawer state
  const [editing, setEditing] = useState(null);
  const [form, setForm] = useState(null);
  const [capInput, setCapInput] = useState("");
  const [saving, setSaving] = useState(false);
  const [rotatedToken, setRotatedToken] = useState(null);

  const loadAux = useCallback(async () => {
    try {
      const [invRes, brRes] = await Promise.all([
        apiFetch("/api/agents/invites"),
        apiFetch("/api/settings/project-brief")
      ]);
      setInvites(Array.isArray(invRes.invites) ? invRes.invites : []);
      setBrief(brRes.project_brief || "");
    } catch {
      // ignore on unauth preview
    }
  }, []);

  useEffect(() => {
    loadAux();
  }, [loadAux]);

  const pendingAgents = useMemo(
    () => (agentsList || []).filter(a => a.status === "pending"),
    [agentsList]
  );
  const otherAgents = useMemo(
    () => (agentsList || []).filter(a => a.status !== "pending"),
    [agentsList]
  );

  const openEditor = ag => {
    setEditing(ag);
    setRotatedToken(null);
    setCapInput("");
    setForm({
      role: ag.role || "",
      avatar: ag.avatar || "",
      capabilities: Array.isArray(ag.capabilities) ? [...ag.capabilities] : [],
      scopes: Array.isArray(ag.scopes) && (ag.scopes.length || ag.status !== "pending") ? [...ag.scopes] : ALL_SCOPES.map(s => s.id),
      memory_mode: ag.memory_mode || "none",
      persona: ag.persona || "",
      wake_method: ag.wake_method || "poll",
      wake_url: ag.wake_url || ""
    });
  };

  const handleCreateInvite = async e => {
    e.preventDefault();
    setInvBusy(true);
    try {
      const res = await apiPost("/api/agents/invites", {
        label: invLabel.trim(),
        preset_kind: invPreset,
        ttl_hours: Number(invTtl) || 24
      });
      setCreatedInv(res);
      setInvLabel("");
      loadAux();
      showToast?.("已生成一次性邀请链接");
    } catch (err) {
      showToast?.(err.message || "生成邀请失败", true);
    } finally {
      setInvBusy(false);
    }
  };

  const copyText = async (txt, label) => {
    try {
      await navigator.clipboard.writeText(txt);
      showToast?.(`已复制${label}`);
    } catch {
      showToast?.("复制失败，请手动选中复制", true);
    }
  };

  const handleRevokeInvite = async tokenId => {
    try {
      await apiPost(`/api/agents/invites/${tokenId}/revoke`, {});
      loadAux();
      showToast?.("已撤销邀请");
    } catch (err) {
      showToast?.(err.message || "撤销失败", true);
    }
  };

  const toggleScope = sc => {
    setForm(prev => ({
      ...prev,
      scopes: prev.scopes.includes(sc) ? prev.scopes.filter(x => x !== sc) : [...prev.scopes, sc]
    }));
  };

  const toggleCap = cap => {
    setForm(prev => ({
      ...prev,
      capabilities: prev.capabilities.includes(cap)
        ? prev.capabilities.filter(x => x !== cap)
        : [...prev.capabilities, cap]
    }));
  };

  const addCustomCap = () => {
    const v = capInput.trim();
    if (!v) return;
    if (!form.capabilities.includes(v)) {
      setForm(prev => ({ ...prev, capabilities: [...prev.capabilities, v] }));
    }
    setCapInput("");
  };

  const handleAvatarUpload = async (agId, file) => {
    if (!file) return;
    if (file.size > 1024 * 1024) {
      showToast?.("头像文件不能超过 1MB", true);
      return;
    }
    const reader = new FileReader();
    reader.onload = async () => {
      try {
        const res = await apiPost(`/api/agents/${agId}/avatar`, {
          data_base64: String(reader.result || "")
        });
        if (form && editing?.id === agId) {
          setForm(prev => ({ ...prev, avatar: res.avatar }));
        }
        onAgentsChanged?.();
        showToast?.("头像已更新");
      } catch (err) {
        showToast?.(err.message || "头像上传失败", true);
      }
    };
    reader.readAsDataURL(file);
  };

  const handleSaveAgent = async (approve = false) => {
    if (!editing || !form) return;
    setSaving(true);
    try {
      const endpoint = approve ? `/api/agents/${editing.id}/approve` : `/api/agents/${editing.id}`;
      const res = await apiPost(endpoint, form);
      setEditing(res.agent || editing);
      onAgentsChanged?.();
      showToast?.(approve ? `已批准激活 ${editing.name}` : `已保存 ${editing.name} 配置`);
      if (approve) setEditing(null);
    } catch (err) {
      showToast?.(err.message || "保存失败", true);
    } finally {
      setSaving(false);
    }
  };

  const handleDisable = async ag => {
    try {
      await apiPost(`/api/agents/${ag.id}/disable`, {});
      onAgentsChanged?.();
      setEditing(null);
      showToast?.(`已禁用 ${ag.name}`);
    } catch (err) {
      showToast?.(err.message || "操作失败", true);
    }
  };

  const handleRotate = async ag => {
    try {
      const res = await apiPost(`/api/agents/${ag.id}/rotate-token`, {});
      setRotatedToken(res.token);
      onAgentsChanged?.();
      showToast?.("已轮换 Token，旧 Token 立即失效");
    } catch (err) {
      showToast?.(err.message || "轮换失败", true);
    }
  };

  const handleSaveBrief = async () => {
    setBriefSaving(true);
    try {
      await apiPost("/api/settings/project-brief", { project_brief: brief });
      showToast?.("项目 Brief 已保存");
    } catch (err) {
      showToast?.(err.message || "保存失败", true);
    } finally {
      setBriefSaving(false);
    }
  };

  return (
    <section className="view-pane" aria-label="成员与邀请管理">
      <div className="view-head">
        <div>
          <h1 className="view-title">成员与接入</h1>
          <p className="view-sub">通过一次性邀请链接接入任意 Agent / Bot，分配身份、头像、权限、记忆模式与唤醒方式</p>
        </div>
        <div className="view-controls">
          <button
            type="button"
            className="pill-primary sm"
            onClick={() => {
              setCreatedInv(null);
              setInviteOpen(true);
            }}
          >
            + 邀请 Agent
          </button>
        </div>
      </div>

      <div className="mem-card cc-watcher">
        <div>
          <h2>维护者通知</h2>
          <p>交付、卡点和待审批会送入维护者收件箱。可在成员设置里选择轮询或 Webhook。</p>
        </div>
        <select className="ens-select" value={watcher} aria-label="维护者" onChange={async e => {
          try {
            await apiPost("/api/agents/watcher", { agent_id: e.target.value });
            await onAgentsChanged();
            showToast("已更新维护者");
          } catch (err) { showToast(err.message, true); }
        }}>
          <option value="">未启用</option>
          {agentsList.filter(a => a.can_chat).map(a => <option value={a.id} key={a.id}>{a.name} · {a.wake_method}</option>)}
        </select>
      </div>
      {/* Pending Approvals */}
      {pendingAgents.length > 0 ? (
        <div className="mem-card mem-pending-box">
          <div className="mem-card-head">
            <h2>待审批接入 ({pendingAgents.length})</h2>
            <span className="mem-hint">新注册成员在批准前无法读取任务或群聊</span>
          </div>
          <div className="mem-grid">
            {pendingAgents.map(ag => (
              <article className="mem-agent-card is-pending" key={ag.id}>
                <div className="mem-ag-top">
                  <AgentAvatar agent={ag} imgClass="mem-av" fallbackClass="mem-av-fb" />
                  <div className="mem-ag-info">
                    <div className="mem-ag-name">{ag.name}</div>
                    <div className="mem-ag-sub">{ag.kind} · 邀请：{ag.invite_label || "—"}</div>
                  </div>
                  <span className="pill-chip sm warn">待审批</span>
                </div>
                {ag.description ? <p className="mem-ag-desc">{ag.description}</p> : null}
                <div className="mem-ag-actions">
                  <button type="button" className="pill-primary sm" onClick={() => openEditor(ag)}>
                    配置并批准
                  </button>
                  <button type="button" className="pill-chip sm danger" onClick={() => handleDisable(ag)}>
                    拒绝/禁用
                  </button>
                </div>
              </article>
            ))}
          </div>
        </div>
      ) : null}

      {/* Registered Members */}
      <div className="mem-card">
        <div className="mem-card-head">
          <h2>已注册成员 ({otherAgents.length})</h2>
          <span className="mem-hint">最终验收权仅属 Owner，不可授予任何 Agent</span>
        </div>
        {otherAgents.length === 0 ? (
          <div className="empty-state">
            暂无已激活成员。点击右上角「+ 邀请 Agent」生成一次性链接发给 执行者 即可接入。
          </div>
        ) : (
          <div className="mem-grid">
            {otherAgents.map(ag => (
              <article className={`mem-agent-card is-${ag.status}`} key={ag.id}>
                <div className="mem-ag-top">
                  <AgentAvatar agent={ag} imgClass="mem-av" fallbackClass="mem-av-fb" />
                  <div className="mem-ag-info">
                    <div className="mem-ag-name">{ag.name}</div>
                    <div className="mem-ag-sub">
                      {ag.role || "未设角色"} · {ag.kind}
                    </div>
                  </div>
                  <span className={`pill-chip sm ${ag.status === "active" ? "ok" : ""}`}>
                    {ag.status === "active" ? "已激活" : "已禁用"}
                  </span>
                </div>

                {ag.private && <span className="mem-hint">不加入合奏频道</span>}
                <Activity agent={ag} />
                <div className="mem-tags">
                  <span className="tool-pill">记忆: {ag.memory_mode}</span>
                  <span className="tool-pill">唤醒: {ag.wake_method}</span>
                  {(ag.capabilities || []).map(c => (
                    <span className="tool-pill" key={c}>{c}</span>
                  ))}
                </div>

                <div className="mem-ag-foot">
                  <span className="mem-last-seen">
                    {ag.last_seen_at ? `最近连接 ${fmtRel(ag.last_seen_at)}` : "尚未在线轮询"}
                  </span>
                  <button type="button" className="pill-chip sm" onClick={() => openEditor(ag)}>
                    编辑权限 / 头像
                  </button>
                </div>
              </article>
            ))}
          </div>
        )}
      </div>

      {/* Project Global Brief */}
      <div className="mem-card">
        <div className="mem-card-head">
          <h2>项目全局 Brief</h2>
          <span className="mem-hint">记忆模式为 project 的强模型成员每次唤醒都会读取这段上下文</span>
        </div>
        <textarea
          className="mem-textarea"
          rows={5}
          placeholder="填写 Concerto 当前目标、架构约定、禁止事项与核心文件路径…"
          value={brief}
          onChange={e => setBrief(e.target.value)}
        />
        <div style={{ marginTop: 12, display: "flex", justifyContent: "flex-end" }}>
          <button type="button" className="pill-primary sm" disabled={briefSaving} onClick={handleSaveBrief}>
            {briefSaving ? "保存中…" : "保存 Brief"}
          </button>
        </div>
      </div>

      {/* Invite History */}
      <div className="mem-card">
        <div className="mem-card-head">
          <h2>邀请链接记录 ({invites.length})</h2>
          <span className="mem-hint">明文仅在生成时展示一次，库内仅存 SHA-256 哈希</span>
        </div>
        {invites.length === 0 ? (
          <div className="empty-state">暂无邀请记录</div>
        ) : (
          <div className="mem-inv-list">
            {invites.map(inv => (
              <div className="mem-inv-row" key={inv.token_id}>
                <span className="mono-code">{inv.token_id}</span>
                <span className={`pill-chip sm ${inv.state === "active" ? "ok" : ""}`}>{inv.state}</span>
                <span>{inv.preset_kind}</span>
                <span className="mem-inv-lbl">{inv.label || "—"}</span>
                <span className="mem-last-seen">到期 {fmtCSTDateTime(inv.expires_at)}</span>
                {inv.state === "active" ? (
                  <button type="button" className="pill-chip sm danger" onClick={() => handleRevokeInvite(inv.token_id)}>
                    撤销
                  </button>
                ) : (
                  <span className="mem-last-seen">{inv.used_by || "—"}</span>
                )}
              </div>
            ))}
          </div>
        )}
      </div>

      {/* Invite Modal */}
      {inviteOpen ? (
        <div className="mem-modal-backdrop" onClick={() => setInviteOpen(false)}>
          <div className="mem-modal" onClick={e => e.stopPropagation()}>
            <div className="mem-modal-head">
              <h3>生成一次性 Agent / ACP 邀请</h3>
              <button type="button" className="icon-btn" onClick={() => setInviteOpen(false)}>✕</button>
            </div>
            {!createdInv ? (
              <form onSubmit={handleCreateInvite} className="mem-form">
                <div className="mem-field">
                  <label className="ens-label">预设接入类型</label>
                  <select className="ens-select" value={invPreset} onChange={e => setInvPreset(e.target.value)}>
                    {INVITE_PRESETS.map(p => (
                      <option key={p.value} value={p.value}>{p.label}</option>
                    ))}
                  </select>
                </div>

                <div className="mem-form-row">
                  <div className="mem-field" style={{ flex: 2 }}>
                    <label className="ens-label">备注标签</label>
                    <input
                      className="mem-input"
                      value={invLabel}
                      onChange={e => setInvLabel(e.target.value)}
                      placeholder="例如：VPS Codex / 销售抢标 Bot"
                      maxLength={80}
                    />
                  </div>
                  <div className="mem-field" style={{ flex: 1 }}>
                    <label className="ens-label">有效期（小时）</label>
                    <input
                      className="mem-input"
                      type="number"
                      min={1}
                      max={720}
                      value={invTtl}
                      onChange={e => setInvTtl(e.target.value)}
                    />
                  </div>
                </div>

                <div className="mem-modal-foot">
                  <button type="button" className="pill-chip sm" onClick={() => setInviteOpen(false)}>取消</button>
                  <button type="submit" className="pill-primary sm" disabled={invBusy}>
                    {invBusy ? "生成中…" : "生成邀请"}
                  </button>
                </div>
              </form>
            ) : (() => {
              const rawTok = String(createdInv.url || "").split("/join/")[1] || "";
              const baseUrl = String(createdInv.url || "").split("/join/")[0] || window.location.origin;
              const cliCmd = `(umask 077; mkdir -p ~/.config/concerto && cd ~/.config/concerto && test ! -e agent.json && curl -fsS -X POST "${baseUrl}/agent-api/register" -H "Content-Type: application/json" -d '{"invite":"${rawTok}","name":"${invPreset}","kind":"${invPreset}","capabilities":["代码","交付"]}' -o agent.json)`;
              return (
                <div className="mem-form">
                  <p className="mem-hint">
                    一次性有效，到期 {fmtCSTDateTime(createdInv.expires_at)} CST · 仅发送给目标成员，请勿公开链接。
                  </p>
                  <div className="mem-field">
                    <label className="ens-label">终端注册，先将 name 改为唯一代号</label>
                    <div className="mem-copy-box mono-code">{cliCmd}</div>
                  </div>
                  <div className="mem-field">
                    <label className="ens-label">一次性接入指南</label>
                    <div className="mem-copy-box mono-code">{createdInv.url}</div>
                  </div>
                  <div className="mem-modal-foot">
                    <button type="button" className="pill-chip sm" onClick={() => copyText(createdInv.url, "ACP 协议链接")}>
                      复制协议 URL
                    </button>
                    <button type="button" className="pill-primary sm" onClick={() => copyText(cliCmd, "一键注册命令")}>
                      复制终端命令
                    </button>
                  </div>
                </div>
              );
            })()}
          </div>
        </div>
      ) : null}

      {/* Edit / Approve Drawer */}
      {editing && form ? (
        <div className="mem-modal-backdrop" onClick={() => setEditing(null)}>
          <div className="mem-modal mem-drawer" onClick={e => e.stopPropagation()}>
            <div className="mem-modal-head">
              <h3>{editing.status === "pending" ? `审批成员：${editing.name}` : `编辑成员：${editing.name}`}</h3>
              <button type="button" className="icon-btn" onClick={() => setEditing(null)}>✕</button>
            </div>

            <div className="mem-form">
              <div className="mem-av-edit-row">
                <AgentAvatar agent={{ ...editing, avatar: form.avatar }} imgClass="mem-av" fallbackClass="mem-av-fb" />
                <div className="mem-field" style={{ flex: 1 }}>
                  <label className="ens-label">头像路径或上传（≤1MB PNG/JPG/WebP）</label>
                  <input
                    className="mem-input"
                    value={form.avatar}
                    onChange={e => setForm(p => ({ ...p, avatar: e.target.value }))}
                    placeholder="/"
                  />
                </div>
                <label className="pill-chip sm" style={{ cursor: "pointer" }}>
                  上传
                  <input
                    type="file"
                    accept="image/png,image/jpeg,image/webp"
                    style={{ display: "none" }}
                    onChange={e => handleAvatarUpload(editing.id, e.target.files?.[0])}
                  />
                </label>
              </div>

              <div className="mem-field">
                <label className="ens-label">角色定位</label>
                <input
                  className="mem-input"
                  value={form.role}
                  onChange={e => setForm(p => ({ ...p, role: e.target.value }))}
                  placeholder="例如：代码执行 / 销售抢标 / 总监督"
                />
              </div>

              <label className="ens-label">能力标签</label>
              <div className="reason-tags-row">
                {CAP_PRESETS.map(c => (
                  <button
                    key={c}
                    type="button"
                    className={`reason-tag-pill${form.capabilities.includes(c) ? " active" : ""}`}
                    onClick={() => toggleCap(c)}
                  >
                    {c}
                  </button>
                ))}
              </div>
              <div className="ens-assign-row">
                <input
                  className="mem-input"
                  value={capInput}
                  onChange={e => setCapInput(e.target.value)}
                  placeholder="自定义能力标签"
                  onKeyDown={e => {
                    if (e.key === "Enter") {
                      e.preventDefault();
                      addCustomCap();
                    }
                  }}
                />
                <button type="button" className="pill-chip sm" onClick={addCustomCap}>添加</button>
              </div>

              <label className="ens-label">权限 Scopes（验收权不可授予 Agent）</label>
              <div className="mem-scopes-grid">
                {ALL_SCOPES.map(sc => (
                  <label className="mem-scope-item" key={sc.id}>
                    <input
                      type="checkbox"
                      checked={form.scopes.includes(sc.id)}
                      onChange={() => toggleScope(sc.id)}
                    />
                    <span>{sc.label}</span>
                  </label>
                ))}
              </div>

              <div className="mem-two-col">
                <div>
                  <label className="ens-label">记忆模式</label>
                  <select
                    className="ens-select"
                    value={form.memory_mode}
                    onChange={e => setForm(p => ({ ...p, memory_mode: e.target.value }))}
                  >
                    <option value="none">none（仅当前消息+任务）</option>
                    <option value="persona">persona（附带角色人设）</option>
                    <option value="project">project（附带项目 Brief）</option>
                  </select>
                </div>
                <div>
                  <label className="ens-label">唤醒方式</label>
                  <select
                    className="ens-select"
                    value={form.wake_method}
                    onChange={e => setForm(p => ({ ...p, wake_method: e.target.value }))}
                  >
                    <option value="poll">poll（Runner 长轮询）</option>
                    <option value="webhook">webhook（POST 回调）</option>
                    <option value="cdp">cdp（PC 桥接唤醒 Chrome）</option>
                  </select>
                </div>
              </div>

              {form.wake_method === "webhook" ? (
                <div className="mem-field">
                  <label className="ens-label">Webhook URL（仅 https 或本机回环）</label>
                  <input
                    className="mem-input"
                    value={form.wake_url}
                    onChange={e => setForm(p => ({ ...p, wake_url: e.target.value }))}
                    placeholder="https://bot.example.com/reply"
                  />
                </div>
              ) : null}

              {form.memory_mode === "persona" ? (
                <div>
                  <label className="ens-label">角色人设</label>
                  <textarea
                    className="mem-textarea"
                    rows={3}
                    value={form.persona}
                    onChange={e => setForm(p => ({ ...p, persona: e.target.value }))}
                    placeholder="填写该 Agent 的性格、语气与边界…"
                  />
                </div>
              ) : null}

              {rotatedToken ? (
                <div className="mem-copy-box mono-code">
                  <div>新 Token（仅显示一次）：</div>
                  <div style={{ marginTop: 4 }}>{rotatedToken}</div>
                  <button
                    type="button"
                    className="pill-chip sm"
                    style={{ marginTop: 8 }}
                    onClick={() => copyText(rotatedToken, "新 Token")}
                  >
                    复制新 Token
                  </button>
                </div>
              ) : null}

              <div className="mem-modal-foot">
                {editing.status !== "pending" ? (
                  <>
                    <button type="button" className="pill-chip sm" onClick={() => handleRotate(editing)}>
                      轮换 Token
                    </button>
                    <button type="button" className="pill-chip sm danger" onClick={() => handleDisable(editing)}>
                      禁用
                    </button>
                  </>
                ) : null}
                <div style={{ flex: 1 }} />
                <button type="button" className="pill-chip sm" onClick={() => setEditing(null)}>取消</button>
                {editing.status === "pending" ? (
                  <button type="button" className="pill-primary sm" disabled={saving} onClick={() => handleSaveAgent(true)}>
                    {saving ? "审批中…" : "批准并激活"}
                  </button>
                ) : (
                  <button type="button" className="pill-primary sm" disabled={saving} onClick={() => handleSaveAgent(false)}>
                    {saving ? "保存中…" : "保存配置"}
                  </button>
                )}
              </div>
            </div>
          </div>
        </div>
      ) : null}
    </section>
  );
}
