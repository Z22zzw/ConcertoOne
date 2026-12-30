import QuotaCard from "../components/QuotaCard";
import { Queue, Team } from "../components/Workboard";
import AgentAvatar from "../components/AgentAvatar";
import ClashDevicesCard from "../components/ClashDevicesCard";
import NatTrafficCard from "../components/NatTrafficCard";
import {
  agentKey,
  agentStatusMeta,
  fmtDur,
  fmtIEC,
  fmtMbps,
  fmtNet,
  fmtRate,
  fmtRel,
  fmtCST,
  isAlertAgent,
  splitAgents,
  svcState
} from "../utils/format";

export default function OverviewView({
  data,
  clientRttMs,
  onSelectView,
  onFocusAgent,
  onCopyIp,
  copiedIp,
  notesCount,
  filesCount,
  devicesData,
  clashData,
  clashError,
  clashLoading,
  onRefreshClash,
  natData,
  natError,
  natLoading,
  onRefreshNat,
  showToast, quotaData, tasksData, tasksError, agentsList, openTasks
}) {
  const t = data?.traffic || {};
  const sys = data?.system || {};
  const nodes = data?.nodes || [];
  const svcs = data?.services || [];
  const ag = data?.agents || {};
  const ly = data?.localagent || null;
  const counts = data?.counts || {};

  const { probeable, unprobeable } = splitAgents(ag.list || []);
  const realBadSvc = svcs.filter(s => svcState(s).kind === "err");
  const realDownNodes = nodes.filter(
    n => !n.listening && n.service_load !== "not-found" && n.service_load !== "unknown"
  );
  const agAlerts = probeable.filter(isAlertAgent).length;
  const agWorking = probeable.filter(a => {
    const g = agentStatusMeta(a.status).group;
    return g === "active" || g === "online";
  }).length;
  const agIdle = probeable.filter(a => agentStatusMeta(a.status).group === "idle").length;

  const heroSub = [sys.hostname, t.iface, sys.uptime_s && `连续运行 ${fmtDur(sys.uptime_s)}`, sys.cpu && `${sys.cpu} vCPU`].filter(Boolean).join(" · ");

  /* Traffic & Quota */
  const quotaBytes = t.quota_bytes || 2000000000000;
  const quotaLabel = fmtNet(quotaBytes).replace(/\.00\s+TB$/, " TB");
  const quotaPct = t.used_bytes != null && quotaBytes ? (100 * t.used_bytes) / quotaBytes : null;
  const quotaFillCls = quotaPct != null && quotaPct >= 90 ? "err" : quotaPct != null && quotaPct >= 75 ? "warn" : "";
  const quotaBadgeCls = quotaPct != null && quotaPct >= 90 ? "err" : quotaPct != null && quotaPct >= 75 ? "warn" : "sky";
  const todaySum = t.today_rx != null && t.today_tx != null ? t.today_rx + t.today_tx : null;
  const rateTotal = t.rate_rx_bps != null && t.rate_tx_bps != null ? t.rate_rx_bps + t.rate_tx_bps : null;

  /* Egress & Browser->Console real RTT */
  const n0 = nodes[0] || {};
  const exitIp = n0.exit_ip || "";
  const rttCls = clientRttMs == null ? "" : clientRttMs < 160 ? "ok" : clientRttMs < 350 ? "warn" : "err";
  const rttLabel = clientRttMs != null ? `你 → 控制台 ${clientRttMs} ms` : "测速中";

  /* LocalAgent summary */
  const lyUnknown = !ly?.available || ly.stale;
  const lyOnline = Boolean(ly && ly.online);
  const lyProbeAt = ly?.probe_at;
  const lyHbText = lyProbeAt ? `${fmtRel(lyProbeAt)} (${fmtCST(lyProbeAt)} CST)` : "未收到推送";
  const lyDetail = lyUnknown
    ? "探针暂不可达"
    : lyOnline
      ? `桥在线${ly.bridge_version ? " v" + ly.bridge_version : ""} · ${ly.comfy_ok ? "ComfyUI在线" : "ComfyUI未运行"}`
      : `心跳 ${lyHbText} · ${ly.comfy_ok ? "ComfyUI在线" : "ComfyUI未运行"}`;

  /* Host summary */
  const cpuPct = sys.cpu_usage_pct;
  const memPct = sys.mem_total && sys.mem_avail != null ? 100 * (1 - sys.mem_avail / sys.mem_total) : null;
  const diskPct = sys.disk && sys.disk.total && sys.disk.free != null ? 100 * (1 - sys.disk.free / sys.disk.total) : null;
  const activeCount = svcs.filter(s => s.active === "active").length;
  const deployedCount = svcs.filter(s => s.load !== "not-found" && s.active !== "unknown").length;

  const effectiveNotes = notesCount ?? counts.notes;
  const effectiveFiles = filesCount ?? counts.files;

  return (
    <section className="view-pane" aria-label="总览">
      <div className="hero">
        <h1 className="hero-title" id="hero-title">Owner 的工作台</h1>
        <p className="hero-sub" id="hero-sub">{heroSub || "任务、成员与额度"}</p>
      </div>

      <div className="cc-overview">
        <Queue tasks={tasksData} error={tasksError} openTasks={openTasks} />
        <QuotaCard quota={quotaData} />
      </div>
      <Team agents={agentsList} onSelectView={onSelectView} />
      <div className="cc-section-head"><h2>节点与流量</h2></div>
      <div className="hero-grid">
        {/* Card 1: 流量配额 */}
        <article className="card">
          <div className="card-head">
            <h2 className="card-title">流量配额</h2>
            <span className={`badge ${quotaBadgeCls}`}>
              {quotaPct != null ? `${quotaPct.toFixed(1)}%` : `${quotaLabel} / 月`}
            </span>
          </div>
          <div className="metric-main">
            <span className="metric-val mono-num">{t.used_bytes != null ? fmtNet(t.used_bytes) : "探不到"}</span>
            <span className="metric-unit">/ {quotaLabel}</span>
          </div>
          <div className="metric-sub">
            {t.month_rx != null || t.month_tx != null
              ? `↓ ${fmtNet(t.month_rx)} 入站 · ↑ ${fmtNet(t.month_tx)} 出站`
              : "vnstat 暂未采集到本月统计"}
          </div>
          <div className="progress-track">
            <div className={`progress-fill ${quotaFillCls}`} style={{ width: `${Math.min(100, quotaPct || 0)}%` }} />
          </div>
          <div className="tile-pair">
            <div className="soft-tile">
              <div className="soft-tile-k">今日累计</div>
              <div className="soft-tile-v mono-num">{todaySum != null ? fmtNet(todaySum) : "探不到"}</div>
              <div className="soft-tile-s">
                {todaySum != null
                  ? `↓ ${fmtNet(t.today_rx)} · ↑ ${fmtNet(t.today_tx)}`
                  : t.vnstat_since
                    ? "今日尚无采样"
                    : "vnstat 无记录"}
              </div>
            </div>
            <div className="soft-tile">
              <div className="soft-tile-k">实时吞吐</div>
              <div className="soft-tile-v mono-num" style={{ color: "var(--link)" }}>
                {t.rate_rx_bps != null ? `↓ ${fmtRate(t.rate_rx_bps)}` : "探不到"}
              </div>
              <div className="soft-tile-s">
                {t.rate_tx_bps != null
                  ? `↑ ${fmtRate(t.rate_tx_bps)}${rateTotal != null ? " · " + fmtMbps(rateTotal) : ""}`
                  : "/proc/net/dev 不可读"}
              </div>
            </div>
          </div>
          <div className="card-foot">
            <button className="pill-link" type="button" onClick={() => onSelectView("traffic")}>
              查看 6h 曲线与日流量 →
            </button>
          </div>
        </article>

        {/* Card 2: 出口节点 */}
        <article className="card">
          <div className="card-head">
            <h2 className="card-title">出口节点</h2>
            <span className={`badge ${rttCls}`} title="浏览器请求 /api/status 实测 HTTPS 往返延迟">
              {rttLabel}
            </span>
          </div>
          <div className="metric-main">
            <span className="metric-val ip mono-num" style={{ color: exitIp ? "var(--ink)" : "var(--ink-quiet)" }}>
              {exitIp || "探不到"}
            </span>
            {exitIp ? (
              <button
                className={`copy-pill${copiedIp ? " copied" : ""}`}
                type="button"
                onClick={() => onCopyIp(exitIp)}
              >
                {copiedIp ? "已复制" : "复制"}
              </button>
            ) : null}
          </div>
          <div className="metric-sub">
            {exitIp
              ? `VPS 公网出口${n0.probe_at ? " · 探测于 " + fmtRel(n0.probe_at) : ""} · 上方为浏览器到控制台实测 RTT`
              : "出口 IP 探不到（公网探针未返回）"}
          </div>
          <div className="stack-list">
            {nodes.length ? (
              nodes.map(n => {
                const up = n.listening;
                const unk = !up && (n.service_load === "not-found" || n.service_load === "unknown" || !n.service_load);
                const dotCls = up ? "ok live" : unk ? "unk" : "err";
                const bCls = up ? "ok" : unk ? "" : "err";
                const stTxt = up
                  ? "监听中"
                  : n.service_load === "not-found"
                    ? "未部署"
                    : unk
                      ? "探不到"
                      : n.service_active === "active"
                        ? "未监听"
                        : "已离线";
                return (
                  <div className="node-pill-row" key={n.id}>
                    <div className="node-pill-l">
                      <span className={`dot sm ${dotCls}`} />
                      <div>
                        <div className="node-pill-name">{n.name}</div>
                        <div className="node-pill-meta mono-num">
                          {n.port}/{n.proto} · sing-box {n.service_active || "unknown"}
                        </div>
                      </div>
                    </div>
                    <span className={`badge ${bCls}`}>{stTxt}</span>
                  </div>
                );
              })
            ) : (
              <div className="soft-tile">
                <div className="soft-tile-k">节点列表</div>
                <div className="soft-tile-v">无节点配置</div>
              </div>
            )}
          </div>
          <div className="card-foot">
            <button className="pill-link" type="button" onClick={() => onSelectView("traffic")}>
              查看出口与趋势明细 →
            </button>
          </div>
        </article>

        {/* Card 3: 团队与LocalAgent (仅计入真实探针节点，不把不可探占位算入分母) */}
        <article className="card card-span-2">
          <div className="card-head">
            <h2 className="card-title">团队与LocalAgent</h2>
            <span className={`badge ${agAlerts > 0 ? "warn" : agWorking > 0 ? "ok" : ""}`}>
              {probeable.length
                ? agAlerts > 0
                  ? `${agAlerts} 项留意`
                  : agWorking > 0
                    ? `${agWorking} 项在线或启用`
                    : "0 卡点"
                : "探不到"}
            </span>
          </div>
          <div className="metric-main">
            {probeable.length ? (
              agAlerts > 0 ? (
                <>
                  <span className="metric-val" style={{ color: "var(--warn)" }}>{agAlerts} 处提醒</span>
                  <span className="metric-unit">/ {probeable.length} 个可探节点</span>
                </>
              ) : agWorking > 0 ? (
                <>
                  <span className="metric-val" style={{ color: "var(--ok)" }}>
                    {agWorking} / {probeable.length}
                  </span>
                  <span className="metric-unit">在线或启用 · {agIdle} 待命</span>
                </>
              ) : (
                <>
                  <span className="metric-val">
                    {agIdle} / {probeable.length}
                  </span>
                  <span className="metric-unit">可探节点待命 · 0 卡点</span>
                </>
              )
            ) : (
              <>
                <span className="metric-val" style={{ color: "var(--ink-quiet)" }}>探不到</span>
                <span className="metric-unit">agents.json 未接入</span>
              </>
            )}
          </div>
          <div className="metric-sub">
            {ag.updated_at ? `可探探针同步于 ${fmtRel(ag.updated_at)}（仅统计真实探针）` : "探针未提供时间戳"}
          </div>

          <div className={`localagent-mini ${lyUnknown ? "" : lyOnline ? "is-ok" : "is-err"}`}>
            <AgentAvatar agent={{ id: "localagent-local", name: "本机LocalAgent" }} imgClass="av-sm" fallbackClass="av-sm-fb" />
            <div style={{ minWidth: 0, flex: 1 }}>
              <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
                <strong style={{ fontSize: 13.5, fontWeight: 540 }}>本机LocalAgent (GPU 桥)</strong>
                <span className={`badge ${lyUnknown ? "" : lyOnline ? "ok" : "err"}`} style={{ padding: "2px 9px", fontSize: 12 }}>
                  <span className={`dot sm ${lyUnknown ? "unk" : lyOnline ? "ok live" : "err"}`} />
                  {lyUnknown ? "未知" : lyOnline ? "在线" : "离线"}
                </span>
              </div>
              <div
                style={{
                  fontSize: 12,
                  color: lyUnknown ? "var(--ink-muted)" : lyOnline ? "var(--ok)" : "#8c1d18",
                  marginTop: 2,
                  whiteSpace: "nowrap",
                  overflow: "hidden",
                  textOverflow: "ellipsis"
                }}
              >
                {lyDetail}
              </div>
            </div>
          </div>

          <div className="avatar-strip">
            {probeable
              .filter(a => a.id !== "localagent-local")
              .map(a => {
                const st = agentStatusMeta(a.status);
                const key = agentKey(a);
                const shortName = String(a.name || a.id).split(" ")[0];
                return (
                  <button
                    key={key}
                    className="avatar-chip"
                    type="button"
                    title={`${a.name} · ${st.label}`}
                    onClick={() => onFocusAgent(key)}
                  >
                    <AgentAvatar agent={a} imgClass="" fallbackClass="av-xs-fb" />
                    <span>{shortName}</span>
                    <span className={`dot sm ${st.dot}`} />
                  </button>
                );
              })}
          </div>

          {unprobeable.length > 0 ? (
            <div className="unprobeable-note">
              {unprobeable.map(a => String(a.name || a.id).split(" ")[0]).join(" / ")} 在云端容器外，VPS 探不到，不展示假状态
            </div>
          ) : null}

          <div className="card-foot">
            <button className="pill-link" type="button" onClick={() => onSelectView("agents")}>
              查看 {probeable.length || 0} 个真实探针详情 →
            </button>
          </div>
        </article>
      </div>

      {/* Online devices via sing-box Clash API (Tokyo + HK) */}
      <ClashDevicesCard
        clashData={clashData}
        clashError={clashError}
        clashLoading={clashLoading}
        onRefresh={onRefreshClash}
        variant="compact"
        ssoSessionCount={devicesData?.summary?.online_count ?? null}
        onSelectLoginLog={() => onSelectView("login-log")}
        showToast={showToast}
      />

      <NatTrafficCard
        natData={natData}
        natError={natError}
        natLoading={natLoading}
        onRefresh={onRefreshNat}
        variant="compact"
        onSelectTraffic={() => onSelectView("traffic")}
      />

      <div className="quick-grid">
        <article
          className="card interactive"
          tabIndex={0}
          onClick={() => onSelectView("infra")}
          onKeyDown={e => {
            if (e.key === "Enter" || e.key === " ") {
              e.preventDefault();
              onSelectView("infra");
            }
          }}
        >
          <div className="card-head">
            <h3 className="card-title">主机与云端服务</h3>
            <span className={`badge ${realBadSvc.length ? "err" : deployedCount && activeCount === deployedCount ? "ok" : ""}`}>
              {realBadSvc.length ? `${realBadSvc.length} 异常` : `${activeCount}/${deployedCount || svcs.length} 正常`}
            </span>
          </div>
          <div className="metric-main">
            <span className="metric-val mono-num">
              {cpuPct != null ? `${cpuPct.toFixed(1)}%` : sys.load ? sys.load[0].toFixed(2) : "—"}
            </span>
            <span className="metric-unit">
              {cpuPct != null ? `CPU · Load ${sys.load ? sys.load[0].toFixed(2) : "—"}` : "Load 1m"}
            </span>
          </div>
          <div className="metric-sub">
            内存 {memPct != null ? `${memPct.toFixed(0)}%` : "—"} · 磁盘 {diskPct != null ? `${diskPct.toFixed(0)}%` : "—"} · 服务{" "}
            {activeCount}/{deployedCount || svcs.length}
          </div>
        </article>

        <article
          className="card interactive"
          tabIndex={0}
          onClick={() => onSelectView("notes")}
          onKeyDown={e => {
            if (e.key === "Enter" || e.key === " ") {
              e.preventDefault();
              onSelectView("notes");
            }
          }}
        >
          <div className="card-head">
            <h3 className="card-title">闪念笔记</h3>
            <span className="badge">{effectiveNotes != null ? `${effectiveNotes} 条` : "—"}</span>
          </div>
          <div className="metric-main">
            <span className="metric-val mono-num">{effectiveNotes ?? 0}</span>
            <span className="metric-unit">条本地持久化记录</span>
          </div>
          <div className="metric-sub">
            {effectiveNotes > 0 ? "点击查看并管理闪念笔记" : "暂无记录 · 点击记下第一条闪念"}
          </div>
        </article>

        <article
          className="card interactive"
          tabIndex={0}
          onClick={() => onSelectView("files")}
          onKeyDown={e => {
            if (e.key === "Enter" || e.key === " ") {
              e.preventDefault();
              onSelectView("files");
            }
          }}
        >
          <div className="card-head">
            <h3 className="card-title">共享文件</h3>
            <span className="badge">{diskPct != null ? `磁盘已用 ${diskPct.toFixed(0)}%` : "/srv/share"}</span>
          </div>
          <div className="metric-main">
            <span className="metric-val mono-num">{effectiveFiles ?? "—"}</span>
            <span className="metric-unit">个根目录条目</span>
          </div>
          <div className="metric-sub">
            {effectiveFiles != null
              ? `根目录共有 ${effectiveFiles} 个项目${sys.disk?.free != null ? `（可用 ${fmtIEC(sys.disk.free)}）` : ""}`
              : "点击浏览、上传或下载服务器文件"}
          </div>
        </article>
      </div>
    </section>
  );
}
