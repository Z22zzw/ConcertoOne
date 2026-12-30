import { useState } from "react";
import AgentAvatar from "./AgentAvatar";
import { fmtRel } from "../utils/format";
import { apiPost } from "../utils/api";

export const STATES = { running: "运行中", idle: "空闲", blocked: "卡点", done: "已完成", unknown: "未知" };

export function Activity({ agent }) {
  const a = agent.activity || {};
  const trigger = agent.trigger;
  return (
    <div className="cc-activity">
      <div><span className={`cc-state is-${a.state || "unknown"}`}>{STATES[a.state] || "未知"}</span>
        {a.running > 1 || (a.blocked > 0 && a.running > 0) ? ` · ${a.running} 项运行中` : null}
        {a.last_at && <time>{fmtRel(a.last_at)}</time>}
      </div>
      <p>{a.summary || "还没有执行回报"}</p>
      {a.last_activity && a.last_activity !== a.summary && <small>最近活动 · {a.last_activity}</small>}
      {a.blocker && !a.summary?.includes(a.blocker) && <small>卡点 · {a.blocker}</small>}
      {trigger && <small>最近触发 · {trigger.acked_at ? "已确认" : trigger.delivered_at ? "已领取" : "已入队，未确认"} · {fmtRel(trigger.created_at)}</small>}
    </div>
  );
}

export function Team({ agents, onSelectView }) {
  const active = agents.filter(a => a.status === "active");
  if (!active.length) return null;
  return (
    <section className="cc-team" aria-label="成员汇报">
      <div className="cc-section-head"><h2>成员汇报</h2><button className="pill-link" onClick={() => onSelectView("members")}>管理接入 →</button></div>
      <div className="cc-people">
        {active.map(agent => (
          <article key={agent.id}>
            <AgentAvatar agent={agent} imgClass="cc-avatar" fallbackClass="cc-avatar" />
            <div><strong>{agent.name}</strong><Activity agent={agent} /></div>
          </article>
        ))}
      </div>
    </section>
  );
}

const filters = [["review", "待验收"], ["blocked", "卡点"], ["running", "运行中"], ["unknown", "未知"]];
export function Queue({ tasks, error, openTasks }) {
  const ok = tasks?.available && !tasks.warning && !error;
  const queue = ok ? tasks.tasks.filter(t => ["已完成待验收", "卡点"].includes(t.status)) : [];
  return (
    <section className="card cc-queue">
      <div className="cc-section-head">
        <h2>任务进展</h2>
        <button className="pill-link" onClick={() => openTasks("all")}>全部任务 →</button>
      </div>
      <div className="cc-metrics">
        {filters.map(([id, label]) => <button key={id} className={`cc-metric is-${id}`} onClick={() => openTasks(id)}>
          <span>{label}</span><b className="mono-num">{ok ? tasks.counts[id] : "—"}</b>
        </button>)}
      </div>
      {!ok ? <p className="cc-empty">{error || tasks?.warning || (tasks ? "任务源不可用，状态未知" : "读取任务中…")}</p>
        : queue.length === 0 ? <p className="cc-empty">暂无待验收或卡点任务</p>
          : queue.slice(0, 3).map(t => <button className="cc-queue-item" key={t.id} onClick={() => openTasks(t.status === "卡点" ? "blocked" : "review", t.id)}>
            <span className={`cc-state is-${t.status === "卡点" ? "blocked" : "review"}`}>{t.status === "卡点" ? "卡点" : "待验收"}</span>
            <strong>{t.title}</strong><span>{t.assignee}</span>
          </button>)}
    </section>
  );
}

export function Dispatch({ agents, onChange, showToast }) {
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  async function submit(e) {
    e.preventDefault();
    if (busy) return;
    const data = Object.fromEntries(new FormData(e.currentTarget));
    setBusy(true);
    try {
      const id = crypto.randomUUID();
      await apiPost(`/api/tasks/${id}/assign`, {
        title: data.title.trim(), agent_id: data.member, summary: data.prompt.trim(),
        acceptance_criteria: data.criteria.split("\n").map(v => v.trim()).filter(Boolean)
      });
      showToast("任务已入队，等待成员接单");
      setOpen(false);
      onChange();
    } catch (err) {
      showToast(err.message, true);
    } finally {
      setBusy(false);
    }
  }
  return (
    <>
      <button className="pill-primary sm" onClick={() => setOpen(true)}>＋ 派发任务</button>
      {open && <div className="mem-modal-backdrop">
        <div role="dialog" aria-label="派发任务" className="mem-modal">
          <div className="mem-modal-head"><h3>派发任务</h3><button className="icon-btn" onClick={() => setOpen(false)}>✕</button></div>
          <form onSubmit={submit} className="mem-form">
            <label className="mem-field">任务名称<input name="title" className="mem-input" required maxLength={160} /></label>
            <label className="mem-field">执行者<select className="ens-select" name="member" required defaultValue="">
              <option value="" disabled>选择已批准的成员</option>
              {agents.filter(a => a.status === "active" && !a.private && a.scopes.includes("tasks:read")).map(a => <option key={a.id} value={a.id}>{a.name} · {a.wake_method}</option>)}
            </select></label>
            <label className="mem-field">任务指令<textarea name="prompt" className="mem-input" maxLength={600} required rows={4} /></label>
            <label className="mem-field">验收标准<textarea name="criteria" className="mem-input" placeholder="每行一条" rows={3} /></label>
            <button className="pill-primary" disabled={busy}>{busy ? "派发中…" : "确认派发"}</button>
          </form>
        </div>
      </div>}
    </>
  );
}
