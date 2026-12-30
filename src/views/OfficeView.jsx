import { STATES } from "../components/Workboard";
import { useMemo, useState } from "react";
import { apiPost } from "../utils/api";
import { fmtRel } from "../utils/format";

const STAGE_META = {
  bidding:   { label: "抢标中",     cls: "is-bid",  dept: "sales" },
  coding:    { label: "开发中",     cls: "is-code", dept: "tech" },
  reviewing: { label: "复核中", cls: "is-rev",  dept: "tech" },
  submitted: { label: "已提交等款", cls: "is-sub",  dept: "closing" },
  paid:      { label: "已打款", cls: "is-paid", dept: "closing" },
  alert:     { label: "红警异常",   cls: "is-err",  dept: "muse" }
};

const actors = [
  ["sales", "sales", "chibi-dragon", "销售"],
  ["intern", "intern", "intern-dragon", "实习生"],
  ["tech_worker", "worker", "worker-catgirl", "Worker"],
  ["tech_astra", "astra", "astra-dragon", "Astra"],
  ["muse", "muse", "muse-fox", "Muse"]
];

function OfficeActor({ actor, station, alerts, ttl }) {
  const [key, position, sprite, name] = actor;
  const alert = alerts.find(a => a.station_id === key || key === "muse");
  const status = station?.status;
  const age = Date.now() / 1000 - station?.updated_at;
  const live = age >= 0 && age <= ttl;
  const state = alert || ["alert", "blocked"].includes(status) ? "blocked"
    : !live ? "unknown" : ["coding", "bidding", "reviewing", "shipping", "running"].includes(status) ? "running"
    : ["idle", "watching", "standby"].includes(status) ? "idle" : status === "done" ? "done" : "unknown";
  const pose = key === "muse" ? { running: "walk", blocked: "alert", done: "heart" }
    : key === "tech_astra" ? { running: "work", idle: "tea", done: "walk" }
    : { running: "work", done: "cheer" };
  const src = key === "intern" ? sprite : sprite + "-" + (pose[state] || "idle");
  const note = alert?.title || (state === "unknown" ? "" : station?.bubble);
  return (
    <div className={`px-map-actor pos-${position} cc-actor is-${state}`} title={note || STATES[state]}>
      {note && <div className={`px-map-bubble${state === "blocked" ? " is-alert" : ""}`}>{note}</div>}
      <img src={`/assets/office/${src}.png`} alt={station?.name || name} className="px-map-sprite" />
      <div className="px-map-plate">{name} · {STATES[state]}</div>
    </div>
  );
}

function money(amount) {
  return Number.isFinite(amount) ? `$${amount.toFixed(2)}` : "未知";
}

