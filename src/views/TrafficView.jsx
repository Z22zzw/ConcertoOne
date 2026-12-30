import { useState } from "react";
import { Traffic5mChart, TrafficDaysChart } from "../components/Charts";
import NatTrafficCard from "../components/NatTrafficCard";
import { fmtMbps, fmtNet, fmtRate, fmtRel } from "../utils/format";

export default function TrafficView({
  data,
  clientRttMs,
  onCopyIp,
  copiedIp,
  natData,
  natError,
  natLoading,
  onRefreshNat
}) {
  const [daySpan, setDaySpan] = useState(7);

  const t = data?.traffic || {};
  const nodes = data?.nodes || [];
  const n0 = nodes[0] || {};
  const exitIp = n0.exit_ip || "";

  const quotaBytes = t.quota_bytes || 2000000000000;
  const quotaLabel = fmtNet(quotaBytes).replace(/\.00\s+TB$/, " TB");
  const quotaPct = t.used_bytes != null && quotaBytes ? (100 * t.used_bytes) / quotaBytes : null;
  const quotaFillCls = quotaPct != null && quotaPct >= 90 ? "err" : quotaPct != null && quotaPct >= 75 ? "warn" : "";
  const quotaBadgeCls = quotaPct != null && quotaPct >= 90 ? "err" : quotaPct != null && quotaPct >= 75 ? "warn" : "sky";
  const todaySum = t.today_rx != null && t.today_tx != null ? t.today_rx + t.today_tx : null;
  const rateTotal = t.rate_rx_bps != null && t.rate_tx_bps != null ? t.rate_rx_bps + t.rate_tx_bps : null;

  const rttCls = clientRttMs == null ? "" : clientRttMs < 160 ? "ok" : clientRttMs < 350 ? "warn" : "err";
  const rttLabel = clientRttMs != null ? `你 → 控制台 ${clientRttMs} ms` : "测速中";

  return (
    <section className="view-pane" aria-label="流量与出口">
      <div className="view-head">
        <div>
          <h1 className="view-title">流量与出口</h1>
          <p className="view-sub">月度 2 TB 配额、出口节点监听及近 6 小时 / 日流量历史（SI 十进制换算）</p>
        </div>
        <div className="view-controls">
          <div className="legend">
            <span>
              <i style={{ background: "var(--rx)" }} />
              rx 入站
            </span>
            <span>
              <i style={{ background: "var(--tx)" }} />
              tx 出站
            </span>
          </div>
          <div className="seg-pill" role="group" aria-label="日流量周期">
            {[7, 30].map(d => (
              <button key={d} type="button" className={daySpan === d ? "active" : ""} onClick={() => setDaySpan(d)}>
                {d} 天
              </button>
            ))}
          </div>
        </div>
      </div>

      <div className="split-2">
        <div className="card">
          <div className="card-head">
            <h2 className="card-title">配额与吞吐</h2>
            <span className={`badge ${quotaBadgeCls}`}>
              {quotaPct != null ? `${quotaPct.toFixed(1)}%` : `${quotaLabel} / 月`}
            </span>
          </div>
          <div className="metric-main">
            <span className="metric-val mono-num">{t.used_bytes != null ? fmtNet(t.used_bytes) : "探不到"}</span>
            <span className="metric-unit">/ {quotaLabel}</span>
          </div>
          <div className="metric-sub">
            {(t.month_rx != null || t.month_tx != null
              ? `↓ ${fmtNet(t.month_rx)} 入站 · ↑ ${fmtNet(t.month_tx)} 出站`
              : "vnstat 暂未采集到本月统计") + (t.vnstat_since ? ` · 统计自 ${t.vnstat_since}` : "")}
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
              <div className="soft-tile-k">实时速率</div>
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
        </div>

        <div className="card">
          <div className="card-head">
            <h2 className="card-title">出口通道</h2>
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
              ? `VPS 公网出口${n0.probe_at ? " · 探测于 " + fmtRel(n0.probe_at) : ""} · 浏览器→控制台实测往返`
              : "出口 IP 探不到（公网探针未返回）"}
          </div>
          <div className="stack-list">
            {nodes.map(n => {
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
            })}
          </div>
        </div>
      </div>

      <NatTrafficCard
        natData={natData}
        natError={natError}
        natLoading={natLoading}
        onRefresh={onRefreshNat}
        variant="full"
      />

      <div className="charts-stack">
        <Traffic5mChart series={t.series_5m || []} nowTs={data?.generated_at || Math.floor(Date.now() / 1000)} />
        <TrafficDaysChart
          days={t.days || []}
          daySpan={daySpan}
          serverDate={t.server_date}
          serverTz={t.server_tz}
          vnstatSince={t.vnstat_since}
        />
      </div>
    </section>
  );
}
