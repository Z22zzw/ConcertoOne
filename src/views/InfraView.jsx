import { SysHistoryChart } from "../components/Charts";
import ClashDevicesCard from "../components/ClashDevicesCard";
import NatTrafficCard from "../components/NatTrafficCard";
import { fmtDur, fmtIEC, fmtNet, fmtRate, svcState } from "../utils/format";

export default function InfraView({
  data,
  clashData,
  clashError,
  clashLoading,
  onRefreshClash,
  natData,
  natError,
  natLoading,
  onRefreshNat,
  showToast
}) {
  const sys = data?.system || {};
  const t = data?.traffic || {};
  const svcs = data?.services || [];

  const osParts = [sys.hostname, sys.os_name, sys.kernel ? `Linux ${sys.kernel}` : null].filter(Boolean);
  const cpuPct = sys.cpu_usage_pct;
  const bd = sys.cpu_breakdown;
  const cpuDetailParts = [];
  if (bd) cpuDetailParts.push(`用户态 ${bd.user_pct}% · 内核 ${bd.sys_pct}% · I/O等待 ${bd.iowait_pct}%`);
  if (sys.cpu_model) cpuDetailParts.push(sys.cpu_model);

  const memPct = sys.mem_total && sys.mem_avail != null ? 100 * (1 - sys.mem_avail / sys.mem_total) : null;
  const memUsed = sys.mem_total && sys.mem_avail != null ? sys.mem_total - sys.mem_avail : null;
  const cacheBytes = (sys.mem_buffers || 0) + (sys.mem_cached || 0);
  const swapUsed = sys.swap_total != null && sys.swap_free != null ? sys.swap_total - sys.swap_free : null;

  const diskPct = sys.disk && sys.disk.total && sys.disk.free != null ? 100 * (1 - sys.disk.free / sys.disk.total) : null;
  const diskUsed = sys.disk && sys.disk.total && sys.disk.free != null ? sys.disk.total - sys.disk.free : null;

  const net = sys.net || {};
  const realBadSvc = svcs.filter(s => svcState(s).kind === "err");
  const activeCount = svcs.filter(s => s.active === "active").length;
  const deployedCount = svcs.filter(s => s.load !== "not-found" && s.active !== "unknown").length;
  const sortedSvcs = realBadSvc.length
    ? [...svcs].sort((a, b) => (svcState(a).kind === "err" ? 0 : 1) - (svcState(b).kind === "err" ? 0 : 1))
    : svcs;

  return (
    <section className="view-pane" aria-label="主机与服务">
      <div className="view-head">
        <div>
          <h1 className="view-title">主机与服务</h1>
          <p className="view-sub">原生服务器资源采样与云端 systemd 服务健康</p>
        </div>
        <div className="view-controls">
          <span className="chart-meta-pill">{osParts.join(" · ") || "Tokyo VPS"}</span>
        </div>
      </div>

      <div className="infra-kpis">
        {/* CPU */}
        <div className="card">
          <div className="card-head">
            <h2 className="card-title">CPU 使用率</h2>
            <span className="badge">{sys.cpu || "—"} vCPU</span>
          </div>
          <div className="metric-main">
            <span className="metric-val mono-num">{cpuPct != null ? `${cpuPct.toFixed(1)}%` : "采样中"}</span>
            <span className="metric-unit">
              {sys.load ? `Load ${sys.load.map(x => x.toFixed(2)).join(" / ")}` : "Load —"}
            </span>
          </div>
          <div className="metric-sub">{cpuDetailParts.join(" · ") || "等待 /proc/stat 二次采样"}</div>
          <div className="progress-track">
            <div
              className={`progress-fill ${cpuPct != null && cpuPct >= 90 ? "err" : cpuPct != null && cpuPct >= 75 ? "warn" : ""}`}
              style={{ width: `${Math.min(100, cpuPct || 0)}%` }}
            />
          </div>
          <div className="core-bars">
            {(sys.cpu_cores || []).map(c => {
              const p = Math.min(100, Math.max(0, c.usage_pct || 0));
              const cls = p >= 90 ? "err" : p >= 75 ? "warn" : "";
              return (
                <div className="core-chip" key={c.core}>
                  <div className="core-chip-top">
                    <span>{c.core}</span>
                    <span className="mono-num">{p.toFixed(0)}%</span>
                  </div>
                  <div className="sys-bar">
                    <i className={cls} style={{ width: `${p}%` }} />
                  </div>
                </div>
              );
            })}
          </div>
        </div>

        {/* Memory & Swap */}
        <div className="card">
          <div className="card-head">
            <h2 className="card-title">内存与交换分区</h2>
            <span className="badge">{sys.mem_total ? fmtIEC(sys.mem_total) : "—"}</span>
          </div>
          <div className="metric-main">
            <span className="metric-val mono-num">{memPct != null ? `${memPct.toFixed(1)}%` : "—"}</span>
            <span className="metric-unit">
              {memUsed != null ? `${fmtIEC(memUsed)} / ${fmtIEC(sys.mem_total)}` : "—"}
            </span>
          </div>
          <div className="metric-sub">{memUsed != null ? "已分配内存（含可回收页外活跃内存）" : "探不到"}</div>
          <div className="progress-track">
            <div
              className={`progress-fill ${memPct != null && memPct >= 92 ? "err" : memPct != null && memPct >= 80 ? "warn" : ""}`}
              style={{ width: `${Math.min(100, memPct || 0)}%` }}
            />
          </div>
          <div className="tile-pair">
            <div className="soft-tile">
              <div className="soft-tile-k">可用 / 缓存</div>
              <div className="soft-tile-v mono-num">{sys.mem_avail != null ? fmtIEC(sys.mem_avail) : "—"}</div>
              <div className="soft-tile-s">{cacheBytes > 0 ? `缓存 ${fmtIEC(cacheBytes)}` : "—"}</div>
            </div>
            <div className="soft-tile">
              <div className="soft-tile-k">Swap</div>
              <div className="soft-tile-v mono-num">
                {sys.swap_total ? `${fmtIEC(swapUsed)} / ${fmtIEC(sys.swap_total)}` : "未启用"}
              </div>
              <div className="soft-tile-s">
                {sys.swap_total ? `空闲 ${fmtIEC(sys.swap_free)}` : "Swap 0 B"}
              </div>
            </div>
          </div>
        </div>

        {/* Disk */}
        <div className="card">
          <div className="card-head">
            <h2 className="card-title">根分区磁盘 /</h2>
            <span className="badge">{sys.disk?.total ? fmtIEC(sys.disk.total) : "—"}</span>
          </div>
          <div className="metric-main">
            <span className="metric-val mono-num">{diskPct != null ? `${diskPct.toFixed(1)}%` : "—"}</span>
            <span className="metric-unit">
              {diskUsed != null ? `${fmtIEC(diskUsed)} / ${fmtIEC(sys.disk.total)}` : "—"}
            </span>
          </div>
          <div className="metric-sub">
            {sys.disk?.free != null ? `可用剩余空间 ${fmtIEC(sys.disk.free)}` : "探不到"}
          </div>
          <div className="progress-track">
            <div
              className={`progress-fill ${diskPct != null && diskPct >= 92 ? "err" : diskPct != null && diskPct >= 80 ? "warn" : ""}`}
              style={{ width: `${Math.min(100, diskPct || 0)}%` }}
            />
          </div>
        </div>

        {/* Network & Sockets */}
        <div className="card">
          <div className="card-head">
            <h2 className="card-title">网络接口与连接</h2>
            <span className="badge">{net.iface || t.iface || "—"}</span>
          </div>
          <div className="metric-main">
            <span className="metric-val mono-num">{sys.tcp_inuse != null ? String(sys.tcp_inuse) : "探不到"}</span>
            <span className="metric-unit">TCP inuse</span>
          </div>
          <div className="metric-sub">
            TIME_WAIT {sys.tcp_tw != null ? sys.tcp_tw : "—"} · UDP inuse {sys.udp_inuse != null ? sys.udp_inuse : "—"} · up{" "}
            {fmtDur(sys.uptime_s)}
          </div>
          <div className="tile-pair">
            <div className="soft-tile">
              <div className="soft-tile-k">实时入站</div>
              <div className="soft-tile-v mono-num" style={{ color: "var(--link)" }}>
                {net.rx_bps != null ? fmtRate(net.rx_bps) : fmtRate(t.rate_rx_bps)}
              </div>
              <div className="soft-tile-s">
                {net.rx_bytes != null ? `累计 ${fmtNet(net.rx_bytes)}` : "实时采样"}
              </div>
            </div>
            <div className="soft-tile">
              <div className="soft-tile-k">实时出站</div>
              <div className="soft-tile-v mono-num">
                {net.tx_bps != null ? fmtRate(net.tx_bps) : fmtRate(t.rate_tx_bps)}
              </div>
              <div className="soft-tile-s">
                {net.tx_bytes != null ? `累计 ${fmtNet(net.tx_bytes)}` : "实时采样"}
              </div>
            </div>
          </div>
        </div>
      </div>

      <SysHistoryChart history={sys.history || []} />

      <div className="card svc-card">
        <div className="card-head">
          <h2 className="card-title">云端服务健康 (systemd)</h2>
          <span className={`badge ${realBadSvc.length ? "err" : deployedCount && activeCount === deployedCount ? "ok" : ""}`}>
            {deployedCount ? `${activeCount}/${deployedCount} active` : `${svcs.length} 探不到`}
          </span>
        </div>
        <div className="svc-grid">
          {sortedSvcs.length ? (
            sortedSvcs.map(s => {
              const st = svcState(s);
              const dotCls = st.kind === "ok" ? "ok" : st.kind === "warn" ? "warn" : st.kind === "unk" ? "unk" : "err";
              const pillCls = st.kind === "err" ? "svc-pill is-err" : st.kind === "warn" ? "svc-pill is-warn" : "svc-pill";
              return (
                <div className={pillCls} key={s.name}>
                  <div className="svc-pill-l">
                    <span className={`dot sm ${dotCls}`} />
                    <div style={{ minWidth: 0 }}>
                      <div className="svc-name">{s.name}</div>
                      <div className="svc-port mono-num">{s.port}</div>
                    </div>
                  </div>
                  <span className={`svc-up ${st.kind} mono-num`}>{st.text}</span>
                </div>
              );
            })
          ) : (
            <div className="soft-tile">无服务定义</div>
          )}
        </div>
      </div>

      <ClashDevicesCard
        clashData={clashData}
        clashError={clashError}
        clashLoading={clashLoading}
        onRefresh={onRefreshClash}
        variant="full"
        showToast={showToast}
      />

      <NatTrafficCard
        natData={natData}
        natError={natError}
        natLoading={natLoading}
        onRefresh={onRefreshNat}
        variant="compact"
      />
    </section>
  );
}
