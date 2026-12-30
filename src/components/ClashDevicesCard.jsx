import { useMemo, useState } from "react";
import { apiFetch, apiPost } from "../utils/api";
import { fmtNet, fmtRel } from "../utils/format";

function hostLabel(item) {
  return String(item?.host || "").trim() || "—";
}

function emptyDraft() {
  return { name: "", ip: "", note: "" };
}

export default function ClashDevicesCard({
  clashData,
  clashError = "",
  clashLoading = false,
  onRefresh,
  variant = "compact", // "compact" (Overview) | "full" (Infra)
  ssoSessionCount = null,
  onSelectLoginLog,
  showToast
}) {
  const [manageOpen, setManageOpen] = useState(false);
  const [editingId, setEditingId] = useState(null);
  const [editDraft, setEditDraft] = useState(emptyDraft);
  const [newDraft, setNewDraft] = useState(emptyDraft);
  const [quickIp, setQuickIp] = useState(null);
  const [quickName, setQuickName] = useState("");
  const [busy, setBusy] = useState(false);
  const [localErr, setLocalErr] = useState("");

  const nodes = clashData?.nodes || [];
  const devices = clashData?.devices || [];
  const knownDevices = clashData?.known_devices || [];
  const summary = clashData?.summary || {};

  const isFull = variant === "full";
  const maxHosts = isFull ? 5 : 3;
  const visibleDevices = isFull ? devices : devices.slice(0, 6);
  const hiddenCount = Math.max(0, devices.length - visibleDevices.length);

  const onlineCount = summary.online_device_count ?? devices.length;
  const unknownCount = summary.unknown_device_count ?? devices.filter(d => d.is_unknown).length;
  const nodesOnline = summary.nodes_online ?? nodes.filter(n => n.online).length;
  const nodesTotal = summary.nodes_total ?? nodes.length;
  const allNodesDown = nodesTotal > 0 && nodesOnline === 0;
  const hasOfflineNode = nodes.some(n => !n.online);

  const offlineNames = useMemo(
    () =>
      nodes
        .filter(n => !n.online)
        .map(n => `${n.label}${n.error ? `（${n.error}）` : ""}`),
    [nodes]
  );

  const notify = (msg, isErr = false) => {
    if (showToast) showToast(msg, isErr);
  };

  const handleQuickMark = async e => {
    e.preventDefault();
    const name = quickName.trim();
    if (!quickIp || !name || busy) return;
    setBusy(true);
    setLocalErr("");
    try {
      await apiPost("/api/clash/known-devices", { name, ip: quickIp, note: "" });
      setQuickIp(null);
      setQuickName("");
      notify(`已标记 ${name}（${quickIp}）`);
      await onRefresh?.(true);
    } catch (err) {
      setLocalErr(err.message || "保存失败");
      notify(err.message || "保存失败", true);
    } finally {
      setBusy(false);
    }
  };

  const startEdit = d => {
    setLocalErr("");
    setEditingId(d.id);
    setEditDraft({
      name: d.name || "",
      ip: d.ip || "",
      note: d.note || ""
    });
  };

  const handleSaveEdit = async e => {
    e.preventDefault();
    if (!editingId || busy) return;
    const name = editDraft.name.trim();
    if (!name) {
      setLocalErr("设备名称不能为空");
      return;
    }
    setBusy(true);
    setLocalErr("");
    try {
      await apiFetch(`/api/clash/known-devices/${encodeURIComponent(editingId)}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          name,
          ip: editDraft.ip.trim(),
          note: editDraft.note.trim()
        })
      });
      setEditingId(null);
      notify(`已更新 ${name}`);
      await onRefresh?.(true);
    } catch (err) {
      setLocalErr(err.message || "更新失败");
      notify(err.message || "更新失败", true);
    } finally {
      setBusy(false);
    }
  };

  const handleCreate = async e => {
    e.preventDefault();
    if (busy) return;
    const name = newDraft.name.trim();
    if (!name) {
      setLocalErr("请输入设备名称");
      return;
    }
    setBusy(true);
    setLocalErr("");
    try {
      await apiPost("/api/clash/known-devices", {
        name,
        ip: newDraft.ip.trim(),
        note: newDraft.note.trim()
      });
      setNewDraft(emptyDraft());
      notify(`已新增 ${name}`);
      await onRefresh?.(true);
    } catch (err) {
      setLocalErr(err.message || "新增失败");
      notify(err.message || "新增失败", true);
    } finally {
      setBusy(false);
    }
  };

  const handleDelete = async d => {
    if (busy) return;
    setBusy(true);
    setLocalErr("");
    try {
      await apiFetch(`/api/clash/known-devices/${encodeURIComponent(d.id)}`, {
        method: "DELETE"
      });
      if (editingId === d.id) setEditingId(null);
      notify(`已移除 ${d.name}`);
      await onRefresh?.(true);
    } catch (err) {
      setLocalErr(err.message || "删除失败");
      notify(err.message || "删除失败", true);
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className={`card devices-card${isFull ? " is-full" : ""}`} aria-label="在线设备监测">
      <div className="card-head clash-head">
        <div className="clash-head-left">
          <h2 className="card-title">在线设备</h2>
          <span className={`badge ${onlineCount > 0 ? "ok" : ""}`}>
            {clashData ? `${onlineCount} 台在线` : "读取中"}
          </span>
          {unknownCount > 0 ? (
            <span className="badge err" role="status">
              <span className="dot sm err" />
              {unknownCount} 个陌生 IP
            </span>
          ) : null}
        </div>

        <div className="clash-head-right">
          {nodes.map(n => (
            <span
              key={n.id}
              className={`badge clash-node-pill ${n.online ? "" : "err"}`}
              title={n.online ? `${n.label}入口 · ${n.connection_count} 条活跃连接` : `${n.label}入口离线：${n.error || "不可达"}`}
            >
              <span className={`dot sm ${n.online ? "ok live" : "err"}`} />
              {n.label}
              {n.online ? (isFull ? ` · ${n.connection_count}` : "") : " 离线"}
            </span>
          ))}
          <button
            className="clash-ghost-btn"
            type="button"
            onClick={() => {
              setLocalErr("");
              setManageOpen(v => !v);
            }}
          >
            {manageOpen ? "收起名单" : "设备名单"}
          </button>
          {onRefresh ? (
            <button
              className="clash-ghost-btn"
              type="button"
              disabled={clashLoading}
              onClick={() => onRefresh(true)}
            >
              {clashLoading ? "刷新中…" : "刷新"}
            </button>
          ) : null}
        </div>
      </div>

      {clashError ? (
        <div className="clash-notice" role="status">
          Clash 连接监测暂不可达（{clashError}）{clashData ? "，已保留上次快照" : ""}
        </div>
      ) : allNodesDown ? (
        <div className="clash-notice is-warn" role="status">
          东京与香港 Clash API 当前均离线（{offlineNames.join(" · ")}），等待自动重试。
        </div>
      ) : hasOfflineNode ? (
        <div className="clash-notice" role="status">
          部分入口离线：{offlineNames.join(" · ")}，已展示其余在线节点设备。
        </div>
      ) : null}

      {isFull && clashData ? (
        <div className="clash-summary-row">
          <div className="soft-tile">
            <div className="soft-tile-k">活跃连接</div>
            <div className="soft-tile-v mono-num">{summary.total_connections ?? 0}</div>
            <div className="soft-tile-s">
              已知 {summary.known_device_count ?? 0} · 陌生 {unknownCount}
            </div>
          </div>
          <div className="soft-tile">
            <div className="soft-tile-k">累计上行</div>
            <div className="soft-tile-v mono-num">{fmtNet(summary.total_upload_bytes ?? 0)}</div>
            <div className="soft-tile-s">当前活跃连接统计</div>
          </div>
          <div className="soft-tile">
            <div className="soft-tile-k">累计下行</div>
            <div className="soft-tile-v mono-num" style={{ color: "var(--link)" }}>
              {fmtNet(summary.total_download_bytes ?? 0)}
            </div>
            <div className="soft-tile-s">当前活跃连接统计</div>
          </div>
          <div className="soft-tile">
            <div className="soft-tile-k">入口连通</div>
            <div className="soft-tile-v mono-num">
              {nodesOnline} / {nodesTotal}
            </div>
            <div className="soft-tile-s">
              {clashData.generated_at ? `同步于 ${fmtRel(clashData.generated_at)}` : "等待采样"}
            </div>
          </div>
        </div>
      ) : null}

      {!clashData && !clashError ? (
        <div className="unprobeable-note">正在读取东京 / 香港 Clash 真实连接…</div>
      ) : visibleDevices.length > 0 ? (
        <div className={`device-grid${isFull ? " is-full" : ""}`}>
          {visibleDevices.map(d => {
            const unknown = Boolean(d.is_unknown);
            const hosts = (d.top_hosts || []).slice(0, maxHosts);
            return (
              <article
                className={`device-tile clash-tile${unknown ? " is-unknown" : ""}`}
                key={d.id}
              >
                <div className="device-tile-head">
                  <span className="device-tile-name">
                    <span className={`dot sm ${unknown ? "err" : "ok live"}`} />
                    <span>{d.device_name || "陌生设备"}</span>
                  </span>
                  <div className="clash-tile-tags">
                    {unknown ? <span className="badge err clash-tag">陌生 IP</span> : null}
                    <span className="badge clash-tag">{d.entry_label}</span>
                  </div>
                </div>

                <div className="device-tile-ip mono-num">{d.source_ip}</div>

                <div className="clash-meta-line mono-num">
                  <span>{d.connection_count} 连接</span>
                  <span className="clash-sep">·</span>
                  <span>↑ {fmtNet(d.upload_bytes)}</span>
                  <span>↓ {fmtNet(d.download_bytes)}</span>
                </div>

                {hosts.length > 0 ? (
                  <div className="clash-hosts" aria-label="目标域名 Top">
                    {hosts.map(h => (
                      <span
                        className="clash-host-chip"
                        key={h.host}
                        title={`${h.host} · ${h.count} 连接 · ↑ ${fmtNet(h.upload_bytes)} / ↓ ${fmtNet(h.download_bytes)}`}
                      >
                        <span className="clash-host-name">{hostLabel(h)}</span>
                        {isFull ? (
                          <span className="clash-host-cnt mono-num">{h.count}</span>
                        ) : null}
                      </span>
                    ))}
                  </div>
                ) : (
                  <div className="clash-empty-hosts">暂无域名记录</div>
                )}

                <div className="clash-tile-foot">
                  <span className="clash-active-text">最近活跃 {fmtRel(d.last_active_at)}</span>
                  {unknown ? (
                    <button
                      className="clash-mark-btn"
                      type="button"
                      onClick={() => {
                        setLocalErr("");
                        setQuickIp(prev => (prev === d.source_ip ? null : d.source_ip));
                        setQuickName("");
                      }}
                    >
                      {quickIp === d.source_ip ? "取消" : "标记已知"}
                    </button>
                  ) : null}
                </div>

                {unknown && quickIp === d.source_ip ? (
                  <form className="clash-inline-form" onSubmit={handleQuickMark}>
                    <input
                      className="clash-input"
                      type="text"
                      maxLength={48}
                      placeholder="输入设备名（如 Owner-Mac）"
                      value={quickName}
                      onChange={e => setQuickName(e.target.value)}
                      autoFocus
                    />
                    <button className="pill-primary sm" type="submit" disabled={busy || !quickName.trim()}>
                      保存
                    </button>
                  </form>
                ) : null}
              </article>
            );
          })}
        </div>
      ) : !allNodesDown && clashData ? (
        <div className="unprobeable-note">当前东京与香港入口暂无活跃代理连接</div>
      ) : null}

      {hiddenCount > 0 ? (
        <div className="clash-more-note">还有 {hiddenCount} 台在线设备未在总览展开，可在「主机与服务」查看全部</div>
      ) : null}

      {manageOpen ? (
        <div className="clash-manage-panel">
          <div className="clash-manage-head">
            <span className="clash-manage-title">已知设备名单</span>
            <span className="metric-sub" style={{ marginTop: 0 }}>
              留空 IP 可作占位（不参与陌生判断），填入来源 IP 后自动匹配
            </span>
          </div>

          {localErr ? (
            <div className="clash-notice is-warn" role="alert" style={{ marginTop: 10 }}>
              {localErr}
            </div>
          ) : null}

          <div className="clash-known-list">
            {knownDevices.map(d => {
              const isEditing = editingId === d.id;
              return (
                <div className="clash-known-row" key={d.id}>
                  {isEditing ? (
                    <form className="clash-known-edit" onSubmit={handleSaveEdit}>
                      <input
                        className="clash-input"
                        type="text"
                        maxLength={48}
                        placeholder="设备名称"
                        value={editDraft.name}
                        onChange={e => setEditDraft(v => ({ ...v, name: e.target.value }))}
                      />
                      <input
                        className="clash-input mono-num"
                        type="text"
                        maxLength={45}
                        placeholder="来源 IP（可选）"
                        value={editDraft.ip}
                        onChange={e => setEditDraft(v => ({ ...v, ip: e.target.value }))}
                      />
                      <input
                        className="clash-input"
                        type="text"
                        maxLength={120}
                        placeholder="备注（可选）"
                        value={editDraft.note}
                        onChange={e => setEditDraft(v => ({ ...v, note: e.target.value }))}
                      />
                      <div className="clash-known-actions">
                        <button className="pill-primary sm" type="submit" disabled={busy}>
                          保存
                        </button>
                        <button
                          className="clash-ghost-btn"
                          type="button"
                          onClick={() => setEditingId(null)}
                        >
                          取消
                        </button>
                      </div>
                    </form>
                  ) : (
                    <>
                      <div className="clash-known-info">
                        <span className="clash-known-name">{d.name}</span>
                        {d.ip ? (
                          <span className="clash-known-ip mono-num">{d.ip}</span>
                        ) : (
                          <span className="badge clash-tag">待填 IP</span>
                        )}
                        {d.note ? <span className="clash-known-note">{d.note}</span> : null}
                      </div>
                      <div className="clash-known-actions">
                        <button className="clash-ghost-btn" type="button" onClick={() => startEdit(d)}>
                          编辑
                        </button>
                        <button
                          className="clash-ghost-btn is-danger"
                          type="button"
                          disabled={busy}
                          onClick={() => handleDelete(d)}
                        >
                          删除
                        </button>
                      </div>
                    </>
                  )}
                </div>
              );
            })}
          </div>

          <form className="clash-add-form" onSubmit={handleCreate}>
            <input
              className="clash-input"
              type="text"
              maxLength={48}
              placeholder="新增设备名"
              value={newDraft.name}
              onChange={e => setNewDraft(v => ({ ...v, name: e.target.value }))}
            />
            <input
              className="clash-input mono-num"
              type="text"
              maxLength={45}
              placeholder="来源 IP（可选）"
              value={newDraft.ip}
              onChange={e => setNewDraft(v => ({ ...v, ip: e.target.value }))}
            />
            <input
              className="clash-input"
              type="text"
              maxLength={120}
              placeholder="备注（可选）"
              value={newDraft.note}
              onChange={e => setNewDraft(v => ({ ...v, note: e.target.value }))}
            />
            <button className="pill-primary sm" type="submit" disabled={busy || !newDraft.name.trim()}>
              添加
            </button>
          </form>
        </div>
      ) : null}

      <div className="card-foot clash-card-foot">
        {onSelectLoginLog ? (
          <button className="pill-link" type="button" onClick={onSelectLoginLog}>
            查看登录日志与全部会话{ssoSessionCount != null ? `（${ssoSessionCount}）` : ""} →
          </button>
        ) : (
          <span className="metric-sub" style={{ marginTop: 0 }}>
            来源：sing-box Clash API（东京 / 香港），每 10s 更新
          </span>
        )}
        {onSelectLoginLog && clashData?.generated_at ? (
          <span className="clash-sync-hint">
            Clash 同步于 {fmtRel(clashData.generated_at)} · 每 10s
          </span>
        ) : null}
      </div>
    </section>
  );
}