export default function OfficeView({ marketplaceData, onRefresh, showToast }) {
  const [filter, setFilter] = useState("all");
  const [selectedOrder, setSelectedOrder] = useState(null);
  const [newOrderOpen, setNewOrderOpen] = useState(false);
  const [alertModalOpen, setAlertModalOpen] = useState(false);
  const [busyId, setBusyId] = useState("");

  // New order form
  const [ordId, setOrdId] = useState("");
  const [ordTitle, setOrdTitle] = useState("");
  const [ordAmt, setOrdAmt] = useState("");
  const [ordStage, setOrdStage] = useState("coding");
  const [ordRole, setOrdRole] = useState("tech_worker");
  const [ordRepo, setOrdRepo] = useState("");
  const [ordSummary, setOrdSummary] = useState("");

  // Red alert form
  const [alKind, setAlKind] = useState("quota_exceeded");
  const [alStation, setAlStation] = useState("sales");
  const [alTitle, setAlTitle] = useState("");
  const [alMsg, setAlMsg] = useState("");

  const stations = marketplaceData?.stations || {};
  const orders = marketplaceData?.orders || [];
  const alerts = marketplaceData?.alerts || [];
  const summary = marketplaceData?.summary || {};

  const closingOrders = useMemo(
    () => orders.filter(o => o.stage === "submitted" || o.stage === "paid"),
    [orders]
  );
  const filteredOrders = useMemo(() => {
    if (filter === "active") return orders.filter(o => ["bidding", "coding", "reviewing", "alert"].includes(o.stage));
    if (filter === "submitted") return orders.filter(o => o.stage === "submitted");
    if (filter === "paid") return orders.filter(o => o.stage === "paid");
    return orders;
  }, [orders, filter]);

  const hasAlerts = alerts.length > 0;
  const handleMoveStage = async (order, nextStage) => {
    setBusyId(order.order_id);
    try {
      const meta = STAGE_META[nextStage] || STAGE_META.coding;
      await apiPost(`/api/marketplace/orders/${encodeURIComponent(order.order_id)}/stage`, {
        stage: nextStage,
        dept: meta.dept
      });
      await onRefresh?.();
      if (selectedOrder?.order_id === order.order_id) {
        setSelectedOrder(prev => (prev ? { ...prev, stage: nextStage, dept: meta.dept } : null));
      }
      showToast?.(`#${order.order_id} 已切至「${meta.label}」`);
    } catch (err) {
      showToast?.(err.message || "更新失败", true);
    } finally {
      setBusyId("");
    }
  };

  const handleCreateOrder = async e => {
    e.preventDefault();
    if (!ordId.trim()) {
      showToast?.("请填写订单号", true);
      return;
    }
    setBusyId("create");
    try {
      await apiPost("/api/marketplace/orders", {
        order_id: ordId.trim(),
        title: ordTitle.trim() || `Marketplace #${ordId.trim().replace(/^#/, "")}`,
        amount_usd: ordAmt ? Number(ordAmt) : null,
        stage: ordStage,
        dept: STAGE_META[ordStage]?.dept || "tech",
        assignee_role: ordRole,
        repo_url: ordRepo.trim(),
        summary: ordSummary.trim()
      });
      setOrdAmt("");
      setOrdId("");
      setOrdTitle("");
      setOrdRepo("");
      setOrdSummary("");
      setNewOrderOpen(false);
      await onRefresh?.();
      showToast?.("新单已进入像素办公室！");
    } catch (err) {
      showToast?.(err.message || "创建失败", true);
    } finally {
      setBusyId("");
    }
  };

  const handleRaiseAlert = async e => {
    e.preventDefault();
    setBusyId("alert");
    try {
      await apiPost("/api/marketplace/alerts", {
        kind: alKind,
        station_id: alStation,
        title: alTitle.trim() || "红色告警：需要 Owner 查看",
        message: alMsg.trim()
      });
      setAlertModalOpen(false);
      await onRefresh?.();
      showToast?.("告警已记录");
    } catch (err) {
      showToast?.(err.message || "触发失败", true);
    } finally {
      setBusyId("");
    }
  };

  const handleAckAlert = async alertId => {
    setBusyId(alertId);
    try {
      await apiPost(`/api/marketplace/alerts/${encodeURIComponent(alertId)}/ack`, {});
      await onRefresh?.();
      showToast?.("告警已确认");
    } catch (err) {
      showToast?.(err.message || "解除失败", true);
    } finally {
      setBusyId("");
    }
  };

  return (
    <section className="view-pane px-office-view" aria-label="Marketplace 像素办公室">
      {/* Top Header */}
      <div className="view-head px-office-head">
        <div>
          <h1 className="view-title">Marketplace 像素办公室</h1>
          <p className="view-sub">工位动作跟随订单与工位回报。长时间没有新回报时显示未知。</p>
        </div>
        <div className="view-controls">
          <button type="button" className="pill-chip sm" onClick={() => setAlertModalOpen(true)}>
            记录告警
          </button>
          <button type="button" className="pill-primary sm" onClick={() => setNewOrderOpen(true)}>
            + 新建单子
          </button>
        </div>
      </div>

      {marketplaceData?.error && <div className="banner-err">工位和订单读取失败，状态未知</div>}
      <div className="px-kpi-strip">
        {[
          ["托管中金额", money(summary.escrow_usd), "is-gold"],
          ["已打款", money(summary.paid_usd), "is-paid"],
          ["抢标中", summary.active_bids ?? "未知", "is-bid"],
          ["待处理告警", summary.alert_count ?? "未知", hasAlerts ? "is-alert" : ""]
        ].map(([label, value, cls]) => (
          <div key={label} className={`px-kpi-card ${cls}`}>
            <span className="px-kpi-lbl">{label}</span>
            <strong className="px-kpi-val mono-num">{value}</strong>
          </div>
        ))}
      </div>

      {/* Red Alert Siren Banner */}
      {hasAlerts ? (
        <div className="px-alert-stack" role="alert">
          {alerts.map(al => (
            <div className="px-alert-banner" key={al.id}>
              <div className="px-alert-left">
                <span className="px-siren-dot" />
                <div>
                  <div className="px-alert-title">{al.title}</div>
                  <div className="px-alert-msg">
                    {al.message || "待查看"} · {fmtRel(al.created_at)}
                  </div>
                </div>
              </div>
              <button
                type="button"
                className="pill-primary sm"
                disabled={busyId === al.id}
                onClick={() => handleAckAlert(al.id)}
              >
                我知道了 · 解除红警
              </button>
            </div>
          ))}
        </div>
      ) : null}

      {/* Real 16:9 Cozy Pixel Office Interior Stage */}
      <div className={`px-map-shell${hasAlerts ? " has-alert" : ""}`}>
        <div className="px-map-stage">
          <img
            src=""
            alt="Marketplace 像素办公室全景"
            className="px-map-bg"
          />

          {actors.map(actor => <OfficeActor key={actor[0]} actor={actor} station={stations[actor[0]]}
            alerts={alerts} ttl={marketplaceData?.activity_ttl || 1800} />)}

          {/* CLOSING PARCEL OVERLAY (左下成交打包台) */}
          <div className="px-map-parcels">
            <div className="px-map-bubble is-closing-bubble">成交台 · 已提交 {summary.submitted_count ?? "未知"}</div>
            <div className="px-parcel-stack is-center">
              {closingOrders.slice(0, 4).map(o => (
                <button
                  key={o.order_id}
                  type="button"
                  className={`px-parcel-chip ${o.stage === "paid" ? "is-paid" : ""}`}
                  onClick={() => setSelectedOrder(o)}
                  title={`查看订单 #${o.order_id}`}
                >
                  <span>#{o.order_id}</span>
                  <strong className="mono-num">{money(o.amount_usd)}</strong>
                </button>
              ))}
            </div>
          </div>

        </div>
      </div>

      {/* Compact Order Conveyor List */}
      <div className="px-orders-panel">
        <div className="px-orders-head">
          <h2>订单 ({marketplaceData?.summary ? filteredOrders.length : "未知"})</h2>
          <div className="px-filter-pills">
            {[
              ["all", "全部"],
              ["active", "进行中"],
              ["submitted", "已提交等打款"],
              ["paid", "已落袋"]
            ].map(([k, lbl]) => (
              <button
                key={k}
                type="button"
                className={`pill-chip sm${filter === k ? " active" : ""}`}
                onClick={() => setFilter(k)}
              >
                {lbl}
              </button>
            ))}
          </div>
        </div>

        <div className="px-order-grid">
          {filteredOrders.map(o => {
            const st = STAGE_META[o.stage] || { label: "未知", cls: "" };
            return (
              <article className={`px-order-card ${st.cls}`} key={o.order_id}>
                <div className="px-order-top">
                  <div className="px-order-id-row">
                    <strong className="mono-num">#{o.order_id}</strong>
                    <span className={`px-stage-pill ${st.cls}`}>{st.label}</span>
                  </div>
                  <span className="px-order-amt mono-num">{money(o.amount_usd)}</span>
                </div>
                <div className="px-order-title">{o.title}</div>
                {o.summary ? <p className="px-order-sum">{o.summary}</p> : null}
                <div className="px-order-foot">
                  <div className="px-order-links">
                    {o.repo_url ? (
                      <a href={o.repo_url} target="_blank" rel="noreferrer" className="px-repo-link">
                        GitHub 仓库 ↗
                      </a>
                    ) : (
                      <span className="px-muted">待建仓</span>
                    )}
                  </div>
                  <div className="px-order-actions">
                    {o.stage !== "paid" ? (
                      <button
                        type="button"
                        className="pill-chip sm"
                        disabled={busyId === o.order_id}
                        onClick={() => handleMoveStage(o, o.stage === "submitted" ? "paid" : "submitted")}
                      >
                        {o.stage === "submitted" ? "💰 标记已打款" : "→ 标记已提交"}
                      </button>
                    ) : null}
                    <button type="button" className="pill-chip sm" onClick={() => setSelectedOrder(o)}>
                      详情
                    </button>
                  </div>
                </div>
              </article>
            );
          })}
        </div>
      </div>

      {/* Order Detail / Diff Modal */}
      {selectedOrder ? (
        <div className="mem-modal-backdrop" onClick={() => setSelectedOrder(null)}>
          <div className="mem-modal" onClick={e => e.stopPropagation()}>
            <div className="mem-modal-head">
              <h3>
                订单 #{selectedOrder.order_id} · {money(selectedOrder.amount_usd)}
              </h3>
              <button type="button" className="icon-btn" onClick={() => setSelectedOrder(null)}>✕</button>
            </div>
            <div className="mem-form">
              <div className="px-detail-meta">
                <span className={`px-stage-pill ${(STAGE_META[selectedOrder.stage] || { label: "未知", cls: "" }).cls}`}>
                  {(STAGE_META[selectedOrder.stage] || { label: "未知", cls: "" }).label}
                </span>
                {selectedOrder.repo_url ? (
                  <a href={selectedOrder.repo_url} target="_blank" rel="noreferrer" className="px-repo-link">
                    {selectedOrder.repo_url} ↗
                  </a>
                ) : null}
              </div>
              <p className="px-detail-sum">{selectedOrder.summary || "暂无摘要"}</p>
              {selectedOrder.diff_preview ? (
                <pre className="px-diff-box">{selectedOrder.diff_preview}</pre>
              ) : null}
              <div className="px-stage-switch-row">
                {Object.entries(STAGE_META).map(([k, m]) => (
                  <button
                    key={k}
                    type="button"
                    className={`pill-chip sm${selectedOrder.stage === k ? " active" : ""}`}
                    disabled={busyId === selectedOrder.order_id}
                    onClick={() => handleMoveStage(selectedOrder, k)}
                  >
                    {m.label}
                  </button>
                ))}
              </div>
            </div>
          </div>
        </div>
      ) : null}

      {/* New Order Modal */}
      {newOrderOpen ? (
        <div className="mem-modal-backdrop" onClick={() => setNewOrderOpen(false)}>
          <div className="mem-modal" onClick={e => e.stopPropagation()}>
            <div className="mem-modal-head">
              <h3>新建 Marketplace 订单</h3>
              <button type="button" className="icon-btn" onClick={() => setNewOrderOpen(false)}>✕</button>
            </div>
            <form onSubmit={handleCreateOrder} className="mem-form">
              <div className="mem-form-row">
                <div className="mem-field">
                  <label className="ens-label">订单号</label>
                  <input
                    className="mem-input"
                    value={ordId}
                    onChange={e => setOrdId(e.target.value)}
                    placeholder="如 23001"
                    required
                  />
                </div>
                <div className="mem-field">
                  <label className="ens-label">金额 (USD)</label>
                  <input
                    className="mem-input"
                    type="number"
                    step="0.01"
                    min="0"
                    value={ordAmt}
                    onChange={e => setOrdAmt(e.target.value)}
                  />
                </div>
              </div>
              <div className="mem-field">
                <label className="ens-label">标题</label>
                <input
                  className="mem-input"
                  value={ordTitle}
                  onChange={e => setOrdTitle(e.target.value)}
                  placeholder="可选，留空自动填 Marketplace #订单号"
                />
              </div>
              <div className="mem-form-row">
                <div className="mem-field">
                  <label className="ens-label">当前阶段</label>
                  <select className="ens-select" value={ordStage} onChange={e => setOrdStage(e.target.value)}>
                    {Object.entries(STAGE_META).map(([k, m]) => (
                      <option key={k} value={k}>{m.label}</option>
                    ))}
                  </select>
                </div>
                <div className="mem-field">
                  <label className="ens-label">技术执行位</label>
                  <select className="ens-select" value={ordRole} onChange={e => setOrdRole(e.target.value)}>
                    <option value="tech_worker">Worker猫娘</option>
                    <option value="tech_astra">Astra 大LeadAgent</option>
                    <option value="sales">Q版降智LeadAgent</option>
                  </select>
                </div>
              </div>
              <div className="mem-field">
                <label className="ens-label">GitHub 仓库链接（可选）</label>
                <input
                  className="mem-input"
                  value={ordRepo}
                  onChange={e => setOrdRepo(e.target.value)}
                  placeholder="https://github.com/Z22zzw/marketplace-..."
                />
              </div>
              <div className="mem-field">
                <label className="ens-label">交付摘要（可选）</label>
                <input
                  className="mem-input"
                  value={ordSummary}
                  onChange={e => setOrdSummary(e.target.value)}
                  placeholder="简述交付内容或进度"
                />
              </div>
              <div className="mem-modal-foot">
                <button type="button" className="pill-chip sm" onClick={() => setNewOrderOpen(false)}>取消</button>
                <button type="submit" className="pill-primary sm" disabled={busyId === "create"}>
                  {busyId === "create" ? "提交中…" : "放进办公室"}
                </button>
              </div>
            </form>
          </div>
        </div>
      ) : null}

      {/* Raise Red Alert Modal */}
      {alertModalOpen ? (
        <div className="mem-modal-backdrop" onClick={() => setAlertModalOpen(false)}>
          <div className="mem-modal" onClick={e => e.stopPropagation()}>
            <div className="mem-modal-head">
              <h3>记录告警</h3>
              <button type="button" className="icon-btn" onClick={() => setAlertModalOpen(false)}>✕</button>
            </div>
            <form onSubmit={handleRaiseAlert} className="mem-form">
              <div className="mem-form-row">
                <div className="mem-field">
                  <label className="ens-label">告警类型</label>
                  <select className="ens-select" value={alKind} onChange={e => setAlKind(e.target.value)}>
                    <option value="quota_exceeded">账号额度打穿 (429)</option>
                    <option value="cookie_expired">平台 Cookie 失效</option>
                    <option value="delivery_failed">交付连续失败</option>
                    <option value="dispute">甲方争议</option>
                  </select>
                </div>
                <div className="mem-field">
                  <label className="ens-label">触发工位</label>
                  <select className="ens-select" value={alStation} onChange={e => setAlStation(e.target.value)}>
                    <option value="sales">销售部 · Q版降智LeadAgent</option>
                    <option value="tech_worker">技术部 · Worker猫娘</option>
                    <option value="tech_astra">技术部 · Astra 大LeadAgent</option>
                    <option value="closing">成交部</option>
                  </select>
                </div>
              </div>
              <div className="mem-field">
                <label className="ens-label">告警标题</label>
                <input className="mem-input" value={alTitle} onChange={e => setAlTitle(e.target.value)} required />
              </div>
              <div className="mem-field">
                <label className="ens-label">详细信息</label>
                <input className="mem-input" value={alMsg} onChange={e => setAlMsg(e.target.value)} />
              </div>
              <div className="mem-modal-foot">
                <button type="button" className="pill-chip sm" onClick={() => setAlertModalOpen(false)}>取消</button>
                <button type="submit" className="pill-primary sm" disabled={busyId === "alert"}>
                  🚨 亮起红警
                </button>
              </div>
            </form>
          </div>
        </div>
      ) : null}
    </section>
  );
}
